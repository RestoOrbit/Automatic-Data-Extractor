"""Deterministic parsers for currencies, percentages, durations, dates, shifts, and store identifiers."""

import json
import re
from datetime import date, datetime
from typing import Any

from app.models.schemas import DurationParts

# Canonical known store metadata for fast, reliable identification (code -> aliases & column)
DEFAULT_STORE_FRONT_TIMER_COLUMNS: dict[str, str] = {
    "10912": "fc_expo",       # Ellijay / Elijay
    "43246": "fc_expo",       # Metter
    "13129": "dt_expeditor",  # Jasper
}

STORE_NAME_ALIASES: dict[str, tuple[str, ...]] = {
    "10912": ("ellijay", "elijay"),
    "43246": ("metter",),
    "13129": ("jasper",),
}

_CURRENCY_RE = re.compile(r"[-+]?\$?\s*([\d,]+(?:\.\d+)?)")
_PERCENT_RE = re.compile(r"([-+]?\d+(?:\.\d+)?)\s*%?")
_STORE_CODE_RE = re.compile(r"\b(\d{4,6})\s*[-–]\s*([A-Za-z][A-Za-z0-9 ,.&'-]*)")
_STORE_HASH_RE = re.compile(r"#\s*(\d{4,6})\b")
_STORE_LABEL_RE = re.compile(r"\bstore\s*#?\s*:?\s*#?\s*(\d{4,6})\b", re.IGNORECASE)
_STORE_FIVE_DIGIT_RE = re.compile(r"(?:^|[\s_\-\[\(+:/])(\d{5})(?=$|[\s_\-\]\),.:/@])")
_LONG_DATE_RE = re.compile(
    r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),?\s+"
    r"([A-Za-z]+\s+\d{1,2},\s+\d{4})",
    re.IGNORECASE,
)
_NUMERIC_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_SHORT_NUMERIC_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2})\b")
_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_COMPACT_MMDDYY_RE = re.compile(r"(?:^|[^0-9])(\d{2})(\d{2})(\d{2})(?:_|[^0-9]|$)")
_DATE_RANGE_START_RE = re.compile(
    r"date\s*range\s*:\s*(\d{1,2}/\d{1,2}/\d{4})\b",
    re.IGNORECASE,
)
_TIME_TOKEN_RE = re.compile(r"\b(\d{1,2}):(\d{2})(?::\d{2})?\s*(AM|PM|A|P)?(?![A-Za-z])", re.IGNORECASE)

# Strong explicit shift/daypart tokens (always take precedence over soft time-of-day words)
_STRONG_SHIFT_1_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:shift[\s_:#-]*1|daypart[\s_:#-]*1|dp[\s_:#-]*1|(?:1st|first)[\s_-]*shift)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_STRONG_SHIFT_2_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:shift[\s_:#-]*2|daypart[\s_:#-]*2|dp[\s_:#-]*2|(?:2nd|second)[\s_-]*shift)(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# Soft time-of-day hints used only when no explicit Shift/Daypart number is present
_SOFT_SHIFT_1_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:morning(?:\s+shift)?|am[\s_-]+shift|lunch(?:\s+shift)?)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_SOFT_SHIFT_2_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:evening(?:\s+shift)?|pm[\s_-]+shift|dinner(?:\s+shift)?|night(?:\s+shift)?)(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# Precompiled store name alias patterns (word-boundary safe)
_STORE_ALIAS_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (code, re.compile(r"\b(?:" + "|".join(re.escape(a) for a in aliases) + r")\b", re.IGNORECASE))
    for code, aliases in STORE_NAME_ALIASES.items()
]


def parse_front_timer_column_map(raw_json: str | None = None) -> dict[str, str]:
    """Parse optional JSON override for store_code -> Kitchen Speed column mapping."""
    mapping = dict(DEFAULT_STORE_FRONT_TIMER_COLUMNS)
    if not raw_json:
        return mapping
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, dict):
            for k, v in parsed.items():
                if isinstance(k, str) and isinstance(v, str) and v.strip():
                    mapping[k.strip()] = re.sub(r"[^a-z0-9]+", "_", v.strip().lower()).strip("_")
    except Exception:
        pass
    return mapping


def get_front_timer_column_for_store(
    store_code: str | None,
    custom_map: dict[str, str] | None = None,
) -> str:
    """Return the canonical Kitchen Speed column key used for Front Timer for a store."""
    mapping = custom_map or DEFAULT_STORE_FRONT_TIMER_COLUMNS
    if store_code and str(store_code).strip() in mapping:
        return mapping[str(store_code).strip()]
    # Default fallback matches majority of stores (Elijay/Metter)
    return "fc_expo"


def parse_currency(raw: str | float | int | None) -> float | None:
    """Parse formatted currency like '$3,754.12' or '($12.50)' into a rounded float."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return round(float(raw), 2)

    text = str(raw).strip()
    if not text:
        return None

    negative = text.startswith("(") and text.endswith(")") or text.startswith("-")
    match = _CURRENCY_RE.search(text.replace("(", "").replace(")", ""))
    if not match:
        return None

    value = float(match.group(1).replace(",", ""))
    return round(-value if negative else value, 2)


def parse_int(raw: str | int | float | None) -> int | None:
    """Parse formatted integer like '1,234' into int."""
    if raw is None:
        return None
    if isinstance(raw, int):
        return raw
    text = re.sub(r"[^\d-]", "", str(raw).strip())
    if not text or text == "-":
        return None
    return int(text)


def parse_float(raw: str | float | int | None) -> float | None:
    """Parse numeric string like '61.22' into float."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    text = str(raw).strip().replace(",", "")
    match = re.search(r"[-+]?\d+(?:\.\d+)?", text)
    return float(match.group(0)) if match else None


def parse_percent(raw: str | float | int | None) -> float | None:
    """Parse percentage string like '20.53%' into float 20.53."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return round(float(raw), 2)
    match = _PERCENT_RE.search(str(raw).strip())
    return round(float(match.group(1)), 2) if match else None


def parse_duration(raw: str | None) -> DurationParts | None:
    """Parse 'MM:SS' (e.g. '5:39') or 'H:MM:SS' (e.g. '1:02:25') into minutes and seconds.

    Note: In RestoOrbit Service Metrics, values are stored as (minutes, seconds),
    so '1:02:25' converts to 62 minutes, 25 seconds.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None

    parts = text.split(":")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        mins = int(parts[0])
        secs = int(parts[1])
    elif len(parts) == 3 and all(p.isdigit() for p in parts):
        hours = int(parts[0])
        mins = hours * 60 + int(parts[1])
        secs = int(parts[2])
    else:
        return None

    if secs >= 60:
        mins += secs // 60
        secs = secs % 60

    total_seconds = mins * 60 + secs
    return DurationParts(
        raw=text,
        minutes=mins,
        seconds=secs,
        total_seconds=total_seconds,
    )


def average_durations(
    raw_values: list[str | None],
    *,
    exclude_zero: bool = True,
) -> DurationParts | None:
    """Compute arithmetic average of MM:SS / H:MM:SS strings, rounded to nearest second."""
    totals: list[int] = []
    for raw in raw_values:
        parsed = parse_duration(raw)
        if parsed is None:
            continue
        if exclude_zero and parsed.total_seconds == 0:
            continue
        totals.append(parsed.total_seconds)

    if not totals:
        return None

    # Exact integer half-up rounding (no floating-point or banker's rounding surprises)
    count = len(totals)
    avg_seconds = (sum(totals) * 2 + count) // (2 * count)
    mins, secs = divmod(avg_seconds, 60)
    return DurationParts(
        raw=f"{mins:02d}:{secs:02d}",
        minutes=mins,
        seconds=secs,
        total_seconds=avg_seconds,
    )


def parse_time_to_minutes(raw: str | None) -> int | None:
    """Parse clock time like '10:00 AM', '4:00 PM', '16:00', or '10:00 AM - 10:59 AM' into minutes since midnight."""
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None

    # For range strings like '10:00 AM - 10:59 AM', use the start time
    start_part = re.split(r"\s*[-–]\s*", text, maxsplit=1)[0].strip()
    match = _TIME_TOKEN_RE.search(start_part)
    if not match:
        return None

    hour = int(match.group(1))
    minute = int(match.group(2))
    ampm = (match.group(3) or "").upper()
    if ampm == "A":
        ampm = "AM"
    elif ampm == "P":
        ampm = "PM"

    if minute < 0 or minute >= 60:
        return None

    if ampm:
        if hour < 1 or hour > 12:
            return None
        if ampm == "AM":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
    else:
        if hour == 24 and minute == 0:
            return 1440
        if hour < 0 or hour > 23:
            return None

    return hour * 60 + minute


# Default metric-specific extraction windows when not yet saved in stores.shift_schedule
DEFAULT_METRIC_SHIFT_WINDOWS: dict[str, dict[str, tuple[str, str]]] = {
    "netSales": {
        "Shift 1": ("10:00 AM", "4:00 PM"),
        "Shift 2": ("4:00 PM", "9:00 PM"),
    },
    "laborCost": {
        "Shift 1": ("9:00 AM", "4:00 PM"),
        # Shift 2 Labor Cost timing slot commented out - Shift 2 Labor Cost should not be extracted
        # "Shift 2": ("4:00 PM", "11:00 PM"),
    },
}

_METRIC_KEY_ALIASES: dict[str, tuple[str, str]] = {
    "netSales": ("netSales", "net_sales"),
    "net_sales": ("netSales", "net_sales"),
    "laborCost": ("laborCost", "labor_cost"),
    "labor_cost": ("laborCost", "labor_cost"),
}


def _coerce_shift_schedule(shift_schedule: dict[str, Any] | str | None) -> dict[str, Any] | None:
    if isinstance(shift_schedule, dict):
        return shift_schedule
    if isinstance(shift_schedule, str):
        try:
            parsed = json.loads(shift_schedule)
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None
    return None


def parse_shift_window(
    shift_schedule: dict[str, Any] | str | None,
    shift_date: date,
    shift_type: str,
) -> tuple[int, int, str]:
    """Return (start_minutes, end_minutes_exclusive, display_label) for a store shift.

    Uses stores.shift_schedule[weekday][shift1|shift2] when configured, else matches
    RestoOrbit backend defaults (8:00 AM - 4:00 PM / 4:00 PM - 12:00 AM).
    If end <= start (e.g. closing at 12:00 AM), end is rolled past midnight (+1440).
    """
    is_shift_1 = shift_type == "Shift 1"
    default_from = "8:00 AM" if is_shift_1 else "4:00 PM"
    default_to = "4:00 PM" if is_shift_1 else "12:00 AM"

    raw_from, raw_to = default_from, default_to
    schedule_dict = _coerce_shift_schedule(shift_schedule)
    if schedule_dict:
        day_key = shift_date.strftime("%A").lower()
        day_cfg = schedule_dict.get(day_key)
        if isinstance(day_cfg, dict):
            shift_cfg = day_cfg.get("shift1" if is_shift_1 else "shift2")
            if isinstance(shift_cfg, dict) and shift_cfg.get("from") and shift_cfg.get("to"):
                raw_from = str(shift_cfg["from"]).strip()
                raw_to = str(shift_cfg["to"]).strip()

    start_min = parse_time_to_minutes(raw_from)
    end_min = parse_time_to_minutes(raw_to)
    if start_min is None or end_min is None:
        start_min = parse_time_to_minutes(default_from) or (480 if is_shift_1 else 960)
        end_min = parse_time_to_minutes(default_to) or (960 if is_shift_1 else 1440)
        raw_from, raw_to = default_from, default_to

    if end_min <= start_min:
        end_min += 1440

    return start_min, end_min, f"{raw_from} – {raw_to}"


def parse_metric_shift_window(
    shift_schedule: dict[str, Any] | None,
    shift_date: date,
    shift_type: str,
    metric_key: str,
) -> tuple[int, int, str, bool]:
    """Return (start_min, end_min_exclusive, display_label, is_enabled) for Net Sales or Labor Cost.

    Defaults when unconfigured:
    - netSales:  Shift 1 = 10:00 AM - 4:00 PM, Shift 2 = 4:00 PM - 9:00 PM
    - laborCost: Shift 1 = 9:00 AM - 4:00 PM,  Shift 2 = 4:00 PM - 11:00 PM
    Respects the shared day Open/Closed flag (isOpen) and the metric's own shift2.enabled flag.
    """
    canonical_key = "netSales" if metric_key in ("netSales", "net_sales") else "laborCost"
    aliases = _METRIC_KEY_ALIASES.get(metric_key, (canonical_key,))
    is_shift_1 = shift_type == "Shift 1"
    shift_field = "shift1" if is_shift_1 else "shift2"

    # Shift 2 Labor Cost extraction is disabled globally
    if canonical_key == "laborCost" and not is_shift_1:
        return 0, 0, "Disabled (Shift 2)", False

    default_from, default_to = DEFAULT_METRIC_SHIFT_WINDOWS[canonical_key][
        "Shift 1" if is_shift_1 else "Shift 2"
    ]

    raw_from, raw_to = default_from, default_to
    is_enabled = True
    disabled_reason: str | None = None

    schedule_dict = _coerce_shift_schedule(shift_schedule)
    if schedule_dict:
        day_key = shift_date.strftime("%A").lower()
        day_cfg = schedule_dict.get(day_key)
        if isinstance(day_cfg, dict):
            if day_cfg.get("isOpen") is False:
                is_enabled = False
                disabled_reason = "Closed"

            metric_cfg = None
            for alias in aliases:
                candidate = day_cfg.get(alias)
                if isinstance(candidate, dict):
                    metric_cfg = candidate
                    break

            if isinstance(metric_cfg, dict):
                shift_cfg = metric_cfg.get(shift_field)
                if isinstance(shift_cfg, dict):
                    if shift_cfg.get("from"):
                        raw_from = str(shift_cfg["from"]).strip()
                    if shift_cfg.get("to"):
                        raw_to = str(shift_cfg["to"]).strip()
                    if is_enabled and not is_shift_1 and shift_cfg.get("enabled") is False:
                        is_enabled = False
                        disabled_reason = "Disabled"

    start_min = parse_time_to_minutes(raw_from)
    end_min = parse_time_to_minutes(raw_to)
    if start_min is None or end_min is None:
        start_min = parse_time_to_minutes(default_from) or (600 if is_shift_1 else 960)
        end_min = parse_time_to_minutes(default_to) or (960 if is_shift_1 else 1260)
        raw_from, raw_to = default_from, default_to

    if end_min <= start_min:
        end_min += 1440

    label = f"{raw_from} – {raw_to}"
    if not is_enabled and disabled_reason:
        label = f"{label} ({disabled_reason})"
    return start_min, end_min, label, is_enabled


def is_hour_in_shift_window(hour_label: str, start_min: int, end_min: int) -> bool:
    """Return True if an hourly row's start time falls inside half-open [start_min, end_min)."""
    h_min = parse_time_to_minutes(hour_label)
    if h_min is None:
        return False
    if start_min <= h_min < end_min:
        return True
    # Handle overnight shifts (e.g. 4:00 PM - 2:00 AM -> [960, 1560))
    if end_min > 1440 and start_min <= (h_min + 1440) < end_min:
        return True
    return False


def filter_rows_by_shift_window(
    hourly_rows: list[dict[str, Any]],
    start_min: int,
    end_min: int,
) -> list[dict[str, Any]]:
    """Filter hourly rows whose 'hour' label falls strictly within [start_min, end_min)."""
    return [
        row
        for row in hourly_rows
        if is_hour_in_shift_window(str(row.get("hour") or ""), start_min, end_min)
    ]


def parse_report_date(text: str, *, allow_compact_mmddyy: bool = False) -> date | None:
    """Extract report date from Date Range, long format, ISO, MM/DD/YYYY, or optional MMDDYY."""
    if not text:
        return None

    range_match = _DATE_RANGE_START_RE.search(text)
    if range_match:
        try:
            return datetime.strptime(range_match.group(1), "%m/%d/%Y").date()
        except ValueError:
            pass

    long_match = _LONG_DATE_RE.search(text)
    if long_match:
        date_fragment = re.sub(r"\s+", " ", long_match.group(1).strip())
        for fmt in ("%B %d, %Y", "%b %d, %Y"):
            try:
                return datetime.strptime(date_fragment, fmt).date()
            except ValueError:
                continue

    iso_match = _ISO_DATE_RE.search(text)
    if iso_match:
        try:
            return date(int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3)))
        except ValueError:
            pass

    num_match = _NUMERIC_DATE_RE.search(text)
    if num_match:
        month, day, year = int(num_match.group(1)), int(num_match.group(2)), int(num_match.group(3))
        try:
            return date(year, month, day)
        except ValueError:
            pass

    short_num_match = _SHORT_NUMERIC_DATE_RE.search(text)
    if short_num_match:
        month, day, yy = (
            int(short_num_match.group(1)),
            int(short_num_match.group(2)),
            int(short_num_match.group(3)),
        )
        try:
            return date(2000 + yy, month, day)
        except ValueError:
            pass

    if allow_compact_mmddyy:
        compact_match = _COMPACT_MMDDYY_RE.search(text)
        if compact_match:
            mm, dd, yy = (
                int(compact_match.group(1)),
                int(compact_match.group(2)),
                int(compact_match.group(3)),
            )
            if 1 <= mm <= 12 and 1 <= dd <= 31:
                try:
                    return date(2000 + yy, mm, dd)
                except ValueError:
                    pass

    return None


def extract_store_code_from_text(
    text: str | None,
    *,
    allow_bare_five_digit: bool = True,
) -> str | None:
    """Extract a store code from text using explicit markers, known codes, or name aliases.

    When allow_bare_five_digit=False (e.g. email body / free text), avoids false positives
    from 5-digit postal codes like 'Ellijay, GA 30540'.
    """
    if not text:
        return None

    for pattern in (_STORE_HASH_RE, _STORE_LABEL_RE):
        match = pattern.search(text)
        if match:
            return match.group(1)

    header_match = _STORE_CODE_RE.search(text)
    if header_match:
        return header_match.group(1)

    # Check known store codes explicitly before generic 5-digit matching
    for known_code in DEFAULT_STORE_FRONT_TIMER_COLUMNS:
        if re.search(rf"(?:^|[\s_\-\[\(+:#/]){re.escape(known_code)}(?=$|[\s_\-\]\),.:/@])", text):
            return known_code

    if allow_bare_five_digit:
        five_digit = _STORE_FIVE_DIGIT_RE.search(text)
        if five_digit:
            return five_digit.group(1)

    for code, pat in _STORE_ALIAS_PATTERNS:
        if pat.search(text):
            return code

    return None


def _pick_earliest_shift_match(
    text: str,
    pat1: re.Pattern[str],
    pat2: re.Pattern[str],
) -> str | None:
    m1 = pat1.search(text)
    m2 = pat2.search(text)
    if m1 and m2:
        return "Shift 1" if m1.start() <= m2.start() else "Shift 2"
    if m1:
        return "Shift 1"
    if m2:
        return "Shift 2"
    return None


def extract_shift_type_from_text(text: str | None) -> str | None:
    """Detect 'Shift 1' or 'Shift 2' from text hints, preferring explicit Shift/Daypart numbers."""
    if not text:
        return None
    strong = _pick_earliest_shift_match(text, _STRONG_SHIFT_1_RE, _STRONG_SHIFT_2_RE)
    if strong:
        return strong
    return _pick_earliest_shift_match(text, _SOFT_SHIFT_1_RE, _SOFT_SHIFT_2_RE)


def infer_shift_from_time_range(
    start_raw: str | None,
    end_raw: str | None,
    *,
    shift2_start_min: int = 960,
) -> str | None:
    """Infer 'Shift 1' vs 'Shift 2' from a report's start/end timestamps (e.g. 10:30 AM - 3:59 PM)."""
    start_min = parse_time_to_minutes(start_raw)
    end_min = parse_time_to_minutes(end_raw)
    if start_min is None and end_min is None:
        return None

    if start_min is not None and end_min is not None and end_min < start_min:
        end_min += 1440

    if start_min is not None and start_min >= shift2_start_min - 30:
        return "Shift 2"
    if end_min is not None and end_min <= shift2_start_min + 15:
        return "Shift 1"
    if end_min is not None and end_min >= shift2_start_min + 60:
        return "Shift 2"
    return None


def resolve_identifier_by_priority(
    *,
    subject: str | None = None,
    body: str | None = None,
    filename: str | None = None,
    pdf_text: str | None = None,
    pdf_store_code: str | None = None,
    pdf_shift_type: str | None = None,
    recipients: list[str] | None = None,
) -> dict[str, Any]:
    """Resolve store_code, shift_type, and report_date strictly in order:
    1. Email Subject
    2. Email Body
    3. PDF Filename / Title
    4. Inside PDF content
    (Recipients used only as a final fallback for store alias emails like inbox+10912@...)
    """
    store_code: str | None = None
    store_source: str | None = None
    for source_name, candidate, allow_bare in (
        ("subject", subject, True),
        ("body", body, False),
        ("filename", filename, True),
        ("pdf_header", pdf_store_code, True),
        ("pdf_text", pdf_text, False),
    ):
        found = extract_store_code_from_text(candidate, allow_bare_five_digit=allow_bare)
        if found:
            store_code = found
            store_source = source_name
            break

    if not store_code and recipients:
        for rcpt in recipients:
            found = extract_store_code_from_text(rcpt)
            if found:
                store_code = found
                store_source = "recipient"
                break

    shift_type: str | None = None
    shift_source: str | None = None
    for source_name, candidate in (
        ("subject", subject),
        ("body", body),
        ("filename", filename),
        ("pdf_shift", pdf_shift_type),
        ("pdf_text", pdf_text),
    ):
        found = extract_shift_type_from_text(candidate)
        if found:
            shift_type = found
            shift_source = source_name
            break

    report_date: date | None = None
    for candidate, allow_compact in (
        (subject, False),
        (body, False),
        (filename, True),
        (pdf_text, False),
    ):
        if not candidate:
            continue
        found_date = parse_report_date(candidate, allow_compact_mmddyy=allow_compact)
        if found_date:
            report_date = found_date
            break

    return {
        "store_code": store_code,
        "store_source": store_source,
        "shift_type": shift_type,
        "shift_source": shift_source,
        "report_date": report_date,
    }


def infer_shift_from_hourly_rows(
    hourly_rows: list[dict[str, Any]],
    shift2_start_min: int = 960,
) -> str | None:
    """Infer Shift 2 for full-day/evening reports and Shift 1 for daytime-only reports.

    Per business rule:
    - If a report contains active data at or after Shift 2 start (e.g. >= 4:00 PM),
      it is a full-day or evening report -> 'Shift 2'.
    - If all active rows are strictly before Shift 2 start (e.g. 10:00 AM - 3:59 PM),
      it is a daytime report -> 'Shift 1'.
    """
    if not hourly_rows:
        return None

    active_minutes: list[int] = []
    for row in hourly_rows:
        h_min = parse_time_to_minutes(str(row.get("hour") or ""))
        if h_min is None:
            continue
        # Consider a row active if it has non-zero sales/labor (Sales & Labor report)
        # or non-zero duration tokens (Kitchen Speed report)
        has_activity = False
        if "net_sales" in row or "labor_cost" in row:
            if (row.get("net_sales") or 0) > 0 or (row.get("labor_cost") or 0) > 0:
                has_activity = True
        else:
            for k, v in row.items():
                if k == "hour":
                    continue
                dur = parse_duration(str(v)) if v is not None else None
                if dur and dur.total_seconds > 0:
                    has_activity = True
                    break
        if has_activity:
            active_minutes.append(h_min)

    if not active_minutes:
        return None

    if max(active_minutes) >= shift2_start_min:
        return "Shift 2"
    return "Shift 1"


def extract_store_header(text: str) -> tuple[str | None, str | None]:
    """Extract (store_code, store_name) from strings like '10912 - Ellijay, GA - GC-B' or 'Store: #10912'."""
    if not text:
        return None, None

    for line in text.splitlines()[:15]:
        clean = " ".join(line.split())
        match = _STORE_CODE_RE.search(clean)
        if match:
            code = match.group(1).strip()
            name = f"{code} - {match.group(2).strip()}"
            return code, name

        label_match = _STORE_LABEL_RE.search(clean)
        if label_match:
            code = label_match.group(1).strip()
            return code, f"Store #{code}"

        hash_match = _STORE_HASH_RE.search(clean)
        if hash_match:
            code = hash_match.group(1).strip()
            return code, f"Store #{code}"

    if "all dq locations" in text.lower():
        return None, "All DQ Locations"

    # Alias fallback in first lines
    top_text = "\n".join(text.splitlines()[:15])
    for code, pat in _STORE_ALIAS_PATTERNS:
        if pat.search(top_text):
            return code, f"Store #{code}"

    return None, None


def extract_email_context(
    subject: str | None = None,
    sender: str | None = None,
    recipients: list[str] | None = None,
    body: str | None = None,
    filename: str | None = None,
) -> dict[str, object]:
    """Extract store_code, shift_type hint, and report_date following Subject -> Body -> Filename hierarchy."""
    resolved = resolve_identifier_by_priority(
        subject=subject,
        body=body,
        filename=filename,
        recipients=recipients,
    )
    # Keep sender fallback only when nothing else matched store_code
    if not resolved["store_code"] and sender:
        resolved["store_code"] = extract_store_code_from_text(sender)

    return {
        "store_code": resolved["store_code"],
        "shift_type": resolved["shift_type"],
        "report_date": resolved["report_date"],
    }
