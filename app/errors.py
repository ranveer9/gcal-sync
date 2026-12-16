import logging
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

log = logging.getLogger(__name__)

class AppError(Exception):
    status_code = 400

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message

class NotFoundError(AppError):
    status_code = 404

class ConflictError(AppError):
    status_code = 409

class InvalidRequestError(AppError):
    status_code = 422

class NotConnectedError(AppError):
    status_code = 400

class GoogleAPIError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"Google API {status}: {message}")
        self.status = status
        self.message = message

class GoogleUnavailableError(GoogleAPIError):
    """Network error or 5xx error that did not went away after retries"""

class GoogleNotFoundError(GoogleAPIError):
    pass

class SyncTokenExpiredError(GoogleAPIError):
    pass

class EtagMismatchError(GoogleAPIError):
    pass

class GoogleAuthError(Exception):
    """Refresh token which was revoked or expired """

def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error(_: Request, exc: AppError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})

    @app.exception_handler(GoogleAuthError)
    async def google_auth_error(_: Request, exc: GoogleAuthError):
        return JSONResponse(
            status_code=401,
            content={"detail": f"Google authorization failed ({exc}). Reconnect at /auth/google/login"},
        )

    @app.exception_handler(GoogleAPIError)
    async def google_error(_: Request, exc: GoogleAPIError):
        log.error("unhandled google api error: %s", exc)
        return JSONResponse(status_code=502, content={"detail": str(exc)})

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception):
        log.exception("unexpected error")
        return JSONResponse(status_code=500, content={"detail": "internal server error"})