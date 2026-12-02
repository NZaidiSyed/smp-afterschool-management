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

# Serve browser assets from a directory that excludes repository and data files.
web_root="$(mktemp -d)"
cp index.html staffbase.html staff-scheduler.html manifest.json styles.css staff-scheduler.css \
  app.js attendance-ui.js camera-scanner.js staff-scheduler.js student-navigation.js sw.js "$web_root/"
mkdir "$web_root/vendor"
cp vendor/zxing-library-0.21.3.min.js "$web_root/vendor/"

cd "$web_root"
exec python -u "$root/app.py" --host 0.0.0.0 --port "${PORT:-8771}"
