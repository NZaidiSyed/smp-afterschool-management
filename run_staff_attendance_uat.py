"""Start the isolated Staff Check-In & Attendance UAT server on this computer."""
import argparse
import os
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8779)
    parser.add_argument("--host", default="127.0.0.1", help="Bind address for a private UAT preview")
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    home = Path(os.environ.get("SMP_STAFF_ATTENDANCE_UAT_HOME", str(Path.home() / ".smp-staff-attendance-uat"))).resolve()
    env = dict(os.environ, SMP_UAT_HOME=str(home))
    for key in ("SENDGRID_API_KEY", "SMTP_HOST", "SMTP_SERVER"):
        env.pop(key, None)
    subprocess.run([sys.executable, str(root / "run_attendance_uat.py"), "--prepare-only"], env=env, cwd=root, check=True)
    python = home / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    env.update(SMP_DATA_DIR=str(home / "data"), SMP_BACKUP_DIR=str(home / "backups"), SMP_SCHEDULING_UAT="1")
    subprocess.run([str(python), str(root / "scripts/seed_staff_attendance_uat.py")], env=env, cwd=root, check=True)
    if not args.prepare_only:
        print(f"Open http://127.0.0.1:{args.port}/staffbase.html on this computer. Production is unchanged.", flush=True)
        subprocess.run([str(python), "-u", str(root / "app.py"), "--host", args.host, "--port", str(args.port)], env=env, cwd=root, check=True)


if __name__ == "__main__":
    main()
