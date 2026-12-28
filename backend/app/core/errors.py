from __future__ import annotations

import logging

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.orm.exc import StaleDataError

logger = logging.getLogger(__name__)


class MediFlowError(Exception):
    """Base domain error mapped to a safe HTTP response."""

    status_code: int = status.HTTP_400_BAD_REQUEST
    error_code: str = "mediflow_error"

    def __init__(self, detail: str, *, error_code: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        if error_code is not None:
            self.error_code = error_code


class NotFoundError(MediFlowError):
    status_code = status.HTTP_404_NOT_FOUND
    error_code = "not_found"


class ConflictError(MediFlowError):
    status_code = status.HTTP_409_CONFLICT
    error_code = "conflict"


class InsufficientResourceError(ConflictError):
    error_code = "insufficient_resource"


class ValidationDomainError(MediFlowError):
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    error_code = "invalid_state"


def register_exception_handlers(app: FastAPI) -> None:
    """Register safe domain and database exception handlers on the FastAPI app."""

    @app.exception_handler(MediFlowError)
    async def mediflow_error_handler(_: Request, exc: MediFlowError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.error_code},
        )

    @app.exception_handler(StaleDataError)
    async def stale_data_handler(_: Request, exc: StaleDataError) -> JSONResponse:
        logger.warning("Concurrent modification detected: %s", exc.__class__.__name__)
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": "Resource was modified by another transaction. Please retry.",
                "code": "concurrent_modification",
            },
        )

    @app.exception_handler(IntegrityError)
    async def integrity_error_handler(_: Request, exc: IntegrityError) -> JSONResponse:
        logger.warning("Database integrity violation: %s", exc.__class__.__name__)
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "detail": "Database constraint violation or duplicate record.",
                "code": "integrity_conflict",
            },
        )

    @app.exception_handler(OperationalError)
    async def operational_error_handler(_: Request, __: OperationalError) -> JSONResponse:
        logger.exception("Database operational failure")
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "detail": "Database is temporarily unavailable.",
                "code": "database_unavailable",
            },
        )

    @app.exception_handler(SQLAlchemyError)
    async def sqlalchemy_error_handler(_: Request, __: SQLAlchemyError) -> JSONResponse:
        logger.exception("Unexpected database error")
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "detail": "An internal database error occurred.",
                "code": "database_error",
            },
        )
