"""Staff check-in/check-out, geofence verification, and scheduled-vs-actual attendance ledger."""
import csv
import hashlib
import io
import json
import math
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_TIMEZONE = "America/Edmonton"


class StaffAttendanceError(ValueError):
    status = 400


class StaffAttendanceConflict(StaffAttendanceError):
    status = 409


class StaffAttendanceDenied(StaffAttendanceError):
    status = 403


def _q(conn, sql, args=(), pg=False):
    return conn.execute(sql.replace("?", "%s") if pg else sql, args)


def _row(r):
    return dict(r) if r is not None else None


def _zone(tz_name):
    try:
        return ZoneInfo(str(tz_name or DEFAULT_TIMEZONE))
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TIMEZONE)


def haversine_meters(lat1, lng1, lat2, lng2):
    """Return distance in metres between two WGS84 coordinates."""
    r = 6371000.0
    p1 = math.radians(float(lat1))
    p2 = math.radians(float(lat2))
    dp = math.radians(float(lat2) - float(lat1))
    dl = math.radians(float(lng2) - float(lng1))
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return round(r * 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a)))


def parse_punch_dt(raw_value, punch_date_str, tz_name=DEFAULT_TIMEZONE):
    """Parse ISO timestamps or legacy HH:MM / 12h strings into centre-local aware datetimes."""
    if not raw_value:
        return None
    text = str(raw_value).strip()
    if not text:
        return None
    z = _zone(tz_name)
    # Try ISO timestamp first
    if "T" in text or (len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-"):
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=z)
            return dt.astimezone(z)
        except ValueError:
            pass
    # Legacy time-only strings combined with punch_date
    try:
        day = date.fromisoformat(str(punch_date_str)[:10])
    except ValueError:
        return None
    for fmt in ("%I:%M %p", "%I:%M%p", "%H:%M:%S", "%H:%M"):
        try:
            parsed_t = datetime.strptime(text.upper(), fmt).time()
            return datetime.combine(day, parsed_t, tzinfo=z)
        except ValueError:
            continue
    return None


def format_local_time(dt):
    if dt is None:
        return None
    return dt.strftime("%I:%M %p").lstrip("0")


def format_hhmm(dt):
    if dt is None:
        return ""
    return dt.strftime("%H:%M")


def parse_hhmm(value):
    text = str(value or "").strip()
    parts = text.split(":")
    if len(parts) != 2:
        raise StaffAttendanceError("Use valid HH:MM time (24-hour format).")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise StaffAttendanceError("Use valid HH:MM time (24-hour format).")
    return time(hour, minute)


def _minutes_between_hhmm(start_hhmm, end_hhmm, break_minutes=0):
    try:
        sh, sm = map(int, str(start_hhmm).split(":")[:2])
        eh, em = map(int, str(end_hhmm).split(":")[:2])
    except (ValueError, TypeError):
        return 0
    diff = (eh * 60 + em) - (sh * 60 + sm) - int(break_minutes or 0)
    return max(0, diff)


def ensure_schema(conn, pg=False):
    """Add attendance tracking columns and persistent timesheet approvals safely."""
    punch_cols = [
        ("gps_ok", "BOOLEAN NOT NULL DEFAULT TRUE" if pg else "INTEGER NOT NULL DEFAULT 1"),
        ("lat", "DOUBLE PRECISION" if pg else "REAL"),
        ("lng", "DOUBLE PRECISION" if pg else "REAL"),
        ("distance_m", "INTEGER"),
        ("override_reason", "TEXT NOT NULL DEFAULT ''"),
        ("approval_status", "TEXT NOT NULL DEFAULT 'verified'"),
        ("approved_by", "TEXT NOT NULL DEFAULT ''"),
        ("approved_at", "TEXT NOT NULL DEFAULT ''"),
        ("edited_by", "TEXT NOT NULL DEFAULT ''"),
        ("edited_at", "TEXT NOT NULL DEFAULT ''"),
    ]
    if pg:
        for col, col_def in punch_cols:
            conn.execute(f"ALTER TABLE public.staff_shift_punches ADD COLUMN IF NOT EXISTS {col} {col_def}")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS public.staff_timesheet_approvals (
                scope TEXT NOT NULL,
                period_start TEXT NOT NULL,
                period_end TEXT NOT NULL,
                staff_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                approved_by TEXT NOT NULL DEFAULT '',
                approved_at TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (scope, period_start, period_end, staff_id)
            )
            """
        )
        conn.execute("ALTER TABLE public.staff_timesheet_approvals ADD COLUMN IF NOT EXISTS reviewed_digest TEXT NOT NULL DEFAULT ''")
        roles = {
            r["rolname"]
            for r in conn.execute("SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated')").fetchall()
        }
        conn.execute("ALTER TABLE public.staff_timesheet_approvals ENABLE ROW LEVEL SECURITY")
        conn.execute("REVOKE ALL ON TABLE public.staff_timesheet_approvals FROM PUBLIC")
        for role in sorted(roles):
            conn.execute(f"REVOKE ALL ON TABLE public.staff_timesheet_approvals FROM {role}")
    else:
        existing = {r["name"] for r in conn.execute("PRAGMA table_info(staff_shift_punches)").fetchall()}
        for col, col_def in punch_cols:
            if col not in existing:
                conn.execute(f"ALTER TABLE staff_shift_punches ADD COLUMN {col} {col_def}")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS staff_timesheet_approvals (
                scope TEXT NOT NULL,
                period_start TEXT NOT NULL,
                period_end TEXT NOT NULL,
                staff_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                approved_by TEXT NOT NULL DEFAULT '',
                approved_at TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (scope, period_start, period_end, staff_id)
            )
            """
        )

        approval_cols = {r["name"] for r in conn.execute("PRAGMA table_info(staff_timesheet_approvals)")}
        if "reviewed_digest" not in approval_cols:
            conn.execute("ALTER TABLE staff_timesheet_approvals ADD COLUMN reviewed_digest TEXT NOT NULL DEFAULT ''")


def _branch_filter_sql(pg=False, branch_id=None, org_id=None, alias=""):
    prefix = f"{alias}." if alias else ""
    clauses = []
    args = []
    if pg and org_id is not None:
        clauses.append(f"{prefix}organization_id=?")
        args.append(org_id)
    if branch_id is not None:
        clauses.append(f"({prefix}branch_id=? OR {prefix}branch_id IS NULL)")
        args.append(branch_id)
    return (" AND ".join(clauses) if clauses else "1=1"), tuple(args)


def _normalize_punch_row(row, tz_name, staff_name=""):
    d = dict(row)
    pdate = str(d.get("punch_date") or "")[:10]
    dt_in = parse_punch_dt(d.get("clock_in"), pdate, tz_name)
    dt_out = parse_punch_dt(d.get("clock_out"), pdate, tz_name)
    duration_minutes = None
    duration_hours = float(d.get("duration_hours") or 0.0)
    if dt_in and dt_out:
        if dt_out < dt_in:
            dt_out = dt_out + timedelta(days=1)
        duration_minutes = max(0, round((dt_out - dt_in).total_seconds() / 60.0))
        duration_hours = round(duration_minutes / 60.0, 2)
    raw_gps = d.get("gps_ok")
    if raw_gps is None:
        raw_gps = d.get("gpsok")
    gps_ok = True if raw_gps is None else bool(raw_gps)
    approval_status = str(d.get("approval_status") or ("verified" if gps_ok else "pending"))
    return {
        "id": str(d["id"]),
        "staffId": str(d["staff_id"]),
        "staffName": staff_name,
        "date": pdate,
        "clockIn": format_local_time(dt_in),
        "clockOut": format_local_time(dt_out),
        "clockInHHMM": format_hhmm(dt_in),
        "clockOutHHMM": format_hhmm(dt_out),
        "clockInISO": dt_in.isoformat() if dt_in else None,
        "clockOutISO": dt_out.isoformat() if dt_out else None,
        "status": "out" if dt_out else ("in" if dt_in else "none"),
        "durationMinutes": duration_minutes,
        "durationHours": duration_hours,
        "gpsOK": gps_ok,
        "distanceM": d.get("distance_m"),
        "lat": d.get("lat"),
        "lng": d.get("lng"),
        "source": d.get("source") or "mobile",
        "notes": d.get("notes") or "",
        "overrideReason": d.get("override_reason") or "",
        "approvalStatus": approval_status,
        "approvedBy": d.get("approved_by") or "",
        "approvedAt": d.get("approved_at") or "",
        "editedBy": d.get("edited_by") or "",
        "editedAt": d.get("edited_at") or "",
    }


def _evaluate_location(school, lat, lng, client_ip, authorized_ip, override_reason, is_manager):
    """Verify GPS geofence or centre Wi-Fi IP; require reason for staff exceptions."""
    reason = str(override_reason or "").strip()
    dist = None
    within_geofence = False
    radius = int(school.get("radius") or 300)
    school_lat = school.get("lat")
    school_lng = school.get("lng")

    if lat is not None and lng is not None and school_lat is not None and school_lng is not None:
        try:
            dist = haversine_meters(lat, lng, school_lat, school_lng)
            within_geofence = dist <= radius
        except (TypeError, ValueError):
            dist = None

    wifi_ok = bool(authorized_ip and client_ip and client_ip == authorized_ip)
    if within_geofence or wifi_ok:
        return {
            "gps_ok": True,
            "distance_m": dist,
            "approval_status": "verified",
            "override_reason": reason,
            "note": f"GPS verified ({dist}m)" if within_geofence and dist is not None else "Centre Wi-Fi verified",
        }

    if is_manager:
        return {
            "gps_ok": False,
            "distance_m": dist,
            "approval_status": "approved",
            "override_reason": reason or "Manager override",
            "note": reason or "Manager override",
        }

    if not reason:
        if dist is not None:
            raise StaffAttendanceDenied(
                f"You are {dist}m from the centre (limit: {radius}m). Enter a reason to submit for manager review."
            )
        raise StaffAttendanceDenied(
            "Location could not be verified. Enable GPS or enter a reason to submit for manager review."
        )

    return {
        "gps_ok": False,
        "distance_m": dist,
        "approval_status": "pending",
        "override_reason": reason,
        "note": f"Pending review: {reason}",
    }


def record_punch(
    conn,
    *,
    pg=False,
    org_id=None,
    branch_id=None,
    tz_name=DEFAULT_TIMEZONE,
    school=None,
    target_staff_id,
    action,
    actor,
    is_manager=False,
    lat=None,
    lng=None,
    override_reason="",
    source="mobile",
    client_ip=None,
    authorized_ip="",
    now=None,
):
    """Record a clock-in or clock-out punch with server timestamps and geofence evaluation."""
    ensure_schema(conn, pg=pg)
    action = str(action or "").strip().lower()
    if action not in {"in", "out"}:
        raise StaffAttendanceError("Action must be 'in' or 'out'.")

    z = _zone(tz_name)
    current_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    local_now = current_utc.astimezone(z)
    today_str = local_now.date().isoformat()
    yesterday_str = (local_now.date() - timedelta(days=1)).isoformat()
    now_iso = current_utc.isoformat()

    staff_table = "public.staff_members" if pg else "staff_members"
    b_sql, b_args = _branch_filter_sql(pg=pg, branch_id=branch_id, org_id=org_id)
    staff_key = str(target_staff_id) if pg else int(target_staff_id)
    member = _row(_q(conn, f"SELECT id, staff_name, active FROM {staff_table} WHERE id=? AND {b_sql}", (staff_key, *b_args), pg=pg).fetchone())
    if not member or not bool(member.get("active", 1)):
        raise StaffAttendanceError("Staff member not found or inactive.")

    punch_table = "public.staff_shift_punches" if pg else "staff_shift_punches"
    pb_sql, pb_args = _branch_filter_sql(pg=pg, branch_id=branch_id, org_id=org_id)

    loc = _evaluate_location(
        school or {},
        lat,
        lng,
        client_ip,
        authorized_ip,
        override_reason,
        is_manager,
    )

    # Check if there is an open punch today (or overnight from yesterday)
    open_row = _row(
        _q(
            conn,
            f"""
            SELECT * FROM {punch_table}
            WHERE staff_id=? AND {pb_sql} AND clock_in IS NOT NULL AND (clock_out IS NULL OR clock_out = '')
              AND punch_date >= ?
            ORDER BY punch_date DESC, id DESC LIMIT 1
            """,
            (staff_key, *pb_args, yesterday_str),
            pg=pg,
        ).fetchone()
    )

    if action == "in":
        if open_row and str(open_row.get("punch_date"))[:10] == today_str:
            raise StaffAttendanceConflict("Already clocked in for an active shift. Clock out first.")
        if pg:
            row = _row(
                _q(
                    conn,
                    """
                    INSERT INTO public.staff_shift_punches
                        (organization_id, branch_id, staff_id, punch_date, clock_in, duration_hours,
                         source, notes, gps_ok, lat, lng, distance_m, override_reason, approval_status,
                         approved_by, approved_at)
                    VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    RETURNING *
                    """,
                    (
                        org_id,
                        branch_id,
                        staff_key,
                        today_str,
                        now_iso,
                        source,
                        loc["note"],
                        loc["gps_ok"],
                        lat,
                        lng,
                        loc["distance_m"],
                        loc["override_reason"],
                        loc["approval_status"],
                        actor if loc["approval_status"] == "approved" else "",
                        now_iso if loc["approval_status"] == "approved" else "",
                    ),
                    pg=True,
                ).fetchone()
            )
        else:
            cur = _q(
                conn,
                """
                INSERT INTO staff_shift_punches
                    (branch_id, staff_id, punch_date, clock_in, duration_hours,
                     source, notes, gps_ok, lat, lng, distance_m, override_reason, approval_status,
                     approved_by, approved_at)
                VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    branch_id,
                    staff_key,
                    today_str,
                    now_iso,
                    source,
                    loc["note"],
                    1 if loc["gps_ok"] else 0,
                    lat,
                    lng,
                    loc["distance_m"],
                    loc["override_reason"],
                    loc["approval_status"],
                    actor if loc["approval_status"] == "approved" else "",
                    now_iso if loc["approval_status"] == "approved" else "",
                ),
                pg=False,
            )
            row = _row(_q(conn, "SELECT * FROM staff_shift_punches WHERE id=?", (cur.lastrowid,), pg=False).fetchone())
        return _normalize_punch_row(row, tz_name, member["staff_name"])

    # action == "out"
    if not open_row:
        raise StaffAttendanceConflict("No active clock-in found to clock out from.")

    dt_in = parse_punch_dt(open_row.get("clock_in"), str(open_row.get("punch_date"))[:10], tz_name)
    dt_out = local_now
    duration_hours = 0.0
    if dt_in:
        duration_hours = max(0.0, round((dt_out - dt_in).total_seconds() / 3600.0, 2))

    # Preserve pending review if check-in or check-out needed review
    prev_status = str(open_row.get("approval_status") or "verified")
    new_status = "pending" if ("pending" in {prev_status, loc["approval_status"]}) else loc["approval_status"]
    merged_gps = bool(open_row.get("gps_ok", True)) and bool(loc["gps_ok"])
    merged_reason = " | ".join(x for x in [str(open_row.get("override_reason") or "").strip(), loc["override_reason"]] if x)
    merged_notes = " | ".join(x for x in [str(open_row.get("notes") or "").strip(), loc["note"]] if x and x != str(open_row.get("notes") or "").strip())

    if pg:
        row = _row(
            _q(
                conn,
                """
                UPDATE public.staff_shift_punches
                SET clock_out=?, duration_hours=?, gps_ok=?, distance_m=COALESCE(?, distance_m),
                    override_reason=?, approval_status=?, notes=?, updated_at=CURRENT_TIMESTAMP
                WHERE id=? RETURNING *
                """,
                (now_iso, duration_hours, merged_gps, loc["distance_m"], merged_reason, new_status, merged_notes, open_row["id"]),
                pg=True,
            ).fetchone()
        )
    else:
        _q(
            conn,
            """
            UPDATE staff_shift_punches
            SET clock_out=?, duration_hours=?, gps_ok=?, distance_m=COALESCE(?, distance_m),
                override_reason=?, approval_status=?, notes=?, updated_at=CURRENT_TIMESTAMP
            WHERE id=?
            """,
            (now_iso, duration_hours, 1 if merged_gps else 0, loc["distance_m"], merged_reason, new_status, merged_notes, open_row["id"]),
            pg=False,
        )
        row = _row(_q(conn, "SELECT * FROM staff_shift_punches WHERE id=?", (open_row["id"],), pg=False).fetchone())
    return _normalize_punch_row(row, tz_name, member["staff_name"])


def correct_or_review_punch(
    conn,
    *,
    pg=False,
    org_id=None,
    branch_id=None,
    tz_name=DEFAULT_TIMEZONE,
    actor,
    punch_id=None,
    staff_id=None,
    punch_date=None,
    clock_in_hhmm=None,
    clock_out_hhmm=None,
    action="save",
    notes="",
    now=None,
):
    """Manager-only: add a missed punch, correct times, or approve/reject a pending GPS exception."""
    ensure_schema(conn, pg=pg)
    action = str(action or "save").strip().lower()
    if action not in {"save", "approve", "reject", "delete", "absence"}:
        raise StaffAttendanceError("Unsupported correction action.")
    z = _zone(tz_name)
    now_iso = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    punch_table = "public.staff_shift_punches" if pg else "staff_shift_punches"
    pb_sql, pb_args = _branch_filter_sql(pg=pg, branch_id=branch_id, org_id=org_id)

    if action in {"approve", "reject", "delete"}:
        if not punch_id:
            raise StaffAttendanceError("Punch ID is required.")
        existing = _row(_q(conn, f"SELECT * FROM {punch_table} WHERE id=? AND {pb_sql}", (punch_id if pg else int(punch_id), *pb_args), pg=pg).fetchone())
        if not existing:
            raise StaffAttendanceError("Punch record not found.")
        if action == "delete":
            _q(conn, f"DELETE FROM {punch_table} WHERE id=? AND {pb_sql}", (punch_id if pg else int(punch_id), *pb_args), pg=pg)
            return {"deleted": True, "id": str(punch_id)}
        new_status = "approved" if action == "approve" else "rejected"
        note_text = str(notes or "").strip() or (f"Approved by {actor}" if action == "approve" else f"Rejected by {actor}")
        if pg:
            row = _row(
                _q(
                    conn,
                    """
                    UPDATE public.staff_shift_punches
                    SET approval_status=?, approved_by=?, approved_at=?, notes=?, updated_at=CURRENT_TIMESTAMP
                    WHERE id=? RETURNING *
                    """,
                    (new_status, actor, now_iso, note_text, punch_id),
                    pg=True,
                ).fetchone()
            )
        else:
            _q(
                conn,
                """
                UPDATE staff_shift_punches
                SET approval_status=?, approved_by=?, approved_at=?, notes=?, updated_at=CURRENT_TIMESTAMP
                WHERE id=?
                """,
                (new_status, actor, now_iso, note_text, int(punch_id)),
                pg=False,
            )
            row = _row(_q(conn, "SELECT * FROM staff_shift_punches WHERE id=?", (int(punch_id),), pg=False).fetchone())
        return _normalize_punch_row(row, tz_name)

    # action == "save" (edit existing or create missed punch)
    if not punch_date:
        raise StaffAttendanceError("Date is required.")
    day = date.fromisoformat(str(punch_date)[:10])
    if action == "absence":
        reason = str(notes or "").strip()
        if not staff_id or not reason or day >= (now or datetime.now(timezone.utc)).astimezone(z).date():
            raise StaffAttendanceError("Select a staff member, a past date, and enter a reason.")
        staff_key = str(staff_id) if pg else int(staff_id)
        existing = _q(conn, f"""SELECT 1 FROM {punch_table}
            WHERE {pb_sql} AND staff_id=? AND punch_date=?
            AND (approval_status != 'rejected' OR source='confirmed_absence')""",
            (*pb_args, staff_key, day.isoformat()), pg=pg).fetchone()
        if existing:
            raise StaffAttendanceConflict("This day already has a punch or a confirmed absence.")
        scope_columns = "organization_id, " if pg else ""
        scope_value = "?, " if pg else ""
        values = (org_id,) if pg else ()
        row = _q(conn, f"""
            INSERT INTO {punch_table}
                ({scope_columns}branch_id, staff_id, punch_date, source, notes, approval_status,
                 approved_by, approved_at, edited_by, edited_at)
            VALUES ({scope_value}?, ?, ?, 'confirmed_absence', ?, 'rejected', ?, ?, ?, ?)
            RETURNING *
        """, (*values, branch_id, staff_key, day.isoformat(), reason, actor, now_iso, actor, now_iso), pg=pg).fetchone()
        return _normalize_punch_row(row, tz_name)

    if not clock_in_hhmm:
        raise StaffAttendanceError("Clock-in time is required.")
    t_in = parse_hhmm(clock_in_hhmm)
    dt_in = datetime.combine(day, t_in, tzinfo=z).astimezone(timezone.utc)
    dt_out = None
    duration_hours = 0.0
    if clock_out_hhmm:
        t_out = parse_hhmm(clock_out_hhmm)
        dt_out_local = datetime.combine(day, t_out, tzinfo=z)
        if dt_out_local <= datetime.combine(day, t_in, tzinfo=z):
            raise StaffAttendanceError("Clock-out time must be after clock-in time.")
        dt_out = dt_out_local.astimezone(timezone.utc)
        duration_hours = round((dt_out - dt_in).total_seconds() / 3600.0, 2)

    reason_note = str(notes or "").strip() or f"Manual entry by {actor}"
    if punch_id:
        pid = punch_id if pg else int(punch_id)
        existing = _row(_q(conn, f"SELECT * FROM {punch_table} WHERE id=? AND {pb_sql}", (pid, *pb_args), pg=pg).fetchone())
        if not existing:
            raise StaffAttendanceError("Punch record not found.")
        if pg:
            row = _row(
                _q(
                    conn,
                    """
                    UPDATE public.staff_shift_punches
                    SET punch_date=?, clock_in=?, clock_out=?, duration_hours=?,
                        approval_status='approved', approved_by=?, approved_at=?,
                        edited_by=?, edited_at=?, notes=?, updated_at=CURRENT_TIMESTAMP
                    WHERE id=? RETURNING *
                    """,
                    (day.isoformat(), dt_in.isoformat(), dt_out.isoformat() if dt_out else None, duration_hours, actor, now_iso, actor, now_iso, reason_note, pid),
                    pg=True,
                ).fetchone()
            )
        else:
            _q(
                conn,
                """
                UPDATE staff_shift_punches
                SET punch_date=?, clock_in=?, clock_out=?, duration_hours=?,
                    approval_status='approved', approved_by=?, approved_at=?,
                    edited_by=?, edited_at=?, notes=?, updated_at=CURRENT_TIMESTAMP
                WHERE id=?
                """,
                (day.isoformat(), dt_in.isoformat(), dt_out.isoformat() if dt_out else None, duration_hours, actor, now_iso, actor, now_iso, reason_note, pid),
                pg=False,
            )
            row = _row(_q(conn, "SELECT * FROM staff_shift_punches WHERE id=?", (pid,), pg=False).fetchone())
        return _normalize_punch_row(row, tz_name)

    if not staff_id:
        raise StaffAttendanceError("Select a staff member.")
    staff_key = str(staff_id) if pg else int(staff_id)
    if pg:
        row = _row(
            _q(
                conn,
                """
                INSERT INTO public.staff_shift_punches
                    (organization_id, branch_id, staff_id, punch_date, clock_in, clock_out, duration_hours,
                     source, notes, gps_ok, approval_status, approved_by, approved_at, edited_by, edited_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'manual_correction', ?, FALSE, 'approved', ?, ?, ?, ?)
                RETURNING *
                """,
                (org_id, branch_id, staff_key, day.isoformat(), dt_in.isoformat(), dt_out.isoformat() if dt_out else None, duration_hours, reason_note, actor, now_iso, actor, now_iso),
                pg=True,
            ).fetchone()
        )
    else:
        cur = _q(
            conn,
            """
            INSERT INTO staff_shift_punches
                (branch_id, staff_id, punch_date, clock_in, clock_out, duration_hours,
                 source, notes, gps_ok, approval_status, approved_by, approved_at, edited_by, edited_at)
            VALUES (?, ?, ?, ?, ?, ?, 'manual_correction', ?, 0, 'approved', ?, ?, ?, ?)
            """,
            (branch_id, staff_key, day.isoformat(), dt_in.isoformat(), dt_out.isoformat() if dt_out else None, duration_hours, reason_note, actor, now_iso, actor, now_iso),
            pg=False,
        )
        row = _row(_q(conn, "SELECT * FROM staff_shift_punches WHERE id=?", (cur.lastrowid,), pg=False).fetchone())
    return _normalize_punch_row(row, tz_name)


def require_payroll_ready(ledger):
    rows = [row for row in ledger["summaries"] if row["hasActivity"]]
    if not rows:
        raise StaffAttendanceConflict("There are no timesheets to export for this period.")
    if ledger["periodEnd"] >= ledger["today"]:
        raise StaffAttendanceConflict("Payroll can be exported after the period ends.")
    if any(row["reviewRequired"] or row["approvalStatus"] != "approved" for row in rows):
        raise StaffAttendanceConflict("Resolve exceptions and approve every timesheet before exporting payroll.")
    return rows


def set_timesheet_approval(conn, *, pg=False, scope, ledger, staff_ids, status, actor, notes="", now=None):
    """Persist approval of the reviewed inputs, or undo it, in the active branch."""
    status = str(status or "approved").strip().lower()
    if status not in {"approved", "pending"}:
        raise StaffAttendanceError("Status must be 'approved' or 'pending'.")
    rows = {row["staffId"]: row for row in ledger["summaries"] if row["hasActivity"]}
    ids = dict.fromkeys(map(str, staff_ids))
    if ids.keys() - rows.keys():
        raise StaffAttendanceError("Select staff with timesheet activity in this branch and period.")
    if status == "approved" and any(rows[sid]["reviewRequired"] for sid in ids):
        raise StaffAttendanceConflict("Resolve open, missed, and pending punches before approving.")
    now_iso = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    table = "public.staff_timesheet_approvals" if pg else "staff_timesheet_approvals"
    period = (scope, ledger["periodStart"], ledger["periodEnd"])

    for sid in ids:
        if status == "pending":
            _q(conn, f"DELETE FROM {table} WHERE scope=? AND period_start=? AND period_end=? AND staff_id=?", (*period, sid), pg=pg)
        else:
            _q(conn, f"""
                INSERT INTO {table}
                    (scope, period_start, period_end, staff_id, status, approved_by, approved_at, notes, reviewed_digest)
                VALUES (?, ?, ?, ?, 'approved', ?, ?, ?, ?)
                ON CONFLICT (scope, period_start, period_end, staff_id)
                DO UPDATE SET status='approved', approved_by=excluded.approved_by,
                    approved_at=excluded.approved_at, notes=excluded.notes, reviewed_digest=excluded.reviewed_digest
                """, (*period, sid, actor, now_iso, str(notes or ""), rows[sid]["reviewDigest"]), pg=pg)
    return {"ok": True, "updated": len(ids), "status": status}


def _load_scheduled_shifts(conn, *, pg=False, scope, branch_id, org_id, start_d, end_d):
    """Collect published shifts from scheduler_weeks (and legacy staff_schedules when unmigrated)."""
    # Find all Mondays covering start_d .. end_d
    first_mon = start_d - timedelta(days=start_d.weekday())
    last_mon = end_d - timedelta(days=end_d.weekday())
    mondays = []
    cur = first_mon
    while cur <= last_mon:
        mondays.append(cur.isoformat())
        cur += timedelta(days=7)

    shifts_by_staff_day = {}
    published_weeks = set()
    sched_weeks_table = "public.scheduler_weeks" if pg else "scheduler_weeks"
    try:
        rows = _q(
            conn,
            f"SELECT week_start, published_revision, published_json FROM {sched_weeks_table} WHERE scope=?",
            (scope,),
            pg=pg,
        ).fetchall()
        for r in rows:
            rd = dict(r)
            ws = str(rd.get("week_start") or "")
            if ws in mondays and int(rd.get("published_revision") or 0) > 0:
                published_weeks.add(ws)
                for s in json.loads(rd.get("published_json") or "[]"):
                    sday = str(s.get("day") or "")[:10]
                    if not (start_d.isoformat() <= sday <= end_d.isoformat()):
                        continue
                    sid = str(s.get("staff_id") or "")
                    mins = _minutes_between_hhmm(s.get("start"), s.get("end"), s.get("break_minutes", 0))
                    shifts_by_staff_day.setdefault((sid, sday), []).append({
                        "start": str(s.get("start") or "")[:5],
                        "end": str(s.get("end") or "")[:5],
                        "breakMinutes": int(s.get("break_minutes") or 0),
                        "kind": s.get("kind") or "Teaching",
                        "location": s.get("location") or "",
                        "paidMinutes": mins,
                    })
    except Exception:
        pass

    # Legacy fallback for weeks without a scheduler_weeks publication
    missing_weeks = [w for w in mondays if w not in published_weeks]
    if missing_weeks:
        legacy_table = "public.staff_schedules" if pg else "staff_schedules"
        staff_table = "public.staff_members" if pg else "staff_members"
        days_map = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
        b_sql, b_args = _branch_filter_sql(pg=pg, branch_id=branch_id, org_id=org_id, alias="m")
        rows = _q(
            conn,
            f"SELECT s.* FROM {legacy_table} s JOIN {staff_table} m ON m.id=s.staff_id WHERE {b_sql}",
            b_args,
            pg=pg,
        ).fetchall()
        for r in rows:
            rd = dict(r)
            ws = str(rd.get("week_start") or "")
            if ws not in missing_weeks:
                continue
            if str(rd.get("shift_type") or "").lower() in {"off", "leave", "holiday"}:
                continue
            if not rd.get("start_time") or not rd.get("end_time"):
                continue
            offset = days_map.get(str(rd.get("weekday") or "")[:3].lower())
            if offset is None:
                continue
            sday = (date.fromisoformat(ws) + timedelta(days=offset)).isoformat()
            if not (start_d.isoformat() <= sday <= end_d.isoformat()):
                continue
            sid = str(rd["staff_id"])
            st = str(rd["start_time"])[:5]
            en = str(rd["end_time"])[:5]
            shifts_by_staff_day.setdefault((sid, sday), []).append({
                "start": st,
                "end": en,
                "breakMinutes": 0,
                "kind": rd.get("shift_type") or "Work",
                "location": rd.get("location") or "",
                "paidMinutes": _minutes_between_hhmm(st, en, 0),
            })

    return shifts_by_staff_day


def build_ledger(
    conn,
    *,
    pg=False,
    scope,
    org_id=None,
    branch_id=None,
    tz_name=DEFAULT_TIMEZONE,
    start_date,
    end_date,
    actor_staff_id=None,
    is_manager=False,
    filter_staff_id=None,
    weekly_ot_threshold=40.0,
    now=None,
):
    """Build reconciled attendance & timesheet ledger for a date range."""
    ensure_schema(conn, pg=pg)
    start_d = date.fromisoformat(str(start_date)[:10])
    end_d = date.fromisoformat(str(end_date)[:10])
    if end_d < start_d:
        raise StaffAttendanceError("End date must be on or after start date.")

    if (end_d - start_d).days >= 93:
        raise StaffAttendanceError("Select a timesheet period of 93 days or fewer.")

    z = _zone(tz_name)
    today_local = (now or datetime.now(timezone.utc)).astimezone(z).date().isoformat()

    staff_table = "public.staff_members" if pg else "staff_members"
    b_sql, b_args = _branch_filter_sql(pg=pg, branch_id=branch_id, org_id=org_id)
    members = [
        dict(r)
        for r in _q(
            conn,
            f"SELECT id, staff_name, role, role_title, subject, hourly_rate, active, avatar_initials, avatar_color FROM {staff_table} WHERE {b_sql} ORDER BY staff_name",
            b_args,
            pg=pg,
        ).fetchall()
    ]

    if not is_manager:
        members = [m for m in members if str(m["id"]) == str(actor_staff_id)]
    elif filter_staff_id:
        members = [m for m in members if str(m["id"]) == str(filter_staff_id)]

    # Include staff/office_assistant/managers who have shifts or punches; by default show active staff & office_assistant
    staff_name_map = {str(m["id"]): m.get("staff_name") or "" for m in members}

    punch_table = "public.staff_shift_punches" if pg else "staff_shift_punches"
    pb_sql, pb_args = _branch_filter_sql(pg=pg, branch_id=branch_id, org_id=org_id)
    raw_punches = _q(
        conn,
        f"""
        SELECT * FROM {punch_table}
        WHERE {pb_sql} AND punch_date >= ? AND punch_date <= ?
        ORDER BY punch_date DESC, id DESC
        """,
        (*pb_args, start_d.isoformat(), end_d.isoformat()),
        pg=pg,
    ).fetchall()

    # Also grab today's open or latest punch per staff for live status
    today_raw = _q(
        conn,
        f"SELECT * FROM {punch_table} WHERE {pb_sql} AND punch_date = ? ORDER BY id ASC",
        (*pb_args, today_local),
        pg=pg,
    ).fetchall()

    today_status = {}
    for r in today_raw:
        sid = str(r["staff_id"])
        if sid not in staff_name_map:
            continue
        norm = _normalize_punch_row(r, tz_name, staff_name_map[sid])
        prev = today_status.get(sid)
        if not prev or norm["status"] == "in" or prev["status"] != "in":
            today_status[sid] = norm

    punches_by_staff_day = {}
    all_punches = []
    pending_reviews = []
    for r in raw_punches:
        sid = str(r["staff_id"])
        if sid not in staff_name_map:
            continue
        norm = _normalize_punch_row(r, tz_name, staff_name_map[sid])
        all_punches.append(norm)
        punches_by_staff_day.setdefault((sid, norm["date"]), []).append(norm)
        if norm["approvalStatus"] == "pending":
            pending_reviews.append(norm)

    shifts_by_staff_day = _load_scheduled_shifts(
        conn,
        pg=pg,
        scope=scope,
        branch_id=branch_id,
        org_id=org_id,
        start_d=start_d,
        end_d=end_d,
    )

    approvals_table = "public.staff_timesheet_approvals" if pg else "staff_timesheet_approvals"
    approval_rows = _q(
        conn,
        f"SELECT * FROM {approvals_table} WHERE scope=? AND period_start=? AND period_end=?",
        (scope, start_d.isoformat(), end_d.isoformat()),
        pg=pg,
    ).fetchall()
    approval_map = {str(r["staff_id"]): dict(r) for r in approval_rows}

    num_days = (end_d - start_d).days + 1
    ot_cap = float(weekly_ot_threshold or 40.0) * max(1.0, num_days / 7.0)

    summaries = []
    for m in members:
        sid = str(m["id"])
        role = str(m.get("role") or "staff").lower()
        has_activity = any(k[0] == sid for k in shifts_by_staff_day) or any(k[0] == sid for k in punches_by_staff_day)
        if not bool(m.get("active", 1)) and not has_activity:
            continue
        if is_manager and role not in {"staff", "office_assistant"} and not has_activity:
            continue

        sched_mins = 0
        actual_mins = 0
        late_count = 0
        missed_punch_count = 0
        pending_count = 0
        shifts_scheduled = 0
        shifts_worked = 0
        daily_rows = []

        for offset in range(num_days):
            d_iso = (start_d + timedelta(days=offset)).isoformat()
            day_shifts = shifts_by_staff_day.get((sid, d_iso), [])
            day_punches = punches_by_staff_day.get((sid, d_iso), [])
            if not day_shifts and not day_punches:
                continue

            day_sched_mins = sum(s["paidMinutes"] for s in day_shifts)
            day_actual_mins = 0
            day_late = False
            day_open = False
            day_pending = False
            missing_punch = False

            for p in day_punches:
                if p["approvalStatus"] == "rejected":
                    continue
                if p["approvalStatus"] == "pending":
                    day_pending = True
                    pending_count += 1
                if p["status"] == "in" and d_iso < today_local:
                    day_open = True
                    missed_punch_count += 1
                elif p["durationMinutes"] is not None:
                    day_actual_mins += p["durationMinutes"]

            if day_shifts:
                shifts_scheduled += len(day_shifts)
            if any(p["approvalStatus"] != "rejected" for p in day_punches):
                shifts_worked += 1
            elif d_iso < today_local and day_shifts and not any(p["source"] == "confirmed_absence" for p in day_punches):
                missed_punch_count += 1
                missing_punch = True

            # Late check: first non-rejected clock-in > 5 min after earliest scheduled start
            if day_shifts and day_punches:
                earliest_sched = min(s["start"] for s in day_shifts if s.get("start"))
                valid_ins = [p for p in day_punches if p["approvalStatus"] != "rejected" and p["clockInHHMM"]]
                if earliest_sched and valid_ins:
                    first_in = min(p["clockInHHMM"] for p in valid_ins)
                    if _minutes_between_hhmm(earliest_sched, first_in, 0) > 5:
                        day_late = True
                        late_count += 1

            sched_mins += day_sched_mins
            actual_mins += day_actual_mins
            daily_rows.append({
                "date": d_iso,
                "scheduledShifts": day_shifts,
                "scheduledHours": round(day_sched_mins / 60.0, 2),
                "punches": day_punches,
                "actualHours": round(day_actual_mins / 60.0, 2),
                "late": day_late,
                "openPunch": day_open,
                "missingPunch": missing_punch,
                "pendingReview": day_pending,
            })

        sched_h = round(sched_mins / 60.0, 2)
        actual_h = round(actual_mins / 60.0, 2)
        ot_h = round(max(0.0, actual_h - ot_cap), 2)
        regular_h = round(actual_h - ot_h, 2)
        rate = round(float(m.get("hourly_rate") or 0.0), 2)
        reg_pay = round(regular_h * rate, 2)
        ot_pay = round(ot_h * rate * 1.5, 2)
        gross_pay = round(reg_pay + ot_pay, 2)
        appr = approval_map.get(sid)
        # Hash the source rows and pay inputs so corrections or rate changes require fresh approval.
        review_data = [rate, ot_cap, daily_rows]
        digest = hashlib.sha256(json.dumps(review_data, sort_keys=True).encode()).hexdigest()
        has_open_punch = any(
            punch["status"] == "in" and punch["approvalStatus"] != "rejected"
            for day in daily_rows for punch in day["punches"]
        )
        review_required = bool(pending_count or missed_punch_count or has_open_punch)
        approved = appr and appr["reviewed_digest"] == digest and not review_required
        summary_entry = {
            "staffId": sid,
            "staffName": m.get("staff_name") or "",
            "roleTitle": m.get("role_title") or role,
            "department": m.get("subject") or "Administration",
            "scheduledHours": sched_h,
            "actualHours": actual_h,
            "regularHours": regular_h,
            "overtimeHours": ot_h,
            "varianceHours": round(actual_h - sched_h, 2),
            "shiftsScheduled": shifts_scheduled,
            "shiftsWorked": shifts_worked,
            "lateCount": late_count,
            "missedPunchCount": missed_punch_count,
            "pendingReviewCount": pending_count,
            "hasActivity": has_activity,
            "reviewRequired": review_required,
            "approvalStatus": "approved" if approved else "changed" if appr else "pending",
            "approvedBy": appr["approved_by"] if appr else "",
            "approvedAt": appr["approved_at"] if appr else "",
            "todayStatus": today_status.get(sid),
            "days": daily_rows,
        }
        if is_manager:
            summary_entry.update({
                "reviewDigest": digest,
                "hourlyRate": rate,
                "regularPay": reg_pay,
                "overtimePay": ot_pay,
                "grossPay": gross_pay,
            })
        summaries.append(summary_entry)

    return {
        "periodStart": start_d.isoformat(),
        "periodEnd": end_d.isoformat(),
        "today": today_local,
        "timezone": tz_name,
        "summaries": summaries,
        "punches": all_punches,
        "pendingReviews": pending_reviews,
        "todayStatus": today_status,
    }


def _csv_safe(value):
    s = str(value if value is not None else "")
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def export_ledger_csv(ledger, include_pay=False):
    """Export payroll-ready CSV summary for the ledger period."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    headers = [
        "Period Start",
        "Period End",
        "Staff Name",
        "Role",
        "Department",
        "Scheduled Hours",
        "Actual Hours",
        "Regular Hours",
        "Overtime Hours",
        "Variance Hours",
    ]
    if include_pay:
        headers.extend(["Hourly Rate", "Regular Pay", "Overtime Pay (1.5x)", "Estimated Gross Pay"])
    headers.extend([
        "Shifts Worked",
        "Shifts Scheduled",
        "Late Arrivals",
        "Missed/Open Punches",
        "Pending GPS Reviews",
        "Approval Status",
        "Approved By",
        "Approved At",
    ])
    writer.writerow(headers)
    for row in ledger.get("summaries", []):
        out = [
            ledger["periodStart"],
            ledger["periodEnd"],
            _csv_safe(row["staffName"]),
            _csv_safe(row["roleTitle"]),
            _csv_safe(row["department"]),
            f"{row['scheduledHours']:.2f}",
            f"{row['actualHours']:.2f}",
            f"{row['regularHours']:.2f}",
            f"{row['overtimeHours']:.2f}",
            f"{row['varianceHours']:.2f}",
        ]
        if include_pay:
            out.extend([
                f"{float(row.get('hourlyRate') or 0.0):.2f}",
                f"{float(row.get('regularPay') or 0.0):.2f}",
                f"{float(row.get('overtimePay') or 0.0):.2f}",
                f"{float(row.get('grossPay') or 0.0):.2f}",
            ])
        out.extend([
            row["shiftsWorked"],
            row["shiftsScheduled"],
            row["lateCount"],
            row["missedPunchCount"],
            row["pendingReviewCount"],
            row["approvalStatus"],
            _csv_safe(row["approvedBy"]),
            row["approvedAt"],
        ])
        writer.writerow(out)
    return buf.getvalue()
