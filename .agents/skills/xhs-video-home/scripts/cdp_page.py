"""Small target-scoped CDP page driver for an existing Chrome session."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Pattern
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, build_opener

try:
    import websocket
except ImportError as exc:  # pragma: no cover - environment failure
    raise RuntimeError(
        "xhs-video-home requires websocket-client. Install it with: pip install websocket-client"
    ) from exc


DEFAULT_CDP_CANDIDATES = [
    "http://127.0.0.1:9222",
    "http://[::1]:9222",
    "http://localhost:9222",
]
URL_OPENER = build_opener(ProxyHandler({}))
_MISSING = object()


class CdpError(RuntimeError):
    pass


class CdpTimeoutError(CdpError):
    pass


def resolve_cdp_url(cdp_url: str | None) -> str:
    if cdp_url and (cdp_url.startswith("ws://") or cdp_url.startswith("wss://")):
        return cdp_url

    candidates = [cdp_url] if cdp_url else DEFAULT_CDP_CANDIDATES
    failures: list[str] = []
    for candidate in candidates:
        if not candidate:
            continue
        try:
            with URL_OPENER.open(candidate.rstrip("/") + "/json/version", timeout=3) as response:
                payload = json.load(response)
        except (HTTPError, OSError, URLError, json.JSONDecodeError) as exc:
            failures.append(f"{candidate}: {exc}")
            continue
        websocket_url = payload.get("webSocketDebuggerUrl")
        if websocket_url:
            return str(websocket_url)
        failures.append(f"{candidate}: missing webSocketDebuggerUrl")

    raise CdpError(
        "No usable Chrome DevTools endpoint found. Start Chrome with --remote-debugging-port=9222.\n"
        + "\n".join(failures)
    )


class _CdpConnection:
    def __init__(self, websocket_url: str, connect_timeout_ms: int = 5000):
        try:
            self._socket = websocket.create_connection(
                websocket_url,
                timeout=connect_timeout_ms / 1000,
                suppress_origin=True,
            )
        except Exception as exc:
            raise CdpError(f"Could not connect to Chrome DevTools websocket: {exc}") from exc
        self._next_id = 0
        self._closed = False

    def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
        timeout_ms: int = 5000,
    ) -> dict[str, Any]:
        if self._closed:
            raise CdpError(f"CDP connection is closed before {method}")
        self._next_id += 1
        request_id = self._next_id
        message: dict[str, Any] = {
            "id": request_id,
            "method": method,
            "params": params or {},
        }
        if session_id:
            message["sessionId"] = session_id
        try:
            self._socket.send(json.dumps(message, ensure_ascii=False))
        except Exception as exc:
            raise CdpError(f"CDP send failed for {method}: {exc}") from exc

        deadline = time.monotonic() + timeout_ms / 1000
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CdpTimeoutError(f"CDP command timed out after {timeout_ms}ms: {method}")
            self._socket.settimeout(max(remaining, 0.05))
            try:
                payload = json.loads(self._socket.recv())
            except websocket.WebSocketTimeoutException as exc:
                raise CdpTimeoutError(f"CDP command timed out after {timeout_ms}ms: {method}") from exc
            except Exception as exc:
                raise CdpError(f"CDP receive failed for {method}: {exc}") from exc
            if payload.get("id") != request_id:
                continue
            if payload.get("error"):
                error = payload["error"]
                raise CdpError(
                    f"CDP command failed: {method}: code={error.get('code')} message={error.get('message')}"
                )
            return payload.get("result") or {}

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._socket.close()


class _CdpMouse:
    def __init__(self, page: "CdpPage"):
        self._page = page
        self._position: tuple[float, float] | None = None

    def click(self, x: float, y: float) -> None:
        common = {"x": float(x), "y": float(y), "button": "left", "clickCount": 1}
        self._page._send("Input.dispatchMouseEvent", {**common, "type": "mouseMoved"})
        self._page._send("Input.dispatchMouseEvent", {**common, "type": "mousePressed"})
        self._page._send("Input.dispatchMouseEvent", {**common, "type": "mouseReleased"})
        self._position = (float(x), float(y))

    def human_click(
        self,
        x: float,
        y: float,
        *,
        start_x: float,
        start_y: float,
        control_x: float,
        control_y: float,
        duration_ms: int,
        steps: int,
        hover_ms: int,
        press_ms: int,
    ) -> None:
        if duration_ms < 0 or hover_ms < 0 or press_ms < 0:
            raise ValueError("Human mouse timing values must be >= 0")
        if steps < 2:
            raise ValueError("Human mouse movement requires at least 2 steps")

        origin_x, origin_y = self._position or (float(start_x), float(start_y))
        target_x, target_y = float(x), float(y)
        interval_ms = duration_ms / steps
        for index in range(steps + 1):
            progress = index / steps
            inverse = 1.0 - progress
            point_x = inverse * inverse * origin_x + 2 * inverse * progress * control_x + progress * progress * target_x
            point_y = inverse * inverse * origin_y + 2 * inverse * progress * control_y + progress * progress * target_y
            self._page._send(
                "Input.dispatchMouseEvent",
                {"type": "mouseMoved", "x": point_x, "y": point_y, "button": "none"},
            )
            if index < steps and interval_ms:
                self._page.wait_for_timeout(round(interval_ms))

        if hover_ms:
            self._page.wait_for_timeout(hover_ms)
        common = {"x": target_x, "y": target_y, "button": "left", "clickCount": 1}
        self._page._send("Input.dispatchMouseEvent", {**common, "type": "mousePressed"})
        if press_ms:
            self._page.wait_for_timeout(press_ms)
        self._page._send("Input.dispatchMouseEvent", {**common, "type": "mouseReleased"})
        self._position = (target_x, target_y)


class CdpPage:
    """Owns one new Chrome target without initializing any pre-existing targets."""

    def __init__(self, connection: _CdpConnection, target_id: str, session_id: str):
        self._connection = connection
        self._target_id = target_id
        self._session_id = session_id
        self._default_timeout_ms = 30000
        self._closed = False
        self.mouse = _CdpMouse(self)

    @classmethod
    def open(cls, cdp_url: str | None = None, *, background: bool = True) -> "CdpPage":
        connection = _CdpConnection(resolve_cdp_url(cdp_url))
        target_id = ""
        try:
            target = connection.send(
                "Target.createTarget",
                {"url": "about:blank", "background": background},
            )
            target_id = str(target.get("targetId") or "")
            if not target_id:
                raise CdpError("Target.createTarget returned no targetId")
            attached = connection.send(
                "Target.attachToTarget",
                {"targetId": target_id, "flatten": True},
            )
            session_id = str(attached.get("sessionId") or "")
            if not session_id:
                raise CdpError("Target.attachToTarget returned no sessionId")
            page = cls(connection, target_id, session_id)
            page._send("Page.enable")
            page._send("Runtime.enable")
            page._send("Page.setLifecycleEventsEnabled", {"enabled": True})
            return page
        except Exception:
            if target_id:
                try:
                    connection.send("Target.closeTarget", {"targetId": target_id}, timeout_ms=2000)
                except Exception:
                    pass
            connection.close()
            raise

    def __enter__(self) -> "CdpPage":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        try:
            self.close()
        except Exception:
            if exc_type is None:
                raise

    def _send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_ms: int | None = None,
    ) -> dict[str, Any]:
        return self._connection.send(
            method,
            params,
            session_id=self._session_id,
            timeout_ms=timeout_ms or self._default_timeout_ms,
        )

    def set_default_timeout(self, timeout_ms: int) -> None:
        self._default_timeout_ms = timeout_ms

    @property
    def target_id(self) -> str:
        return self._target_id

    def activate(self) -> None:
        self._connection.send(
            "Target.activateTarget",
            {"targetId": self._target_id},
            timeout_ms=self._default_timeout_ms,
        )

    def target_infos(self) -> list[dict[str, Any]]:
        result = self._connection.send(
            "Target.getTargets",
            timeout_ms=self._default_timeout_ms,
        )
        return [item for item in result.get("targetInfos") or [] if isinstance(item, dict)]

    def close_target(self, target_id: str) -> None:
        if not target_id or target_id == self._target_id:
            return
        self._connection.send(
            "Target.closeTarget",
            {"targetId": target_id},
            timeout_ms=3000,
        )

    def wait_for_timeout(self, timeout_ms: int) -> None:
        time.sleep(timeout_ms / 1000)

    def _expression(self, script: str, arg: Any) -> str:
        source = script.strip()
        if arg is not _MISSING:
            return f"({source})({json.dumps(arg, ensure_ascii=False)})"
        if source.startswith("function") or re.match(
            r"^(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>",
            source,
        ):
            return f"({source})()"
        return source

    def evaluate(self, script: str, arg: Any = _MISSING, *, timeout_ms: int | None = None) -> Any:
        response = self._send(
            "Runtime.evaluate",
            {
                "expression": self._expression(script, arg),
                "returnByValue": True,
                "awaitPromise": True,
            },
            timeout_ms=timeout_ms,
        )
        if response.get("exceptionDetails"):
            details = response["exceptionDetails"]
            description = (
                (details.get("exception") or {}).get("description")
                or details.get("text")
                or "unknown"
            )
            raise CdpError(f"Runtime.evaluate failed: {description}")
        return (response.get("result") or {}).get("value")

    def _wait_until(self, predicate, *, timeout_ms: int, description: str) -> Any:
        deadline = time.monotonic() + timeout_ms / 1000
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                value = predicate()
                if value:
                    return value
            except CdpError as exc:
                last_error = exc
            time.sleep(0.1)
        suffix = f"; last_error={last_error}" if last_error else ""
        raise CdpTimeoutError(f"Timed out after {timeout_ms}ms waiting for {description}{suffix}")

    def goto(self, url: str, *, wait_until: str = "domcontentloaded", timeout: int | None = None) -> None:
        if wait_until != "domcontentloaded":
            raise ValueError(f"Unsupported wait_until value: {wait_until}")
        timeout_ms = timeout or self._default_timeout_ms
        result = self._send("Page.navigate", {"url": url}, timeout_ms=timeout_ms)
        if result.get("errorText"):
            raise CdpError(f"Page.navigate failed: {result['errorText']}")
        self._wait_until(
            lambda: self.evaluate(
                "document.readyState === 'interactive' || document.readyState === 'complete'",
                timeout_ms=min(2000, timeout_ms),
            ),
            timeout_ms=timeout_ms,
            description="DOM content loaded",
        )

    def wait_for_selector(
        self,
        selector: str,
        *,
        state: str = "attached",
        timeout: int | None = None,
    ) -> None:
        if state != "attached":
            raise ValueError(f"Unsupported selector state: {state}")
        timeout_ms = timeout or self._default_timeout_ms
        selector_json = json.dumps(selector, ensure_ascii=False)
        self._wait_until(
            lambda: self.evaluate(
                f"Boolean(document.querySelector({selector_json}))",
                timeout_ms=min(2000, timeout_ms),
            ),
            timeout_ms=timeout_ms,
            description=f"selector attached: {selector}",
        )

    def wait_for_url(self, pattern: Pattern[str] | str, *, timeout: int | None = None) -> str:
        matcher = pattern if hasattr(pattern, "search") else re.compile(str(pattern))
        return self._wait_until(
            lambda: (current if matcher.search(current := self.url) else ""),
            timeout_ms=timeout or self._default_timeout_ms,
            description="URL match",
        )

    @property
    def url(self) -> str:
        return str(self.evaluate("location.href") or "")

    def body_text(self, *, timeout_ms: int = 1500) -> str:
        return str(self.evaluate("document.body?.innerText || ''", timeout_ms=timeout_ms) or "")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._connection.send(
                "Target.closeTarget",
                {"targetId": self._target_id},
                timeout_ms=3000,
            )
        finally:
            self._connection.close()
