import errno
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from durable_progress import emit_durable


class DurableProgressTests(unittest.TestCase):
    def test_terminal_failure_is_recorded_without_interrupting_work(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "progress.log"
            with mock.patch(
                "builtins.print",
                side_effect=OSError(errno.EINVAL, "Invalid argument"),
            ):
                emit_durable("candidate 149 ok", log_path=log_path)

            content = log_path.read_text(encoding="utf-8")
            self.assertIn("candidate 149 ok", content)
            self.assertIn("terminal_output_failed=OSError", content)
            self.assertIn("Invalid argument", content)

    def test_durable_log_failure_is_not_swallowed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "progress.log"
            log_path.mkdir()
            with self.assertRaises(OSError):
                emit_durable("must fail fast", log_path=log_path)


if __name__ == "__main__":
    unittest.main()
