"""Unit and HTTP API tests for Phase 1 Staff Check-In, Geofence Review, and Attendance Ledger."""
import contextlib
import gc
import json
import os
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import app
from staff_attendance import (
    StaffAttendanceConflict,
    StaffAttendanceDenied,
    build_ledger,
    correct_or_review_punch,
    ensure_schema as ensure_staff_attendance_schema,
    export_ledger_csv,
    record_punch,
    set_timesheet_approval,
    StaffAttendanceError,
)
from staff_scheduling import Scheduler, ensure_schema as ensure_scheduler_schema


SCHOOL_CFG = {"lat": 51.1447, "lng": -113.9672, "radius": 300, "otThreshold": 40.0}


class StaffAttendanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data_dir = app.DATA_DIR
        self.orig_db = app.DB
        app.DATA_DIR = Path(self.tmp.name)
        app.DB = app.DATA_DIR / "test_staff_att.sqlite3"
        app.init_db()
        with contextlib.closing(app.db()) as conn, conn:
            app.ensure_staff_tables(conn)
            ensure_scheduler_schema(conn)
            ensure_staff_attendance_schema(conn)
            self.branch = app.current_branch_id(conn)
            self.scope = f"local:{self.branch}"
            conn.execute(
                """
                INSERT INTO staff_members (branch_id, staff_name, email, role, role_title, subject, pin, pin_hash, active)
                VALUES (?, 'Alex Teacher', 'alex@test.edu', 'staff', 'Teaching Assistant', 'Math', '1234', ?, 1)
                """,
                (self.branch, app.hash_bcrypt("1234")),
            )
            self.alex_id = str(conn.execute("SELECT id FROM staff_members WHERE email='alex@test.edu'").fetchone()["id"])
            conn.execute(
                """
                INSERT INTO staff_members (branch_id, staff_name, email, role, role_title, subject, pin, pin_hash, active)
                VALUES (?, 'Jamie Manager', 'mgr@test.edu', 'office_manager', 'Office Manager', 'Administration', '9999', ?, 1)
                """,
                (self.branch, app.hash_bcrypt("9999")),
            )
            self.mgr_id = str(conn.execute("SELECT id FROM staff_members WHERE email='mgr@test.edu'").fetchone()["id"])
            conn.commit()

    def tearDown(self):
        app.DATA_DIR = self.orig_data_dir
        app.DB = self.orig_db
        gc.collect()
        self.tmp.cleanup()

    def test_geofence_blocks_outside_without_reason_and_queues_review_with_reason(self):
        t_in = datetime(2026, 12, 5, 22, 0, tzinfo=timezone.utc)  # 15:00 MST
        with contextlib.closing(app.db()) as conn:
            with self.assertRaises(StaffAttendanceDenied):
                record_punch(
                    conn,
                    branch_id=self.branch,
                    school=SCHOOL_CFG,
                    target_staff_id=self.alex_id,
                    action="in",
                    actor="alex@test.edu",
                    is_manager=False,
                    lat=51.2000,
                    lng=-113.9672,
                    override_reason="",
                    now=t_in,
                )
            punch = record_punch(
                conn,
                branch_id=self.branch,
                school=SCHOOL_CFG,
                target_staff_id=self.alex_id,
                action="in",
                actor="alex@test.edu",
                is_manager=False,
                lat=51.2000,
                lng=-113.9672,
                override_reason="Covering offsite event",
                now=t_in,
            )
            self.assertFalse(punch["gpsOK"])
            self.assertEqual(punch["approvalStatus"], "pending")
            self.assertGreater(punch["distanceM"], 300)

    def test_verified_split_shifts_and_double_clockin_conflict(self):
        t1 = datetime(2026, 12, 5, 17, 0, tzinfo=timezone.utc)  # 10:00 MST
        t2 = datetime(2026, 12, 5, 19, 0, tzinfo=timezone.utc)  # 12:00 MST
        t3 = datetime(2026, 12, 5, 22, 0, tzinfo=timezone.utc)  # 15:00 MST
        t4 = datetime(2026, 12, 6, 1, 0, tzinfo=timezone.utc)   # 18:00 MST
        with contextlib.closing(app.db()) as conn:
            p1 = record_punch(
                conn, branch_id=self.branch, school=SCHOOL_CFG, target_staff_id=self.alex_id,
                action="in", actor="alex@test.edu", lat=51.1447, lng=-113.9672, now=t1,
            )
            self.assertTrue(p1["gpsOK"])
            self.assertEqual(p1["approvalStatus"], "verified")

            with self.assertRaises(StaffAttendanceConflict):
                record_punch(
                    conn, branch_id=self.branch, school=SCHOOL_CFG, target_staff_id=self.alex_id,
                    action="in", actor="alex@test.edu", lat=51.1447, lng=-113.9672, now=t1 + timedelta(minutes=5),
                )

            p1_out = record_punch(
                conn, branch_id=self.branch, school=SCHOOL_CFG, target_staff_id=self.alex_id,
                action="out", actor="alex@test.edu", lat=51.1447, lng=-113.9672, now=t2,
            )
            self.assertEqual(p1_out["durationMinutes"], 120)

            # Second shift same day works cleanly
            record_punch(
                conn, branch_id=self.branch, school=SCHOOL_CFG, target_staff_id=self.alex_id,
                action="in", actor="alex@test.edu", lat=51.1447, lng=-113.9672, now=t3,
            )
            p2_out = record_punch(
                conn, branch_id=self.branch, school=SCHOOL_CFG, target_staff_id=self.alex_id,
                action="out", actor="alex@test.edu", lat=51.1447, lng=-113.9672, now=t4,
            )
            self.assertEqual(p2_out["durationMinutes"], 180)

    def test_reconciled_ledger_late_missed_approval_and_csv_export(self):
        week = "2026-11-30"
        with contextlib.closing(app.db()) as conn:
            sched = Scheduler(conn, self.scope, [{"id": self.alex_id, "name": "Alex Teacher", "active": True}], "mgr", manager=True)
            sched.availability({"staff_id": self.alex_id, "effective_from": "2026-01-01", "revision": 0, "windows": {str(i): [{"start": "08:00", "end": "21:00"}] for i in range(7)}})
            sched.save({
                "week_start": week,
                "revision": 0,
                "shifts": [
                    {"staff_id": self.alex_id, "day": "2026-12-01", "start": "15:00", "end": "18:00", "kind": "Teaching", "location": "Room 1"},
                    {"staff_id": self.alex_id, "day": "2026-12-02", "start": "15:00", "end": "18:00", "kind": "Teaching", "location": "Room 1"},
                ],
            })
            sched.publish({"week_start": week, "revision": 1})

            # 2026-12-01: arrived 15:15 (late >5m), left 18:00 (2.75h)
            correct_or_review_punch(
                conn, branch_id=self.branch, actor="mgr@test.edu", staff_id=self.alex_id,
                punch_date="2026-12-01", clock_in_hhmm="15:15", clock_out_hhmm="18:00", notes="Verified arrival",
            )
            # 2026-12-02: open punch (missed clock-out)
            correct_or_review_punch(
                conn, branch_id=self.branch, actor="mgr@test.edu", staff_id=self.alex_id,
                punch_date="2026-12-02", clock_in_hhmm="15:00", clock_out_hhmm=None, notes="Open punch",
            )

            ledger = build_ledger(
                conn, scope=self.scope, branch_id=self.branch, start_date="2026-11-30", end_date="2026-12-06",
                actor_staff_id=self.mgr_id, is_manager=True, now=datetime(2026, 12, 5, 20, 0, tzinfo=timezone.utc),
            )
            self.assertEqual(len(ledger["summaries"]), 1)
            row = ledger["summaries"][0]
            self.assertEqual(row["scheduledHours"], 6.0)
            self.assertEqual(row["actualHours"], 2.75)
            self.assertEqual(row["lateCount"], 1)
            self.assertEqual(row["missedPunchCount"], 1)
            self.assertEqual(row["approvalStatus"], "pending")

            with self.assertRaisesRegex(StaffAttendanceError, "Resolve open"):
                set_timesheet_approval(
                    conn, scope=self.scope, ledger=ledger, staff_ids=[self.alex_id],
                    status="approved", actor="mgr@test.edu",
                )
            correct_or_review_punch(
                conn, branch_id=self.branch, actor="mgr@test.edu", punch_id=row["days"][1]["punches"][0]["id"],
                punch_date="2026-12-02", clock_in_hhmm="15:00", clock_out_hhmm="18:00", notes="Verified checkout",
            )
            ledger = build_ledger(
                conn, scope=self.scope, branch_id=self.branch, start_date="2026-11-30", end_date="2026-12-06",
                is_manager=True, now=datetime(2026, 12, 7, 20, 0, tzinfo=timezone.utc),
            )
            # Persist approval and verify in CSV export
            set_timesheet_approval(
                conn, scope=self.scope, ledger=ledger,
                staff_ids=[self.alex_id], status="approved", actor="mgr@test.edu",
            )
            ledger2 = build_ledger(
                conn, scope=self.scope, branch_id=self.branch, start_date="2026-11-30", end_date="2026-12-06",
                actor_staff_id=self.alex_id, is_manager=False, now=datetime(2026, 12, 5, 20, 0, tzinfo=timezone.utc),
            )
            self.assertEqual(ledger2["summaries"][0]["approvalStatus"], "approved")
            csv_out = export_ledger_csv(ledger2)
            self.assertIn("Alex Teacher", csv_out)
            self.assertIn("approved", csv_out)

    def test_http_api_staff_isolation_and_kiosk_pin_enforcement(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            staff_tok = app.sign_jwt({"staffId": self.alex_id})
            mgr_tok = app.sign_jwt({"staffId": self.mgr_id})

            def call(path, token, method="GET", body=None):
                headers = {"Authorization": f"Bearer {token}"}
                data = None
                if body is not None:
                    headers["Content-Type"] = "application/json"
                    data = json.dumps(body).encode("utf-8")
                req = Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
                try:
                    with urlopen(req, timeout=5) as resp:
                        return resp.status, resp.read().decode("utf-8")
                except HTTPError as err:
                    return err.code, err.read().decode("utf-8")

            # Staff self punch within geofence works
            status, body = call("/api/staff-attendance/punch", staff_tok, "POST", {
                "mode": "self", "action": "in", "lat": 51.1447, "lng": -113.9672,
            })
            self.assertEqual(status, 200, body)

            # Staff cannot call manager-only routes
            for path, method, payload in [
                ("/api/staff-attendance/export.csv?start=2026-12-01&end=2026-12-07", "GET", None),
                ("/api/staff-attendance/correct", "POST", {"punch_id": 1, "action": "approve"}),
                ("/api/staff-attendance/approve", "POST", {"period_start": "2026-12-01", "period_end": "2026-12-07", "staff_ids": [self.alex_id]}),
            ]:
                s_code, _ = call(path, staff_tok, method, payload)
                self.assertEqual(s_code, 403)

            # Kiosk punch rejects wrong PIN and accepts right PIN
            bad_code, _ = call("/api/staff-attendance/punch", mgr_tok, "POST", {
                "mode": "kiosk", "staff_id": self.alex_id, "pin": "0000", "action": "out",
            })
            self.assertEqual(bad_code, 401)
            ok_code, ok_body = call("/api/staff-attendance/punch", mgr_tok, "POST", {
                "mode": "kiosk", "staff_id": self.alex_id, "pin": "1234", "action": "out",
            })
            self.assertEqual(ok_code, 200, ok_body)

            # Manager can export CSV
            csv_code, csv_text = call("/api/staff-attendance/export.csv?start=2026-12-01&end=2026-12-31", mgr_tok)
            self.assertEqual(csv_code, 200)
            self.assertIn("Alex Teacher", csv_text)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
