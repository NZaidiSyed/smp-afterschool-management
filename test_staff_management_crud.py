"""HTTP integration tests for Staff Management CRUD (/api/staffbase/staff) & role enforcement."""
import contextlib
import gc
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import app
from staff_scheduling import ensure_schema as ensure_scheduler_schema


class StaffManagementCrudTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data_dir = app.DATA_DIR
        self.orig_db = app.DB
        app.DATA_DIR = Path(self.tmp.name)
        app.DB = app.DATA_DIR / "test_staff_crud.sqlite3"
        app.init_db()
        with contextlib.closing(app.db()) as conn, conn:
            app.ensure_staff_tables(conn)
            ensure_scheduler_schema(conn)
            self.branch = app.current_branch_id(conn)
            org = conn.execute("SELECT organization_id FROM branches WHERE id=?", (self.branch,)).fetchone()["organization_id"]
            conn.execute("INSERT INTO branches (organization_id, name, slug) VALUES (?, 'Other Branch', 'other-branch')", (org,))
            self.other_branch = conn.execute("SELECT id FROM branches WHERE name='Other Branch'").fetchone()["id"]

            conn.execute(
                "INSERT INTO staff_members (branch_id, staff_name, email, role, role_title, subject, pin, pin_hash, active) VALUES (?, 'Owner Boss', 'owner@m.edu', 'principal_owner', 'Owner', 'Admin', '0000', ?, 1)",
                (self.branch, app.hash_bcrypt("0000")),
            )
            self.owner_id = str(conn.execute("SELECT id FROM staff_members WHERE email='owner@m.edu'").fetchone()["id"])

            conn.execute(
                "INSERT INTO staff_members (branch_id, staff_name, email, role, role_title, subject, pin, pin_hash, active) VALUES (?, 'Mgr Boss', 'mgr@m.edu', 'office_manager', 'Office Manager', 'Admin', '9000', ?, 1)",
                (self.branch, app.hash_bcrypt("9000")),
            )
            self.mgr_id = str(conn.execute("SELECT id FROM staff_members WHERE email='mgr@m.edu'").fetchone()["id"])

            conn.execute(
                "INSERT INTO staff_members (branch_id, staff_name, email, role, role_title, subject, pin, pin_hash, active) VALUES (?, 'Alex Staff', 'alex@m.edu', 'staff', 'Teaching Assistant', 'Math', '1111', ?, 1)",
                (self.branch, app.hash_bcrypt("1111")),
            )
            self.staff_id = str(conn.execute("SELECT id FROM staff_members WHERE email='alex@m.edu'").fetchone()["id"])

            conn.execute(
                "INSERT INTO staff_members (branch_id, staff_name, email, role, role_title, subject, pin, pin_hash, active) VALUES (?, 'Other Branch Staff', 'other@b2.edu', 'staff', 'TA', 'Math', '2222', ?, 1)",
                (self.other_branch, app.hash_bcrypt("2222")),
            )
            self.other_id = str(conn.execute("SELECT id FROM staff_members WHERE email='other@b2.edu'").fetchone()["id"])
            conn.commit()

    def tearDown(self):
        app.DATA_DIR = self.orig_data_dir
        app.DB = self.orig_db
        gc.collect()
        self.tmp.cleanup()

    def test_office_manager_and_owner_staff_crud_and_permissions(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            owner_tok = app.sign_jwt({"staffId": self.owner_id})
            mgr_tok = app.sign_jwt({"staffId": self.mgr_id})
            staff_tok = app.sign_jwt({"staffId": self.staff_id})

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
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except HTTPError as err:
                    return err.code, json.loads(err.read().decode("utf-8"))

            # Unauthenticated & regular staff rejected
            self.assertEqual(call("/api/staffbase/staff", method="POST", body={"name": "X", "email": "x@x.edu", "pin": "1234"})[0], 401)
            self.assertEqual(call("/api/staffbase/staff", staff_tok, "POST", {"name": "X", "email": "x@x.edu", "pin": "1234"})[0], 403)
            self.assertEqual(call(f"/api/staffbase/staff/{self.staff_id}", staff_tok)[0], 403)

            # Office Manager adds new staff with phone & exact role
            c_code, c_res = call("/api/staffbase/staff", mgr_tok, "POST", {
                "name": "Maya Patel",
                "email": "maya@kumon.org",
                "pin": "4321",
                "role": "office_assistant",
                "dept": "Mathematics",
                "pos": "Grader",
                "phone": "403-555-0199",
            })
            self.assertEqual(c_code, 200, c_res)
            maya_id = c_res["id"]
            self.assertEqual(c_res["user"]["role"], "office_assistant")
            self.assertEqual(c_res["user"]["phone"], "403-555-0199")
            self.assertTrue(c_res["user"]["has_pin"])

            # Office Manager cannot create administrator or set password
            adm_code, _ = call("/api/staffbase/staff", mgr_tok, "POST", {
                "name": "Bad Admin",
                "email": "bad@kumon.org",
                "pin": "5678",
                "role": "administrator",
            })
            self.assertEqual(adm_code, 403)

            # Office Manager reads and edits Maya's profile & resets PIN -> verify PIN login works!
            g_code, g_res = call(f"/api/staffbase/staff/{maya_id}", mgr_tok)
            self.assertEqual(g_code, 200, g_res)
            self.assertEqual(g_res["user"]["email"], "maya@kumon.org")

            u_code, u_res = call(f"/api/staffbase/staff/{maya_id}", mgr_tok, "PUT", {
                "name": "Maya Patel-Shah",
                "email": "maya.shah@kumon.org",
                "role": "staff",
                "dept": "Reading",
                "pos": "Teaching Assistant",
                "phone": "403-555-0200",
                "pin": "7890",
                "active": True,
            })
            self.assertEqual(u_code, 200, u_res)
            self.assertEqual(u_res["user"]["name"], "Maya Patel-Shah")
            self.assertEqual(u_res["user"]["phone"], "403-555-0200")

            pin_code, _ = call("/api/staffbase/auth/pin", method="POST", body={"staffId": str(maya_id), "pin": "7890"})
            self.assertEqual(pin_code, 200)

            # Office Manager cannot edit Owner account or promote staff to Owner
            self.assertEqual(call(f"/api/staffbase/staff/{self.owner_id}", mgr_tok, "PUT", {
                "name": "Owner Boss", "email": "owner@m.edu", "role": "principal_owner"
            })[0], 403)

            # Owner CAN edit Administrator role & password
            adm2_code, adm2_res = call("/api/staffbase/staff", owner_tok, "POST", {
                "name": "Vice Admin",
                "email": "vice@kumon.org",
                "pin": "3456",
                "password": "StrongPassword2026",
                "role": "administrator",
                "dept": "Administration",
                "pos": "Center Director",
            })
            self.assertEqual(adm2_code, 200, adm2_res)
            self.assertEqual(adm2_res["user"]["role"], "administrator")

            # Cross-branch isolation: cannot read or delete other branch staff
            self.assertEqual(call(f"/api/staffbase/staff/{self.other_id}", owner_tok)[0], 404)
            self.assertEqual(call(f"/api/staffbase/staff/{self.other_id}", owner_tok, "DELETE")[0], 404)

            # Office Manager can deactivate & delete non-admin staff in same branch, and cannot delete self
            self.assertEqual(call(f"/api/staffbase/staff/{self.mgr_id}", mgr_tok, "DELETE")[0], 400)
            self.assertEqual(call(f"/api/staffbase/staff/{maya_id}", mgr_tok, "DELETE")[0], 200)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
