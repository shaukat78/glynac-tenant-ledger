"""Append-only, tenant-scoped ledger; amounts are exact integer cents."""
import hmac
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger (
    tenant TEXT NOT NULL,
    reference TEXT NOT NULL,
    client TEXT NOT NULL,
    destination TEXT,
    currency TEXT NOT NULL,
    kind TEXT NOT NULL,
    cents INTEGER NOT NULL CHECK(cents > 0),
    effective_date TEXT NOT NULL,
    actor TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    reversal_of TEXT,
    PRIMARY KEY (tenant, reference),
    UNIQUE (tenant, reversal_of),
    FOREIGN KEY (tenant, reversal_of) REFERENCES ledger(tenant, reference)
);
CREATE INDEX IF NOT EXISTS ledger_client_date ON ledger(tenant, client, effective_date);
CREATE INDEX IF NOT EXISTS ledger_destination_date ON ledger(tenant, destination, effective_date);
CREATE TRIGGER IF NOT EXISTS ledger_no_update BEFORE UPDATE ON ledger
BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS ledger_no_delete BEFORE DELETE ON ledger
BEGIN SELECT RAISE(ABORT, 'ledger is append-only'); END;
"""
Ref = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.:-]+$")]

class Movement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference: Ref
    client: Ref
    destination: Ref | None = None
    kind: Literal["deposit", "withdrawal", "fee", "transfer"]
    currency: Literal["USD", "EUR", "GBP", "INR"]
    amount: str
    effective_date: date

    @field_validator("amount")
    @classmethod
    def validate_amount(cls, value):
        try:
            d = Decimal(value)
            if not d.is_finite() or d <= 0 or d > Decimal("1000000000") or d.as_tuple().exponent < -2:
                raise ValueError
        except (InvalidOperation, ValueError):
            raise ValueError("amount must be a positive decimal string with at most two decimals, up to 1 billion")
        return value

    @field_validator("effective_date")
    @classmethod
    def no_future(cls, v):
        if v > datetime.now(timezone.utc).date():
            raise ValueError("future dates are not allowed")
        return v

    @model_validator(mode="after")
    def check_transfer(self):
        if self.kind == "transfer":
            if not self.destination or self.destination == self.client:
                raise ValueError("transfer requires a distinct destination client")
        elif self.destination is not None:
            raise ValueError("destination is only valid for transfers")
        return self

    @property
    def cents(self):
        return int(Decimal(self.amount) * 100)

class Reversal(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference: Ref
    effective_date: date

    @field_validator("effective_date")
    @classmethod
    def no_future(cls, v):
        if v > datetime.now(timezone.utc).date():
            raise ValueError("future dates are not allowed")
        return v

class Principal(BaseModel):
    tenant: str
    actor: str
    role: Literal["writer", "reader"]

def iso_now():
    return datetime.now(timezone.utc).isoformat()

def format_money(cents):
    return f"{Decimal(cents) / 100:.2f}"

def create_app(path=None, keys=None):
    db = path or os.environ.get("LEDGER_DB", "ledger.db")
    # Local demo only. Production keys must be supplied externally.
    raw_keys = keys if keys is not None else json.loads(os.environ.get("LEDGER_KEYS", "null") or "null")
    if raw_keys is None:
        raw_keys = {
            "demo-a-write": {"tenant": "firm-a", "actor": "advisor", "role": "writer"},
            "demo-a-read": {"tenant": "firm-a", "actor": "support", "role": "reader"},
            "demo-b-write": {"tenant": "firm-b", "actor": "advisor", "role": "writer"},
        }
    principals = {k: Principal(**v) for k,v in raw_keys.items()}

    @contextmanager
    def connection(write=False):
        con = sqlite3.connect(db, timeout=10, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                con.execute("BEGIN IMMEDIATE")
            yield con
            if write:
                con.commit()
        except BaseException:
            if write:
                con.rollback()
            raise
        finally:
            con.close()

    with connection() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)

    api = FastAPI(title="Tenant Ledger")

    def identity(x_api_key: Annotated[str | None, Header()] = None):
        if x_api_key:
            for secret, principal in principals.items():
                if hmac.compare_digest(x_api_key.encode(), secret.encode()):
                    return principal
        raise HTTPException(401, "Invalid API key")

    def writer(p: Principal = Depends(identity)):
        if p.role != "writer":
            raise HTTPException(403, "Write access required")
        return p

    def get_row(con, tenant, reference):
        return con.execute("SELECT * FROM ledger WHERE tenant=? AND reference=?", (tenant, reference)).fetchone()

    def insert(con, p, ref, client, dest, currency, kind, cents, day, reversal=None):
        con.execute("""INSERT INTO ledger
        (tenant,reference,client,destination,currency,kind,cents,effective_date,actor,recorded_at,reversal_of)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (p.tenant, ref, client, dest, currency, kind, cents, day, p.actor, iso_now(), reversal))

    @api.post("/movements/bulk")
    def ingest(rows: Annotated[list[Any], Field(min_length=1, max_length=500)], p: Principal = Depends(writer)):
        results = []
        with connection(write=True) as con:
            for index, raw in enumerate(rows):
                try:
                    m = Movement.model_validate(raw)
                except ValidationError as exc:
                    results.append({"row":index,"status":"invalid","errors":[
                        {"field":".".join(map(str,e["loc"])), "message":e["msg"]} for e in exc.errors()]})
                    continue
                previous = get_row(con,p.tenant,m.reference)
                payload = (m.client,m.destination,m.currency,m.kind,m.cents,m.effective_date.isoformat(),None)
                if previous:
                    prior = tuple(previous[k] for k in ("client","destination","currency","kind","cents","effective_date","reversal_of"))
                    status = "duplicate" if prior == payload else "conflict"
                else:
                    insert(con,p,m.reference,*payload)
                    status = "created"
                results.append({"row":index,"reference":m.reference,"status":status})
        return {"results":results}

    @api.post("/movements/{reference}/reverse")
    def reverse(reference: Ref, request: Reversal, p: Principal = Depends(writer)):
        with connection(write=True) as con:
            original = get_row(con,p.tenant,reference)
            if not original:
                raise HTTPException(404,"Movement not found")
            if original["reversal_of"] is not None:
                raise HTTPException(409,"Cannot reverse a reversal")
            day = request.effective_date.isoformat()
            if day < original["effective_date"]:
                raise HTTPException(422,"Reversal cannot precede original movement")
            existing = get_row(con,p.tenant,request.reference)
            if existing:
                if existing["reversal_of"] == reference and existing["effective_date"] == day:
                    return {"reference":request.reference,"status":"duplicate"}
                raise HTTPException(409,"Reference already exists")
            already = con.execute("SELECT 1 FROM ledger WHERE tenant=? AND reversal_of=?",(p.tenant,reference)).fetchone()
            if already:
                raise HTTPException(409,"Movement already reversed")
            insert(con,p,request.reference,original["client"],original["destination"],original["currency"],
                original["kind"],original["cents"],day,reference)
            return {"reference":request.reference,"status":"created"}

    @api.get("/clients/{client}/balance")
    def balance(client: Ref, as_of: date, p: Principal = Depends(identity)):
        with connection() as con:
            result = con.execute("""
            SELECT currency, SUM(
              (CASE WHEN reversal_of IS NULL THEN 1 ELSE -1 END) *
              (CASE WHEN kind='deposit' OR (kind='transfer' AND destination=?) THEN cents ELSE -cents END)
            ) AS balance
            FROM ledger WHERE tenant=? AND (client=? OR destination=?) AND effective_date<=?
            GROUP BY currency
            """,(client,p.tenant,client,client,as_of.isoformat())).fetchall()
        return {"client":client,"as_of":as_of,"balances":{r["currency"]:format_money(r["balance"]) for r in result}}

    @api.get("/clients/{client}/monthly-summary")
    def monthly_summary(client: Ref, year: Annotated[int, Query(ge=1900,le=9998)],
                        month: Annotated[int, Query(ge=1,le=12)], p: Principal = Depends(writer)):
        start = date(year,month,1).isoformat()
        end = date(year + (month == 12), month % 12 + 1, 1).isoformat()
        with connection() as con:
            rows = con.execute("""
            WITH entries AS (
              SELECT currency, kind,
                CASE WHEN reversal_of IS NULL THEN cents ELSE -cents END AS signed,
                CASE WHEN kind='deposit' OR (kind='transfer' AND destination=?) THEN 'in'
                     WHEN kind='fee' THEN 'fee' ELSE 'out' END AS category
              FROM ledger WHERE tenant=? AND (client=? OR destination=?)
                AND effective_date>=? AND effective_date<?
            )
            SELECT currency,
              SUM(CASE WHEN category='in' THEN signed ELSE 0 END) AS inflows,
              SUM(CASE WHEN category='out' THEN signed ELSE 0 END) AS outflows,
              SUM(CASE WHEN category='fee' THEN signed ELSE 0 END) AS fees
            FROM entries GROUP BY currency
            """,(client,p.tenant,client,client,start,end)).fetchall()
        return {"client":client,"month":start[:7],"currencies":{
            r["currency"]:{"inflows":format_money(r["inflows"]),"outflows":format_money(r["outflows"]),
                "fees":format_money(r["fees"]),"net":format_money(r["inflows"]-r["outflows"]-r["fees"])}
            for r in rows}}

    @api.get("/clients/{client}/history")
    def history(client: Ref, limit: Annotated[int, Query(ge=1,le=200)]=100,
                offset: Annotated[int, Query(ge=0)]=0, p: Principal = Depends(identity)):
        # Support role receives aggregated balance, not transaction-level audit details.
        if p.role != "writer":
            raise HTTPException(403,"Transaction history requires writer access")
        with connection() as con:
            result = con.execute("""SELECT reference,client,destination,kind,currency,cents,effective_date,actor,recorded_at,reversal_of
              FROM ledger WHERE tenant=? AND (client=? OR destination=?)
              ORDER BY effective_date,reference LIMIT ? OFFSET ?""",(p.tenant,client,client,limit,offset)).fetchall()
        return {"movements":[{**{k:r[k] for k in r.keys() if k!="cents"},"amount":format_money(r["cents"])} for r in result]}

    return api

app = create_app()
