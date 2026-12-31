# Tenant Ledger
Install: `python -m pip install -r requirements.txt`
Run: `uvicorn ledger:app` — open `http://127.0.0.1:8000/docs`; send header `X-API-Key: demo-a-write` (local demo only).
Test: `python -m pytest -q` (also `python -m unittest -v`).
Set `LEDGER_KEYS` (JSON map of keys to tenant/actor/role), `LEDGER_DB` (database path); never use demo keys in production.
