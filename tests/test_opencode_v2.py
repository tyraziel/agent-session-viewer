import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from agent_session_viewer.providers.opencode import (
    DEFAULT_DB_PATH as OPENCODE_V1_DEFAULT_DB_PATH,
    _resolve_dbs as _resolve_v1_dbs,
)
from agent_session_viewer.providers.opencode_v2 import (
    DEFAULT_DB_PATH as OPENCODE_V2_DEFAULT_DB_PATH,
    OpencodeV2Provider,
    _resolve_dbs as _resolve_v2_dbs,
)


def _create_v2_database(path: Path) -> None:
    with sqlite3.connect(path) as db:
        db.executescript(
            """
            create table session_v2 (
                id text primary key, directory text, title text, model text,
                time_updated integer
            );
            create table session_message (
                id text primary key, session_id text, type text, seq integer,
                time_created integer, time_updated integer, data text
            );
            create table session_part (
                message_id text, session_id text, ordinal integer, type text,
                call_id text, time_created integer, time_updated integer, data text
            );
            """
        )
        db.execute(
            "insert into session_v2 values (?, ?, ?, ?, ?)",
            (
                "ses_v2",
                "/workspace/example-project",
                "V2 session",
                json.dumps({"id": "model-x", "providerID": "openai"}),
                2_000_000,
            ),
        )
        db.executemany(
            "insert into session_message values (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "msg-user",
                    "ses_v2",
                    "user",
                    1,
                    1_000_000,
                    1_000_000,
                    json.dumps(
                        {"text": "Please inspect this", "time": {"created": 1_000_000}}
                    ),
                ),
                (
                    "msg-assistant",
                    "ses_v2",
                    "assistant",
                    2,
                    1_001_000,
                    1_002_000,
                    json.dumps(
                        {
                            "content": [],
                            "model": {"id": "model-x", "providerID": "openai"},
                            "tokens": {
                                "input": 12,
                                "output": 5,
                                "reasoning": 2,
                                "cache": {"read": 3, "write": 1},
                            },
                            "time": {"created": 1_001_000},
                        }
                    ),
                ),
                (
                    "msg-idle",
                    "ses_v2",
                    "idle",
                    3,
                    1_003_000,
                    1_003_000,
                    json.dumps({"outcome": "success", "time": {"created": 1_003_000}}),
                ),
            ],
        )
        db.executemany(
            "insert into session_part values (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    "msg-assistant",
                    "ses_v2",
                    0,
                    "tool",
                    "call-1",
                    1_001_000,
                    1_001_000,
                    json.dumps(
                        {
                            "type": "tool",
                            "tool": "read_file",
                            "callID": "call-1",
                            "state": {
                                "status": "completed",
                                "input": {"path": "example.py"},
                                "output": "file contents",
                            },
                        }
                    ),
                ),
                (
                    "msg-assistant",
                    "ses_v2",
                    1,
                    "text",
                    None,
                    1_002_000,
                    1_002_000,
                    json.dumps({"type": "text", "text": "The file looks good."}),
                ),
            ],
        )


class OpencodeV2ProviderTests(unittest.TestCase):
    def test_default_path_is_shared_and_schema_detection_is_exclusive(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            v1_path = root / "opencode-v1.db"
            v2_path = root / "opencode-v2.db"
            with sqlite3.connect(v1_path) as db:
                db.executescript(
                    "create table session (id text);"
                    "create table message (id text);"
                    "create table part (id text);"
                )
            _create_v2_database(v2_path)

            v1_databases = _resolve_v1_dbs([root])
            v2_databases = _resolve_v2_dbs([root])

        self.assertEqual(OPENCODE_V1_DEFAULT_DB_PATH, OPENCODE_V2_DEFAULT_DB_PATH)
        self.assertEqual(v1_databases, [v1_path])
        self.assertEqual(v2_databases, [v2_path])

    def test_discovery_parsing_tail_and_database_revision(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "opencode.db"
            _create_v2_database(db_path)
            provider = OpencodeV2Provider()

            projects = provider.discover_projects([Path(temp_dir)])
            session = provider.parse_session(db_path, "ses_v2")
            exchanges = provider.extract_tail_exchanges(
                db_path,
                session_id="ses_v2",
            )
            revision = provider.get_session_revision(db_path, "ses_v2")
            mtime = provider.get_session_mtime(db_path, "ses_v2")

        self.assertEqual(len(projects), 1)
        self.assertEqual(projects[0].name, "example-project")
        self.assertEqual(projects[0].sessions[0].provider, "opencode-v2")
        self.assertEqual(projects[0].sessions[0].session_id, "ses_v2")
        self.assertEqual(projects[0].sessions[0].title, "V2 session")
        self.assertEqual(projects[0].sessions[0].turn_count, 1)
        self.assertEqual(projects[0].sessions[0].api_call_count, 1)

        self.assertEqual(session.model, "openai/model-x")
        self.assertEqual(len(session.turns), 1)
        messages = session.turns[0].messages
        self.assertEqual(messages[0].content, "Please inspect this")
        self.assertEqual(messages[1].tool_calls[0].tool_id, "call-1")
        self.assertEqual(messages[2].tool_results[0].output, "file contents")
        self.assertEqual(messages[3].content, "The file looks good.")
        self.assertEqual(messages[1].usage["input_tokens"], 12)
        self.assertEqual(messages[1].model, "openai/model-x")
        self.assertEqual(exchanges, [("Please inspect this", "The file looks good.")])
        self.assertIsNotNone(revision)
        self.assertEqual(mtime, 2000.0)


if __name__ == "__main__":
    unittest.main()
