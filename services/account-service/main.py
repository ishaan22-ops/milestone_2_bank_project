"""account-service: open accounts, view balances, list accounts.

Owns the ``accounts`` and ``postings`` tables in its own PostgreSQL database
(account-db). It is the single owner of balances: every balance change is a
*posting* applied in one local ACID transaction with row locks, so a transfer
debits and credits both accounts atomically. Postings are idempotent by
``request_id`` so a retried transfer can never double-debit.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, ForeignKey, Numeric, String, Text, create_engine, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

import common
from common import ApiError, Principal, call_service, current_user, log_event, raise_for_upstream, require_internal

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./account.db")
CUSTOMER_SERVICE_URL = os.getenv("CUSTOMER_SERVICE_URL", "http://customer-service:8000")
engine = create_engine(DATABASE_URL, pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(index=True)
    account_number: Mapped[str] = mapped_column(String(12), unique=True, index=True)
    account_type: Mapped[str] = mapped_column(String(10))
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    balance: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0.00"))
    status: Mapped[str] = mapped_column(String(10), default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class Posting(Base):
    """Idempotency record: one row per money-movement request_id."""

    __tablename__ = "postings"
    request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(12))
    from_account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"), nullable=True)
    to_account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"), nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    result: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def init_db(retries: int = 30) -> None:
    for attempt in range(retries):
        try:
            Base.metadata.create_all(engine)
            return
        except OperationalError:
            log_event("database not ready, retrying", logging.WARNING, attempt=attempt + 1)
            time.sleep(2)
    raise RuntimeError("account database unavailable")


init_db()
app = FastAPI(title="account-service", version="1.0.0")
common.install(app)


class OpenAccount(BaseModel):
    account_type: Literal["SAVINGS", "CURRENT"] = "SAVINGS"


class PostingRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    kind: Literal["DEPOSIT", "WITHDRAWAL", "TRANSFER"]
    actor_user_id: int
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=2)
    from_account_id: int | None = None
    to_account_id: int | None = None


def money(value: Decimal) -> str:
    return f"{Decimal(value):.2f}"


def to_dict(a: Account) -> dict:
    return {
        "id": a.id,
        "account_number": a.account_number,
        "account_type": a.account_type,
        "currency": a.currency,
        "balance": money(a.balance),
        "status": a.status,
        "owner_user_id": a.owner_user_id,
        "created_at": a.created_at.isoformat() if a.created_at else None,
    }


def new_account_number(db: Session) -> str:
    """10-digit number starting with 50 (does not collide with phone/Aadhaar masks)."""
    for _ in range(20):
        number = "50" + "".join(secrets.choice("0123456789") for _ in range(8))
        if not db.scalar(select(Account.id).where(Account.account_number == number)):
            return number
    raise ApiError(500, "ACCOUNT_NUMBER_EXHAUSTED", "Could not generate a unique account number")


@app.get("/health")
def health():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        ok = True
    except Exception:  # noqa: BLE001
        ok = False
    return {"status": "ok" if ok else "degraded", "service": "account-service", "checks": {"database": ok}}


@app.post("/accounts", status_code=201)
async def open_account(payload: OpenAccount, principal: Principal = Depends(current_user)):
    # synchronous REST call (with timeout) to customer-service: a profile is required first
    response = await call_service("GET", f"{CUSTOMER_SERVICE_URL}/internal/customers/by-user/{principal.user_id}", internal=True)
    if response.status_code == 404:
        raise ApiError(409, "PROFILE_REQUIRED", "Create a customer profile (POST /customers) before opening an account")
    raise_for_upstream(response)
    if response.json().get("kyc_status") == "REJECTED":
        raise ApiError(403, "KYC_REJECTED", "KYC was rejected; accounts cannot be opened")
    with Session(engine) as db:
        account = Account(
            owner_user_id=principal.user_id,
            account_number=new_account_number(db),
            account_type=payload.account_type,
            balance=Decimal("0.00"),
        )
        db.add(account)
        db.commit()
        db.refresh(account)
        log_event("account opened", account_id=account.id, user_id=principal.user_id, account_type=account.account_type)
        return to_dict(account)


@app.get("/accounts")
def list_accounts(principal: Principal = Depends(current_user)):
    with Session(engine) as db:
        rows = db.scalars(select(Account).where(Account.owner_user_id == principal.user_id).order_by(Account.id)).all()
        return [to_dict(a) for a in rows]


@app.get("/accounts/{account_id}")
def get_account(account_id: int, principal: Principal = Depends(current_user)):
    with Session(engine) as db:
        account = db.get(Account, account_id)
        if not account:
            raise ApiError(404, "ACCOUNT_NOT_FOUND", "Account not found")
        if account.owner_user_id != principal.user_id and not principal.is_admin:
            log_event("cross-customer access denied", logging.WARNING, account_id=account_id, user_id=principal.user_id)
            raise ApiError(403, "FORBIDDEN", "You can only access your own accounts")
        return to_dict(account)


# ------------------------------------------------------------------ internal API (service-to-service only)
@app.get("/internal/accounts/{account_id}", dependencies=[Depends(require_internal)])
def internal_get(account_id: int):
    with Session(engine) as db:
        account = db.get(Account, account_id)
        if not account:
            raise ApiError(404, "ACCOUNT_NOT_FOUND", "Account not found")
        return to_dict(account)


@app.get("/internal/accounts", dependencies=[Depends(require_internal)])
def internal_list(owner_user_id: int):
    with Session(engine) as db:
        rows = db.scalars(select(Account).where(Account.owner_user_id == owner_user_id).order_by(Account.id)).all()
        return [to_dict(a) for a in rows]


@app.post("/internal/postings", dependencies=[Depends(require_internal)])
def apply_posting(p: PostingRequest):
    """Apply a deposit, withdrawal or transfer atomically and idempotently."""
    with Session(engine) as db:
        prior = db.get(Posting, p.request_id)
        if prior:
            if prior.kind != p.kind or Decimal(prior.amount) != p.amount:
                raise ApiError(409, "REQUEST_ID_REUSED", "requestId was already used for a different operation")
            result = json.loads(prior.result)
            result["replayed"] = True
            return result

        # lock rows in id order to avoid deadlocks between opposite transfers
        ids = sorted({i for i in (p.from_account_id, p.to_account_id) if i is not None})
        if not ids:
            raise ApiError(422, "VALIDATION_ERROR", "An account id is required")
        locked = {a.id: a for a in db.scalars(select(Account).where(Account.id.in_(ids)).order_by(Account.id).with_for_update()).all()}

        def need(account_id: int | None, role: str) -> Account:
            if account_id is None:
                raise ApiError(422, "VALIDATION_ERROR", f"{role} account id is required")
            account = locked.get(account_id)
            if not account:
                raise ApiError(404, "ACCOUNT_NOT_FOUND", f"{role.capitalize()} account {account_id} not found")
            if account.status != "ACTIVE":
                raise ApiError(409, "ACCOUNT_INACTIVE", f"{role.capitalize()} account is not active")
            return account

        result: dict = {"request_id": p.request_id, "kind": p.kind, "amount": money(p.amount), "replayed": False}
        if p.kind == "DEPOSIT":
            target = need(p.to_account_id, "destination")
            if target.owner_user_id != p.actor_user_id:
                raise ApiError(403, "FORBIDDEN", "You can only deposit into your own accounts")
            target.balance = Decimal(target.balance) + p.amount
            result["to"] = {"account_id": target.id, "owner_user_id": target.owner_user_id, "balance_after": money(target.balance)}
        else:
            source = need(p.from_account_id, "source")
            if source.owner_user_id != p.actor_user_id:
                raise ApiError(403, "FORBIDDEN", "You can only move money out of your own accounts")
            if Decimal(source.balance) < p.amount:
                raise ApiError(
                    422,
                    "INSUFFICIENT_FUNDS",
                    f"Insufficient funds: available balance is {money(source.balance)}, requested {money(p.amount)}",
                )
            if p.kind == "TRANSFER":
                target = need(p.to_account_id, "destination")
                if target.id == source.id:
                    raise ApiError(422, "SAME_ACCOUNT", "Source and destination accounts must differ")
                source.balance = Decimal(source.balance) - p.amount
                target.balance = Decimal(target.balance) + p.amount
                result["to"] = {"account_id": target.id, "owner_user_id": target.owner_user_id, "balance_after": money(target.balance)}
            else:
                source.balance = Decimal(source.balance) - p.amount
            result["from"] = {"account_id": source.id, "owner_user_id": source.owner_user_id, "balance_after": money(source.balance)}

        db.add(Posting(request_id=p.request_id, kind=p.kind, from_account_id=p.from_account_id, to_account_id=p.to_account_id,
                       amount=p.amount, result=json.dumps(result)))
        try:
            db.commit()  # balances and the idempotency record commit together, or not at all
        except IntegrityError:
            db.rollback()  # a concurrent request with the same id won the race: return its result
            prior = db.get(Posting, p.request_id)
            if not prior:
                raise
            replay = json.loads(prior.result)
            replay["replayed"] = True
            return replay
        log_event("posting applied", request_id=p.request_id, kind=p.kind, amount=money(p.amount))
        return result
