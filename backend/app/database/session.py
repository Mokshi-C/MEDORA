
import ssl
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from pydantic_settings import BaseSettings, SettingsConfigDict


# MediFlow backend directory
BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    database_url: str

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )


settings = Settings()


# SSL certificate
ssl_context = ssl.create_default_context(
    cafile=str(BASE_DIR / "certificates" / "prod-ca-2021.crt")
)


# Database engine
engine = create_engine(
    settings.database_url,
    connect_args={
        "ssl_context": ssl_context
    },
    pool_pre_ping=True
)


SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine
)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
