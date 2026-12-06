"""Excel (.xlsx/.xlsm) and CSV monthly/weekly schedule parser and DB importer."""
import base64
import csv
import io
import json
import math
import re
import uuid
import zipfile
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta

from staff_scheduling import Scheduler, SchedulingError, monday, month_bounds_and_weeks

WEEKDAY_NAMES = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}

MONTH_NAMES = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

IGNORE_FILLS = {"", "00000000", "FFFFFFFF", "FF000000", "FF20124D", "FFD9D9D9"}
PLACEHOLDER_NAMES = {"tbd", "open", "unassigned", "vacant", "blank", "n/a", "na", "none"}
AVATAR_COLORS = ["#6366f1", "#0ea5e9", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6", "#ec4899", "#14b8a6"]

XLSX_NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}


def _col_index(ref):
    letters = "".join(ch for ch in ref if ch.isalpha())
    total = 0
    for ch in letters.upper():
        total = total * 26 + ord(ch) - 64
    return total - 1


def _row_index(ref):
    digits = "".join(ch for ch in ref if ch.isdigit())
    return int(digits) - 1 if digits else 0


def _rgb_dist(hex1, hex2):
    if len(hex1) < 6 or len(hex2) < 6:
        return 999.0
    a, b = hex1[-6:], hex2[-6:]
    try:
        r1, g1, b1 = int(a[0:2], 16), int(a[2:4], 16), int(a[4:6], 16)
        r2, g2, b2 = int(b[0:2], 16), int(b[2:4], 16), int(b[4:6], 16)
    except ValueError:
        return 999.0
    return math.sqrt((r1 - r2) ** 2 + (g1 - g2) ** 2 + (b1 - b2) ** 2)


def _match_legend_role(fill_rgb, color_to_role):
    rgb = (fill_rgb or "").upper()
    if not rgb or rgb in IGNORE_FILLS or not color_to_role:
        return None
    if rgb in color_to_role:
        return color_to_role[rgb]
    best_role, best_dist = None, 999.0
    for leg_rgb, role in color_to_role.items():
        d = _rgb_dist(rgb, leg_rgb)
        if d < best_dist:
            best_dist, best_role = d, role
    return best_role if best_dist <= 45 else None


def _norm_ws(text):
    return " ".join(str(text or "").strip().split())


def _is_placeholder(name_part):
    cleaned = _norm_ws(name_part).strip(",;:")
    if not cleaned:
        return True
    if re.fullmatch(r"[.\-_*\s/?]+", cleaned):
        return True
    return cleaned.lower() in PLACEHOLDER_NAMES


def parse_shift_cell_text(text, afternoon_bias=False):
    """Parse cells like 'Maryam 3:30-7:30 pm' or 'Maryam 10-2' into (name, start_hhmm, end_hhmm)."""
    raw = _norm_ws(text)
    if not raw:
        return None
    pattern = re.compile(
        r"^(?P<name>.+?)\s+(?P<s_h>\d{1,2})(?::(?P<s_m>\d{2}))?\s*(?P<s_ap>am|pm|a\.m\.|p\.m\.)?\s*[-–—]+\s*(?P<e_h>\d{1,2})(?::(?P<e_m>\d{2}))?\s*(?P<e_ap>am|pm|a\.m\.|p\.m\.)?$",
        re.IGNORECASE,
    )
    m = pattern.match(raw)
    if not m:
        return None
    name = _norm_ws(m.group("name")).rstrip("-–—:,")
    sh, sm = int(m.group("s_h")), int(m.group("s_m") or 0)
    eh, em = int(m.group("e_h")), int(m.group("e_m") or 0)
    if not (0 <= sh <= 23 and 0 <= sm <= 59 and 0 <= eh <= 23 and 0 <= em <= 59):
        return None
    s_ap = (m.group("s_ap") or "").lower().replace(".", "")
    e_ap = (m.group("e_ap") or "").lower().replace(".", "")

    def apply_ap(h, ap):
        if h > 12:
            return h
        if ap == "pm" and h < 12:
            return h + 12
        if ap == "am" and h == 12:
            return 0
        return h

    if s_ap and e_ap:
        sh24, eh24 = apply_ap(sh, s_ap), apply_ap(eh, e_ap)
    elif e_ap == "pm":
        eh24 = apply_ap(eh, "pm")
        if sh <= 11 and sh + 12 < eh24 and (sh <= 7 or afternoon_bias):
            sh24 = sh + 12
        elif sh <= 11 and sh < eh and eh < 12:
            sh24 = sh + 12
        else:
            sh24 = sh
    elif e_ap == "am":
        sh24 = 0 if sh == 12 else sh
        eh24 = 0 if eh == 12 else eh
    else:
        # No am/pm markers: e.g. '10-2', '10:30-1:30', or '3:30-7:30' in afternoon block
        if eh < sh:
            sh24 = sh
            eh24 = eh + 12 if eh < 12 else eh
        elif afternoon_bias and sh < 8 and eh <= 11:
            sh24 = sh + 12
            eh24 = eh + 12
        elif sh < 7 and eh < 12:
            sh24 = sh + 12
            eh24 = eh + 12
        else:
            sh24, eh24 = sh, eh

    start_min = sh24 * 60 + sm
    end_min = eh24 * 60 + em
    if not (0 <= start_min < end_min < 1440):
        return None
    return name, f"{sh24:02d}:{sm:02d}", f"{eh24:02d}:{em:02d}"


def infer_month_year_hint(filename="", target_month=""):
    """Determine (year, month) hint from target_month YYYY-MM or filename."""
    if target_month and re.fullmatch(r"\d{4}-\d{2}", str(target_month).strip()):
        y, m = map(int, str(target_month).strip().split("-"))
        return y, m
    fname = str(filename or "").lower()
    ym = re.search(r"(20\d{2})[-_\s/](\d{1,2})", fname)
    year = None
    month = None
    if ym:
        return int(ym.group(1)), int(ym.group(2))
    y_match = re.search(r"\b(20\d{2})\b", fname)
    if y_match:
        year = int(y_match.group(1))
    for word, mnum in MONTH_NAMES.items():
        if re.search(rf"\b{re.escape(word)}\b", fname):
            month = mnum
            break
    today = date.today()
    return year or today.year, month or today.month


def parse_week_start_from_label(label, default_year, default_month):
    """Parse Monday YYYY-MM-DD from tab names like 'Dec 1-5', '2026-12-01', or 'Nov 30-Dec 5'."""
    text = _norm_ws(label)
    if not text:
        return None
    iso_m = re.search(r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", text)
    if iso_m:
        d = date(int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3)))
        return (d - timedelta(days=d.weekday())).isoformat()
    year_m = re.search(r"\b(20\d{2})\b", text)
    yr = int(year_m.group(1)) if year_m else default_year
    mon_day = re.search(r"\b([a-zA-Z]+)\s+(\d{1,2})\b", text)
    if mon_day:
        m_word = mon_day.group(1).lower()
        day_num = int(mon_day.group(2))
        if m_word in MONTH_NAMES:
            try:
                d = date(yr, MONTH_NAMES[m_word], day_num)
                return (d - timedelta(days=d.weekday())).isoformat()
            except ValueError:
                return None
    return None


def _parse_sheet_grid_xlsx(raw_bytes):
    """Return list of {'name': str, 'rows': {r: {c: {'val': str, 'fill': str}}}}."""
    sheets = []
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        names = set(zf.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            sr = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sr.findall(".//m:si", XLSX_NS):
                shared.append("".join(t.text or "" for t in si.findall(".//m:t", XLSX_NS)))

        fills = []
        xfs = []
        if "xl/styles.xml" in names:
            styles = ET.fromstring(zf.read("xl/styles.xml"))
            for f in styles.findall(".//m:fills/m:fill", XLSX_NS):
                pf = f.find("m:patternFill", XLSX_NS)
                color = ""
                if pf is not None:
                    fg = pf.find("m:fgColor", XLSX_NS)
                    if fg is not None and fg.attrib.get("rgb"):
                        color = fg.attrib["rgb"].upper()
                fills.append(color)
            xfs = [xf.attrib.get("fillId") for xf in styles.findall(".//m:cellXfs/m:xf", XLSX_NS)]

        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rmap = {e.attrib["Id"]: e.attrib["Target"] for e in rels}
        r_attr = f"{{{XLSX_NS['r']}}}id"

        for s_el in wb.findall(".//m:sheet", XLSX_NS):
            sname = s_el.attrib.get("name", "Sheet")
            rid = s_el.attrib.get(r_attr)
            target = rmap.get(rid, "")
            zip_path = target.lstrip("/")
            if not zip_path.startswith("xl/"):
                zip_path = "xl/" + zip_path
            if zip_path not in names:
                continue
            ws = ET.fromstring(zf.read(zip_path))
            grid = {}
            for row_el in ws.findall(".//m:sheetData/m:row", XLSX_NS):
                fallback_r = int(row_el.attrib.get("r", 1)) - 1
                for idx, c_el in enumerate(row_el.findall("m:c", XLSX_NS)):
                    ref = c_el.attrib.get("r")
                    r = _row_index(ref) if ref else fallback_r
                    c = _col_index(ref) if ref else idx
                    t = c_el.attrib.get("t")
                    s = c_el.attrib.get("s")
                    v = c_el.find("m:v", XLSX_NS)
                    val = ""
                    if t == "s" and v is not None and v.text is not None:
                        val = shared[int(v.text)]
                    elif t == "inlineStr":
                        is_el = c_el.find("m:is", XLSX_NS)
                        if is_el is not None:
                            val = "".join(x.text or "" for x in is_el.findall(".//m:t", XLSX_NS))
                    elif t == "str" and v is not None:
                        val = v.text or ""
                    elif v is not None and v.text is not None:
                        val = v.text
                    fill_color = ""
                    if s is not None and s.isdigit() and int(s) < len(xfs):
                        fid = xfs[int(s)]
                        if fid is not None and str(fid).isdigit() and int(fid) < len(fills):
                            fill_color = fills[int(fid)]
                    if str(val).strip() or (fill_color and fill_color not in IGNORE_FILLS):
                        grid.setdefault(r, {})[c] = {"val": str(val), "fill": fill_color}
            sheets.append({"name": sname, "rows": grid})
    return sheets


def _parse_sheet_grid_csv(raw_bytes, filename=""):
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text))
    grid = {}
    for r, row in enumerate(reader):
        for c, val in enumerate(row):
            if str(val).strip():
                grid.setdefault(r, {})[c] = {"val": str(val), "fill": ""}
    return [{"name": filename or "Sheet1", "rows": grid}]


def _find_header_rows(grid):
    """Find row indices that look like weekly matrix headers (>= 2 weekday columns)."""
    headers = []
    for r in sorted(grid.keys()):
        weekdays_found = 0
        for cell in grid[r].values():
            token = _norm_ws(cell["val"]).lower()
            if token in WEEKDAY_NAMES:
                weekdays_found += 1
        if weekdays_found >= 2:
            headers.append(r)
    return headers


def _extract_matrix_block(grid, start_row, end_row):
    """Parse one weekly matrix block from grid rows [start_row, end_row)."""
    header_cells = grid.get(start_row, {})
    max_col = max(
        [max(grid[r].keys()) for r in range(start_row, end_row) if grid.get(r)] + [0]
    )

    # Identify column anchors in header row
    markers = []
    staff_list_col = None
    legend_col = None
    for c in sorted(header_cells.keys()):
        label = _norm_ws(header_cells[c]["val"]).lower()
        if label in WEEKDAY_NAMES:
            markers.append((c, "day", WEEKDAY_NAMES[label]))
        elif label == "time":
            markers.append((c, "time", None))
        elif label in {"staff list", "staff"}:
            markers.append((c, "staff_list", None))
            staff_list_col = c
        elif label == "legend":
            markers.append((c, "legend", None))
            legend_col = c

    col_to_weekday = {}
    time_cols = [c for c, kind, _ in markers if kind == "time"]
    for idx, (c_start, kind, day_idx) in enumerate(markers):
        if kind != "day":
            continue
        c_end = markers[idx + 1][0] - 1 if idx + 1 < len(markers) else max_col
        for col in range(c_start, c_end + 1):
            col_to_weekday[col] = day_idx

    # Extract Legend fill -> role label
    color_to_role = {}
    if legend_col is not None:
        for r in range(start_row + 1, end_row):
            row = grid.get(r, {})
            row_fill = ""
            row_label = ""
            for c in range(legend_col, legend_col + 3):
                cell = row.get(c)
                if not cell:
                    continue
                if cell["fill"] and cell["fill"] not in IGNORE_FILLS and not row_fill:
                    row_fill = cell["fill"]
                if _norm_ws(cell["val"]) and not row_label:
                    row_label = _norm_ws(cell["val"])
            if row_fill and row_label:
                color_to_role[row_fill] = row_label

    # Extract Staff List canonical names + colors
    staff_list = []
    if staff_list_col is not None:
        for r in range(start_row + 1, end_row):
            cell = grid.get(r, {}).get(staff_list_col)
            if not cell:
                continue
            val = _norm_ws(cell["val"])
            if not val or _is_placeholder(val):
                continue
            role = _match_legend_role(cell["fill"], color_to_role)
            staff_list.append({"name": val, "role_title": role or ""})

    # Scan shift cells in weekday columns
    shifts = []
    placeholders = []
    unparsed = []
    for r in range(start_row + 1, end_row):
        row = grid.get(r, {})
        for c in sorted(row.keys()):
            if c not in col_to_weekday:
                continue
            val = _norm_ws(row[c]["val"])
            if not val:
                continue
            wday = col_to_weekday[c]
            # Check nearest TIME cell left of c to see if this row is afternoon (>= 12:00)
            afternoon_bias = False
            nearest_time_cols = [tc for tc in time_cols if tc < c]
            if nearest_time_cols:
                tcell = row.get(nearest_time_cols[-1])
                if tcell and tcell["val"]:
                    try:
                        tnum = float(tcell["val"])
                        if 0.0 < tnum < 0.35 or tnum >= 0.5:
                            # Note: in this sheet A3..A11 store 0.1458 (3:30) .. 0.3125 (7:30) as PM
                            afternoon_bias = nearest_time_cols[-1] == time_cols[0]
                    except ValueError:
                        pass
            parsed = parse_shift_cell_text(val, afternoon_bias=afternoon_bias or wday < 5)
            if not parsed:
                if _is_placeholder(val):
                    placeholders.append({"row": r + 1, "weekday": wday, "raw": val})
                else:
                    unparsed.append({"row": r + 1, "weekday": wday, "raw": val})
                continue
            raw_name, start_hm, end_hm = parsed
            if _is_placeholder(raw_name):
                placeholders.append({"row": r + 1, "weekday": wday, "raw": val})
                continue
            kind = _match_legend_role(row[c]["fill"], color_to_role) or "Teaching"
            shifts.append({
                "raw_name": raw_name,
                "weekday": wday,
                "start": start_hm,
                "end": end_hm,
                "kind": kind,
            })

    return {
        "staff_list": staff_list,
        "color_to_role": color_to_role,
        "shifts": shifts,
        "placeholders": placeholders,
        "unparsed": unparsed,
    }


def _extract_flat_table(grid, filename, default_year, default_month):
    """Fallback parser for standard flat tables: Staff, Date, Start, End, Type, Location, Notes."""
    for r in sorted(grid.keys()):
        row = grid[r]
        cmap = {}
        for c, cell in row.items():
            h = _norm_ws(cell["val"]).lower()
            if h in {"staff", "staff name", "staff_name", "name", "employee"}:
                cmap["staff"] = c
            elif h in {"date", "day", "shift date", "shift_date"}:
                cmap["day"] = c
            elif h in {"start", "start time", "start_time"}:
                cmap["start"] = c
            elif h in {"end", "end time", "end_time"}:
                cmap["end"] = c
            elif h in {"type", "kind", "shift type", "shift_type", "role"}:
                cmap["kind"] = c
            elif h in {"location", "room", "room / location"}:
                cmap["location"] = c
            elif h in {"notes", "note"}:
                cmap["notes"] = c
        if {"staff", "day", "start", "end"} <= cmap.keys():
            weeks = {}
            unparsed = []
            for rr in sorted(k for k in grid.keys() if k > r):
                rdict = grid[rr]
                raw_name = _norm_ws(rdict.get(cmap["staff"], {}).get("val", ""))
                raw_day = _norm_ws(rdict.get(cmap["day"], {}).get("val", ""))
                raw_start = _norm_ws(rdict.get(cmap["start"], {}).get("val", ""))
                raw_end = _norm_ws(rdict.get(cmap["end"], {}).get("val", ""))
                if not raw_name and not raw_day:
                    continue
                if _is_placeholder(raw_name):
                    continue
                try:
                    if raw_day.replace(".", "", 1).isdigit() and 20000 <= float(raw_day) <= 80000:
                        d = (datetime(1899, 12, 30) + timedelta(days=float(raw_day))).date()
                    else:
                        d = date.fromisoformat(raw_day[:10])
                except ValueError:
                    unparsed.append({"row": rr + 1, "raw": f"{raw_name} {raw_day}"})
                    continue
                parsed_time = parse_shift_cell_text(f"{raw_name} {raw_start}-{raw_end}")
                if not parsed_time:
                    unparsed.append({"row": rr + 1, "raw": f"{raw_name} {raw_start}-{raw_end}"})
                    continue
                _, st_hm, en_hm = parsed_time
                wk = (d - timedelta(days=d.weekday())).isoformat()
                kind = _norm_ws(rdict.get(cmap["kind"], {}).get("val", "")) if "kind" in cmap else "Teaching"
                loc = _norm_ws(rdict.get(cmap["location"], {}).get("val", "")) if "location" in cmap else ""
                notes = _norm_ws(rdict.get(cmap["notes"], {}).get("val", "")) if "notes" in cmap else ""
                weeks.setdefault(wk, []).append({
                    "raw_name": raw_name,
                    "day": d.isoformat(),
                    "start": st_hm,
                    "end": en_hm,
                    "kind": kind or "Teaching",
                    "location": loc,
                    "notes": notes,
                })
            return weeks, unparsed
    return None, []


def _resolve_staff_name(raw_name, roster_names, db_staff):
    """Resolve short or full name against workbook Staff List and existing DB staff.

    Returns (canonical_name, matched_db_staff_or_None, warning_or_None).
    """
    target = _norm_ws(raw_name).lower()

    # 1. Exact match against existing DB staff
    db_exact = [s for s in db_staff if _norm_ws(s["name"]).lower() == target]
    if len(db_exact) == 1:
        return db_exact[0]["name"], db_exact[0], None
    if len(db_exact) > 1:
        active = [s for s in db_exact if s.get("active", True)]
        chosen = active[0] if active else db_exact[0]
        return chosen["name"], chosen, f"Multiple DB staff match '{raw_name}'; using '{chosen['name']}'."

    # 2. Match against workbook Staff List to expand first name -> 'Maryam N.'
    canonical = _norm_ws(raw_name)
    roster_exact = [r for r in roster_names if _norm_ws(r).lower() == target]
    if roster_exact:
        canonical = roster_exact[0]
    else:
        first_matches = [r for r in roster_names if _norm_ws(r).lower().split(" ")[0].rstrip(".") == target]
        if len(first_matches) == 1:
            canonical = first_matches[0]
        elif len(first_matches) > 1:
            canonical = first_matches[0]
            # Try exact match with canonical before falling back
            pass

    c_lower = canonical.lower()
    c_first = c_lower.split(" ")[0].rstrip(".")

    # 3. Try exact full match of canonical name against DB
    db_canon = [s for s in db_staff if _norm_ws(s["name"]).lower() == c_lower]
    if len(db_canon) >= 1:
        active = [s for s in db_canon if s.get("active", True)]
        chosen = active[0] if active else db_canon[0]
        return chosen["name"], chosen, None

    # 4. Try unique first-name match against active DB staff
    db_first = [s for s in db_staff if s.get("active", True) and _norm_ws(s["name"]).lower().split(" ")[0].rstrip(".") == c_first]
    if len(db_first) == 1:
        return db_first[0]["name"], db_first[0], None
    if len(db_first) > 1:
        return canonical, None, f"Ambiguous first name '{raw_name}' matched multiple active staff ({', '.join(s['name'] for s in db_first)}); keeping as '{canonical}'."

    return canonical, None, None


def parse_schedule_workbook(file_bytes, filename, existing_staff, target_month="", start_week=""):
    """Parse an uploaded .xlsx/.xlsm/.csv schedule and return a structured preview plan."""
    if not file_bytes:
        raise SchedulingError("Choose a non-empty .xlsx, .xlsm, or .csv schedule file.")
    ext = (filename or "").rsplit(".", 1)[-1].lower() if "." in (filename or "") else ""
    if ext in {"xlsx", "xlsm"}:
        try:
            sheets = _parse_sheet_grid_xlsx(file_bytes)
        except zipfile.BadZipFile:
            raise SchedulingError("Could not read this Excel workbook. Save it as .xlsx or .csv and try again.")
    elif ext == "csv":
        sheets = _parse_sheet_grid_csv(file_bytes, filename=filename)
    else:
        # Sniff ZIP signature vs CSV text
        if file_bytes[:2] == b"PK":
            sheets = _parse_sheet_grid_xlsx(file_bytes)
        else:
            sheets = _parse_sheet_grid_csv(file_bytes, filename=filename)

    default_year, default_month = infer_month_year_hint(filename=filename, target_month=target_month)
    fallback_month_str = f"{default_year:04d}-{default_month:02d}"
    if start_week:
        base_monday = date.fromisoformat(monday(start_week))
    else:
        _, _, _, month_mondays = month_bounds_and_weeks(fallback_month_str)
        base_monday = date.fromisoformat(month_mondays[0])

    warnings = []
    placeholders_skipped = []
    unparsed_cells = []
    roster_roles = {}
    roster_names = []
    blocks = []

    seq_week_idx = 0
    for s_idx, sheet in enumerate(sheets):
        grid = sheet["rows"]
        if not grid:
            continue
        header_rows = _find_header_rows(grid)
        if header_rows:
            tab_monday = parse_week_start_from_label(sheet["name"], default_year, default_month)
            max_row = max(grid.keys()) + 1
            for b_idx, hr in enumerate(header_rows):
                end_r = header_rows[b_idx + 1] if b_idx + 1 < len(header_rows) else max_row
                parsed_block = _extract_matrix_block(grid, hr, end_r)
                for st in parsed_block["staff_list"]:
                    if st["name"] not in roster_names:
                        roster_names.append(st["name"])
                    if st["role_title"] and not roster_roles.get(st["name"]):
                        roster_roles[st["name"]] = st["role_title"]
                placeholders_skipped.extend({**p, "sheet": sheet["name"]} for p in parsed_block["placeholders"])
                unparsed_cells.extend({**u, "sheet": sheet["name"]} for u in parsed_block["unparsed"])
                if not parsed_block["shifts"] and not parsed_block["placeholders"]:
                    continue
                if tab_monday and b_idx == 0:
                    wk_start = date.fromisoformat(tab_monday)
                elif tab_monday:
                    wk_start = date.fromisoformat(tab_monday) + timedelta(days=7 * b_idx)
                else:
                    wk_start = base_monday + timedelta(days=7 * seq_week_idx)
                seq_week_idx += 1
                blocks.append({
                    "sheet": sheet["name"],
                    "week_start": wk_start.isoformat(),
                    "shifts": [
                        {
                            "raw_name": sh["raw_name"],
                            "day": (wk_start + timedelta(days=sh["weekday"])).isoformat(),
                            "start": sh["start"],
                            "end": sh["end"],
                            "kind": sh["kind"],
                            "location": "",
                            "notes": f"Imported from {sheet['name']}",
                        }
                        for sh in parsed_block["shifts"]
                    ],
                })
        else:
            flat_weeks, flat_unparsed = _extract_flat_table(grid, sheet["name"], default_year, default_month)
            unparsed_cells.extend({**u, "sheet": sheet["name"]} for u in flat_unparsed)
            if flat_weeks:
                for wk, sh_list in sorted(flat_weeks.items()):
                    blocks.append({"sheet": sheet["name"], "week_start": wk, "shifts": sh_list})

    # Include any roster staff referenced even before resolution
    for rname in roster_names:
        if rname not in roster_roles:
            roster_roles[rname] = "Teaching Assistant"

    matched_map = {}
    new_staff_map = {}
    weeks_map = {}

    # Seed new_staff_map from Staff List too? Only create staff who appear in Staff List OR have shifts
    for blk in blocks:
        wk = blk["week_start"]
        wk_entry = weeks_map.setdefault(wk, {"week_start": wk, "sheets": [], "shifts": [], "_seen": set()})
        if blk["sheet"] not in wk_entry["sheets"]:
            wk_entry["sheets"].append(blk["sheet"])
        for sh in blk["shifts"]:
            canonical, db_match, warn = _resolve_staff_name(sh["raw_name"], roster_names, existing_staff)
            if warn:
                warnings.append(warn)
            if db_match is not None:
                matched_map[db_match["id"]] = {
                    "id": db_match["id"],
                    "name": db_match["name"],
                    "source_names": sorted({*(matched_map.get(db_match["id"], {}).get("source_names") or []), sh["raw_name"]}),
                }
                staff_ref = {"mode": "existing", "staff_id": db_match["id"], "name": db_match["name"]}
                dedup_staff = f"id:{db_match['id']}"
            else:
                key = canonical.lower()
                if key not in new_staff_map:
                    role_title = roster_roles.get(canonical) or (sh["kind"] if sh["kind"] != "Teaching" else "Teaching Assistant")
                    new_staff_map[key] = {
                        "temp_key": key,
                        "name": canonical,
                        "role_title": role_title,
                        "default_pin": "1111",
                        "source_names": [],
                    }
                if sh["raw_name"] not in new_staff_map[key]["source_names"]:
                    new_staff_map[key]["source_names"].append(sh["raw_name"])
                staff_ref = {"mode": "new", "temp_key": key, "name": canonical}
                dedup_staff = f"new:{key}"
            dedup_sig = (dedup_staff, sh["day"], sh["start"], sh["end"], sh["kind"])
            if dedup_sig in wk_entry["_seen"]:
                warnings.append(f"Removed duplicate cell in {blk['sheet']}: {canonical} ({sh['day']} {sh['start']}-{sh['end']})")
                continue
            wk_entry["_seen"].add(dedup_sig)
            wk_entry["shifts"].append({
                **staff_ref,
                "day": sh["day"],
                "start": sh["start"],
                "end": sh["end"],
                "kind": sh["kind"],
                "location": sh.get("location", ""),
                "notes": sh.get("notes", ""),
            })

    # Also include Staff List people who had no shifts in the uploaded tabs (so roster stays complete if desired)
    for rname in roster_names:
        canonical, db_match, _ = _resolve_staff_name(rname, roster_names, existing_staff)
        if db_match is not None:
            matched_map.setdefault(db_match["id"], {"id": db_match["id"], "name": db_match["name"], "source_names": [rname]})
        else:
            key = canonical.lower()
            if key not in new_staff_map:
                new_staff_map[key] = {
                    "temp_key": key,
                    "name": canonical,
                    "role_title": roster_roles.get(canonical) or "Teaching Assistant",
                    "default_pin": "1111",
                    "source_names": [rname],
                }

    weeks_out = [weeks_map[wk] for wk in sorted(weeks_map.keys())]
    if not weeks_out:
        raise SchedulingError("No weekly or daily schedule blocks were found in this file.")

    return {
        "ok": True,
        "filename": filename or "schedule",
        "inferred_month": fallback_month_str,
        "weeks": [
            {
                "week_start": w["week_start"],
                "sheets": w["sheets"],
                "shift_count": len(w["shifts"]),
                "shifts": w["shifts"],
            }
            for w in weeks_out
        ],
        "total_shifts": sum(len(w["shifts"]) for w in weeks_out),
        "matched_staff": sorted(matched_map.values(), key=lambda x: x["name"].lower()),
        "new_staff": sorted(new_staff_map.values(), key=lambda x: x["name"].lower()),
        "placeholders_skipped": placeholders_skipped,
        "unparsed_cells": unparsed_cells,
        "warnings": sorted(set(warnings)),
    }


def _unique_placeholder_email(name, existing_emails):
    slug = re.sub(r"[^a-z0-9]+", ".", _norm_ws(name).lower()).strip(".") or "staff"
    candidate = f"{slug}@pending.local"
    idx = 2
    while candidate.lower() in existing_emails:
        candidate = f"{slug}.{idx}@pending.local"
        idx += 1
    existing_emails.add(candidate.lower())
    return candidate


def _create_default_staff_member(conn, pg, branch_id, org_id, name, role_title, existing_emails, hash_fn):
    """Insert a new staff member with default info and PIN 1111, returning new staff dict."""
    pin = "1111"
    pin_hash = hash_fn(pin)
    email = _unique_placeholder_email(name, existing_emails)
    parts = [p for p in _norm_ws(name).split(" ") if p]
    initials = "".join(p[0] for p in parts).upper()[:2] or "ST"
    color = AVATAR_COLORS[sum(ord(ch) for ch in name) % len(AVATAR_COLORS)]
    clean_role_title = (role_title or "Teaching Assistant").strip()[:80]
    notes = "Auto-created from Excel schedule upload (default PIN 1111; update email and PIN in Staff Management)."

    if pg:
        row = conn.execute(
            """
            INSERT INTO public.staff_members(
                organization_id, branch_id, staff_name, role_title, subject, email,
                pin, pin_hash, role, avatar_initials, avatar_color, active, notes
            )
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,true,%s)
            RETURNING id
            """,
            (org_id, branch_id, name, clean_role_title, "All", email, pin, pin_hash, "staff", initials, color, notes),
        ).fetchone()
        new_id = str(row["id"])
    else:
        cur = conn.execute(
            """
            INSERT INTO staff_members(
                branch_id, staff_name, role_title, subject, email,
                pin, pin_hash, role, avatar_initials, avatar_color, active, notes
            )
            VALUES (?,?,?,?,?,?,?,?,?,?,1,?)
            """,
            (branch_id, name, clean_role_title, "All", email, pin, pin_hash, "staff", initials, color, notes),
        )
        new_id = str(cur.lastrowid)

    return {"id": new_id, "name": name, "role": "staff", "role_title": clean_role_title, "email": email, "active": True}


def apply_schedule_workbook_import(
    conn,
    pg,
    branch_id,
    org_id,
    existing_staff,
    actor,
    actor_id,
    manager,
    leave,
    legacy_loader,
    hash_fn,
    file_bytes,
    filename,
    target_month="",
    start_week="",
    mode="merge",
    create_missing_staff=True,
    auto_availability=True,
):
    """Parse workbook, optionally auto-create new staff with PIN 1111, and save week drafts."""
    if not manager:
        raise SchedulingError("Manager permission is required to import schedules.")
    if mode not in {"merge", "replace"}:
        raise SchedulingError("Choose merge or replace import mode.")

    preview = parse_schedule_workbook(
        file_bytes=file_bytes,
        filename=filename,
        existing_staff=existing_staff,
        target_month=target_month,
        start_week=start_week,
    )

    if preview["new_staff"] and not create_missing_staff:
        missing_names = ", ".join(s["name"] for s in preview["new_staff"][:8])
        raise SchedulingError(f"Unmatched staff found ({missing_names}). Enable auto-create staff (PIN 1111) to proceed.")

    email_table = "public.staff_members" if pg else "staff_members"
    existing_emails = {
        str(r["email"]).strip().lower()
        for r in conn.execute(f"SELECT email FROM {email_table} WHERE email IS NOT NULL").fetchall()
    }

    updated_staff = list(existing_staff)
    created_staff = []
    temp_to_id = {}
    for entry in preview["new_staff"]:
        member = _create_default_staff_member(
            conn=conn,
            pg=pg,
            branch_id=branch_id,
            org_id=org_id,
            name=entry["name"],
            role_title=entry.get("role_title") or "Teaching Assistant",
            existing_emails=existing_emails,
            hash_fn=hash_fn,
        )
        temp_to_id[entry["temp_key"]] = member["id"]
        updated_staff.append(member)
        created_staff.append({"id": member["id"], "name": member["name"], "role_title": member["role_title"], "email": member["email"], "pin": "1111"})

    store = Scheduler(
        conn,
        f"{org_id or 'local'}:{branch_id}",
        updated_staff,
        actor,
        staff_id=actor_id,
        manager=manager,
        pg=pg,
        leave=leave,
        legacy_loader=legacy_loader,
    )

    # Seed open availability windows for newly created staff if requested so they can publish cleanly
    if auto_availability and created_staff:
        earliest_day = min(s["day"] for w in preview["weeks"] for s in w["shifts"]) if preview["total_shifts"] else date.today().isoformat()
        eff_monday = (date.fromisoformat(earliest_day) - timedelta(days=date.fromisoformat(earliest_day).weekday())).isoformat()
        full_week = {str(d): [{"start": "08:00", "end": "21:00"}] for d in range(7)}
        for member in created_staff:
            store.availability({
                "staff_id": member["id"],
                "effective_from": eff_monday,
                "revision": 0,
                "windows": full_week,
            })

    weeks_saved = 0
    total_saved_shifts = 0
    all_conflicts = []
    all_warnings = []
    for wk in preview["weeks"]:
        wk_row = store.week(wk["week_start"])
        existing_shifts = json.loads(wk_row["draft_json"]) if mode == "merge" else []
        dedup_key = lambda s: (s["staff_id"], s["day"], s["start"], s["end"], s.get("kind") or "Teaching")
        seen = {dedup_key(s) for s in existing_shifts}
        merged = list(existing_shifts)
        added_here = 0
        for item in wk["shifts"]:
            sid = item["staff_id"] if item["mode"] == "existing" else temp_to_id[item["temp_key"]]
            candidate = {
                "id": str(uuid.uuid4()),
                "staff_id": sid,
                "day": item["day"],
                "start": item["start"],
                "end": item["end"],
                "break_minutes": 0,
                "kind": item["kind"] or "Teaching",
                "location": item.get("location") or "",
                "notes": item.get("notes") or "",
            }
            k = dedup_key(candidate)
            if k not in seen:
                seen.add(k)
                merged.append(candidate)
                added_here += 1
        res = store.save({"week_start": wk["week_start"], "revision": wk_row["revision"], "shifts": merged})
        weeks_saved += 1
        total_saved_shifts += added_here
        all_conflicts.extend(res.get("conflicts") or [])
        all_warnings.extend(res.get("warnings") or [])

    store.audit("import_workbook", {
        "filename": preview["filename"],
        "mode": mode,
        "weeks": [w["week_start"] for w in preview["weeks"]],
        "created_staff_count": len(created_staff),
        "imported_shifts": total_saved_shifts,
    })

    return {
        "ok": True,
        "filename": preview["filename"],
        "inferred_month": preview["inferred_month"],
        "weeks_updated": weeks_saved,
        "shifts_imported": total_saved_shifts,
        "created_staff": created_staff,
        "matched_staff_count": len(preview["matched_staff"]),
        "placeholders_skipped": len(preview["placeholders_skipped"]),
        "unparsed_cells": preview["unparsed_cells"],
        "conflicts": sorted(set(all_conflicts)),
        "warnings": sorted(set(preview["warnings"] + all_warnings)),
        "first_week": preview["weeks"][0]["week_start"],
    }
