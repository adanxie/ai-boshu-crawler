from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path
from typing import TextIO


TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def _append_log(log_path: Path, line: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(line)


def emit_durable(
    message: str,
    *,
    log_path: Path,
    stream: TextIO | None = None,
) -> None:
    """Persist progress before attempting terminal output.

    Codex command runners may close their output handle when the caller times out.
    That is an observability-channel failure, not a data-sync failure. The durable
    log remains authoritative; failures to write that log are deliberately raised.
    """

    timestamp = datetime.now().strftime(TIME_FORMAT)
    prefix = f"{timestamp} pid={os.getpid()}"
    _append_log(log_path, f"{prefix} {message}\n")
    target = stream if stream is not None else sys.stdout
    try:
        print(message, file=target, flush=True)
    except (OSError, ValueError) as exc:
        _append_log(
            log_path,
            f"{prefix} terminal_output_failed={type(exc).__name__}: {exc}\n",
        )
