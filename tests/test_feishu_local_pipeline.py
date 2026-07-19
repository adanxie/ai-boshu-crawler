import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import run_feishu_local_sync as pipeline


class FakeRunner:
    def __init__(self, manifest_root: Path, outcomes: dict[str, tuple[int, str]]):
        self.manifest_root = manifest_root
        self.outcomes = outcomes
        self.calls: list[str] = []

    def __call__(self, command, *, cwd):
        script_name = Path(command[1]).name
        self.calls.append(script_name)
        return_code, manifest_status = self.outcomes[script_name]
        suffix = (
            "feishu-local-sync.json"
            if script_name == "sync_feishu_base_to_local.py"
            else "feishu-transcript-mirror.json"
        )
        payload = {
            "status": manifest_status,
            "summary": {"read": 5},
            "counts": {"mirrored": 1, "unchanged": 4, "error": 0},
        }
        path = self.manifest_root / f"{len(self.calls):02d}-{suffix}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
        return subprocess.CompletedProcess(command, return_code)


class FeishuLocalPipelineTests(unittest.TestCase):
    def make_stages(self, root: Path):
        base_script = root / "sync_feishu_base_to_local.py"
        transcript_script = root / "sync_feishu_transcript_docs_to_local.py"
        base_script.write_text("", encoding="utf-8")
        transcript_script.write_text("", encoding="utf-8")
        return (
            pipeline.StageSpec(
                "feishu_base_sync", base_script, "*-feishu-local-sync.json"
            ),
            pipeline.StageSpec(
                "readable_transcript_sync",
                transcript_script,
                "*-feishu-transcript-mirror.json",
            ),
        )

    def latest_pipeline_manifest(self, manifest_root: Path):
        paths = list(manifest_root.glob("*-feishu-local-pipeline.json"))
        self.assertEqual(len(paths), 1)
        return json.loads(paths[0].read_text(encoding="utf-8"))

    def test_success_runs_only_the_two_sync_stages_in_order(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest_root = root / "manifests"
            stages = self.make_stages(root)
            runner = FakeRunner(
                manifest_root,
                {
                    "sync_feishu_base_to_local.py": (0, "success"),
                    "sync_feishu_transcript_docs_to_local.py": (0, "success"),
                },
            )
            exit_code = pipeline.run_pipeline(
                root=root,
                manifest_root=manifest_root,
                lock_path=root / ".pipeline.lock",
                stages=stages,
                runner=runner,
            )
            self.assertEqual(exit_code, 0)
            self.assertEqual(
                runner.calls,
                [
                    "sync_feishu_base_to_local.py",
                    "sync_feishu_transcript_docs_to_local.py",
                ],
            )
            manifest = self.latest_pipeline_manifest(manifest_root)
            self.assertEqual(manifest["status"], "success")
            self.assertEqual(len(manifest["stages"]), 2)

    def test_base_failure_stops_before_transcript_stage(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest_root = root / "manifests"
            stages = self.make_stages(root)
            runner = FakeRunner(
                manifest_root,
                {
                    "sync_feishu_base_to_local.py": (1, "failed"),
                    "sync_feishu_transcript_docs_to_local.py": (0, "success"),
                },
            )
            exit_code = pipeline.run_pipeline(
                root=root,
                manifest_root=manifest_root,
                lock_path=root / ".pipeline.lock",
                stages=stages,
                runner=runner,
            )
            self.assertEqual(exit_code, 1)
            self.assertEqual(runner.calls, ["sync_feishu_base_to_local.py"])
            manifest = self.latest_pipeline_manifest(manifest_root)
            self.assertEqual(manifest["status"], "failed")
            self.assertIn("exited with code 1", manifest["fatal_error"])

    def test_exit_zero_without_new_manifest_is_failure(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest_root = root / "manifests"
            stages = self.make_stages(root)

            def no_manifest_runner(command, *, cwd):
                return subprocess.CompletedProcess(command, 0)

            exit_code = pipeline.run_pipeline(
                root=root,
                manifest_root=manifest_root,
                lock_path=root / ".pipeline.lock",
                stages=stages,
                runner=no_manifest_runner,
            )
            self.assertEqual(exit_code, 1)
            manifest = self.latest_pipeline_manifest(manifest_root)
            self.assertIn("did not create or update", manifest["fatal_error"])
            self.assertEqual(len(manifest["stages"]), 1)

    def test_pipeline_lock_rejects_overlapping_runs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            lock_path = Path(temp_dir) / ".pipeline.lock"
            with pipeline.pipeline_run_lock(lock_path):
                with self.assertRaisesRegex(RuntimeError, "already running"):
                    with pipeline.pipeline_run_lock(lock_path):
                        self.fail("overlapping pipeline unexpectedly acquired the lock")


if __name__ == "__main__":
    unittest.main()
