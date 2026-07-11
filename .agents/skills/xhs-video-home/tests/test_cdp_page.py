import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

import cdp_page


class FakeSocket:
    def __init__(self):
        self.sent = []
        self.responses = []
        self.closed = False

    def send(self, raw):
        message = json.loads(raw)
        self.sent.append(message)
        method = message["method"]
        result = {}
        if method == "Target.createTarget":
            result = {"targetId": "new-target"}
        elif method == "Target.attachToTarget":
            result = {"sessionId": "new-session"}
        elif method == "Runtime.evaluate":
            result = {"result": {"value": "ok"}}
        self.responses.append(
            {"method": "Target.targetInfoChanged", "params": {}}
        )
        self.responses.append({"id": message["id"], "result": result})

    def recv(self):
        return json.dumps(self.responses.pop(0))

    def settimeout(self, timeout):
        self.timeout = timeout

    def close(self):
        self.closed = True


class CdpPageTests(unittest.TestCase):
    def open_page(self):
        socket = FakeSocket()
        patches = (
            patch.object(cdp_page, "resolve_cdp_url", return_value="ws://example/devtools/browser/test"),
            patch.object(cdp_page.websocket, "create_connection", return_value=socket),
        )
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        return cdp_page.CdpPage.open(), socket

    def test_open_attaches_only_the_new_target(self):
        page, socket = self.open_page()
        page.close()

        methods = [message["method"] for message in socket.sent]
        self.assertIn("Target.createTarget", methods)
        self.assertIn("Target.attachToTarget", methods)
        self.assertIn("Target.closeTarget", methods)
        self.assertNotIn("Target.getTargets", methods)
        self.assertNotIn("Target.setAutoAttach", methods)

        attach = next(message for message in socket.sent if message["method"] == "Target.attachToTarget")
        self.assertEqual(attach["params"]["targetId"], "new-target")
        page_commands = [message for message in socket.sent if message["method"].startswith(("Page.", "Runtime."))]
        self.assertTrue(page_commands)
        self.assertTrue(all(message.get("sessionId") == "new-session" for message in page_commands))
        self.assertTrue(socket.closed)

    def test_evaluate_serializes_function_argument(self):
        page, socket = self.open_page()
        try:
            self.assertEqual(page.evaluate("(value) => value.name", {"name": "demo"}), "ok")
        finally:
            page.close()

        evaluate = next(message for message in socket.sent if message["method"] == "Runtime.evaluate")
        self.assertIn('({"name": "demo"})', evaluate["params"]["expression"])


if __name__ == "__main__":
    unittest.main()
