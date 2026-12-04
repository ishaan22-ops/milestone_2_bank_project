"""customer-service: customer profile and KYC status.

Owns the ``customers`` table in its own PostgreSQL database (customer-db).
"""
from __future__ import annotations

import logging
import os
import time
from datetime import date, datetime, timezone
from typing import Literal

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field
from sqlalchemy import Date, DateTime, String, create_engine, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

import common
from common import ApiError, Principal, current_user, log_event, require_admin, require_internal

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./customer.db")
engine = create_engine(DATABASE_URL, pool_pre_ping=True)

KycStatus = Literal["PENDING", "VERIFIED", "REJECTED"]


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    date_of_birth: Mapped[date | None] = mapped_column(Date, nullable=True)
    address: Mapped[str | None] = mapped_column(String(300), nullable=True)
    kyc_status: Mapped[str] = mapped_column(String(16), default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


def init_db(retries: int = 30) -> None:
    for attempt in range(retries):
        try:
            Base.metadata.create_all(engine)
            return
        except OperationalError:
            log_event("database not ready, retrying", logging.WARNING, attempt=attempt + 1)
            time.sleep(2)
    raise RuntimeError("customer database unavailable")


init_db()
app = FastAPI(title="customer-service", version="1.0.0")
common.install(app)


class ProfileIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    phone: str | None = Field(default=None, pattern=r"^\+?[0-9 \-]{7,20}$")
    date_of_birth: date | None = None
    address: str | None = Field(default=None, max_length=300)


class KycUpdate(BaseModel):
    kyc_status: KycStatus


def to_dict(c: Customer) -> dict:
    return {
        "id": c.id,
        "user_id": c.user_id,
        "full_name": c.full_name,
        "phone": c.phone,
        "date_of_birth": c.date_of_birth.isoformat() if c.date_of_birth else None,
        "address": c.address,
        "kyc_status": c.kyc_status,
        "created_at": c.created_at.isoformat() if c.created_at else None,
    }


@app.get("/health")
def health():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        ok = True
    except Exception:  # noqa: BLE001
        ok = False
    return {"status": "ok" if ok else "degraded", "service": "customer-service", "checks": {"database": ok}}


@app.post("/customers", status_code=201)
def create_profile(payload: ProfileIn, principal: Principal = Depends(current_user)):
    with Session(engine) as db:
        customer = Customer(user_id=principal.user_id, **payload.model_dump())
        db.add(customer)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise ApiError(409, "PROFILE_EXISTS", "Customer profile already exists for this user") from None
        db.refresh(customer)
        log_event("customer profile created", customer_id=customer.id, user_id=principal.user_id)
        return to_dict(customer)


@app.get("/customers/me")
def get_me(principal: Principal = Depends(current_user)):
    with Session(engine) as db:
        customer = db.scalar(select(Customer).where(Customer.user_id == principal.user_id))
        if not customer:
            raise ApiError(404, "PROFILE_NOT_FOUND", "Customer profile not found; create one with POST /customers")
        return to_dict(customer)


@app.put("/customers/me")
def update_me(payload: ProfileIn, principal: Principal = Depends(current_user)):
    with Session(engine) as db:
        customer = db.scalar(select(Customer).where(Customer.user_id == principal.user_id))
        if not customer:
            raise ApiError(404, "PROFILE_NOT_FOUND", "Customer profile not found")
        for key, value in payload.model_dump().items():
            setattr(customer, key, value)
        customer.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(customer)
        return to_dict(customer)


@app.get("/customers")
def list_customers(principal: Principal = Depends(current_user)):
    require_admin(principal)
    with Session(engine) as db:
        return [to_dict(c) for c in db.scalars(select(Customer).order_by(Customer.id)).all()]


@app.get("/customers/{customer_id}")
def get_customer(customer_id: int, principal: Principal = Depends(current_user)):
    with Session(engine) as db:
        customer = db.get(Customer, customer_id)
        if not customer:
            raise ApiError(404, "PROFILE_NOT_FOUND", "Customer not found")
        if customer.user_id != principal.user_id and not principal.is_admin:
            raise ApiError(403, "FORBIDDEN", "You can only view your own customer profile")
        return to_dict(customer)


@app.patch("/customers/{customer_id}/kyc")
def update_kyc(customer_id: int, payload: KycUpdate, principal: Principal = Depends(current_user)):
    require_admin(principal)
    with Session(engine) as db:
        customer = db.get(Customer, customer_id)
        if not customer:
            raise ApiError(404, "PROFILE_NOT_FOUND", "Customer not found")
        customer.kyc_status = payload.kyc_status
        customer.updated_at = datetime.now(timezone.utc)
        db.commit()
        log_event("kyc status updated", customer_id=customer_id, kyc_status=payload.kyc_status)
        return to_dict(customer)


@app.get("/internal/customers/by-user/{user_id}", dependencies=[Depends(require_internal)])
def internal_by_user(user_id: int):
    """Used by account-service before opening an account."""
    with Session(engine) as db:
        customer = db.scalar(select(Customer).where(Customer.user_id == user_id))
        if not customer:
            raise ApiError(404, "PROFILE_NOT_FOUND", "Customer profile not found")
        return {"id": customer.id, "user_id": customer.user_id, "kyc_status": customer.kyc_status}
