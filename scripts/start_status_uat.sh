#!/usr/bin/env bash
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ -n "${DATABASE_URL:-}${SUPABASE_DB_URL:-}${SUPABASE_URL:-}${SUPABASE_ANON_KEY:-}" ]]; then
  echo "Remove database and Supabase credentials from this synthetic UAT service." >&2
  exit 1
fi

export SMP_DATA_DIR="${SMP_DATA_DIR:-/tmp/smp-status-uat/data}"
export SMP_BACKUP_DIR="${SMP_BACKUP_DIR:-/tmp/smp-status-uat/backups}"
export SUPABASE_REQUIRE_AUTH=0
mkdir -p "$SMP_DATA_DIR" "$SMP_BACKUP_DIR"

cd "$root"
python scripts/seed_attendance_uat.py
python - <<'PY'
from datetime import date
import app

with app.db() as conn:
    branch = app.current_branch_id(conn)
    student = conn.execute(
        "SELECT id FROM students WHERE branch_id=? AND student_name='UAT Alex Regular' ORDER BY id LIMIT 1",
        (branch,),
    ).fetchone()
    for offset, amount in [(-2, 95), (-1, 145)]:
        month = app.month_label(app.add_months(date.today().replace(day=1), offset))
        conn.execute(
            "INSERT INTO payments(branch_id, student_id, month_label, amount) VALUES (?,?,?,?) "
            "ON CONFLICT(student_id, month_label) DO UPDATE SET amount=excluded.amount WHERE payments.amount=0",
            (branch, student["id"], month, amount),
        )
PY


python - <<'PYTHON'
from datetime import date, timedelta

import app

with app.db() as conn:
    names = {row["student_name"] for row in app.get_students(conn, include_deleted=True)}
    month_start = date.today().replace(day=1)
    current_month = app.month_label(month_start)
    previous_month = app.month_label(app.add_months(month_start, -1))
    for number in [*range(1, 38), *range(41, 51)]:
        name = f"UAT Student {number:02d}"
        if name in names:
            continue
        current = number < 41
        fee = 240 if number % 3 == 0 else 125
        student = app.normalize_student({
            "student_name": name,
            "parent_guardian": f"UAT Guardian {(number + 1) // 2:02d}",
            "status": "C" if current else "D",
            "enrol_date": (month_start - timedelta(days=45)).isoformat(),
            "subjects": "Math, Reading" if number % 3 == 0 else "Math",
            "rate_type": "EL" if number == 1 else "R",
            "schedules": [
                {"weekday": "Saturday", "start_time": "09:15", "end_time": "10:15"}
            ] if number in {1, 2} else [],
            "std_monthly_fee": fee,
            "payment_method": ("PAD", "Credit Card", "Cash")[number % 3],
        })
        student_id = app.insert_student_record(conn, student, app.next_student_number(conn), "uat-fixture")
        if previous_month in app.MONTHS:
            app.update_payment_amount(conn, student_id, previous_month, fee, "uat-fixture", "uat-fixture")
        if current and number % 6 < 3 and current_month in app.MONTHS:
            app.update_payment_amount(conn, student_id, current_month, fee, "uat-fixture", "uat-fixture")
print("Prepared synthetic Fee Tracker students and PAD review examples.", flush=True)
PYTHON

# Serve browser assets from a directory that excludes repository and data files.
web_root="$(mktemp -d)"
cp index.html staffbase.html staff-scheduler.html manifest.json styles.css staff-scheduler.css \
  app.js attendance-ui.js camera-scanner.js staff-scheduler.js student-navigation.js sw.js "$web_root/"
mkdir "$web_root/vendor"
cp vendor/zxing-library-0.21.3.min.js "$web_root/vendor/"

cd "$web_root"
exec python -u "$root/app.py" --host 0.0.0.0 --port "${PORT:-8771}"
