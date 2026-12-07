"""DemoBank HTTP API (FastAPI). All decision logic lives in bank_core.py. Accounts are fictional.

Run (from demo/bank):  BANK_CONFIG=config.json ../.venv/bin/uvicorn app:app --port 8100
POST /transfer   contract 5 body -> 200 accepted, 403 {"detail": "no valid safety proof", ...}, or 400
GET  /accounts   fictional demo balances
GET  /decisions  decision log, newest first
"""
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

import bank_core


def create_app(bank: Optional[bank_core.Bank] = None) -> FastAPI:
    app = FastAPI(title="DemoBank (fictional accounts)")
    app.state.bank = bank or bank_core.bank_from_config()

    @app.post("/transfer")
    async def transfer(request: Request):
        try:
            body = await request.json()
        except Exception:
            body = None
        status, out = app.state.bank.handle_transfer(body if isinstance(body, dict) else {})
        return JSONResponse(out, status_code=status)

    @app.get("/accounts")
    def accounts():
        rows = app.state.bank.db.execute("SELECT id, owner, balance_pkr FROM accounts ORDER BY id").fetchall()
        return [{"id": r[0], "owner": r[1], "balance_pkr": r[2]} for r in rows]

    @app.get("/decisions")
    def decisions(limit: int = 50):
        return app.state.bank.decisions(limit)

    return app


def __getattr__(name):
    # `uvicorn app:app` builds the real app lazily, so importing this module in tests has no side effects.
    if name == "app":
        globals()["app"] = create_app()
        return globals()["app"]
    raise AttributeError(name)
