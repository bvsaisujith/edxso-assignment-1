from __future__ import annotations

import logging
import re
import time
from contextlib import asynccontextmanager
from typing import Annotated, Any
from uuid import UUID, uuid4

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, EmailStr, Field
from psycopg import errors

from app.config import Settings, get_settings
from app.credits import (
    InsufficientCredits,
    create_job_with_reservation,
    get_job_for_user,
    get_wallet,
    list_jobs_for_user,
)
from app.db import check_db, close_pool, get_pool, user_connection
from app.logging_config import configure_logging, request_id_var
from app.metrics import (
    AUTH_FAILURES_TOTAL,
    HTTP_REQUEST_DURATION_SECONDS,
    HTTP_REQUESTS_TOTAL,
    JOBS_CREATED_TOTAL,
)
from app.queueing import check_redis, enqueue_job
from app.ratelimit import check_rate_limit
from app.security import create_access_token, decode_access_token, hash_password, verify_password

logger = logging.getLogger("app.api")
settings = get_settings()
configure_logging(settings.log_level)

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_bearer = HTTPBearer(auto_error=False)
# Used to equalise timing when an email is unknown.
_DUMMY_HASH = hash_password("dummy-password-for-timing-equalisation")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    logger.info("api starting", extra={"app_env": settings.app_env})
    yield
    close_pool()
    logger.info("api stopped")


app = FastAPI(title="EDXSO AI Studio API", version="1.0.0", lifespan=lifespan)


# --------------------------------------------------------------------------- models
class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    id: str
    email: str
    role: str


class WalletOut(BaseModel):
    balance: int
    reserved: int
    available: int


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut


class GenerateResponse(BaseModel):
    job_id: str
    status: str
    created: bool


class JobOut(BaseModel):
    id: str
    status: str
    attempt: int
    max_attempts: int
    cost: int
    error: str | None = None
    request_id: str | None = None
    created_at: Any
    updated_at: Any
    started_at: Any = None
    finished_at: Any = None


class JobListResponse(BaseModel):
    items: list[JobOut]


class MeResponse(BaseModel):
    user: UserOut
    wallet: WalletOut
    job_cost: int


# ----------------------------------------------------------------------- middleware
def _safe_request_id(value: str | None) -> str:
    if value and _REQUEST_ID_RE.match(value):
        return value
    return uuid4().hex


@app.middleware("http")
async def request_context_middleware(request: Request, call_next):
    request_id = _safe_request_id(request.headers.get("x-request-id"))
    token = request_id_var.set(request_id)
    start = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
    except Exception:
        logger.exception("unhandled error", extra={"method": request.method, "path": request.url.path})
        response = JSONResponse(
            status_code=500,
            content={"detail": "Internal Server Error", "request_id": request_id},
        )
    finally:
        elapsed = time.perf_counter() - start
        route = request.scope.get("route")
        path_label = getattr(route, "path", None) or "unmatched"
        if path_label not in ("/metrics", "/healthz", "/readyz"):
            HTTP_REQUESTS_TOTAL.labels(request.method, path_label, str(status_code)).inc()
            HTTP_REQUEST_DURATION_SECONDS.labels(request.method, path_label).observe(elapsed)
        logger.info(
            "request completed",
            extra={
                "method": request.method,
                "path": request.url.path,
                "route": path_label,
                "status": status_code,
                "duration_ms": round(elapsed * 1000, 2),
            },
        )
        request_id_var.reset(token)
    response.headers["X-Request-ID"] = request_id
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


# --------------------------------------------------------------------- dependencies
def _unauthorized(reason: str, detail: str = "Not authenticated") -> HTTPException:
    AUTH_FAILURES_TOTAL.labels(reason).inc()
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> dict[str, Any]:
    if credentials is None or not credentials.credentials:
        raise _unauthorized("missing_token")
    try:
        payload = decode_access_token(credentials.credentials, settings)
    except jwt.PyJWTError:
        raise _unauthorized("invalid_token", "Invalid or expired token")
    try:
        user_id = UUID(str(payload.get("sub")))
    except (ValueError, TypeError):
        raise _unauthorized("invalid_token", "Invalid or expired token")
    # The role is read from the database on every request (not trusted from the
    # token), and the RLS policy for users only exposes this user's own row.
    with user_connection(str(user_id)) as conn:
        user = conn.execute(
            "SELECT id, email, role FROM users WHERE id = %s", (user_id,)
        ).fetchone()
    if user is None:
        raise _unauthorized("unknown_user", "Invalid or expired token")
    return {"id": str(user["id"]), "email": user["email"], "role": user["role"]}


CurrentUser = Annotated[dict[str, Any], Depends(get_current_user)]


# ------------------------------------------------------------------------- health
@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def readyz() -> JSONResponse:
    db_ok = check_db()
    redis_ok = check_redis(settings)
    ready = db_ok and redis_ok
    return JSONResponse(
        status_code=200 if ready else 503,
        content={"status": "ready" if ready else "not_ready", "db": db_ok, "redis": redis_ok},
    )


@app.get("/metrics")
def metrics() -> Response:
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)


# --------------------------------------------------------------------------- auth
def _issue_token(user: dict[str, Any]) -> TokenResponse:
    token, expires_in = create_access_token(str(user["id"]), user["role"], settings)
    return TokenResponse(
        access_token=token,
        expires_in=expires_in,
        user=UserOut(id=str(user["id"]), email=user["email"], role=user["role"]),
    )


@app.post("/api/auth/register", status_code=status.HTTP_201_CREATED, response_model=TokenResponse)
def register(payload: RegisterRequest) -> TokenResponse:
    email = str(payload.email).strip().lower()
    user_id = str(uuid4())
    password_hash = hash_password(payload.password)
    try:
        # The API role has no direct INSERT privilege on users/wallets; the
        # SECURITY DEFINER function creates both rows in one transaction.
        with get_pool().connection() as conn:
            with conn.transaction():
                conn.execute(
                    "SELECT register_user(%s, %s, %s, %s)",
                    (user_id, email, password_hash, settings.initial_credits),
                )
    except errors.UniqueViolation:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")
    logger.info("user registered", extra={"user_id": user_id})
    return _issue_token({"id": user_id, "email": email, "role": "user"})


@app.post("/api/auth/login", response_model=TokenResponse)
def login(payload: LoginRequest) -> TokenResponse:
    email = str(payload.email).strip().lower()
    # auth_get_user_by_email is SECURITY DEFINER because the caller is not
    # authenticated yet, so no app.user_id exists for the users RLS policy.
    with get_pool().connection() as conn:
        with conn.transaction():
            user = conn.execute(
                "SELECT id, email, role, password_hash FROM auth_get_user_by_email(%s)",
                (email,),
            ).fetchone()
    stored_hash = user["password_hash"] if user else _DUMMY_HASH
    password_ok = verify_password(payload.password, stored_hash)
    if user is None or not password_ok:
        AUTH_FAILURES_TOTAL.labels("bad_credentials").inc()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    return _issue_token(user)


@app.get("/api/me", response_model=MeResponse)
def me(user: CurrentUser) -> MeResponse:
    check_rate_limit(
        user_id=user["id"],
        bucket="me",
        limit=settings.rate_limit_me_per_minute,
        settings=settings,
    )
    with user_connection(user["id"]) as conn:
        wallet = get_wallet(conn, user["id"])
    if wallet is None:
        raise HTTPException(status_code=404, detail="Wallet not found")
    return MeResponse(
        user=UserOut(**user),
        wallet=WalletOut(
            balance=wallet["balance"], reserved=wallet["reserved"], available=wallet["available"]
        ),
        job_cost=settings.job_cost,
    )


# --------------------------------------------------------------------------- jobs
@app.post("/api/generate", status_code=status.HTTP_202_ACCEPTED, response_model=GenerateResponse)
def generate(
    user: CurrentUser,
    response: Response,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
) -> GenerateResponse:
    key = idempotency_key.strip()
    if not key:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Idempotency-Key is required")
    request_id = request_id_var.get()
    check_rate_limit(
        user_id=user["id"],
        bucket="generate",
        limit=settings.rate_limit_generate_per_minute,
        settings=settings,
    )

    with user_connection(user["id"]) as conn:
        try:
            job, created = create_job_with_reservation(
                conn,
                user_id=user["id"],
                idempotency_key=key,
                request_id=request_id,
                cost=settings.job_cost,
                max_attempts=settings.max_attempts,
            )
        except InsufficientCredits as exc:
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail=f"Insufficient credits: available {exc.available}, required {exc.required}",
            )

    if created:
        JOBS_CREATED_TOTAL.inc()
        try:
            enqueue_job(
                job["id"],
                attempt_number=1,
                request_id=request_id,
                settings=settings,
            )
        except Exception:
            # The job and reservation are committed; the reconciler will enqueue
            # it from Postgres once Redis is reachable again.
            logger.exception("enqueue failed after commit", extra={"job_id": str(job["id"])})
        logger.info(
            "job accepted",
            extra={"job_id": str(job["id"]), "user_id": user["id"], "cost": settings.job_cost},
        )
    response.headers["Idempotent-Replayed"] = "false" if created else "true"
    return GenerateResponse(job_id=str(job["id"]), status=job["status"], created=created)


def _job_out(row: dict[str, Any]) -> JobOut:
    return JobOut(
        id=str(row["id"]),
        status=row["status"],
        attempt=row["attempt"],
        max_attempts=row["max_attempts"],
        cost=row["cost"],
        error=row.get("error"),
        request_id=row.get("request_id"),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        started_at=row.get("started_at"),
        finished_at=row.get("finished_at"),
    )


@app.get("/api/jobs", response_model=JobListResponse)
def list_jobs(user: CurrentUser, limit: Annotated[int, Query(ge=1, le=50)] = 20) -> JobListResponse:
    # Page size is capped at 50 so a script cannot dump the whole table per call.
    check_rate_limit(
        user_id=user["id"],
        bucket="jobs_read",
        limit=settings.rate_limit_read_per_minute,
        settings=settings,
    )
    with user_connection(user["id"]) as conn:
        rows = list_jobs_for_user(conn, user["id"], limit)
    return JobListResponse(items=[_job_out(r) for r in rows])


@app.get("/api/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: UUID, user: CurrentUser) -> JobOut:
    check_rate_limit(
        user_id=user["id"],
        bucket="jobs_read",
        limit=settings.rate_limit_read_per_minute,
        settings=settings,
    )
    with user_connection(user["id"]) as conn:
        row = get_job_for_user(conn, str(job_id), user["id"], is_admin=(user["role"] == "admin"))
    if row is None:
        # Same response for missing and foreign jobs: no existence oracle.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return _job_out(row)


@app.get("/", include_in_schema=False)
def root() -> PlainTextResponse:
    return PlainTextResponse("EDXSO AI Studio API. See /docs for the API reference.")
