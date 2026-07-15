import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import sync_feishu_base_to_local as sync


class FeishuLocalSyncTests(unittest.TestCase):
    def test_incremental_filter_uses_overlap_and_supported_operator(self):
        result = sync.incremental_filter("2026-07-15 22:00:30", 2)
        self.assertEqual(
            result,
            {
                "logic": "and",
                "conditions": [["最后修改时间", ">", "ExactDate(2026-07-15 21:58)"]],
            },
        )

    def test_apply_records_is_idempotent_and_advances_cursor(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            connection = sync.connect_db(Path(temp_dir) / "mirror.sqlite3")
            sync.ensure_schema(connection)
            spec = sync.TableSpec("creators", "creators")
            first = sync.apply_table_records(
                connection,
                spec,
                "tbl_creator",
                [
                    {
                        "record_id": "rec1",
                        "fields": {"博主名称": "A", "最后修改时间": "2026-07-15 20:00:00"},
                        "modified_at": "2026-07-15 20:00:00",
                    }
                ],
                synced_at="2026-07-15 22:00:00",
                cursor_before=None,
            )
            connection.commit()
            self.assertEqual(first["inserted"], 1)
            second = sync.apply_table_records(
                connection,
                spec,
                "tbl_creator",
                [
                    {
                        "record_id": "rec1",
                        "fields": {"博主名称": "A", "最后修改时间": "2026-07-15 20:00:00"},
                        "modified_at": "2026-07-15 20:00:00",
                    },
                    {
                        "record_id": "rec2",
                        "fields": {"博主名称": "B", "最后修改时间": "2026-07-15 21:00:00"},
                        "modified_at": "2026-07-15 21:00:00",
                    },
                ],
                synced_at="2026-07-15 22:05:00",
                cursor_before="2026-07-15 20:00:00",
            )
            connection.commit()
            self.assertEqual(second["inserted"], 1)
            self.assertEqual(second["unchanged_overlap"], 1)
            self.assertEqual(second["cursor_after"], "2026-07-15 21:00:00")
            rows = connection.execute("SELECT record_id, fields_json FROM creators ORDER BY record_id").fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual(json.loads(rows[1]["fields_json"])["博主名称"], "B")
            connection.close()

    def test_sync_fetches_all_tables_before_local_transaction(self):
        config = {
            "tables": {
                spec.config_key: {"table_id": f"tbl_{spec.config_key}"}
                for spec in sync.TABLES
            }
        }
        calls = []

        def failing_fetcher(config, table_id, *, cursor, overlap_minutes):
            calls.append(table_id)
            if table_id == "tbl_video_comments":
                raise RuntimeError("remote read failed")
            return (
                [
                    {
                        "record_id": f"rec_{table_id}",
                        "fields": {"最后修改时间": "2026-07-15 20:00:00"},
                        "modified_at": "2026-07-15 20:00:00",
                    }
                ],
                1,
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            connection = sync.connect_db(Path(temp_dir) / "mirror.sqlite3")
            sync.ensure_schema(connection)
            with self.assertRaisesRegex(RuntimeError, "remote read failed"):
                sync.sync_tables(
                    config,
                    connection,
                    full=False,
                    overlap_minutes=2,
                    fetcher=failing_fetcher,
                )
            count = connection.execute("SELECT COUNT(*) FROM creators").fetchone()[0]
            self.assertEqual(count, 0)
            connection.close()


if __name__ == "__main__":
    unittest.main()
