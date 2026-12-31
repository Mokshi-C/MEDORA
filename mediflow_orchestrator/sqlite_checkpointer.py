"""Durable stdlib-sqlite3 LangGraph checkpoint saver for local restart persistence.

Implements ``langgraph.checkpoint.base.BaseCheckpointSaver`` so interrupted workflows,
pending ``interrupt()`` payloads, channel versions, and pending writes survive full
FastAPI process stops and restarts without requiring external C/Rust packages.

Note: For multi-node cloud production backed by Supabase PostgreSQL, configure
``LANGGRAPH_POSTGRES_URL`` with ``langgraph-checkpoint-postgres`` via
``create_persistent_checkpointer()``.
"""
from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
    get_checkpoint_metadata,
)
from langchain_core.runnables import RunnableConfig


class PersistentSQLiteSaver(BaseCheckpointSaver[str]):
    """Thread-safe SQLite-backed LangGraph ``BaseCheckpointSaver``."""

    def __init__(self, db_path: str | Path) -> None:
        super().__init__()
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False, timeout=15)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS lg_checkpoints (
                    thread_id TEXT NOT NULL,
                    checkpoint_ns TEXT NOT NULL DEFAULT '',
                    checkpoint_id TEXT NOT NULL,
                    parent_checkpoint_id TEXT,
                    checkpoint_type TEXT NOT NULL,
                    checkpoint_blob BLOB NOT NULL,
                    metadata_type TEXT NOT NULL,
                    metadata_blob BLOB NOT NULL,
                    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS lg_checkpoint_writes (
                    thread_id TEXT NOT NULL,
                    checkpoint_ns TEXT NOT NULL DEFAULT '',
                    checkpoint_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    idx INTEGER NOT NULL,
                    channel TEXT NOT NULL,
                    value_type TEXT NOT NULL,
                    value_blob BLOB NOT NULL,
                    task_path TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
                )
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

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
        thread_id: str,
        checkpoint_ns: str,
        checkpoint_id: str,
    ) -> list[tuple[str, str, Any]]:
        rows = self._conn.execute(
            """
            SELECT task_id, channel, value_type, value_blob
            FROM lg_checkpoint_writes
            WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
            ORDER BY task_id ASC, idx ASC
            """,
            (thread_id, checkpoint_ns, checkpoint_id),
        ).fetchall()
        return [
            (task_id, channel, self.serde.loads_typed((v_type, bytes(v_blob))))
            for task_id, channel, v_type, v_blob in rows
        ]

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        configurable = config.get("configurable") or {}
        thread_id = str(configurable["thread_id"])
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        checkpoint_id = get_checkpoint_id(config)

        with self._lock:
            if checkpoint_id:
                row = self._conn.execute(
                    """
                    SELECT checkpoint_id, parent_checkpoint_id,
                           checkpoint_type, checkpoint_blob,
                           metadata_type, metadata_blob
                    FROM lg_checkpoints
                    WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
                    """,
                    (thread_id, checkpoint_ns, checkpoint_id),
                ).fetchone()
            else:
                row = self._conn.execute(
                    """
                    SELECT checkpoint_id, parent_checkpoint_id,
                           checkpoint_type, checkpoint_blob,
                           metadata_type, metadata_blob
                    FROM lg_checkpoints
                    WHERE thread_id = ? AND checkpoint_ns = ?
                    ORDER BY checkpoint_id DESC
                    LIMIT 1
                    """,
                    (thread_id, checkpoint_ns),
                ).fetchone()

            if row is None:
                return None

            cid, parent_cid, ck_type, ck_blob, md_type, md_blob = row
            checkpoint = self.serde.loads_typed((ck_type, bytes(ck_blob)))
            metadata = self.serde.loads_typed((md_type, bytes(md_blob)))
            pending_writes = self._load_writes(thread_id, checkpoint_ns, cid)

        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": cid,
                }
            },
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=(
                {
                    "configurable": {
                        "thread_id": thread_id,
                        "checkpoint_ns": checkpoint_ns,
                        "checkpoint_id": parent_cid,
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
        params: list[Any] = []
        clauses: list[str] = []
        if config:
            configurable = config.get("configurable") or {}
            if "thread_id" in configurable:
                clauses.append("thread_id = ?")
                params.append(str(configurable["thread_id"]))
            if "checkpoint_ns" in configurable:
                clauses.append("checkpoint_ns = ?")
                params.append(str(configurable["checkpoint_ns"]))
        before_cid = get_checkpoint_id(before) if before else None
        if before_cid:
            clauses.append("checkpoint_id < ?")
            params.append(before_cid)

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"""
            SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                   checkpoint_type, checkpoint_blob, metadata_type, metadata_blob
            FROM lg_checkpoints
            {where}
            ORDER BY checkpoint_id DESC
        """
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()

        yielded = 0
        for tid, cns, cid, parent_cid, ck_type, ck_blob, md_type, md_blob in rows:
            metadata = self.serde.loads_typed((md_type, bytes(md_blob)))
            if filter and not all(metadata.get(k) == v for k, v in filter.items()):
                continue
            checkpoint = self.serde.loads_typed((ck_type, bytes(ck_blob)))
            with self._lock:
                pending_writes = self._load_writes(tid, cns, cid)
            yield CheckpointTuple(
                config={
                    "configurable": {
                        "thread_id": tid,
                        "checkpoint_ns": cns,
                        "checkpoint_id": cid,
                    }
                },
                checkpoint=checkpoint,
                metadata=metadata,
                parent_config=(
                    {
                        "configurable": {
                            "thread_id": tid,
                            "checkpoint_ns": cns,
                            "checkpoint_id": parent_cid,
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

        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO lg_checkpoints (
                    thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id,
                    checkpoint_type, checkpoint_blob, metadata_type, metadata_blob
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (thread_id, checkpoint_ns, cid, parent_cid, ck_type, ck_blob, md_type, md_blob),
            )
            self._conn.commit()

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

        with self._lock:
            for idx, (channel, value) in enumerate(writes):
                v_type, v_blob = self.serde.dumps_typed(value)
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO lg_checkpoint_writes (
                        thread_id, checkpoint_ns, checkpoint_id, task_id, idx,
                        channel, value_type, value_blob, task_path
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        thread_id,
                        checkpoint_ns,
                        checkpoint_id,
                        task_id,
                        idx,
                        str(channel),
                        v_type,
                        v_blob,
                        task_path,
                    ),
                )
            self._conn.commit()

    def clear_failed_resume_writes(self, thread_id: str) -> int:
        """Remove poisoned ``__resume__`` / ``__error__`` writes on the latest checkpoint if errored."""
        tid = str(thread_id)
        with self._lock:
            latest = self._conn.execute(
                """
                SELECT checkpoint_ns, checkpoint_id
                FROM lg_checkpoints
                WHERE thread_id = ?
                ORDER BY checkpoint_id DESC
                LIMIT 1
                """,
                (tid,),
            ).fetchone()
            if latest is None:
                return 0
            cns, cid = str(latest[0]), str(latest[1])
            has_err = self._conn.execute(
                """
                SELECT 1 FROM lg_checkpoint_writes
                WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
                  AND channel = '__error__'
                LIMIT 1
                """,
                (tid, cns, cid),
            ).fetchone()
            if has_err is None:
                return 0
            cur = self._conn.execute(
                """
                DELETE FROM lg_checkpoint_writes
                WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
                  AND channel IN ('__resume__', '__error__')
                """,
                (tid, cns, cid),
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def delete_thread(self, thread_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM lg_checkpoint_writes WHERE thread_id = ?", (str(thread_id),))
            self._conn.execute("DELETE FROM lg_checkpoints WHERE thread_id = ?", (str(thread_id),))
            self._conn.commit()

    def count_checkpoints(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM lg_checkpoints").fetchone()[0])
