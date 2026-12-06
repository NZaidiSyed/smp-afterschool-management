"""Unit and HTTP API integration tests for Excel (.xlsx) and CSV schedule workbook upload."""
import base64
import contextlib
import gc
import io
import json
import sqlite3
import tempfile
import threading
import unittest
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import app
from staff_schedule_import import parse_schedule_workbook
from staff_scheduling import ensure_schema as ensure_scheduler_schema


def _build_synthetic_kumon_xlsx():
    """Create a realistic two-tab .xlsx workbook matching the centre's Kumon Shift Schedule."""
    strings = [
        "TIME", "Tuesday", "Wednesday", "Saturday", "Staff List", "Legend",
        "Teaching Assistant", "Grader", "Training",
        "Maryam N.", "Eman S.", "Nicole C.",
        "Maryam        3:30-7:30 pm",
        "Eman             5:00-7:00 pm",
        "Maryam              10-2",
        "....                  5:00-7:00 pm",
        "Nicole                  10:30-1:30",
    ]
    idx = {s: i for i, s in enumerate(strings)}

    def s_cell(ref, text, style="0"):
        return f'<c r="{ref}" t="s" s="{style}"><v>{idx[text]}</v></c>'

    # Styles: 0=none, 1=green (FFD9EAD3 Teaching Assistant), 2=blue (FFC9DAF8 Grader), 3=legend blue (FFCFE2F3)
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fills count="6">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFD9EAD3"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFC9DAF8"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFCFE2F3"/></patternFill></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFF4CCCC"/></patternFill></fill>'
        '</fills>'
        '<cellXfs count="5">'
        '<xf fillId="0"/><xf fillId="2"/><xf fillId="3"/><xf fillId="4"/><xf fillId="5"/>'
        '</cellXfs></styleSheet>'
    )
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{s}</t></si>" for s in strings)
        + "</sst>"
    )
    sheet1_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="2">'
        + s_cell("A2", "TIME") + s_cell("B2", "Tuesday") + s_cell("E2", "Wednesday")
        + s_cell("G2", "TIME") + s_cell("H2", "Saturday") + s_cell("K2", "Staff List") + s_cell("L2", "Legend")
        + "</row>"
        '<row r="3">'
        + '<c r="A3"><v>0.1458333333</v></c>'
        + s_cell("B3", "Maryam        3:30-7:30 pm", "1")
        + s_cell("H3", "Maryam              10-2", "1")
        + s_cell("K3", "Maryam N.", "1")
        + '<c r="L3" s="1"/>' + s_cell("M3", "Teaching Assistant")
        + "</row>"
        '<row r="4">'
        + s_cell("E4", "Eman             5:00-7:00 pm", "2")
        + s_cell("I4", "Nicole                  10:30-1:30", "1")
        + s_cell("K4", "Eman S.", "2")
        + '<c r="L4" s="3"/>' + s_cell("M4", "Grader")
        + "</row>"
        '<row r="5">'
        + s_cell("B5", "....                  5:00-7:00 pm", "1")
        + s_cell("K5", "Nicole C.", "1")
        + '<c r="L5" s="4"/>' + s_cell("M5", "Training")
        + "</row>"
        "</sheetData></worksheet>"
    )
    sheet2_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        '<row r="2">'
        + s_cell("A2", "TIME") + s_cell("B2", "Tuesday")
        + s_cell("E2", "TIME") + s_cell("F2", "Saturday") + s_cell("I2", "Staff List")
        + "</row>"
        '<row r="3">'
        + s_cell("B3", "Maryam        3:30-7:30 pm", "1")
        + s_cell("F3", "Nicole                  10:30-1:30", "1")
        + s_cell("I3", "Maryam N.") + s_cell("I4", "Nicole C.")
        + "</row>"
        "</sheetData></worksheet>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets>'
        '<sheet name="Dec 1-5" sheetId="1" r:id="rId1"/>'
        '<sheet name="Dec 8-12" sheetId="2" r:id="rId2"/>'
        '</sheets></workbook>'
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
        '</Relationships>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        zf.writestr("xl/sharedStrings.xml", shared_xml)
        zf.writestr("xl/styles.xml", styles_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1_xml)
        zf.writestr("xl/worksheets/sheet2.xml", sheet2_xml)
    return buf.getvalue()


class ScheduleImportUnitTests(unittest.TestCase):
    def test_kumon_multi_tab_xlsx_parses_dates_roles_times_and_placeholders(self):
        xlsx = _build_synthetic_kumon_xlsx()
        existing = [{"id": "existing-1", "name": "Maryam N.", "role": "staff", "active": True}]
        res = parse_schedule_workbook(
            xlsx,
            "Kumon_Shift_Schedule_December_2026.xlsx",
            existing_staff=existing,
        )
        self.assertEqual(res["inferred_month"], "2026-12")
        self.assertEqual(res["total_shifts"], 6)
        self.assertEqual(len(res["placeholders_skipped"]), 1)
        self.assertEqual([w["week_start"] for w in res["weeks"]], ["2026-11-30", "2026-12-07"])
        self.assertEqual([s["name"] for s in res["matched_staff"]], ["Maryam N."])
        self.assertEqual([s["name"] for s in res["new_staff"]], ["Eman S.", "Nicole C."])
        eman_meta = next(s for s in res["new_staff"] if s["name"] == "Eman S.")
        self.assertEqual(eman_meta["role_title"], "Grader")
        self.assertEqual(eman_meta["default_pin"], "1111")

        wk1 = res["weeks"][0]["shifts"]
        sat_nicole = next(s for s in wk1 if s["name"] == "Nicole C.")
        self.assertEqual((sat_nicole["day"], sat_nicole["start"], sat_nicole["end"]), ("2026-12-05", "10:30", "13:30"))
        wed_eman = next(s for s in wk1 if s["name"] == "Eman S.")
        self.assertEqual((wed_eman["day"], wed_eman["start"], wed_eman["end"], wed_eman["kind"]), ("2026-12-02", "17:00", "19:00", "Grader"))

    def test_csv_stacked_and_flat_formats(self):
        stacked_csv = (
            "TIME,Tuesday,,Wednesday,,TIME,Saturday,Staff List\n"
            "3:30,Maryam 3:30-7:30 pm,,Eman 5:00-7:00 pm,,10:00,Maryam 10-2,Maryam N.\n"
            "4:00,.... 4:00-6:00 pm,,,,,Nicole 11-2,Eman S.\n"
            "TIME,Tuesday,,Wednesday,,TIME,Saturday,Staff List\n"
            "3:30,Nicole 3:30-7:30 pm,,,,,,,\n"
        ).encode("utf-8")
        res = parse_schedule_workbook(stacked_csv, "dec.csv", existing_staff=[], target_month="2026-12")
        self.assertEqual(res["total_shifts"], 5)
        self.assertEqual([w["week_start"] for w in res["weeks"]], ["2026-11-30", "2026-12-07"])

        flat_csv = (
            "Staff Name,Date,Start,End,Type,Location\n"
            "Alice P.,2026-12-08,3:30pm,7:30pm,Teaching,Room 1\n"
        ).encode("utf-8")
        flat_res = parse_schedule_workbook(flat_csv, "flat.csv", existing_staff=[])
        self.assertEqual(flat_res["total_shifts"], 1)
        self.assertEqual(flat_res["weeks"][0]["shifts"][0]["start"], "15:30")
        self.assertEqual(flat_res["weeks"][0]["shifts"][0]["end"], "19:30")


class ScheduleImportHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_data_dir = app.DATA_DIR
        self.orig_db = app.DB
        app.DATA_DIR = Path(self.tmp.name)
        app.DB = app.DATA_DIR / "test_import.sqlite3"
        app.init_db()
        with contextlib.closing(app.db()) as conn, conn:
            app.ensure_staff_tables(conn)
            ensure_scheduler_schema(conn)
            self.branch = app.current_branch_id(conn)
            conn.execute(
                "INSERT INTO staff_members (branch_id, staff_name, email, role, role_title, subject, pin, pin_hash, active) VALUES (?, 'Maryam N.', 'maryam@m.edu', 'staff', 'Teaching Assistant', 'All', '2468', ?, 1)",
                (self.branch, app.hash_bcrypt("2468")),
            )
            self.maryam_id = str(conn.execute("SELECT id FROM staff_members WHERE email='maryam@m.edu'").fetchone()["id"])
            conn.execute(
                "INSERT INTO staff_members (branch_id, staff_name, email, role, role_title, subject, pin, pin_hash, active) VALUES (?, 'Center Admin', 'admin@m.edu', 'office_manager', 'Office Manager', 'Admin', '9000', ?, 1)",
                (self.branch, app.hash_bcrypt("9000")),
            )
            self.mgr_id = str(conn.execute("SELECT id FROM staff_members WHERE email='admin@m.edu'").fetchone()["id"])
            conn.commit()

    def tearDown(self):
        app.DATA_DIR = self.orig_data_dir
        app.DB = self.orig_db
        gc.collect()
        self.tmp.cleanup()

    def test_http_import_creates_new_staff_with_pin_1111_and_saves_month_drafts(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            mgr_tok = app.sign_jwt({"staffId": self.mgr_id})
            staff_tok = app.sign_jwt({"staffId": self.maryam_id})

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
                    with urlopen(req, timeout=8) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except HTTPError as err:
                    return err.code, json.loads(err.read().decode("utf-8"))

            file_b64 = base64.b64encode(_build_synthetic_kumon_xlsx()).decode("ascii")

            # Non-manager gets 403
            denied_code, _ = call("/api/scheduling/import-preview", staff_tok, "POST", {
                "filename": "Kumon_Shift_Schedule_December_2026.xlsx",
                "file_b64": file_b64,
            })
            self.assertEqual(denied_code, 403)

            # Preview does NOT create staff yet
            prev_code, prev = call("/api/scheduling/import-preview", mgr_tok, "POST", {
                "filename": "Kumon_Shift_Schedule_December_2026.xlsx",
                "file_b64": file_b64,
            })
            self.assertEqual(prev_code, 200, prev)
            self.assertEqual(prev["total_shifts"], 6)
            self.assertEqual(len(prev["new_staff"]), 2)
            with contextlib.closing(app.db()) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM staff_members").fetchone()[0], 2)

            # Import creates Eman S. and Nicole C. with PIN 1111 + saves 2 week drafts
            imp_code, imp = call("/api/scheduling/import", mgr_tok, "POST", {
                "filename": "Kumon_Shift_Schedule_December_2026.xlsx",
                "file_b64": file_b64,
                "mode": "merge",
                "create_missing_staff": True,
                "auto_availability": True,
            })
            self.assertEqual(imp_code, 200, imp)
            self.assertEqual(imp["weeks_updated"], 2)
            self.assertEqual(imp["shifts_imported"], 6)
            self.assertEqual(len(imp["created_staff"]), 2)
            nicole = next(s for s in imp["created_staff"] if s["name"] == "Nicole C.")
            self.assertEqual(nicole["pin"], "1111")

            # Newly created staff can actually sign in with PIN 1111!
            pin_code, pin_res = call("/api/staffbase/auth/pin", method="POST", body={"staffId": nicole["id"], "pin": "1111"})
            self.assertEqual(pin_code, 200, pin_res)
            self.assertTrue(pin_res["ok"])

            # Re-importing same file in merge mode creates 0 duplicate staff & 0 duplicate shifts
            re_code, re_imp = call("/api/scheduling/import", mgr_tok, "POST", {
                "filename": "Kumon_Shift_Schedule_December_2026.xlsx",
                "file_b64": file_b64,
                "mode": "merge",
            })
            self.assertEqual(re_code, 200, re_imp)
            self.assertEqual(re_imp["created_staff"], [])
            self.assertEqual(re_imp["shifts_imported"], 0)

            # Publish month works cleanly and staff can read their schedule
            pub_code, pub = call("/api/scheduling/publish-month", mgr_tok, "POST", {"month": "2026-12", "accept_warnings": True})
            self.assertEqual(pub_code, 200, pub)
            m_code, month_res = call("/api/scheduling/month?month=2026-12", mgr_tok)
            self.assertEqual(m_code, 200)
            self.assertEqual(len(month_res["shifts"]), 6)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
