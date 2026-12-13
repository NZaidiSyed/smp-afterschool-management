"""Unit and HTTP tests for Phase 3 Onboarding PIN change, Admin hourly rates, Payroll CSV, and Email Status."""
import contextlib
import gc
import json
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import app
from staff_attendance import build_ledger, export_ledger_csv, ensure_schema as ensure_att_schema
from staff_scheduling import Scheduler, ensure_schema as ensure_scheduler_schema


class Phase3OnboardingAndPayrollTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data_dir = app.DATA_DIR
        self.orig_db = app.DB
        app.DATA_DIR = Path(self.tmp.name)
        app.DB = app.DATA_DIR / "test_phase3.sqlite3"
        app.init_db()
        with contextlib.closing(app.db()) as conn, conn:
            app.ensure_staff_tables(conn)
            ensure_scheduler_schema(conn)
            ensure_att_schema(conn)
            self.branch = app.current_branch_id(conn)

            conn.execute(
                "INSERT INTO staff_members (branch_id, staff_name, email, role, role_title, subject, hourly_rate, pin, pin_hash, active) VALUES (?, 'Owner Boss', 'owner@p3.edu', 'principal_owner', 'Owner', 'Admin', 0, '0000', ?, 1)",
                (self.branch, app.hash_bcrypt("0000")),
            )
            self.owner_id = str(conn.execute("SELECT id FROM staff_members WHERE email='owner@p3.edu'").fetchone()["id"])

            conn.execute(
                "INSERT INTO staff_members (branch_id, staff_name, email, role, role_title, subject, hourly_rate, pin, pin_hash, active) VALUES (?, 'Office Mgr', 'mgr@p3.edu', 'office_manager', 'Office Manager', 'Admin', 0, '9000', ?, 1)",
                (self.branch, app.hash_bcrypt("9000")),
            )
            self.mgr_id = str(conn.execute("SELECT id FROM staff_members WHERE email='mgr@p3.edu'").fetchone()["id"])

            conn.execute(
                "INSERT INTO staff_members (branch_id, staff_name, email, role, role_title, subject, hourly_rate, pin, pin_hash, active) VALUES (?, 'New Temp Staff', 'temp.staff@pending.local', 'staff', 'Teaching Assistant', 'Math', 20.0, '1111', ?, 1)",
                (self.branch, app.hash_bcrypt("1111")),
            )
            self.staff_id = str(conn.execute("SELECT id FROM staff_members WHERE email='temp.staff@pending.local'").fetchone()["id"])

            # Seed worked hours + overtime test punch for payroll calculation
            conn.execute(
                "INSERT INTO staff_shift_punches (branch_id, staff_id, punch_date, clock_in, clock_out, duration_hours, source, notes, gps_ok, approval_status) VALUES (?, ?, '2026-12-01', '2026-12-01T10:00:00-07:00', '2026-12-01T15:30:00-07:00', 5.5, 'kiosk', '', 1, 'approved')",
                (self.branch, int(self.staff_id)),
            )
            conn.commit()

    def tearDown(self):
        app.DATA_DIR = self.orig_data_dir
        app.DB = self.orig_db
        gc.collect()
        self.tmp.cleanup()

    def test_payroll_calculation_and_csv_export(self):
        with contextlib.closing(app.db()) as conn:
            ledger = build_ledger(
                conn,
                scope=f"local:{self.branch}",
                branch_id=self.branch,
                tz_name="America/Edmonton",
                start_date="2026-12-01",
                end_date="2026-12-07",
                is_manager=True,
                weekly_ot_threshold=4.0,
                now=datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc),
            )
            st = next(r for r in ledger["summaries"] if r["staffId"] == self.staff_id)
            self.assertEqual(st["actualHours"], 5.5)
            self.assertEqual(st["regularHours"], 4.0)
            self.assertEqual(st["overtimeHours"], 1.5)
            self.assertEqual(st["hourlyRate"], 20.0)
            self.assertEqual(st["regularPay"], 80.0)
            self.assertEqual(st["overtimePay"], 45.0)
            self.assertEqual(st["grossPay"], 125.0)

            csv_pay = export_ledger_csv(ledger, include_pay=True)
            self.assertIn("Estimated Gross Pay", csv_pay)
            self.assertIn("125.00", csv_pay)

            staff_ledger = build_ledger(
                conn,
                scope=f"local:{self.branch}",
                branch_id=self.branch,
                tz_name="America/Edmonton",
                start_date="2026-12-01",
                end_date="2026-12-07",
                actor_staff_id=self.staff_id,
                is_manager=False,
                now=datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc),
            )
            self.assertNotIn("grossPay", staff_ledger["summaries"][0])

    def test_http_pin_onboarding_self_profile_welcome_and_rate_guards(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            owner_tok = app.sign_jwt({"staffId": self.owner_id})
            mgr_tok = app.sign_jwt({"staffId": self.mgr_id})

            def call(path, token=None, method="GET", body=None):
                headers = {}
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                data = None
                if body is not None:
                    headers["Content-Type"] = "application/json"
                    data = json.dumps(body).encode("utf-8")
                req = Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
                try:
                    with urlopen(req, timeout=6) as resp:
                        ctype = resp.headers.get("Content-Type", "")
                        raw = resp.read().decode("utf-8")
                        return resp.status, (json.loads(raw) if "json" in ctype else raw)
                except HTTPError as err:
                    raw = err.read().decode("utf-8")
                    try:
                        return err.code, json.loads(raw)
                    except ValueError:
                        return err.code, raw

            # 1. PIN login with 1111 flags must_change_pin=True
            pin_code, pin_res = call("/api/staffbase/auth/pin", method="POST", body={"staffId": self.staff_id, "pin": "1111"})
            self.assertEqual(pin_code, 200, pin_res)
            self.assertTrue(pin_res["user"]["must_change_pin"])
            staff_tok = pin_res["token"]

            # 2. Self-profile rejects keeping 1111, accepts real email + new PIN 5678
            bad_code, _ = call("/api/staffbase/self-profile", staff_tok, "POST", {"email": "real.staff@kumon.org", "new_pin": "1111"})
            self.assertEqual(bad_code, 400)

            ok_code, ok_res = call("/api/staffbase/self-profile", staff_tok, "POST", {"email": "real.staff@kumon.org", "phone": "403-555-8888", "new_pin": "5678"})
            self.assertEqual(ok_code, 200, ok_res)
            self.assertFalse(ok_res["user"]["must_change_pin"])
            self.assertEqual(ok_res["user"]["email"], "real.staff@kumon.org")

            # New PIN 5678 works for login and clears must_change_pin
            p2_code, p2_res = call("/api/staffbase/auth/pin", method="POST", body={"staffId": self.staff_id, "pin": "5678"})
            self.assertEqual(p2_code, 200)
            self.assertFalse(p2_res["user"]["must_change_pin"])

            # 3. Office Manager cannot modify hourly_rate (403); Owner CAN update hourly_rate (200)
            mgr_rate_code, _ = call(f"/api/staffbase/staff/{self.staff_id}", mgr_tok, "PUT", {
                "name": "New Temp Staff", "email": "real.staff@kumon.org", "role": "staff", "hourly_rate": 25.5
            })
            self.assertEqual(mgr_rate_code, 403)

            own_rate_code, own_rate_res = call(f"/api/staffbase/staff/{self.staff_id}", owner_tok, "PUT", {
                "name": "New Temp Staff", "email": "real.staff@kumon.org", "role": "staff", "hourly_rate": 24.0
            })
            self.assertEqual(own_rate_code, 200, own_rate_res)
            self.assertEqual(own_rate_res["user"]["hourly_rate"], 24.0)

            # 4. Resend welcome email writes simulation file inside DATA_DIR/emails and reports email-status
            es_code, es_res = call("/api/staffbase/email-status", owner_tok)
            self.assertEqual(es_code, 200)
            self.assertEqual(es_res["provider"], "simulation")

            w_code, w_res = call(f"/api/staffbase/staff/{self.staff_id}/welcome", mgr_tok, "POST")
            self.assertEqual(w_code, 200, w_res)
            self.assertTrue((app.DATA_DIR / "emails").exists())

            # Payroll requires the current approval and an administrator.
            query = "?start=2026-12-01&end=2026-12-07"
            export = f"/api/staff-attendance/export.csv{query}&include_pay=1"
            self.assertEqual(call(export, mgr_tok)[0], 403)
            self.assertEqual(call(export, owner_tok)[0], 409)
            _, manager_ledger = call("/api/staff-attendance/ledger" + query, mgr_tok)
            row = manager_ledger["summaries"][0]
            self.assertNotIn("hourlyRate", row)
            approval = {
                "period_start": "2026-12-01", "period_end": "2026-12-07",
                "staff_ids": [self.staff_id], "reviews": {self.staff_id: row["reviewDigest"]},
            }
            self.assertEqual(call("/api/staff-attendance/approve", mgr_tok, "POST", approval)[0], 200)
            csv_code, csv_text = call(export, owner_tok)
            self.assertEqual(csv_code, 200)
            self.assertIn("Hourly Rate", csv_text)
            self.assertIn("132.00", csv_text)
            self.assertFalse(call("/api/staff-attendance/ledger" + query, owner_tok)[1]["payrollHistory"][0]["outdated"])

            edited, _ = call("/api/staff-attendance/correct", mgr_tok, "POST", {
                "punch_id": row["days"][0]["punches"][0]["id"], "punch_date": "2026-12-01",
                "clock_in": "10:00", "clock_out": "16:00", "notes": "Verified checkout",
            })
            self.assertEqual(edited, 200)
            self.assertTrue(call("/api/staff-attendance/ledger" + query, owner_tok)[1]["payrollHistory"][0]["outdated"])
            self.assertEqual(call(export, owner_tok)[0], 409)
            self.assertEqual(call("/api/staff-attendance/approve", mgr_tok, "POST", approval)[0], 409)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
