"""SQLite persistence, schema migrations, and append-only event audit helpers."""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, cast

from .constants import SCHEMA_VERSION, VERSION
from .errors import HubError
from .i18n import tr


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def load_state_json(raw: str, label: str) -> Any:
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError) as exc:
        raise HubError("state.corrupt", tr("err.state.corrupt", label=label, exc=exc)) from exc


def connect(path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    if read_only:
        if not path.is_file():
            raise HubError(
                "state.migration",
                tr("err.migration.dry_run_uninit", schema=SCHEMA_VERSION),
            )
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def read_schema_version(conn: sqlite3.Connection) -> int | None:
    if not _table_exists(conn, "metadata"):
        return None
    row = conn.execute("SELECT value FROM metadata WHERE key='schema_version'").fetchone()
    if not row:
        return None
    try:
        return int(row[0])
    except (TypeError, ValueError) as exc:
        raise HubError("state.migration", tr("err.migration.unknown_table")) from exc


def _detect_schema(conn: sqlite3.Connection) -> int | None:
    if not _table_exists(conn, "tasks"):
        return None
    columns = _columns(conn, "tasks")
    if "contract_json" in columns:
        if _table_exists(conn, "task_dispatch"):
            return 7
        if _table_exists(conn, "task_chains") or _table_exists(conn, "task_chain_steps"):
            return 6
        return 5
    if "instructions_json" in columns:
        return 4
    raise HubError("state.migration", tr("err.migration.unknown_table"))


_INDEXES = {
    "idx_tasks_status_priority": "tasks(status, priority, created_at)",
    "idx_tasks_assignee": "tasks(assignee, status)",
    "idx_tasks_decision": "tasks(decision_key)",
    "idx_tasks_chain": "tasks(chain_id)",
    "idx_tasks_owner_session": "tasks(claimed_by, claim_session, status)",
    "idx_events_entity": "events(entity_id, event_id)",
    "idx_checkpoints_task": "checkpoints(task_id, checkpoint_id)",
    "idx_submissions_task": "submissions(task_id, submission_id)",
    "idx_decision_revisions_key": "decision_revisions(decision_key, revision_id)",
}


def create_indexes(conn: sqlite3.Connection) -> None:
    for name, definition in _INDEXES.items():
        conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {definition}")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    decision_key TEXT PRIMARY KEY,
    summary TEXT NOT NULL,
    rationale TEXT NOT NULL,
    decided_by TEXT NOT NULL,
    device TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decision_revisions (
    revision_id INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_key TEXT NOT NULL,
    summary TEXT NOT NULL,
    rationale TEXT NOT NULL,
    decided_by TEXT NOT NULL,
    device TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    occurred_at TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    device TEXT NOT NULL,
    action TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    detail_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 50,
    assignee TEXT NOT NULL,
    decision_key TEXT NOT NULL,
    base_commit TEXT NOT NULL,
    branch TEXT NOT NULL,
    worktree_path TEXT NOT NULL,
    contract_json TEXT NOT NULL,
    approved_submission_id INTEGER,
    chain_id TEXT,
    supersedes TEXT,
    superseded_by TEXT,
    created_by TEXT NOT NULL,
    claimed_by TEXT,
    active_device TEXT,
    claim_session TEXT,
    last_heartbeat_at TEXT,
    lease_seconds INTEGER NOT NULL DEFAULT 0,
    claim_generation INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cancelled_at TEXT,
    cancelled_by TEXT,
    cancel_reason TEXT
);
CREATE TABLE IF NOT EXISTS checkpoints (
    checkpoint_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    device TEXT NOT NULL,
    summary TEXT NOT NULL,
    next_step TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    generation INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);
CREATE TABLE IF NOT EXISTS submissions (
    submission_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    device TEXT NOT NULL,
    outcome TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);
CREATE TABLE IF NOT EXISTS task_chains (
    chain_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    decision_key TEXT NOT NULL REFERENCES decisions(decision_key),
    base_commit TEXT NOT NULL,
    target_branch TEXT NOT NULL,
    status TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_chain_steps (
    task_id TEXT PRIMARY KEY REFERENCES tasks(task_id),
    chain_id TEXT NOT NULL REFERENCES task_chains(chain_id),
    position INTEGER NOT NULL,
    submission_id INTEGER REFERENCES submissions(submission_id),
    UNIQUE(chain_id, position)
);
CREATE TABLE IF NOT EXISTS task_dispatch (
    task_id TEXT PRIMARY KEY REFERENCES tasks(task_id),
    target_branch TEXT,
    scope_json TEXT,
    reserved_scope_json TEXT,
    work_id TEXT UNIQUE,
    planning_session TEXT,
    planning_device TEXT,
    planning_until TEXT
);
"""
_SCHEMA_STATEMENTS = [statement.strip() for statement in _SCHEMA.split(";") if statement.strip()]
_SCHEMA_TABLES = {
    statement.split()[5]: statement.replace(" IF NOT EXISTS", "", 1)
    for statement in _SCHEMA_STATEMENTS
}
_SCHEMA_COLUMNS = {
    name: {
        line.split()[0] for line in sql.splitlines()[1:-1]
        if not line.lstrip().startswith(("FOREIGN KEY", "UNIQUE("))
    }
    for name, sql in _SCHEMA_TABLES.items()
}
_CHAIN_TABLES = ("task_chains", "task_chain_steps")
_SCHEMA_V6_TABLES = [name for name in _SCHEMA_TABLES if name != "task_dispatch"]
_SCHEMA_V5_TABLES = [name for name in _SCHEMA_V6_TABLES if name not in _CHAIN_TABLES]


def create_schema(conn: sqlite3.Connection, *, version: int = SCHEMA_VERSION) -> None:
    # executescript() would commit a transaction started by the caller.
    for name, statement in zip(_SCHEMA_TABLES, _SCHEMA_STATEMENTS, strict=True):
        if version != 6 or name in _SCHEMA_V6_TABLES:
            conn.execute(statement)
    create_indexes(conn)
    conn.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('schema_version',?)", (str(version),))
    _stamp_runtime(conn)


def _stamp_runtime(conn: sqlite3.Connection) -> None:
    conn.execute(
        "INSERT INTO metadata(key,value) VALUES('agenthub_version',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE value<>excluded.value",
        (VERSION,),
    )


def _state_layout(conn: sqlite3.Connection) -> int | None:
    tables = dict(conn.execute(
        "SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid"
    ))
    actual = _detect_schema(conn)
    if not tables and not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
    ).fetchone():
        return None
    if "metadata" in tables and set(_columns(conn, "metadata")) != {"key", "value"}:
        raise HubError("state.migration", tr("err.migration.unknown_table"))
    version = read_schema_version(conn)
    if version not in (None, 4, 5, 6, SCHEMA_VERSION):
        raise HubError("state.migration", tr("err.migration.unsupported_newer", version=version, supported=SCHEMA_VERSION))
    expected = {6: _SCHEMA_V6_TABLES, SCHEMA_VERSION: list(_SCHEMA_TABLES)}.get(actual or 0, _SCHEMA_V5_TABLES)
    complete = set(expected) <= tables.keys() and all(
        _SCHEMA_COLUMNS[name] <= _columns(conn, name)
        for name in expected if name != "tasks" or actual != 4
    )
    if actual == 4 and version in (None, 4) and complete:
        return 4
    if actual in (5, 6, SCHEMA_VERSION) and version in (None, actual):
        if complete:
            return actual
        if list(tables) == expected[:len(tables)] and all(
            _normalized_sql(sql) == _normalized_sql(_SCHEMA_TABLES[name])
            for name, sql in tables.items()
        ) and not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view','index') AND name NOT LIKE 'sqlite_%' LIMIT 1"
        ).fetchone() and all(
            not conn.execute(f"SELECT 1 FROM {name} LIMIT 1").fetchone()
            for name in tables if name != "metadata"
        ) and all(
            row[0] in {"schema_version", "agenthub_version"} for row in conn.execute("SELECT key FROM metadata")
        ):
            # Recognize an empty prefix of the runtime's own schema definitions.
            return None
    raise HubError("state.migration", tr("err.migration.unknown_table"))


def _normalized_sql(sql: str) -> str:
    return re.sub(r"\s+", " ", sql.strip()).casefold()


def _backup_path(path: Path, schema: int) -> Path:
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = path.with_name(f"{path.name}.v{schema}-{stamp}.bak")
    counter = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.name}.v{schema}-{stamp}-{counter}.bak")
        counter += 1
    return candidate


def backup_database(path: Path, schema: int = 4) -> Path:
    target = _backup_path(path, schema)
    with tempfile.TemporaryDirectory(prefix=".agenthub-backup-", dir=path.parent) as temp:
        staged = Path(temp) / target.name
        source = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        try:
            destination = sqlite3.connect(staged)
            try:
                source.backup(destination)
                if destination.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise HubError("state.migration", tr("err.migration.unknown_table"))
            finally:
                destination.close()
        finally:
            source.close()
        staged.replace(target)
    return target


def _parse_column(row: sqlite3.Row, name: str, default: Any) -> Any:
    if name not in row.keys():
        return default
    raw = row[name]
    if raw is None:
        return default
    return load_state_json(raw, f"tasks[{row['task_id']}].{name}")


def _migrated_contract(row: sqlite3.Row) -> dict[str, Any]:
    legacy = {
        "scope": _parse_column(row, "scope_json", []),
        "constraints": _parse_column(row, "constraints_json", []),
        "validation": _parse_column(row, "validation_json", []),
        "deliverables": _parse_column(row, "deliverables_json", []),
        "evidence_requirements": _parse_column(row, "evidence_requirements_json", []),
        "blocked_protocol": row["blocked_protocol"] if "blocked_protocol" in row.keys() else "",
        "context_budget": row["context_budget"] if "context_budget" in row.keys() else 6000,
    }
    return {
        "id": row["task_id"],
        "title": row["title"],
        "objective": row["objective"],
        "assignee": row["assignee"],
        "decision_key": row["decision_key"],
        "base_commit": row["base_commit"],
        "instructions": _parse_column(row, "instructions_json", []),
        "acceptance": _parse_column(row, "acceptance_json", []),
        "allowed_paths": _parse_column(row, "allowed_paths_json", []),
        "forbidden_paths": _parse_column(row, "forbidden_paths_json", []),
        "depends_on": _parse_column(row, "depends_on_json", []),
        "gates": _parse_column(row, "gates_json", []),
        "artifacts": _parse_column(row, "artifacts_json", []),
        "allow_path_overlap": bool(row["allow_path_overlap"]) if "allow_path_overlap" in row.keys() else False,
        "priority": row["priority"],
        "chain_id": row["chain_id"] or "" if "chain_id" in row.keys() else "",
        "legacy": legacy,
    }


def _synthetic_submission(conn: sqlite3.Connection, row: sqlite3.Row) -> int:
    result_raw = row["result_json"] if "result_json" in row.keys() else None
    if not result_raw:
        raise HubError("state.migration", tr("err.migration.missing_result", task_id=row["task_id"]))
    result = load_state_json(result_raw, f"tasks[{row['task_id']}].result")
    outcome = result.get("outcome") if isinstance(result, dict) else None
    if outcome not in {"completed", "blocked"}:
        outcome = "completed"
    agent = row["claimed_by"] or row["created_by"]
    device = row["active_device"] or ""
    cursor = conn.execute(
        "INSERT INTO submissions(task_id,agent_id,device,outcome,result_json,created_at) VALUES(?,?,?,?,?,?)",
        (row["task_id"], agent, device, outcome, result_raw, row["updated_at"]),
    )
    assert cursor.lastrowid is not None
    return int(cursor.lastrowid)


def migrate_v4_to_v5(conn: sqlite3.Connection, path: Path) -> dict[str, Any] | None:
    backup: Path | None = None
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        version = _state_layout(conn)
        if version in (5, 6, SCHEMA_VERSION):
            conn.rollback()
            return None
        if version != 4:
            raise HubError(
                "state.migration",
                tr("err.migration.cannot_migrate", version=version, supported=5),
            )
        backup = backup_database(path)
        rows = conn.execute("SELECT * FROM tasks").fetchall()
        conn.execute(
            """
            CREATE TABLE tasks_v5 (
                task_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                status TEXT NOT NULL,
                priority INTEGER NOT NULL DEFAULT 50,
                assignee TEXT NOT NULL,
                decision_key TEXT NOT NULL,
                base_commit TEXT NOT NULL,
                branch TEXT NOT NULL,
                worktree_path TEXT NOT NULL,
                contract_json TEXT NOT NULL,
                approved_submission_id INTEGER,
                chain_id TEXT,
                supersedes TEXT,
                superseded_by TEXT,
                created_by TEXT NOT NULL,
                claimed_by TEXT,
                active_device TEXT,
                claim_session TEXT,
                last_heartbeat_at TEXT,
                lease_seconds INTEGER NOT NULL DEFAULT 0,
                claim_generation INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                cancelled_at TEXT,
                cancelled_by TEXT,
                cancel_reason TEXT
            )
            """
        )
        for row in rows:
            contract = _migrated_contract(row)
            approved: int | None = None
            if row["status"] in {"approved", "closed"}:
                submission = conn.execute(
                    "SELECT submission_id FROM submissions WHERE task_id=? ORDER BY submission_id DESC LIMIT 1",
                    (row["task_id"],),
                ).fetchone()
                if submission:
                    approved = int(submission["submission_id"])
                elif "result_json" in row.keys() and row["result_json"]:
                    approved = _synthetic_submission(conn, row)
            conn.execute(
                "INSERT INTO tasks_v5(task_id,title,status,priority,assignee,decision_key,base_commit,"
                "branch,worktree_path,contract_json,approved_submission_id,chain_id,supersedes,superseded_by,"
                "created_by,claimed_by,active_device,claim_session,last_heartbeat_at,lease_seconds,"
                "claim_generation,created_at,updated_at,cancelled_at,cancelled_by,cancel_reason) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    row["task_id"],
                    row["title"],
                    row["status"],
                    row["priority"],
                    row["assignee"],
                    row["decision_key"],
                    row["base_commit"],
                    row["branch"],
                    row["worktree_path"],
                    json_dump(contract),
                    approved,
                    row["chain_id"] if "chain_id" in row.keys() else None,
                    row["supersedes"] if "supersedes" in row.keys() else None,
                    row["superseded_by"] if "superseded_by" in row.keys() else None,
                    row["created_by"],
                    row["claimed_by"],
                    row["active_device"] if "active_device" in row.keys() else None,
                    row["claim_session"] if "claim_session" in row.keys() else None,
                    row["last_heartbeat_at"] if "last_heartbeat_at" in row.keys() else None,
                    row["lease_seconds"] if "lease_seconds" in row.keys() else 0,
                    row["claim_generation"] if "claim_generation" in row.keys() else 0,
                    row["created_at"],
                    row["updated_at"],
                    row["cancelled_at"] if "cancelled_at" in row.keys() else None,
                    row["cancelled_by"] if "cancelled_by" in row.keys() else None,
                    row["cancel_reason"] if "cancel_reason" in row.keys() else None,
                ),
            )
        conn.execute("DROP TABLE tasks")
        conn.execute("ALTER TABLE tasks_v5 RENAME TO tasks")
        create_indexes(conn)
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise HubError("state.migration", tr("err.migration.fk_failed", count=len(violations)))
        conn.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('schema_version','5')")
        _stamp_runtime(conn)
        conn.commit()
        return {"from": 4, "to": 5, "backup": str(backup), "tasks": len(rows)}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def _migrate_additive(conn: sqlite3.Connection, path: Path, source: int, target: int) -> dict[str, Any] | None:
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        version = _state_layout(conn)
        if version is not None and version >= target:
            return None
        if version != source:
            raise HubError(
                "state.migration",
                tr("err.migration.cannot_migrate", version=version, supported=target),
            )
        backup = backup_database(path, schema=source)
        create_schema(conn, version=target)
    return {"from": source, "to": target, "backup": str(backup)}


def _database_is_ready(conn: sqlite3.Connection) -> bool:
    if _state_layout(conn) != SCHEMA_VERSION or read_schema_version(conn) != SCHEMA_VERSION:
        return False
    runtime = conn.execute("SELECT value FROM metadata WHERE key='agenthub_version'").fetchone()
    if runtime is None or runtime[0] != VERSION:
        return False
    indexes = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    return _INDEXES.keys() <= indexes and conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def prepare_database(conn: sqlite3.Connection, path: Path) -> dict[str, Any] | None:
    with conn:
        conn.execute("BEGIN")
        if _database_is_ready(conn):
            return None

    # A different process may have initialized or migrated the database in the meantime.
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _state_layout(conn)
        if version is None:
            create_schema(conn)
        elif version == SCHEMA_VERSION:
            create_indexes(conn)
            conn.execute("INSERT OR IGNORE INTO metadata(key,value) VALUES('schema_version',?)", (str(SCHEMA_VERSION),))
            _stamp_runtime(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    migration = migrate_v4_to_v5(conn, path) if version == 4 else None
    if version in (4, 5, 6):
        for source in range(max(5, version), SCHEMA_VERSION):
            upgraded = _migrate_additive(conn, path, source, source + 1)
            if migration is None:
                migration = upgraded
            elif upgraded is not None:
                migration[f"schema{source}_backup"] = upgraded["backup"]
        if migration is not None:
            migration["to"] = SCHEMA_VERSION
    if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        try:
            conn.execute("PRAGMA journal_mode=WAL").fetchone()
        except sqlite3.OperationalError as exc:
            # Another first opener can hold a transaction during this optional switch.
            if str(exc) != "database is locked":
                raise
    return migration


def record(
    conn: sqlite3.Connection,
    agent: str,
    device: str,
    action: str,
    entity: str,
    detail: dict[str, Any],
) -> None:
    conn.execute(
        "INSERT INTO events(occurred_at,agent_id,device,action,entity_id,detail_json) VALUES(?,?,?,?,?,?)",
        (now(), agent, device, action, entity, json_dump(detail)),
    )


def save_decision(
    conn: sqlite3.Connection, agent: str, device: str, key: str, summary: str, rationale: str, stamp: str,
) -> None:
    conn.execute(
        "INSERT INTO decisions(decision_key,summary,rationale,decided_by,device,updated_at) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(decision_key) DO UPDATE SET summary=excluded.summary,rationale=excluded.rationale,"
        "decided_by=excluded.decided_by,device=excluded.device,updated_at=excluded.updated_at",
        (key, summary, rationale, agent, device, stamp),
    )
    conn.execute(
        "INSERT INTO decision_revisions(decision_key,summary,rationale,decided_by,device,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (key, summary, rationale, agent, device, stamp),
    )
    record(conn, agent, device, "decision.set", key, {"summary": summary})


def load_task(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
    if not row:
        raise HubError("task.not_found", tr("err.task.not_found", task_id=task_id))
    return cast(sqlite3.Row, row)


def chain_step(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
    return cast(sqlite3.Row | None, conn.execute(
        "SELECT * FROM task_chain_steps WHERE task_id=?", (task_id,)
    ).fetchone())


def dispatch_row(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
    return cast(sqlite3.Row | None, conn.execute("SELECT * FROM task_dispatch WHERE task_id=?", (task_id,)).fetchone())


def clear_claim(conn: sqlite3.Connection, task_id: str, status: str, stamp: str, **extra: Any) -> None:
    values: dict[str, Any] = {
        "status": status,
        "claimed_by": None,
        "active_device": None,
        "claim_session": None,
        "last_heartbeat_at": None,
        "lease_seconds": 0,
        "updated_at": stamp,
    }
    values.update(extra)
    statement = "UPDATE tasks SET " + ",".join(f"{key}=?" for key in values) + " WHERE task_id=?"
    cursor = conn.execute(statement, (*values.values(), task_id))
    if cursor.rowcount != 1:
        raise HubError("state.conflict", tr("err.task.conflict"))


def touch_claim(conn: sqlite3.Connection, task_id: str, stamp: str, **extra: Any) -> None:
    values: dict[str, Any] = {"last_heartbeat_at": stamp, "updated_at": stamp}
    values.update(extra)
    statement = "UPDATE tasks SET " + ",".join(f"{key}=?" for key in values) + " WHERE task_id=?"
    cursor = conn.execute(statement, (*values.values(), task_id))
    if cursor.rowcount != 1:
        raise HubError("state.conflict", tr("err.task.conflict"))
