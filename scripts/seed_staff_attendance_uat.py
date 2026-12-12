"""Synthetic staff, schedules, and punches for isolated Staff Check-In & Attendance UAT."""
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
from staff_attendance import ensure_schema as ensure_staff_attendance_schema
from staff_scheduling import Scheduler, ensure_schema as ensure_scheduler_schema


def main():
    if app.PG_MODE or app.SUPABASE_REQUIRE_AUTH or "uat" not in str(app.DATA_DIR).lower():
        raise SystemExit("Use a dedicated local UAT SQLite directory without production authentication.")

    with app.db() as conn:
        app.ensure_staff_tables(conn)
        ensure_scheduler_schema(conn)
        ensure_staff_attendance_schema(conn)
        branch = app.current_branch_id(conn)
        scope = f"local:{branch}"

        accounts = [
            ("Attendance UAT Owner", "owner@attendance.uat", "principal_owner", "Administration", "9010"),
            ("Attendance UAT Manager", "manager@attendance.uat", "office_manager", "Administration", "9000"),
            ("Attendance UAT Alex", "alex@attendance.uat", "staff", "Math", "1111"),
            ("Attendance UAT Jamie", "jamie@attendance.uat", "staff", "Reading", "2222"),
            ("Attendance UAT Taylor", "taylor@attendance.uat", "staff", "Administration", "3333"),
        ]
        for name, email, role, subject, pin in accounts:
            existing = conn.execute("SELECT id FROM staff_members WHERE email=?", (email,)).fetchone()
            if not existing:
                conn.execute(
                    """
                    INSERT INTO staff_members
                        (branch_id, staff_name, email, role, role_title, subject, pin, pin_hash, active, password_hash)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        branch,
                        name,
                        email,
                        role,
                        "Office Manager" if role == "office_manager" else "Teaching Assistant",
                        subject,
                        pin,
                        app.hash_bcrypt(pin),
                        app.hash_bcrypt("UatAttendance2026!"),
                    ),
                )

        members = conn.execute("SELECT * FROM staff_members WHERE branch_id=?", (branch,)).fetchall()
        staff = [{"id": str(r["id"]), "name": r["staff_name"], "active": bool(r["active"])} for r in members]
        store = Scheduler(conn, scope, staff, "uat-fixture", manager=True)
        for person in staff:
            if not store.q("SELECT staff_id FROM scheduler_availability WHERE scope=? AND staff_id=?", (scope, person["id"])).fetchone():
                store.availability({
                    "staff_id": person["id"],
                    "effective_from": "2026-01-01",
                    "revision": 0,
                    "windows": {str(d): [{"start": "08:00", "end": "21:00"}] for d in range(7)},
                })

        today = date.today()
        monday = today - timedelta(days=today.weekday() + 7)
        week_str = monday.isoformat()
        row = store.week(week_str)
        alex = next(p for p in staff if p["name"] == "Attendance UAT Alex")
        jamie = next(p for p in staff if p["name"] == "Attendance UAT Jamie")
        taylor = next(p for p in staff if p["name"] == "Attendance UAT Taylor")

        if not row["revision"]:
            shifts = [
                {"staff_id": alex["id"], "day": (monday + timedelta(days=1)).isoformat(), "start": "15:00", "end": "19:00", "kind": "Teaching", "location": "Room 101"},
                {"staff_id": jamie["id"], "day": (monday + timedelta(days=2)).isoformat(), "start": "15:00", "end": "18:30", "kind": "Teaching", "location": "Room 102"},
                {"staff_id": taylor["id"], "day": (monday + timedelta(days=2)).isoformat(), "start": "14:30", "end": "18:00", "kind": "Reception", "location": "Front Desk"},
                {"staff_id": taylor["id"], "day": (monday + timedelta(days=3)).isoformat(), "start": "14:30", "end": "18:00", "kind": "Reception", "location": "Front Desk"},
            ]
            store.save({"week_start": week_str, "revision": 0, "shifts": shifts})
            store.publish({"week_start": week_str, "revision": 1})

        existing_punches = conn.execute("SELECT COUNT(*) AS cnt FROM staff_shift_punches WHERE branch_id=?", (branch,)).fetchone()["cnt"]
        if not existing_punches:
            yesterday = (monday + timedelta(days=2)).isoformat()
            two_days_ago = (monday + timedelta(days=1)).isoformat()
            # Alex: clean verified punch 2 days ago
            conn.execute(
                """
                INSERT INTO staff_shift_punches
                    (branch_id, staff_id, punch_date, clock_in, clock_out, duration_hours, source, notes, gps_ok, distance_m, approval_status)
                VALUES (?, ?, ?, '15:00', '19:00', 4.0, 'mobile', 'GPS verified (35m)', 1, 35, 'verified')
                """,
                (branch, int(alex["id"]), two_days_ago),
            )
            # Jamie: pending GPS review punch yesterday (arrived 15:12 -> late >5m + outside geofence)
            conn.execute(
                """
                INSERT INTO staff_shift_punches
                    (branch_id, staff_id, punch_date, clock_in, clock_out, duration_hours, source, notes, gps_ok, distance_m, override_reason, approval_status)
                VALUES (?, ?, ?, '15:12', '18:30', 3.3, 'mobile', 'Pending review: Weak indoor GPS signal', 0, 420, 'Weak indoor GPS signal', 'pending')
                """,
                (branch, int(jamie["id"]), yesterday),
            )
            # Taylor: open punch from yesterday (missed clock-out)
            conn.execute(
                """
                INSERT INTO staff_shift_punches
                    (branch_id, staff_id, punch_date, clock_in, clock_out, duration_hours, source, notes, gps_ok, distance_m, approval_status)
                VALUES (?, ?, ?, '14:30', NULL, 0, 'mobile', 'GPS verified (22m)', 1, 22, 'verified')
                """,
                (branch, int(taylor["id"]), yesterday),
            )

        conn.execute("UPDATE staff_members SET hourly_rate=24 WHERE email IN ('alex@attendance.uat', 'jamie@attendance.uat', 'taylor@attendance.uat') AND hourly_rate=0")
        conn.commit()

    print("Prepared Staff Check-In & Attendance UAT database (Production is untouched).")
    print(f"Payroll review period: {week_str} through {(monday + timedelta(days=6)).isoformat()} (Last week)")
    print("Owner login: owner@attendance.uat / UatAttendance2026!")
    print("Manager login: manager@attendance.uat / UatAttendance2026!")
    print("Staff PIN logins: Alex (PIN 1111) | Jamie (PIN 2222) | Taylor (PIN 3333)")


if __name__ == "__main__":
    main()
