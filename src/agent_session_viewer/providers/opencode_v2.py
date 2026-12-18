"""OpenCode v2 session provider (normalized SQLite storage)."""

import json
import sqlite3
from pathlib import Path
from typing import Any

from agent_session_viewer.config import SessionPath, normalize_session_path
from agent_session_viewer.discovery import ProjectInfo, SessionInfo, file_content_hash
from agent_session_viewer.parser import Message, Session, ToolCall, ToolResult, Turn
from agent_session_viewer.providers import ProviderBase
from agent_session_viewer.providers.opencode import (
    DEFAULT_DB_PATH as DEFAULT_OPENCODE_DB_PATH,
    _iso_ms,
    _json,
    _model_str,
    _opencode_pricing,
    _project_name,
    _tool_output,
    _usage_from,
)

DEFAULT_DB_PATH = DEFAULT_OPENCODE_DB_PATH
_REQUIRED_TABLES = ("session_v2", "session_message", "session_part")

_DISCOVER_SQL = """
select
    s.id,
    s.directory,
    s.title,
    s.time_updated,
    (select coalesce(sum(length(m.data)), 0)
       from session_message m where m.session_id = s.id)
  + (select coalesce(sum(length(p.data)), 0)
       from session_part p where p.session_id = s.id) as byte_count,
    (select count(*) from session_message m
      where m.session_id = s.id and m.type = 'user') as turn_count,
    (select count(*) from session_message m
      where m.session_id = s.id and m.type = 'assistant') as api_call_count
from session_v2 s
order by s.time_updated desc
"""

_PARSE_SQL = """
select m.id as m_id, m.type as m_type, m.seq as m_seq,
       m.time_created as m_time, m.data as m_data,
       p.type as p_type, p.call_id as p_call_id,
       p.ordinal as p_ordinal, p.data as p_data
from session_message m
left join session_part p
  on p.message_id = m.id and p.session_id = m.session_id
where m.session_id = ?
order by m.seq, m.id, p.ordinal
"""

_TAIL_SQL = """
select m.id as m_id, m.type as m_type, m.data as m_data,
       p.data as p_data
from session_message m
left join session_part p
  on p.message_id = m.id and p.session_id = m.session_id and p.type = 'text'
where m.session_id = ?
  and (m.type = 'user' or p.type = 'text')
order by m.seq, m.id, p.ordinal
"""


class OpencodeV2Provider(ProviderBase):
    @property
    def slug(self) -> str:
        return "opencode-v2"

    @property
    def name(self) -> str:
        return "OpenCode v2"

    def default_paths(self) -> list[Path]:
        return [DEFAULT_DB_PATH]

    def discover_projects(
        self,
        paths: list[Path | SessionPath],
    ) -> list[ProjectInfo]:
        projects_by_name: dict[str, ProjectInfo] = {}
        for db_path in _resolve_dbs(paths):
            for row in _discover_sessions(db_path):
                directory = row["directory"] or ""
                name = _project_name(directory)
                if name not in projects_by_name:
                    projects_by_name[name] = ProjectInfo(
                        name=name,
                        path=Path(directory) if directory else db_path,
                        provider=self.slug,
                    )
                projects_by_name[name].sessions.append(
                    SessionInfo(
                        session_id=row["id"],
                        path=db_path,
                        size_bytes=row["byte_count"] or 0,
                        mtime=(row["time_updated"] or 0) / 1000,
                        provider=self.slug,
                        cwd=directory,
                        title=row["title"] or "",
                        turn_count=row["turn_count"] or 0,
                        api_call_count=row["api_call_count"] or 0,
                    )
                )

        projects = list(projects_by_name.values())
        for project in projects:
            project.sessions.sort(key=lambda session: session.mtime, reverse=True)
        projects.sort(
            key=lambda project: max(session.mtime for session in project.sessions),
            reverse=True,
        )
        return projects

    def parse_session(self, path: Path, session_id: str | None = None) -> Session:
        if not session_id:
            return Session(session_id=path.stem)

        session = Session(session_id=session_id)
        try:
            conn = _open_db(path)
        except sqlite3.Error:
            return session

        try:
            meta = conn.execute(
                "select model, title, directory from session_v2 where id = ?",
                (session_id,),
            ).fetchone()
            if meta:
                session.model = _model_from_value(meta["model"])
                session.metadata = {
                    "title": meta["title"] or "",
                    "directory": meta["directory"] or "",
                }
            rows = conn.execute(_PARSE_SQL, (session_id,)).fetchall()
        except sqlite3.Error:
            rows = []
        finally:
            conn.close()

        buffer: list[Message] = []
        turn_number = 0
        for group in _group_rows(rows):
            messages = _parse_message_rows(group)
            if not messages:
                continue
            if any(
                message.role == "user" and message.content.strip()
                for message in messages
            ):
                if buffer:
                    turn_number += 1
                    session.turns.append(Turn(number=turn_number, messages=buffer))
                buffer = []
            buffer.extend(messages)

        if buffer:
            turn_number += 1
            session.turns.append(Turn(number=turn_number, messages=buffer))
        return session

    def extract_tail_exchanges(
        self,
        path: Path,
        max_exchanges: int = 3,
        session_id: str | None = None,
    ) -> list[tuple[str, str]]:
        if not session_id:
            return []
        try:
            conn = _open_db(path)
        except sqlite3.Error:
            return []
        try:
            rows = conn.execute(_TAIL_SQL, (session_id,)).fetchall()
        except sqlite3.Error:
            rows = []
        finally:
            conn.close()

        exchanges: list[tuple[str, str]] = []
        current_user: str | None = None
        current_assistant = ""
        seen_user_ids: set[str] = set()
        for row in rows:
            message_data = _json(row["m_data"])
            if row["m_type"] == "user":
                if row["m_id"] in seen_user_ids:
                    continue
                text = message_data.get("text", "")
                if not isinstance(text, str) or not text.strip():
                    text = _json(row["p_data"]).get("text", "")
                if not isinstance(text, str) or not text.strip():
                    continue
                seen_user_ids.add(row["m_id"])
                if current_user is not None:
                    exchanges.append((current_user, current_assistant))
                current_user = text.strip()
                current_assistant = ""
            elif current_user is not None:
                text = _json(row["p_data"]).get("text", "")
                if isinstance(text, str) and text.strip():
                    current_assistant = text.strip()

        if current_user is not None:
            exchanges.append((current_user, current_assistant))
        return exchanges[-max_exchanges:]

    def get_session_revision(
        self,
        path: Path,
        session_id: str | None = None,
    ) -> tuple[int, ...] | None:
        if not session_id:
            return super().get_session_revision(path, session_id)
        try:
            conn = _open_db(path)
        except sqlite3.Error:
            return super().get_session_revision(path, session_id)
        try:
            row = conn.execute(
                """
                select s.time_updated,
                       (select count(*) from session_message m where m.session_id = s.id),
                       (select coalesce(sum(length(m.data)), 0)
                          from session_message m where m.session_id = s.id),
                       (select count(*) from session_part p where p.session_id = s.id),
                       (select coalesce(sum(length(p.data)), 0)
                          from session_part p where p.session_id = s.id)
                from session_v2 s where s.id = ?
                """,
                (session_id,),
            ).fetchone()
            if row is None:
                return super().get_session_revision(path, session_id)
            revision = tuple(int(value or 0) for value in row)
            database_stat = path.stat()
            try:
                wal_stat = path.with_name(path.name + "-wal").stat()
                wal_revision = (wal_stat.st_mtime_ns, wal_stat.st_size)
            except OSError:
                wal_revision = (0, 0)
            return revision + (
                database_stat.st_mtime_ns,
                database_stat.st_size,
                *wal_revision,
            )
        except (OSError, sqlite3.Error, TypeError, ValueError, OverflowError):
            return super().get_session_revision(path, session_id)
        finally:
            conn.close()

    def get_session_mtime(
        self,
        path: Path,
        session_id: str | None = None,
    ) -> float:
        if not session_id:
            return super().get_session_mtime(path, session_id)
        try:
            conn = _open_db(path)
        except sqlite3.Error:
            return super().get_session_mtime(path, session_id)
        try:
            row = conn.execute(
                "select time_updated from session_v2 where id = ?",
                (session_id,),
            ).fetchone()
            if row is not None and row[0] is not None:
                return int(row[0]) / 1000
        except (sqlite3.Error, TypeError, ValueError, OverflowError):
            pass
        finally:
            conn.close()
        return super().get_session_mtime(path, session_id)

    def get_pricing(self, model: str):
        return _opencode_pricing(model)


def _resolve_dbs(paths: list[Path | SessionPath]) -> list[Path]:
    dbs: list[Path] = []
    seen: set[Path] = set()
    for path_entry in paths:
        spec = normalize_session_path(path_entry)
        path = spec.path
        seen_hashes: set[str] = set()
        if path.is_file():
            candidates = [path]
        elif path.is_dir():
            scan = path.rglob("*.db") if spec.recursive is True else path.glob("*.db")
            candidates = sorted(scan)
        else:
            candidates = []
        for candidate in candidates:
            if not _is_opencode_v2_db(candidate):
                continue
            if spec.deduplicate:
                digest = file_content_hash(candidate)
                if digest is not None:
                    if digest in seen_hashes:
                        continue
                    seen_hashes.add(digest)
            resolved = candidate.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            dbs.append(candidate)
    return dbs


def _is_opencode_v2_db(path: Path) -> bool:
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error:
        return False
    try:
        tables = {
            row[0]
            for row in conn.execute("select name from sqlite_master where type='table'")
        }
        return all(table in tables for table in _REQUIRED_TABLES)
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def _discover_sessions(db_path: Path) -> list[sqlite3.Row]:
    try:
        conn = _open_db(db_path)
    except sqlite3.Error:
        return []
    try:
        return conn.execute(_DISCOVER_SQL).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def _open_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def _group_rows(rows: list[sqlite3.Row]) -> list[list[sqlite3.Row]]:
    groups: list[list[sqlite3.Row]] = []
    for row in rows:
        if not groups or groups[-1][0]["m_id"] != row["m_id"]:
            groups.append([])
        groups[-1].append(row)
    return groups


def _parse_message_rows(rows: list[sqlite3.Row]) -> list[Message]:
    if not rows:
        return []
    first = rows[0]
    role = first["m_type"]
    if role not in ("user", "assistant"):
        return []

    message_data = _json(first["m_data"])
    time_data = message_data.get("time", {})
    created = time_data.get("created") if isinstance(time_data, dict) else None
    timestamp = _iso_ms(created or first["m_time"])
    raw_base: dict[str, Any] = {
        "timestamp": timestamp,
        "id": first["m_id"],
        "role": role,
    }
    if role == "assistant":
        raw_base["requestId"] = first["m_id"]

    model_data = message_data.get("model", {})
    if not isinstance(model_data, dict):
        model_data = {}
    model = _model_str(model_data.get("id", ""), model_data.get("providerID", ""))
    usage = _usage_from(message_data)
    output: list[Message] = []

    direct_text = message_data.get("text")
    if role == "user" and isinstance(direct_text, str) and direct_text.strip():
        output.append(Message(role=role, content=direct_text, raw=dict(raw_base)))

    for row in rows:
        if row["p_data"] is None:
            continue
        part = _json(row["p_data"])
        part_type = row["p_type"] or part.get("type", "")
        raw = dict(raw_base)
        if part_type == "text":
            text = part.get("text", "")
            if not isinstance(text, str) or not text.strip():
                continue
            if role == "user" and text == direct_text:
                continue
            output.append(Message(role=role, content=text, raw=raw))
        elif part_type == "reasoning":
            text = part.get("text", "")
            if isinstance(text, str) and text.strip():
                output.append(
                    Message(role="assistant", content=f"[thinking] {text}", raw=raw)
                )
        elif part_type == "tool":
            tool_name = part.get("tool", "")
            call_id = part.get("callID") or row["p_call_id"] or ""
            state = part.get("state", {})
            if not isinstance(state, dict):
                state = {}
            tool_input = state.get("input", {})
            if not isinstance(tool_input, dict):
                tool_input = {"raw": str(tool_input)}
            output.append(
                Message(
                    role="assistant",
                    tool_calls=[
                        ToolCall(
                            tool_name=tool_name,
                            tool_input=tool_input,
                            tool_id=call_id,
                        )
                    ],
                    raw=raw,
                )
            )
            tool_output, is_error = _tool_output(state)
            output.append(
                Message(
                    role="tool_result",
                    tool_results=[
                        ToolResult(
                            tool_name=tool_name,
                            output=tool_output,
                            tool_id=call_id,
                            is_error=is_error,
                        )
                    ],
                    raw=raw,
                )
            )

    if output and usage:
        output[0].usage = usage
        if model and not output[0].model:
            output[0].model = model
    return output


def _model_from_value(value: Any) -> str:
    if not value:
        return ""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return value
    if isinstance(value, dict):
        return _model_str(value.get("id", ""), value.get("providerID", ""))
    return str(value)
