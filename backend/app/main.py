
import logging

from fastapi import FastAPI, HTTPException
from sqlalchemy import text

from app.core.errors import register_exception_handlers
from app.database.session import engine
from app.routes import api_router

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(
    title="MediFlow AI",
    description="Autonomous Multi-Agent Emergency Healthcare Coordination System",
    version="1.0.0"
)

register_exception_handlers(app)
app.include_router(api_router)


@app.get("/")
def home():
    return {
        "message": "Welcome to MediFlow AI",
        "status": "Backend Running Successfully"
    }


@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "application": "MediFlow AI"
    }


@app.get("/db-health")
def database_health():
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))

        return {
            "status": "connected",
            "database": "Supabase PostgreSQL"
        }

    except Exception:
        logger.exception("Database connection failed")

        raise HTTPException(
            status_code=503,
            detail="Database connection failed. Check backend terminal."
        )
