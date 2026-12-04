"""transaction-service: deposit, withdraw, transfer and statements.

Owns the ``money_requests``, ``ledger_entries`` and ``outbox`` tables in its own
PostgreSQL database (transaction-db).

Flow for every money movement (see docs/architecture.md):
1. record the request as PENDING under its ``requestId`` (unique) - a replay returns the stored result
2. ask account-service (sole owner of balances) to apply the posting atomically; it is idempotent too
3. on success write ledger entries with running balances, mark COMPLETED and insert an outbox
   event - all in one local transaction
4. a background relay publishes outbox events to RabbitMQ, so the API never waits on notifications
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal

import aio_pika
from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import Boolean, DateTime, Numeric, String, Text, create_engine, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

import common
from common import ApiError, Principal, call_service, current_user, log_event, raise_for_upstream

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./transaction.db")
ACCOUNT_SERVICE_URL = os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000")
RABBITMQ_URL = os.getenv("RABBITMQ_URL", "")
EXCHANGE = "bank.events"
MAX_AMOUNT = Decimal(os.getenv("MAX_TRANSACTION_AMOUNT", "1000000"))

engine = create_engine(DATABASE_URL, pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class MoneyRequest(Base):
    __tablename__ = "money_requests"
    request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(12))
    user_id: Mapped[int] = mapped_column(index=True)
    from_account_id: Mapped[int | None] = mapped_column(nullable=True)
    to_account_id: Mapped[int | None] = mapped_column(nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    description: Mapped[str | None] = mapped_column(String(140), nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="PENDING")
    failure_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(String(64), index=True)
    account_id: Mapped[int] = mapped_column(index=True)
    owner_user_id: Mapped[int] = mapped_column(index=True)
    entry_type: Mapped[str] = mapped_column(String(14))  # DEPOSIT | WITHDRAWAL | TRANSFER_OUT | TRANSFER_IN
    direction: Mapped[str] = mapped_column(String(6))  # CREDIT | DEBIT
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    balance_after: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    counterparty_account_id: Mapped[int | None] = mapped_column(nullable=True)
    description: Mapped[str | None] = mapped_column(String(140), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, default=lambda: datetime.now(timezone.utc))


class OutboxEvent(Base):
    __tablename__ = "outbox"
    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    routing_key: Mapped[str] = mapped_column(String(64))
    payload: Mapped[str] = mapped_column(Text)
    correlation_id: Mapped[str] = mapped_column(String(64))
    published: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def init_db(retries: int = 30) -> None:
    for attempt in range(retries):
        try:
            Base.metadata.create_all(engine)
            return
        except OperationalError:
            log_event("database not ready, retrying", logging.WARNING, attempt=attempt + 1)
            time.sleep(2)
    raise RuntimeError("transaction database unavailable")


# ------------------------------------------------------------------ outbox relay
class OutboxRelay:
    def __init__(self) -> None:
        self.connected = False
        self._task: asyncio.Task | None = None

    async def run(self) -> None:
        while True:
            try:
                connection = await aio_pika.connect_robust(RABBITMQ_URL, timeout=5)
                async with connection:
                    channel = await connection.channel(publisher_confirms=True)
                    exchange = await channel.declare_exchange(EXCHANGE, aio_pika.ExchangeType.TOPIC, durable=True)
                    self.connected = True
                    log_event("outbox relay connected to broker")
                    while True:
                        await self._drain(exchange)
                        await asyncio.sleep(0.5)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - keep relaying after broker restarts
                self.connected = False
                log_event("outbox relay error, retrying", logging.WARNING, error=str(exc))
                await asyncio.sleep(3)

    async def _drain(self, exchange) -> None:
        with Session(engine) as db:
            pending = db.scalars(select(OutboxEvent).where(OutboxEvent.published.is_(False)).order_by(OutboxEvent.created_at).limit(50)).all()
            for event in pending:
                token = common.correlation_id_var.set(event.correlation_id)
                try:
                    await exchange.publish(
                        aio_pika.Message(event.payload.encode(), content_type="application/json", message_id=event.event_id,
                                         correlation_id=event.correlation_id, delivery_mode=aio_pika.DeliveryMode.PERSISTENT),
                        routing_key=event.routing_key,
                    )
                    event.published = True
                    db.commit()
                    log_event("event published", routing_key=event.routing_key, event_id=event.event_id)
                finally:
                    common.correlation_id_var.reset(token)

    def start(self) -> None:
        if RABBITMQ_URL:
            self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()


relay = OutboxRelay()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    relay.start()
    yield
    await relay.stop()


app = FastAPI(title="transaction-service", version="1.0.0", lifespan=lifespan)
common.install(app)


# ------------------------------------------------------------------ models
AmountField = Field(gt=0, le=MAX_AMOUNT, max_digits=18, decimal_places=2)


class DepositWithdraw(BaseModel):
    account_id: int
    amount: Decimal = AmountField
    requestId: str | None = Field(default=None, min_length=8, max_length=64)
    description: str | None = Field(default=None, max_length=140)


class TransferIn(BaseModel):
    from_account_id: int
    to_account_id: int
    amount: Decimal = AmountField
    requestId: str = Field(min_length=8, max_length=64, description="Client-generated idempotency key")
    description: str | None = Field(default=None, max_length=140)

    @model_validator(mode="after")
    def different_accounts(self):
        if self.from_account_id == self.to_account_id:
            raise ValueError("from_account_id and to_account_id must differ")
        return self


def money(v) -> str:
    return f"{Decimal(v):.2f}"


def entry_dict(e: LedgerEntry) -> dict:
    return {
        "id": e.id,
        "request_id": e.request_id,
        "date": e.created_at.isoformat(),
        "type": e.entry_type,
        "direction": e.direction,
        "amount": money(e.amount),
        "running_balance": money(e.balance_after),
        "counterparty_account_id": e.counterparty_account_id,
        "description": e.description,
    }


# ------------------------------------------------------------------ core flow
def _start_request(user_id: int, kind: str, request_id: str, amount: Decimal, src: int | None, dst: int | None, desc: str | None):
    """Insert the PENDING request; return (record, replay_result_or_None)."""
    with Session(engine) as db:
        existing = db.get(MoneyRequest, request_id)
        if existing is None:
            db.add(MoneyRequest(request_id=request_id, kind=kind, user_id=user_id, from_account_id=src, to_account_id=dst,
                                amount=amount, description=desc))
            try:
                db.commit()
                return None
            except IntegrityError:
                db.rollback()
                existing = db.get(MoneyRequest, request_id)
        same = (existing.user_id == user_id and existing.kind == kind and Decimal(existing.amount) == amount
                and existing.from_account_id == src and existing.to_account_id == dst)
        if not same:
            raise ApiError(409, "REQUEST_ID_REUSED", "requestId was already used for a different request")
        if existing.status == "COMPLETED":
            result = json.loads(existing.result)
            result["replayed"] = True
            log_event("idempotent replay", request_id=request_id)
            return result
        if existing.status == "FAILED":
            raise ApiError(422, "REQUEST_FAILED", f"This requestId previously failed: {existing.failure_reason}")
        return None  # PENDING: resume (account-service is idempotent, so no double debit)


def _fail(request_id: str, reason: str) -> None:
    with Session(engine) as db:
        req = db.get(MoneyRequest, request_id)
        if req and req.status == "PENDING":
            req.status, req.failure_reason = "FAILED", reason[:300]
            db.commit()


def _complete(request_id: str, posting: dict, kind: str, desc: str | None) -> dict:
    with Session(engine) as db:
        req = db.get(MoneyRequest, request_id)
        if req.status == "COMPLETED":
            return json.loads(req.result)
        amount = Decimal(posting["amount"])
        src, dst = posting.get("from"), posting.get("to")
        entries: list[LedgerEntry] = []
        if kind == "DEPOSIT":
            entries.append(LedgerEntry(request_id=request_id, account_id=dst["account_id"], owner_user_id=dst["owner_user_id"],
                                       entry_type="DEPOSIT", direction="CREDIT", amount=amount, balance_after=Decimal(dst["balance_after"]), description=desc))
        elif kind == "WITHDRAWAL":
            entries.append(LedgerEntry(request_id=request_id, account_id=src["account_id"], owner_user_id=src["owner_user_id"],
                                       entry_type="WITHDRAWAL", direction="DEBIT", amount=amount, balance_after=Decimal(src["balance_after"]), description=desc))
        else:
            entries.append(LedgerEntry(request_id=request_id, account_id=src["account_id"], owner_user_id=src["owner_user_id"],
                                       entry_type="TRANSFER_OUT", direction="DEBIT", amount=amount, balance_after=Decimal(src["balance_after"]),
                                       counterparty_account_id=dst["account_id"], description=desc))
            entries.append(LedgerEntry(request_id=request_id, account_id=dst["account_id"], owner_user_id=dst["owner_user_id"],
                                       entry_type="TRANSFER_IN", direction="CREDIT", amount=amount, balance_after=Decimal(dst["balance_after"]),
                                       counterparty_account_id=src["account_id"], description=desc))
        db.add_all(entries)
        result = {"requestId": request_id, "status": "COMPLETED", "type": kind, "amount": money(amount), "replayed": False}
        if src:
            result["from_account"] = {"account_id": src["account_id"], "balance": src["balance_after"]}
        if dst and kind != "WITHDRAWAL":
            result["to_account"] = {"account_id": dst["account_id"], "balance": dst["balance_after"]}
        if kind == "TRANSFER":
            result["to_account"] = {"account_id": dst["account_id"]}  # never reveal another customer's balance
            event = {
                "event_id": str(uuid.uuid4()),
                "type": "transfer.completed",
                "occurred_at": datetime.now(timezone.utc).isoformat(),
                "request_id": request_id,
                "amount": money(amount),
                "from_account_id": src["account_id"],
                "from_user_id": src["owner_user_id"],
                "to_account_id": dst["account_id"],
                "to_user_id": dst["owner_user_id"],
            }
            db.add(OutboxEvent(event_id=event["event_id"], routing_key="transfer.completed", payload=json.dumps(event),
                               correlation_id=common.correlation_id_var.get()))
        req.status, req.result = "COMPLETED", json.dumps(result)
        db.commit()  # ledger + status + outbox in one local transaction
        return result


async def execute(principal: Principal, kind: str, request_id: str, amount: Decimal, src: int | None, dst: int | None, desc: str | None) -> dict:
    replay = _start_request(principal.user_id, kind, request_id, amount, src, dst, desc)
    if replay:
        return replay
    body = {"request_id": request_id, "kind": kind, "actor_user_id": principal.user_id, "amount": str(amount),
            "from_account_id": src, "to_account_id": dst}
    try:
        response = await call_service("POST", f"{ACCOUNT_SERVICE_URL}/internal/postings", json_body=body, internal=True)
    except ApiError:
        # timeout/unavailable: outcome unknown, keep PENDING; retrying with the same requestId is safe
        raise ApiError(503, "PENDING_RETRY", "Account service unavailable; retry with the same requestId") from None
    if 400 <= response.status_code < 500:
        try:
            message = response.json()["error"]["message"]
        except Exception:  # noqa: BLE001
            message = response.text
        _fail(request_id, message)
    raise_for_upstream(response)
    result = _complete(request_id, response.json(), kind, desc)
    log_event("money movement completed", request_id=request_id, kind=kind, amount=money(amount))
    return result


@app.get("/health")
def health():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        ok = True
    except Exception:  # noqa: BLE001
        ok = False
    return {"status": "ok" if ok else "degraded", "service": "transaction-service", "checks": {"database": ok, "broker": relay.connected}}


@app.post("/transactions/deposit")
async def deposit(payload: DepositWithdraw, principal: Principal = Depends(current_user)):
    return await execute(principal, "DEPOSIT", payload.requestId or str(uuid.uuid4()), payload.amount, None, payload.account_id, payload.description)


@app.post("/transactions/withdraw")
async def withdraw(payload: DepositWithdraw, principal: Principal = Depends(current_user)):
    return await execute(principal, "WITHDRAWAL", payload.requestId or str(uuid.uuid4()), payload.amount, payload.account_id, None, payload.description)


@app.post("/transactions/transfer")
async def transfer(payload: TransferIn, principal: Principal = Depends(current_user)):
    return await execute(principal, "TRANSFER", payload.requestId, payload.amount, payload.from_account_id, payload.to_account_id, payload.description)


@app.get("/transactions/{request_id}")
def get_request(request_id: str, principal: Principal = Depends(current_user)):
    with Session(engine) as db:
        req = db.get(MoneyRequest, request_id)
        if not req:
            raise ApiError(404, "NOT_FOUND", "Transaction request not found")
        if req.user_id != principal.user_id and not principal.is_admin:
            raise ApiError(403, "FORBIDDEN", "You can only view your own transactions")
        return {"requestId": req.request_id, "type": req.kind, "status": req.status, "amount": money(req.amount),
                "failure_reason": req.failure_reason, "created_at": req.created_at.isoformat()}


async def assert_owner(account_id: int, principal: Principal) -> dict:
    response = await call_service("GET", f"{ACCOUNT_SERVICE_URL}/internal/accounts/{account_id}", internal=True)
    raise_for_upstream(response)
    account = response.json()
    if account["owner_user_id"] != principal.user_id and not principal.is_admin:
        log_event("cross-customer statement access denied", logging.WARNING, account_id=account_id, user_id=principal.user_id)
        raise ApiError(403, "FORBIDDEN", "You can only access your own accounts")
    return account


@app.get("/accounts/{account_id}/statement")
async def statement(
    account_id: int,
    principal: Principal = Depends(current_user),
    from_date: date | None = Query(default=None, alias="from", description="YYYY-MM-DD, inclusive"),
    to_date: date | None = Query(default=None, alias="to", description="YYYY-MM-DD, inclusive"),
    limit: int = Query(default=100, ge=1, le=500),
):
    if from_date and to_date and from_date > to_date:
        raise ApiError(422, "VALIDATION_ERROR", "'from' must be on or before 'to'")
    account = await assert_owner(account_id, principal)
    with Session(engine) as db:
        query = select(LedgerEntry).where(LedgerEntry.account_id == account_id)
        if from_date:
            query = query.where(LedgerEntry.created_at >= datetime.combine(from_date, dtime.min, tzinfo=timezone.utc))
        if to_date:
            query = query.where(LedgerEntry.created_at < datetime.combine(to_date + timedelta(days=1), dtime.min, tzinfo=timezone.utc))
        rows = db.scalars(query.order_by(LedgerEntry.created_at.desc(), LedgerEntry.id.desc()).limit(limit)).all()
    return {
        "account_id": account_id,
        "account_number": account["account_number"],
        "currency": account["currency"],
        "current_balance": account["balance"],
        "from": from_date.isoformat() if from_date else None,
        "to": to_date.isoformat() if to_date else None,
        "order": "newest_first",
        "count": len(rows),
        "transactions": [entry_dict(e) for e in rows],
    }
