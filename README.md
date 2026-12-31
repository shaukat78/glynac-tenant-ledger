# Tenant Ledger
Install: `python -m pip install -r requirements.txt`
Run: `uvicorn ledger:app` — open `http://127.0.0.1:8000/docs`; send header `X-API-Key: demo-a-write` (local demo only).
Test: `python -m pytest -q` (also `python -m unittest -v`).
Set `LEDGER_KEYS` (JSON map of keys to tenant/actor/role), `LEDGER_DB` (database path); never use demo keys in production.

## Original development history

The original locally developed assessment has four incremental commits. GitHub's web upload imported its final working tree; the accompanying `original-development-history.bundle` preserves the original Git objects and commit history for review without inventing new history.

To inspect it after downloading the bundle:

```bash
git clone original-development-history.bundle tenant-ledger-original
cd tenant-ledger-original
git log --oneline --reverse
python -m unittest -v
```

All seven behavioral tests were rerun successfully before the upload on December 31, 2026. See `AI_USAGE.md` for the AI-assistance disclosure and candidate review status.
