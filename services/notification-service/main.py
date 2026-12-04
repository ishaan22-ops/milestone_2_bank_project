"""notification-service: consumes bank events and records notifications.

Owns the ``notifications`` table in its own PostgreSQL database (notification-db).
Consumes ``transfer.completed`` and ``user.login`` from the ``bank.events`` topic
exchange. Processing is idempotent by (event_id, user_id) so redelivered
messages never create duplicates.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import aio_pika
from fastapi import Depends, FastAPI, Query
from sqlalchemy import DateTime, String, UniqueConstraint, create_engine, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

import common
from common import Principal, current_user, log_event

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./notification.db")
RABBITMQ_URL = os.getenv("RABBITMQ_URL", "")
EXCHANGE = "bank.events"
QUEUE = "notification-service.events"
engine = create_engine(DATABASE_URL, pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("event_id", "user_id", name="uq_event_user"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[str] = mapped_column(String(36))
    user_id: Mapped[int] = mapped_column(index=True)
    event_type: Mapped[str] = mapped_column(String(40))
    channel: Mapped[str] = mapped_column(String(10), default="IN_APP")
    message: Mapped[str] = mapped_column(String(500))
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def init_db(retries: int = 30) -> None:
    for attempt in range(retries):
        try:
            Base.metadata.create_all(engine)
            return
        except OperationalError:
            log_event("database not ready, retrying", logging.WARNING, attempt=attempt + 1)
            time.sleep(2)
    raise RuntimeError("notification database unavailable")


def mask_account(account_id) -> str:
    return f"account #{account_id}"


def notifications_for(event: dict) -> list[tuple[int, str, str]]:
    """Map an event to (user_id, event_type, message) rows."""
    kind = event.get("type")
    if kind == "transfer.completed":
        amount = event["amount"]
        return [
            (event["from_user_id"], "TRANSFER_SENT",
             f"Your transfer of INR {amount} from {mask_account(event['from_account_id'])} to {mask_account(event['to_account_id'])} was completed (ref {event['request_id']})."),
            (event["to_user_id"], "TRANSFER_RECEIVED",
             f"You received INR {amount} into {mask_account(event['to_account_id'])} (ref {event['request_id']})."),
        ]
    if kind == "user.login":
        return [(event["user_id"], "LOGIN", f"New sign-in to your account at {event['occurred_at']}.")]
    return []


def store(event: dict, correlation_id: str | None) -> int:
    created = 0
    for user_id, event_type, message in notifications_for(event):
        with Session(engine) as db:
            db.add(Notification(event_id=event["event_id"], user_id=user_id, event_type=event_type, message=message,
                                correlation_id=correlation_id))
            try:
                db.commit()
                created += 1
            except IntegrityError:
                db.rollback()  # duplicate delivery: already recorded
    return created


class Consumer:
    def __init__(self) -> None:
        self.connected = False
        self.processed = 0
        self._task: asyncio.Task | None = None

    async def run(self) -> None:
        while True:
            try:
                connection = await aio_pika.connect_robust(RABBITMQ_URL, timeout=5)
                async with connection:
                    channel = await connection.channel()
                    await channel.set_qos(prefetch_count=20)
                    exchange = await channel.declare_exchange(EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True)
                    queue = await channel.declare_queue(QUEUE, durable=True)
                    for key in ("transfer.completed", "user.login"):
                        await queue.bind(exchange, routing_key=key)
                    self.connected = True
                    log_event("consumer connected", queue=QUEUE)
                    async with queue.iterator() as messages:
                        async for message in messages:
                            await self.handle(message)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect forever
                self.connected = False
                log_event("consumer error, reconnecting", logging.WARNING, error=str(exc))
                await asyncio.sleep(3)

    async def handle(self, message: aio_pika.abc.AbstractIncomingMessage) -> None:
        token = common.correlation_id_var.set(message.correlation_id or "-")
        try:
            try:
                event = json.loads(message.body)
                created = await asyncio.to_thread(store, event, message.correlation_id)
                await message.ack()
                self.processed += 1
                log_event("event consumed", routing_key=message.routing_key, event_id=event.get("event_id"), notifications_created=created)
            except (ValueError, KeyError) as exc:
                log_event("malformed event rejected", logging.ERROR, error=str(exc))
                await message.reject(requeue=False)
            except Exception as exc:  # noqa: BLE001 - transient (e.g. DB): retry later
                log_event("event processing failed, requeue", logging.ERROR, error=str(exc))
                await message.nack(requeue=True)
                await asyncio.sleep(1)
        finally:
            common.correlation_id_var.reset(token)

    def start(self) -> None:
        if RABBITMQ_URL:
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()


consumer = Consumer()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    consumer.start()
    yield
    await consumer.stop()


app = FastAPI(title="notification-service", version="1.0.0", lifespan=lifespan)
common.install(app)


def to_dict(n: Notification) -> dict:
    return {"id": n.id, "user_id": n.user_id, "event_type": n.event_type, "channel": n.channel, "message": n.message,
            "event_id": n.event_id, "correlation_id": n.correlation_id, "created_at": n.created_at.isoformat()}


@app.get("/health")
def health():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        ok = True
    except Exception:  # noqa: BLE001
        ok = False
    return {"status": "ok" if ok else "degraded", "service": "notification-service",
            "checks": {"database": ok, "broker_consumer": consumer.connected}, "events_processed": consumer.processed}


@app.get("/notifications")
def list_notifications(
    principal: Principal = Depends(current_user),
    all_users: bool = Query(default=False, alias="all", description="ADMIN only: include every user's notifications"),
    limit: int = Query(default=50, ge=1, le=500),
):
    with Session(engine) as db:
        query = select(Notification)
        if not (all_users and principal.is_admin):
            query = query.where(Notification.user_id == principal.user_id)
        rows = db.scalars(query.order_by(Notification.id.desc()).limit(limit)).all()
        return [to_dict(n) for n in rows]
