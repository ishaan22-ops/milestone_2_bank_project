"""auth-service: registration, login, JWT issue/validation and roles (CUSTOMER, ADMIN).

Owns the ``users`` table in its own PostgreSQL database (auth-db).
Publishes ``user.login`` events to RabbitMQ for notification-service.
"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import aio_pika
import bcrypt
from fastapi import BackgroundTasks, Depends, FastAPI, Request
from jose import jwt
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, String, create_engine, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

import common
from common import ApiError, Principal, current_user, log_event

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./auth.db")
RABBITMQ_URL = os.getenv("RABBITMQ_URL", "")
TOKEN_TTL_MINUTES = int(os.getenv("JWT_TTL_MINUTES", "60"))
BOOTSTRAP_ADMIN_EMAIL = os.getenv("BOOTSTRAP_ADMIN_EMAIL", "")
BOOTSTRAP_ADMIN_PASSWORD = os.getenv("BOOTSTRAP_ADMIN_PASSWORD", "")
EXCHANGE = "bank.events"
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$"

engine = create_engine(DATABASE_URL, pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(16), default="CUSTOMER")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def init_db(retries: int = 30) -> None:
    for attempt in range(retries):
        try:
            Base.metadata.create_all(engine)
            return
        except OperationalError:
            log_event("database not ready, retrying", logging.WARNING, attempt=attempt + 1)
            time.sleep(2)
    raise RuntimeError("auth database unavailable")


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


def bootstrap_admin() -> None:
    """ADMIN accounts cannot be self-registered; one is created from environment config."""
    if not (BOOTSTRAP_ADMIN_EMAIL and BOOTSTRAP_ADMIN_PASSWORD):
        return
    with Session(engine) as db:
        if db.scalar(select(User).where(User.email == BOOTSTRAP_ADMIN_EMAIL.lower())):
            return
        db.add(User(email=BOOTSTRAP_ADMIN_EMAIL.lower(), password_hash=hash_password(BOOTSTRAP_ADMIN_PASSWORD), role="ADMIN"))
        try:
            db.commit()
            log_event("bootstrap admin created", admin_user=BOOTSTRAP_ADMIN_EMAIL.split("@")[0])
        except IntegrityError:
            db.rollback()


class EventPublisher:
    def __init__(self) -> None:
        self.connection: aio_pika.abc.AbstractRobustConnection | None = None
        self.exchange: aio_pika.abc.AbstractExchange | None = None

    async def connect(self) -> None:
        if not RABBITMQ_URL:
            return
        try:
            self.connection = await aio_pika.connect_robust(RABBITMQ_URL, timeout=5)
            channel = await self.connection.channel()
            self.exchange = await channel.declare_exchange(EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True)
        except Exception as exc:  # noqa: BLE001 - login must keep working if the broker is down
            log_event("broker connect failed", logging.WARNING, error=str(exc))

    async def publish(self, routing_key: str, event: dict, correlation_id: str) -> None:
        if not self.exchange:
            await self.connect()
        if not self.exchange:
            log_event("event dropped: broker unavailable", logging.WARNING, routing_key=routing_key)
            return
        token = common.correlation_id_var.set(correlation_id)
        try:
            await self.exchange.publish(
                aio_pika.Message(
                    json.dumps(event).encode(),
                    content_type="application/json",
                    delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                    correlation_id=correlation_id,
                    message_id=event["event_id"],
                ),
                routing_key=routing_key,
            )
            log_event("event published", routing_key=routing_key, event_id=event["event_id"])
        except Exception as exc:  # noqa: BLE001
            log_event("event publish failed", logging.WARNING, routing_key=routing_key, error=str(exc))
        finally:
            common.correlation_id_var.reset(token)

    async def close(self) -> None:
        if self.connection:
            await self.connection.close()


publisher = EventPublisher()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    bootstrap_admin()
    await publisher.connect()
    yield
    await publisher.close()


app = FastAPI(title="auth-service", version="1.0.0", lifespan=lifespan)
common.install(app)


class RegisterRequest(BaseModel):
    email: str = Field(pattern=EMAIL_PATTERN, max_length=255)
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(max_length=255)
    password: str = Field(min_length=1, max_length=128)


def issue_token(user: User) -> tuple[str, datetime]:
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=TOKEN_TTL_MINUTES)
    claims = {"sub": str(user.id), "email": user.email, "role": user.role, "iat": now, "exp": expires, "jti": str(uuid.uuid4())}
    return jwt.encode(claims, common.JWT_SECRET, algorithm=common.JWT_ALGORITHM), expires


@app.get("/health")
def health():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        db_ok = True
    except Exception:  # noqa: BLE001
        db_ok = False
    status = "ok" if db_ok else "degraded"
    return {"status": status, "service": "auth-service", "checks": {"database": db_ok, "broker": publisher.exchange is not None}}


@app.post("/auth/register", status_code=201)
def register(payload: RegisterRequest):
    with Session(engine) as db:
        user = User(email=payload.email.lower(), password_hash=hash_password(payload.password), role="CUSTOMER")
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise ApiError(409, "EMAIL_TAKEN", "Email already registered") from None
        db.refresh(user)
        log_event("user registered", user_id=user.id)
        return {"id": user.id, "email": user.email, "role": user.role}


@app.post("/auth/login")
async def login(payload: LoginRequest, request: Request, background: BackgroundTasks):
    with Session(engine) as db:
        user = db.scalar(select(User).where(User.email == payload.email.lower()))
        if not user or not verify_password(payload.password, user.password_hash):
            log_event("login failed", logging.WARNING)
            raise ApiError(401, "INVALID_CREDENTIALS", "Invalid email or password")
        token, expires = issue_token(user)
        user_id, role = user.id, user.role
    event = {
        "event_id": str(uuid.uuid4()),
        "type": "user.login",
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "user_id": user_id,
        "role": role,
    }
    # fire-and-forget: the login response never waits for the broker
    background.add_task(publisher.publish, "user.login", event, common.correlation_id_var.get())
    log_event("login succeeded", user_id=user_id)
    return {"access_token": token, "token_type": "bearer", "expires_at": expires.isoformat(), "user_id": user_id, "role": role}


@app.get("/auth/validate")
def validate(principal: Principal = Depends(current_user)):
    """Called by api-gateway for every protected request."""
    return {"valid": True, "user_id": principal.user_id, "role": principal.role, "email": principal.email}


@app.get("/auth/me")
def me(principal: Principal = Depends(current_user)):
    return {"user_id": principal.user_id, "role": principal.role, "email": principal.email}
