import json
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from unittest import mock

import download_bili_following_latest as bili
import lark_cli_runtime as runtime


class LarkCliRuntimeTests(unittest.TestCase):
    def make_env(self, root: Path) -> tuple[dict[str, str], Path]:
        executable = root / "lark-cli.exe"
        executable.touch()
        return (
            {
                "PATH": "",
                "LARK_CLI_BINARY": str(executable),
                "LARK_CLI_RUNTIME_LOG": str(root / "runtime.jsonl"),
            },
            executable,
        )

    def test_transient_credential_read_retries_in_new_process(self):
        missing = CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr=json.dumps(
                {
                    "ok": False,
                    "error": {
                        "type": "auth",
                        "subtype": "token_missing",
                        "message": "missing client_secret",
                    },
                }
            ),
        )
        success = CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps({"ok": True, "data": {"fields": []}}),
            stderr="",
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            env, executable = self.make_env(root)
            runner = mock.Mock(side_effect=[missing, success])
            sleep = mock.Mock()
            with mock.patch.object(
                runtime,
                "_process_identity",
                return_value={"username": "test-user", "sid": "test-sid"},
            ):
                result = runtime.run_lark_cli_command(
                    [
                        "lark-cli",
                        "--profile",
                        "profile-1",
                        "base",
                        "+field-list",
                        "--base-token",
                        "secret-base-token",
                    ],
                    cwd=root,
                    env=env,
                    retry_delays=(0,),
                    runner=runner,
                    sleep_fn=sleep,
                )

            self.assertEqual(result.returncode, 0)
            self.assertEqual(runner.call_count, 2)
            self.assertEqual(runner.call_args_list[0].args[0][0], str(executable.resolve()))
            sleep.assert_called_once_with(0.0)
            events = [
                json.loads(line)
                for line in (root / "runtime.jsonl").read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(
                [event["classification"] for event in events],
                ["transient_credential_read", "success"],
            )
            self.assertEqual(events[0]["operation"], "base +field-list")
            self.assertEqual(events[0]["profile"], "profile-1")
            self.assertNotIn(
                "secret-base-token",
                (root / "runtime.jsonl").read_text(encoding="utf-8"),
            )

    def test_non_retryable_error_fails_without_retry(self):
        denied = CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr=json.dumps(
                {
                    "ok": False,
                    "error": {
                        "type": "api",
                        "subtype": "permission_denied",
                        "code": 99991679,
                    },
                }
            ),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            env, _ = self.make_env(root)
            runner = mock.Mock(return_value=denied)
            sleep = mock.Mock()
            with (
                mock.patch.object(
                    runtime,
                    "_process_identity",
                    return_value={"username": "test-user", "sid": "test-sid"},
                ),
                self.assertRaisesRegex(RuntimeError, "classification=non_retryable"),
            ):
                runtime.run_lark_cli_command(
                    ["lark-cli", "--profile", "profile-1", "base", "+field-list"],
                    cwd=root,
                    env=env,
                    retry_delays=(0, 0),
                    runner=runner,
                    sleep_fn=sleep,
                )
            runner.assert_called_once()
            sleep.assert_not_called()

    def test_bilibili_precheck_uses_structured_verified_user_status(self):
        available = CompletedProcess(args=[], returncode=0, stdout="1.0.78", stderr="")
        auth = CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(
                {
                    "identity": "user",
                    "verified": True,
                    "identities": {
                        "user": {
                            "status": "ready",
                            "available": True,
                            "verified": True,
                            "tokenStatus": "valid",
                        }
                    },
                }
            ),
            stderr="",
        )
        with mock.patch.object(
            bili,
            "run_command",
            side_effect=[available, available, available, auth],
        ) as run:
            bili.precheck({"profile": "profile-1"})

        self.assertEqual(run.call_count, 4)
        self.assertIn("--json", run.call_args_list[-1].args[0])
        self.assertIn("--verify", run.call_args_list[-1].args[0])

    def test_bilibili_precheck_rejects_unverified_user(self):
        available = CompletedProcess(args=[], returncode=0, stdout="1.0.78", stderr="")
        auth = CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(
                {
                    "identity": "user",
                    "verified": False,
                    "identities": {
                        "user": {
                            "status": "ready",
                            "available": True,
                            "verified": False,
                            "tokenStatus": "valid",
                        }
                    },
                }
            ),
            stderr="",
        )
        with (
            mock.patch.object(
                bili,
                "run_command",
                side_effect=[available, available, available, auth],
            ),
            self.assertRaisesRegex(RuntimeError, "user identity is not ready"),
        ):
            bili.precheck({"profile": "profile-1"})


if __name__ == "__main__":
    unittest.main()
