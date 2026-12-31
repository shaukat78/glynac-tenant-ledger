import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient
from ledger import create_app

class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name)/"test.db")
        self.app = create_app(self.db)
        self.client = TestClient(self.app)
        self.a = {"X-API-Key":"demo-a-write"}
        self.b = {"X-API-Key":"demo-b-write"}
        self.reader = {"X-API-Key":"demo-a-read"}

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def movement(self, reference="ref-1", **changes):
        row = {"reference":reference,"client":"client-1","kind":"deposit","currency":"USD",
               "amount":"10.10","effective_date":"2024-01-01"}
        return {**row,**changes}

    def bulk(self, *rows, headers=None):
        r = self.client.post("/movements/bulk",json=list(rows),headers=headers or self.a)
        self.assertEqual(r.status_code,200,r.text)
        return [x["status"] for x in r.json()["results"]]

    def balance(self, client="client-1", day="2024-01-31", headers=None):
        r = self.client.get(f"/clients/{client}/balance",params={"as_of":day},headers=headers or self.a)
        self.assertEqual(r.status_code,200,r.text)
        return r.json()["balances"]

    def test_mixed_batch_and_precision(self):
        valid = self.movement()
        self.assertEqual(self.bulk(valid, self.movement("bad",amount="-3"),
          self.movement("bad2",currency="XXX"), self.movement("bad3",effective_date="2999-01-01"),
          {}, 42, self.movement("bad4",amount="0.001"), self.movement("good",amount="0.20")),
          ["created","invalid","invalid","invalid","invalid","invalid","invalid","created"])
        self.assertEqual(self.balance(),{"USD":"10.30"})

    def test_duplicate_and_conflict(self):
        r=self.movement()
        self.assertEqual(self.bulk(r,r,self.movement(amount="99.00")),["created","duplicate","conflict"])
        self.assertEqual(self.balance(),{"USD":"10.10"})

    def test_tenant_isolation_and_same_reference(self):
        self.bulk(self.movement())
        self.assertEqual(self.balance(headers=self.b),{})
        r=self.client.post("/movements/ref-1/reverse",headers=self.b,json={"reference":"r","effective_date":"2024-01-03"})
        self.assertEqual(r.status_code,404)
        self.assertEqual(self.bulk(self.movement(amount="20.00"),headers=self.b),["created"])
        self.assertEqual(self.balance(headers=self.b),{"USD":"20.00"})
        self.assertEqual(self.balance(),{"USD":"10.10"})

    def test_transfer_reversal_as_of_and_audit(self):
        self.bulk(self.movement(),self.movement("ref-2",kind="transfer",destination="client-2",amount="4.00",effective_date="2024-01-02"))
        self.assertEqual(self.balance(),{"USD":"6.10"})
        self.assertEqual(self.balance("client-2"),{"USD":"4.00"})
        args={"reference":"correction","effective_date":"2024-01-04"}
        self.assertEqual(self.client.post("/movements/ref-2/reverse",headers=self.a,json=args).status_code,200)
        self.assertEqual(self.client.post("/movements/ref-2/reverse",headers=self.a,json=args).json()["status"],"duplicate")
        self.assertEqual(self.client.post("/movements/ref-2/reverse",headers=self.a,json={**args,"reference":"other"}).status_code,409)
        self.assertEqual(self.balance(day="2024-01-03"),{"USD":"6.10"})
        self.assertEqual(self.balance(),{"USD":"10.10"})
        self.assertEqual(self.balance("client-2"),{"USD":"0.00"})
        history=self.client.get("/clients/client-1/history",headers=self.a).json()["movements"]
        self.assertEqual(len(history),3)
        self.assertEqual(history[-1]["reversal_of"],"ref-2")
        self.assertEqual(history[-1]["actor"],"advisor")
        with sqlite3.connect(self.db) as con:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("DELETE FROM ledger")

    def test_monthly_summary_and_permissions(self):
        self.bulk(self.movement(),self.movement("fee",kind="fee",amount="1.10"),self.movement("wd",kind="withdrawal",amount="2.00"))
        self.assertEqual(self.client.get("/clients/client-1/monthly-summary?year=2024&month=1",headers=self.a).json()["currencies"]["USD"],
          {"inflows":"10.10","outflows":"2.00","fees":"1.10","net":"7.00"})
        self.assertEqual(self.balance(headers=self.reader),{"USD":"7.00"})
        self.assertEqual(self.client.get("/clients/client-1/history",headers=self.reader).status_code,403)
        self.assertEqual(self.client.post("/movements/bulk",headers=self.reader,json=[self.movement("x")]).status_code,403)
        self.assertEqual(self.client.get("/clients/client-1/balance?as_of=2024-01-31").status_code,401)

    def test_concurrent_duplicate(self):
        def worker(_):
            with TestClient(self.app) as c:
                r=c.post("/movements/bulk",headers=self.a,json=[self.movement()])
                return r.json()["results"][0]["status"]
        with ThreadPoolExecutor(max_workers=8) as pool:
            statuses=list(pool.map(worker,range(12)))
        self.assertEqual(statuses.count("created"),1)
        self.assertEqual(statuses.count("duplicate"),11)
        self.assertEqual(self.balance(),{"USD":"10.10"})

    def test_independent_currencies(self):
        self.bulk(self.movement(),self.movement("eur",currency="EUR",amount="1.50"))
        self.assertEqual(self.balance(),{"USD":"10.10","EUR":"1.50"})

if __name__ == "__main__":
    unittest.main()
