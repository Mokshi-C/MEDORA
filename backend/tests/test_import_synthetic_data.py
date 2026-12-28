"""Offline tests verifying multi-row INSERT, timeouts, locking, progress logging, and rollback.

Does NOT connect to Supabase or execute any live import.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import pg8000 as sa_pg8000

BACKEND_DIR = Path(__file__).resolve().parents[1]
SCRIPT_PATH = BACKEND_DIR / "scripts" / "import_synthetic_data.py"


def _load_importer():
    spec = importlib.util.spec_from_file_location("import_synthetic_data", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["import_synthetic_data"] = mod
    spec.loader.exec_module(mod)
    return mod


class _FakeResult:
    def __init__(self, scalar=None, scalars_list=None):
        self._scalar = scalar
        self._scalars_list = scalars_list or []

    def scalar_one(self):
        return self._scalar

    def scalars(self):
        return self

    def all(self):
        return list(self._scalars_list)


class _RecordingSession:
    """Tracks every SQL statement executed in order inside a single transaction."""

    def __init__(
        self,
        mod,
        *,
        alembic_rev=None,
        non_empty_table=None,
        fail_insert_table=None,
        fail_post_verify=False,
    ):
        self.mod = mod
        self.alembic_rev = alembic_rev or [mod.REQUIRED_ALEMBIC_REVISION]
        self.non_empty_table = non_empty_table
        self.fail_insert_table = fail_insert_table
        self.fail_post_verify = fail_post_verify
        self.events: list[str] = []
        self.insert_statements: list[sa.sql.dml.Insert] = []
        self.inserted_counts: dict[str, int] = {}
        self.committed = False
        self.rolled_back = False
        self.closed = False
        self._in_post_verify = False

    def __enter__(self):
        self.events.append("ENTER_SESSION")
        return self

    def __exit__(self, exc_type, exc, tb):
        self.closed = True
        self.events.append("EXIT_SESSION")
        return False

    def connection(self):
        self.events.append("SESSION_CONNECTION")
        return MagicMock()

    def execute(self, stmt, params=None):
        if isinstance(stmt, sa.sql.dml.Insert):
            # Must use multi-row .values(batch) rather than executemany params!
            assert params is None, "Expected multi-row .values(batch), not executemany params"
            tname = stmt.table.name
            if tname == self.fail_insert_table:
                self.events.append(f"INSERT_FAIL:{tname}")
                raise RuntimeError(f"Simulated insert failure on {tname}")
            batch_len = sum(len(mv) for mv in stmt._multi_values)
            self.insert_statements.append(stmt)
            self.inserted_counts[tname] = self.inserted_counts.get(tname, 0) + batch_len
            self.events.append(f"INSERT:{tname}:{batch_len}")
            self._in_post_verify = True
            return _FakeResult()

        sql = str(stmt)
        if sql.startswith("LOCK TABLE"):
            self.events.append(f"SQL:{sql}")
            return _FakeResult()
        if sql.startswith("SET LOCAL "):
            self.events.append(f"SQL:{sql}")
            return _FakeResult()
        if "alembic_version" in sql:
            self.events.append("SQL:CHECK_ALEMBIC_VERSION")
            return _FakeResult(scalars_list=self.alembic_rev)
        if sql.startswith("SELECT COUNT(*) FROM public."):
            tname = sql.removeprefix("SELECT COUNT(*) FROM public.").strip()
            if self._in_post_verify:
                self.events.append(f"SQL:POST_COUNT:{tname}")
                return _FakeResult(scalar=self.inserted_counts.get(tname, 0))
            self.events.append(f"SQL:PRE_COUNT:{tname}")
            return _FakeResult(scalar=1 if tname == self.non_empty_table else 0)
        if "WITH active_res AS" in sql:
            self.events.append("SQL:POST_RESOURCE_CHECK")
            return _FakeResult(scalar=1 if self.fail_post_verify else 0)
        if "hr.hospital_id" in sql:
            self.events.append("SQL:POST_CROSS_HOSPITAL_CHECK")
            return _FakeResult(scalar=0)
        raise AssertionError(f"Unexpected SQL: {sql}")

    def commit(self):
        self.events.append("COMMIT")
        self.committed = True

    def rollback(self):
        self.events.append("ROLLBACK")
        self.rolled_back = True


def _run_with_mocked_session(mod, fake_session, argv, tmp_path):
    fake_db_mod = types.ModuleType("app.database.session")
    fake_db_mod.SessionLocal = MagicMock(return_value=fake_session)

    mock_insp = MagicMock()
    mock_insp.get_table_names.return_value = [s.table_name for s in mod.IMPORT_PLAN]

    full_argv = ["import_synthetic_data.py", *argv, "--report-dir", str(tmp_path)]
    with (
        patch.dict(sys.modules, {"app.database.session": fake_db_mod}),
        patch.object(mod, "inspect", return_value=mock_insp),
        patch.object(sys, "argv", full_argv),
    ):
        mod.main()
    return fake_db_mod.SessionLocal


def test_multirow_insert_compilation_and_param_limit(tmp_path):
    mod = _load_importer()
    sess = _RecordingSession(mod)
    _run_with_mocked_session(
        mod, sess, ["--execute", "--allow-synthetic-users"], tmp_path
    )

    dialect = sa_pg8000.dialect()
    # 16 total multi-row batches instead of 5,435 individual round trips!
    assert len(sess.insert_statements) == 16

    for stmt in sess.insert_statements:
        compiled = stmt.compile(dialect=dialect)
        sql_text = str(compiled)
        batch_len = sum(len(mv) for mv in stmt._multi_values)
        num_params = len(compiled.params)
        assert sql_text.startswith(f"INSERT INTO {stmt.table.name} ")
        assert "VALUES (" in sql_text
        if batch_len > 1:
            assert "), (" in sql_text
        assert num_params < mod.MAX_PARAMS_PER_BATCH


def test_batch_size_calculations_for_all_ten_tables():
    mod = _load_importer()
    for spec in mod.IMPORT_PLAN:
        ncols = len(spec.model.__table__.columns)
        bsize = mod._calculate_batch_size(ncols)
        assert 1 <= bsize <= mod.BATCH_SIZE
        assert bsize * ncols < mod.MAX_PARAMS_PER_BATCH

    # Even if max_rows is very large, dynamic cap enforces < 20,000 bound params
    assert mod._calculate_batch_size(20, max_rows=5000) == 999
    assert 999 * 20 == 19980 < mod.MAX_PARAMS_PER_BATCH


def test_lock_timeouts_preflight_and_inserts_in_same_tx_with_verbose_logs(
    tmp_path, capsys
):
    mod = _load_importer()
    sess = _RecordingSession(mod)

    session_factory = _run_with_mocked_session(
        mod, sess, ["--execute", "--allow-synthetic-users", "--verbose"], tmp_path
    )

    assert session_factory.call_count == 1
    assert sess.committed is True
    assert sess.rolled_back is False
    assert sess.closed is True

    expected_tables = ", ".join(f"public.{s.table_name}" for s in mod.IMPORT_PLAN)
    assert sess.events[0] == "ENTER_SESSION"
    assert sess.events[1] == f"SQL:LOCK TABLE {expected_tables} IN SHARE ROW EXCLUSIVE MODE"
    assert sess.events[2] == "SQL:SET LOCAL lock_timeout = '15s'"
    assert sess.events[3] == "SQL:SET LOCAL statement_timeout = '60s'"
    assert sess.events[4] == "SQL:SET LOCAL idle_in_transaction_session_timeout = '60s'"
    assert sess.events[5] == "SQL:CHECK_ALEMBIC_VERSION"

    first_insert_idx = next(i for i, e in enumerate(sess.events) if e.startswith("INSERT:"))
    pre_counts = [i for i, e in enumerate(sess.events) if e.startswith("SQL:PRE_COUNT:")]
    assert len(pre_counts) == 10
    assert max(pre_counts) < first_insert_idx

    # Exact FK order & row count
    assert sum(sess.inserted_counts.values()) == 5435
    insert_order = []
    for e in sess.events:
        if e.startswith("INSERT:"):
            tname = e.split(":")[1]
            if not insert_order or insert_order[-1] != tname:
                insert_order.append(tname)
    assert insert_order == [s.table_name for s in mod.IMPORT_PLAN]

    last_insert_idx = max(i for i, e in enumerate(sess.events) if e.startswith("INSERT:"))
    assert last_insert_idx < sess.events.index("SQL:POST_RESOURCE_CHECK") < sess.events.index("COMMIT")

    out = capsys.readouterr().out
    assert "[1/10] hospitals: 50/50 rows (1 batch," in out
    assert "[3/10] hospital_resources: 550/550 rows (2 batches," in out
    assert "[9/10] audit_logs: 2517/2517 rows (6 batches," in out
    assert "batch 1: 500/2517 rows" in out
    assert "IMPORT COMMITTED: 5435 rows across 10 tables in " in out
    assert "password" not in out.lower()


def test_rollback_on_insertion_failure(tmp_path):
    mod = _load_importer()
    sess = _RecordingSession(mod, fail_insert_table="allocations")

    with pytest.raises(SystemExit) as exc:
        _run_with_mocked_session(
            mod, sess, ["--execute", "--allow-synthetic-users"], tmp_path
        )
    assert exc.value.code == 1
    assert sess.committed is False
    assert sess.rolled_back is True
    assert sess.closed is True
    assert "INSERT_FAIL:allocations" in sess.events


def test_rollback_on_post_insert_failure(tmp_path):
    mod = _load_importer()
    sess = _RecordingSession(mod, fail_post_verify=True)

    with pytest.raises(SystemExit) as exc:
        _run_with_mocked_session(
            mod, sess, ["--execute", "--allow-synthetic-users"], tmp_path
        )
    assert exc.value.code == 1
    assert sess.committed is False
    assert sess.rolled_back is True
    assert sess.closed is True
    assert sum(sess.inserted_counts.values()) == 5435


def test_non_empty_table_rolls_back_without_inserting(tmp_path):
    mod = _load_importer()
    sess = _RecordingSession(mod, non_empty_table="hospitals")

    with pytest.raises(SystemExit) as exc:
        _run_with_mocked_session(
            mod, sess, ["--execute", "--allow-synthetic-users"], tmp_path
        )
    assert exc.value.code == 1
    assert sess.committed is False
    assert sess.rolled_back is True
    assert sess.closed is True
    assert sess.inserted_counts == {}


def test_wrong_alembic_revision_rolls_back_without_inserting(tmp_path):
    mod = _load_importer()
    sess = _RecordingSession(mod, alembic_rev=["5f7f9376004a"])

    with pytest.raises(SystemExit) as exc:
        _run_with_mocked_session(
            mod, sess, ["--execute", "--allow-synthetic-users"], tmp_path
        )
    assert exc.value.code == 1
    assert sess.committed is False
    assert sess.rolled_back is True
    assert sess.closed is True
    assert sess.inserted_counts == {}


def test_live_dry_run_skips_write_locks_and_timeouts_and_rolls_back(tmp_path):
    mod = _load_importer()
    sess = _RecordingSession(mod)

    session_factory = _run_with_mocked_session(mod, sess, ["--dry-run"], tmp_path)
    assert session_factory.call_count == 1
    assert sess.committed is False
    assert sess.rolled_back is True
    assert sess.closed is True
    assert sess.inserted_counts == {}
    assert not any(e.startswith("SQL:LOCK TABLE") for e in sess.events)
    assert not any(e.startswith("SQL:SET LOCAL") for e in sess.events)
