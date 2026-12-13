"""Unit and HTTP API tests for Phase 2 Monthly Scheduling, Publish Month, Copy Month, and ICS Export."""
import contextlib
import gc
import json
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import app
from staff_scheduling import (
    Scheduler,
    SchedulingDenied,
    SchedulingError,
    ensure_schema as ensure_scheduler_schema,
)


STAFF = [
    {"id": "a", "name": "Alex Teacher", "role": "staff", "active": True},
    {"id": "b", "name": "Jamie Teacher", "role": "staff", "active": True},
]


class MonthlySchedulingTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        ensure_scheduler_schema(self.conn)
        self.store = self.as_user(manager=True)
        for s in STAFF:
            self.store.availability({
                "staff_id": s["id"],
                "effective_from": "2026-01-01",
                "revision": 0,
                "windows": {str(i): [{"start": "09:00", "end": "21:00"}] for i in range(7)},
            })

    def tearDown(self):
        self.conn.close()

    def as_user(self, sid=None, manager=True):
        return Scheduler(
            self.conn,
            "org:branch",
            STAFF,
            "mgr@test.edu" if manager else f"{sid}@test.edu",
            staff_id=sid,
            manager=manager,
            now=datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc),
        )

    def test_month_snapshot_shares_published_weeks_and_keeps_drafts_private(self):
        # 2026-12 has Mondays: 2026-11-30, 2026-12-07, 2026-12-14, 2026-12-21, 2026-12-28
        self.store.save({
            "week_start": "2026-11-30",
            "revision": 0,
            "shifts": [
                # 2026-11-30 is November (outside 2026-12), 2026-12-01 is December
                {"id": "nov1", "staff_id": "a", "day": "2026-11-30", "start": "15:00", "end": "18:00", "kind": "Teaching", "location": "R1"},
                {"id": "dec1", "staff_id": "a", "day": "2026-12-01", "start": "15:00", "end": "18:00", "kind": "Teaching", "location": "R1"},
            ],
        })
        self.store.save({
            "week_start": "2026-12-07",
            "revision": 0,
            "shifts": [
                {"id": "dec8", "staff_id": "b", "day": "2026-12-08", "start": "15:00", "end": "19:00", "kind": "Reception", "location": "Desk"},
            ],
        })
        # Publish only the first week; leave second week as draft
        self.store.publish({"week_start": "2026-11-30", "revision": 1})

        mgr = self.store.month_snapshot("2026-12")
        self.assertEqual([s["id"] for s in mgr["shifts"]], ["dec1", "dec8"])
        self.assertEqual([s["id"] for s in mgr["published_shifts"]], ["dec1"])

        # Both staff see the published December shift and the unpublished draft stays private.
        alex = self.as_user("a", manager=False).month_snapshot("2026-12")
        self.assertEqual([s["id"] for s in alex["shifts"]], ["dec1"])
        jamie = self.as_user("b", manager=False).month_snapshot("2026-12")
        self.assertEqual([s["id"] for s in jamie["shifts"]], ["dec1"])

    def test_publish_month_is_atomic_on_conflict_and_publishes_all_weeks(self):
        self.store.save({
            "week_start": "2026-12-07",
            "revision": 0,
            "shifts": [{"id": "w1", "staff_id": "a", "day": "2026-12-08", "start": "15:00", "end": "18:00", "kind": "Teaching", "location": "R1"}],
        })
        # Week 2 has a conflict (overlapping shifts for 'a')
        self.store.save({
            "week_start": "2026-12-14",
            "revision": 0,
            "shifts": [
                {"id": "w2a", "staff_id": "a", "day": "2026-12-15", "start": "15:00", "end": "18:00", "kind": "Teaching", "location": "R1"},
                {"id": "w2b", "staff_id": "a", "day": "2026-12-15", "start": "16:00", "end": "19:00", "kind": "Teaching", "location": "R2"},
            ],
        })
        with self.assertRaisesRegex(SchedulingError, "overlapping"):
            self.store.publish_month({"month": "2026-12"})
        # Week 1 must remain unpublished because publish_month rejected before publishing any week
        self.assertEqual(self.store.week("2026-12-07")["published_revision"], 0)

        # Fix conflict in week 2 and publish month cleanly
        self.store.save({
            "week_start": "2026-12-14",
            "revision": 1,
            "shifts": [{"id": "w2a", "staff_id": "b", "day": "2026-12-15", "start": "15:00", "end": "18:00", "kind": "Teaching", "location": "R1"}],
        })
        res = self.store.publish_month({"month": "2026-12"})
        self.assertEqual(res["weeks_published"], 2)
        self.assertEqual(self.store.week("2026-12-07")["published_revision"], 1)
        self.assertEqual(self.store.week("2026-12-14")["published_revision"], 2)

    def test_copy_month_preview_and_replace_preserves_other_month_boundary(self):
        # Source 2026-12: shift on 2026-12-08
        self.store.save({
            "week_start": "2026-12-07",
            "revision": 0,
            "shifts": [{"id": "d1", "staff_id": "a", "day": "2026-12-08", "start": "15:00", "end": "18:00", "kind": "Teaching", "location": "R1"}],
        })
        self.store.publish({"week_start": "2026-12-07", "revision": 1})

        # Boundary week 2026-12-28 has a December shift (2026-12-29) and a January shift (2027-01-05 is next week; 2027-01-01 is in 2026-12-28!)
        self.store.save({
            "week_start": "2026-12-28",
            "revision": 0,
            "shifts": [{"id": "dec29", "staff_id": "a", "day": "2026-12-29", "start": "15:00", "end": "18:00", "kind": "Teaching", "location": "R1"}],
        })

        prev = self.store.copy_month({"source_month": "2026-12", "target_month": "2027-01", "source_version": "published", "mode": "replace"}, preview=True)
        self.assertTrue(len(prev["shifts"]) >= 1)
        # Preview must not mutate 2027-01
        self.assertEqual(self.store.month_snapshot("2027-01")["shifts"], [])

        res = self.store.copy_month({"source_month": "2026-12", "target_month": "2027-01", "source_version": "published", "mode": "replace"}, preview=False)
        self.assertGreaterEqual(res["weeks_updated"], 1)
        # 2026-12-29 in boundary week must still be preserved!
        dec_shifts = [s["day"] for s in self.store.month_snapshot("2026-12")["shifts"]]
        self.assertIn("2026-12-29", dec_shifts)

    def test_ics_export_respects_staff_privacy(self):
        self.store.save({
            "week_start": "2026-12-07",
            "revision": 0,
            "shifts": [
                {"id": "s1", "staff_id": "a", "day": "2026-12-08", "start": "15:00", "end": "18:00", "kind": "Teaching", "location": "Room 101, North", "notes": "Line1\nLine2"},
                {"id": "s2", "staff_id": "b", "day": "2026-12-09", "start": "15:00", "end": "18:00", "kind": "Reception", "location": "Desk"},
            ],
        })
        self.store.publish({"week_start": "2026-12-07", "revision": 1})

        # Staff 'a' requesting scope_mode='team' still only receives their own shift
        ics_alex = self.as_user("a", manager=False).export_ics(month_str="2026-12", scope_mode="team", centre_name="Kumon Calgary")
        self.assertIn("BEGIN:VCALENDAR", ics_alex)
        self.assertIn("UID:s1@smp-afterschools.org", ics_alex)
        self.assertNotIn("UID:s2@smp-afterschools.org", ics_alex)
        self.assertIn("Room 101\\, North", ics_alex)

        # Manager requesting team sees both
        ics_mgr = self.store.export_ics(month_str="2026-12", scope_mode="team", centre_name="Kumon Calgary")
        self.assertIn("UID:s1@smp-afterschools.org", ics_mgr)
        self.assertIn("UID:s2@smp-afterschools.org", ics_mgr)


class MonthlySchedulingHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data_dir = app.DATA_DIR
        self.orig_db = app.DB
        app.DATA_DIR = Path(self.tmp.name)
        app.DB = app.DATA_DIR / "test_monthly.sqlite3"
        app.init_db()
        with contextlib.closing(app.db()) as conn, conn:
            app.ensure_staff_tables(conn)
            ensure_scheduler_schema(conn)
            self.branch = app.current_branch_id(conn)
            conn.execute(
                "INSERT INTO staff_members (branch_id, staff_name, email, role, role_title, subject, pin, pin_hash, active) VALUES (?, 'Alex Staff', 'alex@m.edu', 'staff', 'TA', 'Math', '1111', ?, 1)",
                (self.branch, app.hash_bcrypt("1111")),
            )
            self.alex_id = str(conn.execute("SELECT id FROM staff_members WHERE email='alex@m.edu'").fetchone()["id"])
            conn.execute(
                "INSERT INTO staff_members (branch_id, staff_name, email, role, role_title, subject, pin, pin_hash, active) VALUES (?, 'Mgr Boss', 'mgr@m.edu', 'office_manager', 'Office Manager', 'Admin', '9000', ?, 1)",
                (self.branch, app.hash_bcrypt("9000")),
            )
            self.mgr_id = str(conn.execute("SELECT id FROM staff_members WHERE email='mgr@m.edu'").fetchone()["id"])
            conn.commit()

    def tearDown(self):
        app.DATA_DIR = self.orig_data_dir
        app.DB = self.orig_db
        gc.collect()
        self.tmp.cleanup()

    def test_http_monthly_publish_and_ics_download(self):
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
                        return resp.status, dict(resp.headers), resp.read().decode("utf-8")
                except HTTPError as err:
                    return err.code, dict(err.headers), err.read().decode("utf-8")

            # Manager saves draft and publishes month
            s_code, _, _ = call("/api/scheduling/draft", mgr_tok, "POST", {
                "week_start": "2026-12-07",
                "revision": 0,
                "shifts": [{"id": "m1", "staff_id": self.alex_id, "day": "2026-12-08", "start": "15:00", "end": "18:00", "kind": "Teaching", "location": "R1"}],
            })
            self.assertEqual(s_code, 200)

            # Staff cannot publish month
            st_code, _, _ = call("/api/scheduling/publish-month", staff_tok, "POST", {"month": "2026-12", "accept_warnings": True})
            self.assertEqual(st_code, 403)

            pub_code, _, pub_body = call("/api/scheduling/publish-month", mgr_tok, "POST", {"month": "2026-12", "accept_warnings": True})
            self.assertEqual(pub_code, 200, pub_body)

            # Staff can read monthly schedule and download .ics
            m_code, _, m_body = call("/api/scheduling/month?month=2026-12", staff_tok)
            self.assertEqual(m_code, 200)
            self.assertEqual(len(json.loads(m_body)["shifts"]), 1)

            def authenticate_office_assistant(handler):
                handler.auth_access = {"role": "Office Assistant", "email": "assistant@m.edu",
                                       "display_name": "School Office"}
                return True

            with patch.object(app.Handler, "require_auth", authenticate_office_assistant), patch.object(app, "SUPABASE_REQUIRE_AUTH", True):
                session_code, _, session = call("/api/staffbase/session?centre=1", "test-centre-token")
                self.assertEqual(session_code, 200)
                self.assertEqual(json.loads(session)["user"]["role"], "office_assistant")
                week_code, _, week = call("/api/scheduling?week_start=2026-12-07", "test-centre-token")
                self.assertEqual(week_code, 200, week)
                self.assertEqual([shift["id"] for shift in json.loads(week)["shifts"]], ["m1"])
                write_code, _, _ = call("/api/scheduling/availability", "test-centre-token", "POST", {
                    "staff_id": self.alex_id, "effective_from": "2026-12-07", "revision": 0, "windows": {},
                })
                self.assertEqual(write_code, 403)

            with contextlib.closing(app.db()) as conn, conn:
                app.ensure_access_tables(conn)
                conn.execute("INSERT INTO users (email,display_name,role) VALUES ('assistant@m.edu','School Office','Office Assistant')")
            status, _, listing = call("/api/scheduling/messages", staff_tok)
            self.assertEqual(status, 200, listing)
            listing = json.loads(listing)
            self.assertEqual(listing["receipts"], [])
            assistant = next(person for person in listing["recipients"] if person["name"] == "School Office")
            from uuid import uuid4
            self.assertEqual(call("/api/scheduling/messages", staff_tok, "POST", {
                "request_id": str(uuid4()), "title": "Room changes", "body": "See the weekly schedule",
                "recipients": [assistant["id"]],
            })[0], 200)
            with patch.object(app.Handler, "require_auth", authenticate_office_assistant), patch.object(app, "SUPABASE_REQUIRE_AUTH", True):
                code, _, payload = call("/api/scheduling?week_start=2026-12-07", "test-centre-token")
                self.assertEqual(code, 200)
                message, = json.loads(payload)["inbox"]
                self.assertEqual(message["title"], "Room changes")
                self.assertEqual(call("/api/scheduling/inbox", "test-centre-token", "POST", {
                    "id": message["id"], "action": "read",
                })[0], 200)
            code, _, payload = call("/api/scheduling/messages", mgr_tok)
            self.assertEqual(code, 200)
            receipt, = json.loads(payload)["receipts"]
            self.assertIsNotNone(receipt["recipients"][0]["read_at"])

            # staffbase snapshot endpoint must succeed with published scheduler_weeks on SQLite
            snap_code, _, snap_body = call("/api/staffbase/data", staff_tok)
            self.assertEqual(snap_code, 200, snap_body)
            self.assertIn("users", json.loads(snap_body))

            ics_code, ics_headers, ics_body = call("/api/scheduling/calendar.ics?month=2026-12", staff_tok)
            self.assertEqual(ics_code, 200)
            self.assertIn("text/calendar", ics_headers.get("Content-Type", ""))
            self.assertIn("BEGIN:VEVENT", ics_body)
            self.assertIn("Teaching Shift", ics_body)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
