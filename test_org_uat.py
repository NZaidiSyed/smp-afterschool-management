from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import gc
import json
from pathlib import Path
import tempfile
import threading
import unittest

import run_org_uat as uat


class OrganizationTrial(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # Release cyclic sqlite connection references before Windows removes the files.
        self.addCleanup(gc.collect)
        self.addCleanup(setattr, uat.app, "BACKUP_DIR", uat.app.BACKUP_DIR)
        self.http = uat.server(Path(temp.name), 0)
        self.addCleanup(self.http.server_close)
        thread = threading.Thread(target=self.http.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(self.http.shutdown)

    def call(self, org, path="/api/bootstrap", user="alex", method="GET", body=None, expected=200):
        conn = HTTPConnection("127.0.0.1", self.http.server_port, timeout=10)
        headers = {"X-UAT-Profile": user or ""}
        if user:
            headers["Authorization"] = "Bearer " + self.http.tokens[user]
        if org:
            headers["X-Organization-Id"] = org
        try:
            conn.request(method, path, json.dumps(body) if body else None, headers)
            response = conn.getresponse()
            data = response.read()
            self.assertEqual(response.status, expected, data[:120])
            return data if path.endswith(".csv") else json.loads(data)
        finally:
            conn.close()

    def test_roles_and_membership(self):
        self.assertEqual(self.call("maple")["current_user"]["role"], "Owner")
        self.assertEqual(self.call("cedar")["current_user"]["role"], "Office Manager")
        config = self.call(None, "/api/config", "taylor")
        self.assertEqual([c["id"] for c in config["organizations"]], ["maple"])
        self.call("cedar", "/api/settings", method="POST", expected=403)
        self.call(None, expected=403)
        self.call("maple", user=None, expected=401)
        self.call("cedar", user="taylor", expected=403)
        self.call("cedar", "/api/students", "taylor", "POST", expected=403)
        self.call("cedar", "/api/export", "taylor", expected=403)

    def test_membership_deactivation(self):
        self.call("maple", user="taylor")
        with uat.database(self.http.paths["maple"]), uat.app.db() as db:
            db.execute("UPDATE users SET active=0 WHERE email='taylor@org.test'")
        self.call("maple", user="taylor", expected=403)

    def test_parallel_exports(self):
        def check(key):
            csv = self.call(key, "/api/export/roster.csv")
            self.assertEqual(b"Maple Avery" in csv, key == "maple")
            self.assertEqual(b"Cedar Jordan" in csv, key == "cedar")
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(check, ["maple", "cedar"] * 6))

    def test_roster_write(self):
        self.call("maple", "/api/students", method="POST", body=dict(student_name="Trial New",
                  parent_guardian="Test Family", status="C", enrol_date="2026-05-01",
                  subjects="Math", rate_type="R"))
        self.assertIn(b"Trial New", self.call("maple", "/api/export/roster.csv"))
        self.assertNotIn(b"Trial New", self.call("cedar", "/api/export/roster.csv"))

    def test_payment_isolation(self):
        path = "/api/export/fee-tracker.csv"
        before = self.call("cedar", path)
        self.call("maple", "/api/payments/1/Dec-26", method="PUT", body={"amount": 128})
        self.assertIn(b"128", self.call("maple", path))
        self.assertEqual(before, self.call("cedar", path))
