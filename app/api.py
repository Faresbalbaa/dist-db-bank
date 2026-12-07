"""
REST API for the banking transfer system.

Run (from the repo root):   uvicorn app.api:app --port 8000 --workers 2
Docs (Swagger UI):          http://localhost:8000/docs
"""
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import bank, db


@asynccontextmanager
async def lifespan(_app):
    db.open_pool()
    yield
    db.close_pool()


app = FastAPI(title="Distributed Bank (CockroachDB)", version="1.0", lifespan=lifespan)


# ---- error mapping --------------------------------------------------------
@app.exception_handler(bank.BadRequest)
async def _bad(_r: Request, e):
    return JSONResponse(status_code=400, content={"error": str(e)})


@app.exception_handler(bank.NotFound)
async def _nf(_r: Request, e):
    return JSONResponse(status_code=404, content={"error": str(e)})


@app.exception_handler(bank.IdempotencyConflict)
async def _conflict(_r: Request, e):
    return JSONResponse(status_code=409, content={"error": str(e)})


@app.exception_handler(db.TransactionRetryExhausted)
async def _unavail(_r: Request, e):
    # The client may safely retry with the SAME idempotency key.
    return JSONResponse(status_code=503, content={"error": str(e), "retry_safe": True})


# ---- request models -------------------------------------------------------
class CustomerIn(BaseModel):
    full_name: str
    email: str


class AccountIn(BaseModel):
    customer_id: str
    currency: str = "EGP"
    opening_balance: str = "0"
    account_id: Optional[str] = Field(None, description="optional client-chosen id (idempotent create)")


class TransferIn(BaseModel):
    from_account_id: str
    to_account_id: str
    amount: str
    transfer_id: Optional[str] = Field(None, description="idempotency key; or send the Idempotency-Key header")


# ---- endpoints -------------------------------------------------------------
@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/customers", status_code=201)
def create_customer(body: CustomerIn):
    return bank.create_customer(body.full_name, body.email)


@app.post("/accounts", status_code=201)
def open_account(body: AccountIn):
    return bank.open_account(body.customer_id, body.currency, body.opening_balance, body.account_id)


@app.get("/accounts/{account_id}")
def get_account(account_id: str):
    return bank.get_account(account_id)


@app.get("/accounts/{account_id}/statement")
def statement(account_id: str, limit: int = 20):
    return bank.statement(account_id, limit)


@app.post("/transfers")
def create_transfer(body: TransferIn, idempotency_key: Optional[str] = Header(None)):
    key = body.transfer_id or idempotency_key
    if not key:
        raise HTTPException(400, "transfer_id (or Idempotency-Key header) is required: "
                                 "generate a UUID on the client and reuse it when retrying")
    return bank.transfer(key, body.from_account_id, body.to_account_id, body.amount)


@app.get("/transfers/{transfer_id}")
def get_transfer(transfer_id: str):
    return bank.get_transfer(transfer_id)


@app.get("/audit")
def audit():
    return bank.audit()


@app.get("/cluster")
def cluster():
    return bank.cluster_info()


@app.get("/metrics")
def metrics():
    s = db.pool.get_stats()
    return {"transactions": dict(db.metrics),
            "pool": {k: s.get(k) for k in ("pool_size", "pool_available", "requests_waiting",
                                           "connections_num", "connections_lost")}}
