from __future__ import annotations

from collections.abc import Generator

from sqlalchemy.orm import Session

from app.database.session import SessionLocal


def get_db() -> Generator[Session, None, None]:
    """Yield a SQLAlchemy Session using the existing SessionLocal factory.

    Rolls back automatically on any unhandled exception and always closes the
    session cleanly.
    """
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def commit_or_rollback(db: Session) -> None:
    """Commit the current transaction or roll back cleanly on failure."""
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
