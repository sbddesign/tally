"""One error shape for the whole API: {"error": {"code", "message"}}."""

from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from tally_core.models import LedgerError


class ApiError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _payload(code: str, message: str) -> dict:
    return {"error": {"code": code, "message": message}}


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, e: ApiError):
        return JSONResponse(_payload(e.code, e.message), status_code=e.status)

    @app.exception_handler(LedgerError)
    async def _ledger_error(_: Request, e: LedgerError):
        return JSONResponse(_payload("ledger_error", str(e)), status_code=400)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, e: RequestValidationError):
        return JSONResponse(
            _payload("validation", str(e.errors()[0].get("msg", e)) if e.errors() else str(e)), status_code=422
        )

    @app.exception_handler(HTTPException)
    async def _http(_: Request, e: HTTPException):
        code = {401: "unauthorized", 403: "forbidden", 404: "not_found", 409: "conflict", 429: "rate_limited"}.get(
            e.status_code, "error"
        )
        return JSONResponse(_payload(code, str(e.detail)), status_code=e.status_code)
