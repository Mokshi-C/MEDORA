"""Pure-Python pg8000 / SQLAlchemy LangGraph checkpoint saver (Windows-safe).

Avoids ``psycopg-binary`` native ``libpq`` DLLs (blocked by Windows Application Control
on some hosts) by using SQLAlchemy + ``pg8000`` with explicit SSL CA support and
LangGraph's own ``BaseCheckpointSaver`` serialization interface (``serde.dumps_typed`` /
``loads_typed``).

Safety invariants:
  - ``setup()`` is NEVER invoked automatically in ``__init__``. Run ``setup()`` only
    after explicit approval to create ``lg_checkpoints`` and ``lg_checkpoint_writes``
    in PostgreSQL.
  - All writes run inside explicit ``engine.begin()`` transactions with parameterized
    queries and PostgreSQL ``ON CONFLICT ... DO UPDATE`` upserts.
  - Never logs or prints database URLs or passwords.
"""
from __future__ import annotations

import ssl
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
    get_checkpoint_metadata,
)
from sqlalchemy import Engine, create_engine, text

CHECKPOINTS_TABLE = "lg_checkpoints"
CHECKPOINT_WRITES_TABLE = "lg_checkpoint_writes"

DDL_CREATE_CHECKPOINTS = f"""
CREATE TABLE IF NOT EXISTS {CHECKPOINTS_TABLE} (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    parent_checkpoint_id TEXT,
    checkpoint_type TEXT NOT NULL,
    checkpoint_blob BYTEA NOT NULL,
    metadata_type TEXT NOT NULL,
    metadata_blob BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
)
""".strip()

DDL_CREATE_CHECKPOINT_WRITES = f"""
CREATE TABLE IF NOT EXISTS {CHECKPOINT_WRITES_TABLE} (
    thread_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    idx INTEGER NOT NULL,
    channel TEXT NOT NULL,
    value_type TEXT NOT NULL,
    value_blob BYTEA NOT NULL,
    task_path TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
)
""".strip()

DDL_CREATE_INDEXES = (
    f"CREATE INDEX IF NOT EXISTS ix_lg_checkpoints_thread_ns_id ON {CHECKPOINTS_TABLE} (thread_id, checkpoint_ns, checkpoint_id DESC)",
    f"CREATE INDEX IF NOT EXISTS ix_lg_checkpoint_writes_lookup ON {CHECKPOINT_WRITES_TABLE} (thread_id, checkpoint_ns, checkpoint_id)",
)


def build_pg8000_engine(
    database_url: str,
    *,
    ssl_ca_path: str | Path | None = None,
    pool_size: int = 5,
    max_overflow: int = 10,
) -> Engine:
    """Create a pooled SQLAlchemy engine using pure-Python ``pg8000`` + optional SSL CA."""
    if not database_url or not database_url.strip():
        raise ValueError("database_url must be a non-empty postgresql+pg8000:// URI.")
    url = database_url.strip()
    if url.startswith("postgresql://"):
        url = "postgresql+pg8000://" + url[len("postgresql://"):]
    if not url.startswith("postgresql+pg8000://"):
        raise ValueError(
            "Pg8000CheckpointSaver requires a 'postgresql+pg8000://' or 'postgresql://' URL."
        )

    connect_args: dict[str, Any] = {}
    if ssl_ca_path is not None:
        ca_file = Path(ssl_ca_path)
        if not ca_file.is_file():
            raise FileNotFoundError(f"SSL CA certificate not found: {ca_file}")
        connect_args["ssl_context"] = ssl.create_default_context(cafile=str(ca_file))
    elif "supabase.co" in url or "supabase.com" in url:
        connect_args["ssl_context"] = ssl.create_default_context()

    return create_engine(
        url,
        connect_args=connect_args,
        pool_pre_ping=False,
        pool_recycle=300,
        pool_size=pool_size,
        max_overflow=max_overflow,
    )


class Pg8000CheckpointSaver(BaseCheckpointSaver[str]):
    """Thread-safe pure-Python PostgreSQL LangGraph checkpointer via SQLAlchemy + pg8000."""

    def __init__(
        self,
        engine: Engine,
        *,
        owns_engine: bool = False,
    ) -> None:
        super().__init__()
        self._engine = engine
        self._owns_engine = owns_engine
        self._lock = threading.RLock()

    @classmethod
    def from_conn_string(
        cls,
        database_url: str,
        *,
        ssl_ca_path: str | Path | None = None,
        pool_size: int = 5,
        max_overflow: int = 10,
    ) -> "Pg8000CheckpointSaver":
        """Construct a saver owning a pooled ``pg8000`` SQLAlchemy engine (does NOT call setup())."""
        engine = build_pg8000_engine(
            database_url,
            ssl_ca_path=ssl_ca_path,
            pool_size=pool_size,
            max_overflow=max_overflow,
        )
        return cls(engine, owns_engine=True)

    def setup(self) -> None:
        """Create checkpoint tables & indexes inside a single transaction (explicit call only!)."""
        with self._engine.begin() as conn:
            conn.execute(text(DDL_CREATE_CHECKPOINTS))
            conn.execute(text(DDL_CREATE_CHECKPOINT_WRITES))
            for idx_ddl in DDL_CREATE_INDEXES:
                conn.execute(text(idx_ddl))

    def close(self) -> None:
        if self._owns_engine:
            self._engine.dispose()

    def get_next_version(self, current: str | None, channel: None) -> str:  # type: ignore[override]
        if current is None:
            current_v = 0
        elif isinstance(current, int):
            current_v = current
        else:
            current_v = int(str(current).split(".")[0])
        return f"{current_v + 1:032d}"

    def _load_writes(
        self,
        conn: Any,
        thread_id: str,
        checkpoint_ns: str,
        checkpoint_id: str,
    ) -> list[tuple[str, str, Any]]:
        rows = conn.execute(
            text(
                f"""
                SELECT task_id, channel, value_type, value_blob
                FROM {CHECKPOINT_WRITES_TABLE}
                WHERE thread_id = :thread_id
                  AND checkpoint_ns = :checkpoint_ns
                  AND checkpoint_id = :checkpoint_id
                ORDER BY task_id ASC, idx ASC
                """
            ),
            {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint_id,
            },
        ).fetchall()
        return [
            (str(task_id), str(channel), self.serde.loads_typed((str(v_type), bytes(v_blob))))
            for task_id, channel, v_type, v_blob in rows
        ]

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        configurable = config.get("configurable") or {}
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        checkpoint_id = get_checkpoint_id(config)

        with self._engine.connect() as conn:
            if checkpoint_id:
                row = conn.execute(
                    text(
                        f"""
                        SELECT checkpoint_id, parent_checkpoint_id,
                               checkpoint_type, checkpoint_blob,
                               metadata_type, metadata_blob
                        FROM {CHECKPOINTS_TABLE}
                        WHERE thread_id = :thread_id
                          AND checkpoint_ns = :checkpoint_ns
                          AND checkpoint_id = :checkpoint_id
                        """
                    ),
                    {
                        "thread_id": thread_id,
                        "checkpoint_ns": checkpoint_ns,
                        "checkpoint_id": checkpoint_id,
                    },
                ).fetchone()
            else:
                row = conn.execute(
                    text(
                        f"""
                        SELECT checkpoint_id, parent_checkpoint_id,
                               checkpoint_type, checkpoint_blob,
                               metadata_type, metadata_blob
                        FROM {CHECKPOINTS_TABLE}
                        WHERE thread_id = :thread_id
                          AND checkpoint_ns = :checkpoint_ns
                        ORDER BY checkpoint_id DESC
                        LIMIT 1
                        """
                    ),
                    {
                        "thread_id": thread_id,
                        "checkpoint_ns": checkpoint_ns,
                    },
                ).fetchone()

            if row is None:
                return None

            cid, parent_cid, ck_type, ck_blob, md_type, md_blob = row
            checkpoint = self.serde.loads_typed((str(ck_type), bytes(ck_blob)))
            metadata = self.serde.loads_typed((str(md_type), bytes(md_blob)))
            pending_writes = self._load_writes(conn, thread_id, checkpoint_ns, str(cid))

        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": str(cid),
                }
            },
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=(
                {
                    "configurable": {
                        "thread_id": thread_id,
                        "checkpoint_ns": checkpoint_ns,
                        "checkpoint_id": str(parent_cid),
                    }
                }
                if parent_cid
                else None
            ),
            pending_writes=pending_writes,
        )

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        params: dict[str, Any] = {}
        clauses: list[str] = []
        if config:
            configurable = config.get("configurable") or {}
            if "thread_id" in configurable:
                clauses.append("thread_id = :thread_id")
                params["thread_id"] = str(configurable["thread_id"])
            if "checkpoint_ns" in configurable:
                clauses.append("checkpoint_ns = :checkpoint_ns")
                params["checkpoint_ns"] = str(configurable["checkpoint_ns"])
        before_cid = get_checkpoint_id(before) if before else None
        if before_cid:
            clauses.append("checkpoint_id < :before_cid")
            params["before_cid"] = str(before_cid)

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"""
            SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                   checkpoint_type, checkpoint_blob, metadata_type, metadata_blob
            FROM {CHECKPOINTS_TABLE}
            {where}
            ORDER BY checkpoint_id DESC
        """
        with self._engine.connect() as conn:
            rows = conn.execute(text(sql), params).fetchall()
            yielded = 0
            for tid, cns, cid, parent_cid, ck_type, ck_blob, md_type, md_blob in rows:
                metadata = self.serde.loads_typed((str(md_type), bytes(md_blob)))
                if filter and not all(metadata.get(k) == v for k, v in filter.items()):
                    continue
                checkpoint = self.serde.loads_typed((str(ck_type), bytes(ck_blob)))
                pending_writes = self._load_writes(conn, str(tid), str(cns), str(cid))
                yield CheckpointTuple(
                    config={
                        "configurable": {
                            "thread_id": str(tid),
                            "checkpoint_ns": str(cns),
                            "checkpoint_id": str(cid),
                        }
                    },
                    checkpoint=checkpoint,
                    metadata=metadata,
                    parent_config=(
                        {
                            "configurable": {
                                "thread_id": str(tid),
                                "checkpoint_ns": str(cns),
                                "checkpoint_id": str(parent_cid),
                            }
                        }
                        if parent_cid
                        else None
                    ),
                    pending_writes=pending_writes,
                )
                yielded += 1
                if limit is not None and yielded >= limit:
                    break

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        del new_versions
        configurable = config.get("configurable") or {}
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        parent_cid = configurable.get("checkpoint_id")
        cid = str(checkpoint["id"])

        ck_type, ck_blob = self.serde.dumps_typed(checkpoint)
        md_obj = get_checkpoint_metadata(config, metadata)
        md_type, md_blob = self.serde.dumps_typed(md_obj)

        with self._engine.begin() as conn:
            conn.execute(
                text(
                    f"""
                    INSERT INTO {CHECKPOINTS_TABLE} (
                        thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                        checkpoint_type, checkpoint_blob, metadata_type, metadata_blob
                    ) VALUES (
                        :thread_id, :checkpoint_ns, :checkpoint_id, :parent_checkpoint_id,
                        :checkpoint_type, :checkpoint_blob, :metadata_type, :metadata_blob
                    )
                    ON CONFLICT (thread_id, checkpoint_ns, checkpoint_id) DO UPDATE SET
                        parent_checkpoint_id = EXCLUDED.parent_checkpoint_id,
                        checkpoint_type = EXCLUDED.checkpoint_type,
                        checkpoint_blob = EXCLUDED.checkpoint_blob,
                        metadata_type = EXCLUDED.metadata_type,
                        metadata_blob = EXCLUDED.metadata_blob
                    """
                ),
                {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": cid,
                    "parent_checkpoint_id": str(parent_cid) if parent_cid else None,
                    "checkpoint_type": str(ck_type),
                    "checkpoint_blob": bytes(ck_blob),
                    "metadata_type": str(md_type),
                    "metadata_blob": bytes(md_blob),
                },
            )

        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": cid,
            }
        }

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        configurable = config.get("configurable") or {}
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        checkpoint_id = str(configurable["checkpoint_id"])

        with self._engine.begin() as conn:
            for idx, (channel, value) in enumerate(writes):
                v_type, v_blob = self.serde.dumps_typed(value)
                conn.execute(
                    text(
                        f"""
                        INSERT INTO {CHECKPOINT_WRITES_TABLE} (
                            thread_id, checkpoint_ns, checkpoint_id, task_id, idx,
                            channel, value_type, value_blob, task_path
                        ) VALUES (
                            :thread_id, :checkpoint_ns, :checkpoint_id, :task_id, :idx,
                            :channel, :value_type, :value_blob, :task_path
                        )
                        ON CONFLICT (thread_id, checkpoint_ns, checkpoint_id, task_id, idx) DO UPDATE SET
                            channel = EXCLUDED.channel,
                            value_type = EXCLUDED.value_type,
                            value_blob = EXCLUDED.value_blob,
                            task_path = EXCLUDED.task_path
                        """
                    ),
                    {
                        "thread_id": thread_id,
                        "checkpoint_ns": checkpoint_ns,
                        "checkpoint_id": checkpoint_id,
                        "task_id": str(task_id),
                        "idx": int(idx),
                        "channel": str(channel),
                        "value_type": str(v_type),
                        "value_blob": bytes(v_blob),
                        "task_path": str(task_path),
                    },
                )

    def clear_failed_resume_writes(self, thread_id: str) -> int:
        """Remove poisoned ``__resume__`` / ``__error__`` writes from a failed resume attempt.

        Never modifies or deletes checkpoints themselves; only clears pending resume/error
        writes on the latest checkpoint when an ``__error__`` write is present so a clean
        retry can supply a fresh ``Command(resume=...)`` payload.
        """
        tid = str(thread_id)
        with self._engine.begin() as conn:
            latest = conn.execute(
                text(
                    f"""
                    SELECT checkpoint_ns, checkpoint_id
                    FROM {CHECKPOINTS_TABLE}
                    WHERE thread_id = :tid
                    ORDER BY checkpoint_id DESC
                    LIMIT 1
                    """
                ),
                {"tid": tid},
            ).fetchone()
            if latest is None:
                return 0
            cns, cid = str(latest[0]), str(latest[1])
            has_err = conn.execute(
                text(
                    f"""
                    SELECT 1 FROM {CHECKPOINT_WRITES_TABLE}
                    WHERE thread_id = :tid
                      AND checkpoint_ns = :cns
                      AND checkpoint_id = :cid
                      AND channel = '__error__'
                    LIMIT 1
                    """
                ),
                {"tid": tid, "cns": cns, "cid": cid},
            ).fetchone()
            if has_err is None:
                return 0
            res = conn.execute(
                text(
                    f"""
                    DELETE FROM {CHECKPOINT_WRITES_TABLE}
                    WHERE thread_id = :tid
                      AND checkpoint_ns = :cns
                      AND checkpoint_id = :cid
                      AND channel IN ('__resume__', '__error__')
                    """
                ),
                {"tid": tid, "cns": cns, "cid": cid},
            )
            return int(res.rowcount or 0)

    def delete_thread(self, thread_id: str) -> None:
        tid = str(thread_id)
        with self._engine.begin() as conn:
            conn.execute(
                text(f"DELETE FROM {CHECKPOINT_WRITES_TABLE} WHERE thread_id = :tid"),
                {"tid": tid},
            )
            conn.execute(
                text(f"DELETE FROM {CHECKPOINTS_TABLE} WHERE thread_id = :tid"),
                {"tid": tid},
            )

    def count_checkpoints(self) -> int:
        with self._engine.connect() as conn:
            return int(conn.execute(text(f"SELECT COUNT(*) FROM {CHECKPOINTS_TABLE}")).scalar_one())


__all__ = [
    "CHECKPOINTS_TABLE",
    "CHECKPOINT_WRITES_TABLE",
    "DDL_CREATE_CHECKPOINTS",
    "DDL_CREATE_CHECKPOINT_WRITES",
    "DDL_CREATE_INDEXES",
    "Pg8000CheckpointSaver",
    "build_pg8000_engine",
]
