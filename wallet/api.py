import os
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from wallet.store import (
    MAX_PAISE,
    AccountNotFound,
    BalanceLimitExceeded,
    InsufficientFunds,
    WalletStore,
)


class Deposit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_paise: Annotated[int, Field(strict=True, gt=0, le=MAX_PAISE)]


class Transfer(Deposit):
    source_account_id: UUID
    destination_account_id: UUID

    @model_validator(mode="after")
    def different_accounts(self):
        if self.source_account_id == self.destination_account_id:
            raise ValueError("Source and destination accounts must differ")
        return self


def create_app(database_path: str | Path | None = None) -> FastAPI:
    if database_path is None:
        database_path = os.environ.get("WALLET_DB_PATH", "wallet.sqlite3")
    store = WalletStore(Path(database_path))

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        store.initialize()
        yield

    app = FastAPI(title="SafeAI Wallet API", lifespan=lifespan)

    @app.exception_handler(AccountNotFound)
    async def account_not_found(_: Request, exc: AccountNotFound):
        return JSONResponse(status_code=404, content={"detail": f"Account {exc.account_id} not found"})

    @app.exception_handler(InsufficientFunds)
    async def insufficient_funds(_: Request, exc: InsufficientFunds):
        return JSONResponse(status_code=409, content={"detail": "Insufficient funds"})

    @app.exception_handler(BalanceLimitExceeded)
    async def balance_limit(_: Request, exc: BalanceLimitExceeded):
        return JSONResponse(status_code=409, content={"detail": "Balance would exceed the maximum"})

    @app.exception_handler(sqlite3.OperationalError)
    async def database_error(_: Request, exc: sqlite3.OperationalError):
        primary_code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if primary_code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return JSONResponse(
                status_code=503,
                content={"detail": "Wallet database is busy"},
                headers={"Retry-After": "1"},
            )
        raise exc

    @app.post("/accounts", status_code=201)
    def create_account():
        return {"account_id": store.create_account(), "balance_paise": 0}

    @app.get("/accounts/{account_id}/balance")
    def get_balance(account_id: UUID):
        return {"account_id": str(account_id), "balance_paise": store.get_balance(str(account_id))}

    @app.post("/accounts/{account_id}/deposits", status_code=201)
    def deposit(account_id: UUID, deposit: Deposit):
        transaction_id, balance = store.deposit(str(account_id), deposit.amount_paise)
        return {"transaction_id": transaction_id, "balance_paise": balance}

    @app.post("/transfers", status_code=201)
    def transfer(transfer: Transfer):
        transaction_id = store.transfer(
            str(transfer.source_account_id), str(transfer.destination_account_id), transfer.amount_paise
        )
        return {"transaction_id": transaction_id}

    @app.get("/accounts/{account_id}/transactions")
    def history(
        account_id: UUID,
        after_id: Annotated[int, Query(ge=0, le=MAX_PAISE)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ):
        return store.history(str(account_id), after_id, limit)

    return app


app = create_app()
