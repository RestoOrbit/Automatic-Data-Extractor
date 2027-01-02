"""Human-readable, structured, rotating audit log file writer for PDF/email extraction tracking.

Logs every processed, skipped, duplicate, or failed PDF with:
- Exact processing timestamp & email received timestamp
- Email sender, subject, message ID, UID (never body or secrets)
- PDF filename, size, SHA-256 fingerprint, report type
- Store code/name, shift type/window, business date, and how each was identified
- Exact extracted & imported metric values (Sales & Labor, Front Timer, Service Time, Cars Over 4:30)
- Target daily_shift_id, import action, processing time, warnings, and errors
"""

import logging
import re
from datetime import date, datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_SEPARATOR = "=" * 88
_SUB_SEPARATOR = "-" * 88
_CTRL_CHARS_RE = re.compile(r"[\r\n\t\x00-\x1f\x7f]+")

_REPORT_DISPLAY_NAMES: dict[str, str] = {
    "sales_and_labor_by_hour": "Sales and Labor Report by Hour",
    "kitchen_speed_of_service_by_hour": "Kitchen Speed of Service by Hour",
    "hme_zoom_nitro_day_report": "HME ZOOM Nitro Summary Daypart Report",
    "unknown": "Unknown / Unrecognized Report",
}

_COLUMN_DISPLAY_NAMES: dict[str, str] = {
    "fc_expo": "FC Expo",
    "dt_expeditor": "DT Expeditor",
    "dt_expo": "DT Expo",
    "dt_expo_window": "DT Expo Window",
}


def _safe_text(value: Any, max_len: int = 300) -> str:
    """Prevent log-injection by stripping newlines/control chars and bounding length."""
    if value is None:
        return "N/A"
    cleaned = _CTRL_CHARS_RE.sub(" ", str(value)).strip()
    if not cleaned:
        return "N/A"
    return cleaned if len(cleaned) <= max_len else cleaned[: max_len - 3] + "..."


def _resolve_tz(tz_name: str | None) -> timezone | ZoneInfo:
    if not tz_name:
        return timezone.utc
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, Exception):
        return timezone.utc


def _format_dt(value: datetime | str | None, tz: timezone | ZoneInfo) -> str:
    if value is None:
        return "N/A"
    dt_obj: datetime | None = None
    if isinstance(value, datetime):
        dt_obj = value
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            return "N/A"
        try:
            dt_obj = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return _safe_text(raw, 80)

    if dt_obj.tzinfo is None:
        dt_obj = dt_obj.replace(tzinfo=timezone.utc)
    localized = dt_obj.astimezone(tz)
    tz_label = localized.strftime("%Z") or "UTC"
    return localized.strftime(f"%Y-%m-%d %I:%M:%S %p {tz_label}")


def _format_size(num_bytes: int | None) -> str:
    if num_bytes is None or num_bytes < 0:
        return "N/A"
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def _format_mmss(minutes: Any, seconds: Any) -> str | None:
    if minutes is None or seconds is None:
        return None
    try:
        return f"{int(minutes):02d}:{int(seconds):02d}"
    except (TypeError, ValueError):
        return None


def _format_currency(value: Any) -> str | None:
    if value is None:
        return None
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return None


def _extract_metric_lines(
    report_type: str,
    extracted_data: dict[str, Any],
    mapped_shift: dict[str, Any],
) -> list[tuple[str, str]]:
    """Return ordered (label, human_readable_value) pairs for the report's extracted metrics."""
    lines: list[tuple[str, str]] = []

    if report_type == "sales_and_labor_by_hour":
        net_sales = _format_currency(mapped_shift.get("net_sales"))
        labor_cost = _format_currency(mapped_shift.get("labor_cost"))
        labor_pct = mapped_shift.get("labor_percent")
        shift_totals = (
            extracted_data.get("applied_shift_totals")
            or extracted_data.get("shift_totals_preview")
            or {}
        )
        if net_sales is not None:
            lines.append(("Net Sales", net_sales))
        last_hour_sales = _format_currency(mapped_shift.get("last_hour_sales"))
        if last_hour_sales is not None:
            bucket = extracted_data.get("applied_last_hour_bucket") or shift_totals.get("last_hour_bucket")
            lh_display = f"{last_hour_sales}  [hour: {bucket}]" if bucket else last_hour_sales
            lines.append(("Last Hour Sales", lh_display))
        if labor_cost is not None:
            lines.append(("Labor Cost", labor_cost))
        if labor_pct is not None:
            lines.append(("Labor Percent", f"{float(labor_pct):.2f}%"))
        ns_hours = shift_totals.get("net_sales_hours_included")
        lc_hours = shift_totals.get("labor_cost_hours_included")
        if ns_hours is not None or lc_hours is not None:
            ns_label = ", ".join(str(h) for h in (ns_hours or [])) or "None"
            lc_label = ", ".join(str(h) for h in (lc_hours or [])) or "None"
            lines.append(("Net Sales Hours", ns_label))
            lines.append(("Labor Cost Hours", lc_label))
        elif shift_totals.get("hours_included"):
            hours_str = ", ".join(str(h) for h in shift_totals["hours_included"])
            lines.append(("Hours Included", hours_str))
        if shift_totals.get("guests") is not None:
            lines.append(("Guests / Orders", f"{shift_totals.get('guests')} / {shift_totals.get('orders', 0)}"))
        full_totals = extracted_data.get("totals") or {}
        if full_totals.get("net_sales") is not None:
            full_ns = _format_currency(full_totals.get("net_sales"))
            full_lc = _format_currency(full_totals.get("labor_cost"))
            lines.append(("Full-Day Ref.", f"Net Sales {full_ns} | Labor {full_lc}"))

    elif report_type == "kitchen_speed_of_service_by_hour":
        col_key = str(extracted_data.get("front_timer_column") or "")
        col_label = _COLUMN_DISPLAY_NAMES.get(col_key, col_key or "N/A")
        ft_str = _format_mmss(
            mapped_shift.get("front_timer_minutes"),
            mapped_shift.get("front_timer_seconds"),
        )
        if ft_str is not None:
            lines.append(("Front Timer (Avg)", f"{ft_str}  [column: {col_label}]"))
        else:
            lines.append(("Front Timer (Avg)", f"N/A  [column: {col_label}]"))
        rows_count = extracted_data.get("applied_shift_rows_count") or extracted_data.get(
            "shift_rows_count"
        )
        if rows_count is not None:
            lines.append(("Hourly Rows Used", str(rows_count)))
        if extracted_data.get("generated_at_raw"):
            lines.append(("Report Generated", _safe_text(extracted_data["generated_at_raw"], 80)))

    elif report_type == "hme_zoom_nitro_day_report":
        shift_str = _format_mmss(
            mapped_shift.get("shift_minutes"),
            mapped_shift.get("shift_seconds"),
        )
        if shift_str is not None:
            lines.append(("Avg Shift Time", f"{shift_str}  [Row: Lane Total, Col: Avg Time]"))
        over_430 = mapped_shift.get("cars_over_430")
        total_cars = mapped_shift.get("cars_over_430_total")
        over_pct = mapped_shift.get("cars_over_430_percent")
        if over_430 is not None or total_cars is not None:
            goal_label = extracted_data.get("goal_d_threshold") or "04:30"
            source_group = extracted_data.get("goal_430_source_group")
            goal_tag = f"{source_group}: {goal_label}" if source_group else f"Goal >= {goal_label}"
            pct_text = (
                f" ({int(over_pct) if float(over_pct).is_integer() else float(over_pct)}%)"
                if over_pct is not None
                else ""
            )
            lines.append(
                (
                    "Cars Over 4:30",
                    f"{over_430 if over_430 is not None else 'N/A'} / {total_cars if total_cars is not None else 'N/A'}{pct_text}  [{goal_tag}]",
                )
            )
        if extracted_data.get("date_range_start") or extracted_data.get("date_range_end"):
            lines.append(
                ("Report Date Range", f"{_safe_text(extracted_data.get('date_range_start'), 40)} to {_safe_text(extracted_data.get('date_range_end'), 40)}")
            )

    else:
        # Generic/custom rule fields fallback
        for key in (
            "net_sales",
            "labor_cost",
            "labor_percent",
            "last_hour_sales",
            "front_timer_minutes",
            "front_timer_seconds",
            "shift_minutes",
            "shift_seconds",
            "cars_over_430",
            "cars_over_430_total",
            "pulled_cars",
            "trainees_count",
        ):
            val = mapped_shift.get(key)
            if val is not None:
                lines.append((key.replace("_", " ").title(), _safe_text(val, 80)))

    return lines


def build_audit_record(
    *,
    job_id: UUID | str | None,
    source_type: str,
    status: str,
    import_action: str | None = None,
    import_message: str | None = None,
    filename: str,
    file_sha256: str | None = None,
    file_size_bytes: int | None = None,
    report_type: str,
    report_title: str | None = None,
    store_code: str | None = None,
    store_name: str | None = None,
    store_source: str | None = None,
    shift_type: str | None = None,
    shift_source: str | None = None,
    shift_window: str | None = None,
    report_date: date | str | None = None,
    target_daily_shift_id: UUID | str | None = None,
    email_meta: dict[str, Any] | None = None,
    extracted_data: dict[str, Any] | None = None,
    mapped_shift: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    error_message: str | None = None,
    processing_ms: int | None = None,
    logged_at: datetime | None = None,
    tz_name: str = "America/New_York",
) -> dict[str, Any]:
    """Build a structured, JSON-serializable audit record matching the log file format."""
    tz = _resolve_tz(tz_name)
    meta = email_meta or {}
    ext_data = extracted_data or {}
    mapped = mapped_shift or {}
    effective_tz_at = logged_at or datetime.now(timezone.utc)
    display_report = report_title or _REPORT_DISPLAY_NAMES.get(report_type, report_type)

    effective_window = (
        shift_window
        or ext_data.get("applied_shift_window")
        or ext_data.get("shift_window_preview")
    )
    metric_pairs = _extract_metric_lines(report_type, ext_data, mapped)

    return {
        "logged_at": effective_tz_at.isoformat(),
        "logged_at_display": _format_dt(effective_tz_at, tz),
        "job_id": str(job_id) if job_id else None,
        "status": status,
        "import_action": import_action,
        "import_message": import_message,
        "source_type": source_type,
        "email": {
            "sender": _safe_text(meta.get("sender")) if meta.get("sender") else None,
            "subject": _safe_text(meta.get("subject")) if meta.get("subject") else None,
            "message_id": _safe_text(meta.get("message_id"), 200) if meta.get("message_id") else None,
            "uid": _safe_text(meta.get("uid"), 64) if meta.get("uid") else None,
            "received_at": (
                meta["received_at"].isoformat()
                if isinstance(meta.get("received_at"), datetime)
                else (str(meta.get("received_at")) if meta.get("received_at") else None)
            ),
            "received_at_display": _format_dt(meta.get("received_at"), tz)
            if meta.get("received_at")
            else None,
        },
        "pdf": {
            "filename": _safe_text(filename, 260),
            "size_bytes": file_size_bytes,
            "size_display": _format_size(file_size_bytes),
            "sha256": file_sha256,
            "report_type": report_type,
            "report_title": _safe_text(display_report, 160),
        },
        "routing": {
            "store_code": store_code or mapped.get("store_code"),
            "store_name": store_name or mapped.get("store_name_hint"),
            "store_matched_via": store_source or ext_data.get("store_matched_via"),
            "shift_type": shift_type or mapped.get("shift_type"),
            "shift_matched_via": shift_source or ext_data.get("shift_matched_via"),
            "shift_window": effective_window,
            "business_date": (
                report_date.isoformat()
                if isinstance(report_date, date)
                else (str(report_date) if report_date else None)
            ),
            "target_daily_shift_id": str(target_daily_shift_id) if target_daily_shift_id else None,
        },
        "metrics": [{"label": k, "value": v} for k, v in metric_pairs],
        "warnings": [_safe_text(w, 260) for w in (warnings or [])],
        "error_message": _safe_text(error_message, 400) if error_message else None,
        "processing_ms": processing_ms,
    }


def format_audit_entry(record: dict[str, Any]) -> str:
    """Render a structured audit record as a clean, human-readable multi-line log block."""
    status = str(record.get("status") or "unknown").upper()
    action = record.get("import_action")
    header_status = f"{status} ({action})" if action else status
    email_info = record.get("email") or {}
    pdf_info = record.get("pdf") or {}
    routing = record.get("routing") or {}
    metrics = record.get("metrics") or []
    warnings = record.get("warnings") or []

    store_code = routing.get("store_code")
    store_name = routing.get("store_name")
    if store_code and store_name and str(store_code) not in str(store_name):
        store_display = f"#{store_code} - {store_name}"
    else:
        store_display = store_name or (f"#{store_code}" if store_code else "Unresolved")
    if routing.get("store_matched_via"):
        store_display += f"  [matched via: {routing['store_matched_via']}]"

    shift_display = routing.get("shift_type") or "N/A"
    if routing.get("shift_window"):
        shift_display += f" ({routing['shift_window']})"
    if routing.get("shift_matched_via"):
        shift_display += f"  [matched via: {routing['shift_matched_via']}]"

    sha = pdf_info.get("sha256") or ""
    sha_short = f"{sha[:12]}..." if len(sha) > 12 else (sha or "N/A")

    lines = [
        _SEPARATOR,
        f"[EXTRACTION AUDIT] {record.get('logged_at_display') or 'N/A'}  |  STATUS: {header_status}",
        _SUB_SEPARATOR,
        f"Source          : {str(record.get('source_type') or 'unknown').upper()}",
    ]

    if str(record.get("source_type") or "").lower() == "email" or email_info.get("sender"):
        lines.extend(
            [
                f"Email From      : {_safe_text(email_info.get('sender'))}",
                f"Email Subject   : {_safe_text(email_info.get('subject'))}",
                f"Email Received  : {email_info.get('received_at_display') or 'N/A'}",
                f"Email ID / UID  : {_safe_text(email_info.get('message_id'), 120)} | UID: {_safe_text(email_info.get('uid'), 40)}",
            ]
        )

    lines.extend(
        [
            f"PDF File        : {_safe_text(pdf_info.get('filename'), 200)} ({pdf_info.get('size_display') or 'N/A'} | sha256: {sha_short})",
            f"Report Type     : {_safe_text(pdf_info.get('report_title'), 160)}",
            f"Store           : {store_display}",
            f"Shift           : {shift_display}",
            f"Business Date   : {routing.get('business_date') or 'N/A'}",
        ]
    )

    if metrics:
        lines.append(_SUB_SEPARATOR)
        lines.append("Extracted & Imported Data:")
        for item in metrics:
            lines.append(f"  - {item['label']:<20}: {item['value']}")

    if record.get("import_message"):
        lines.append(f"Result Note     : {_safe_text(record['import_message'], 300)}")
    if routing.get("target_daily_shift_id"):
        lines.append(f"Target Shift ID : {routing['target_daily_shift_id']}")
    if warnings:
        lines.append("Warnings        :")
        for w in warnings:
            lines.append(f"  ! {_safe_text(w, 260)}")
    if record.get("error_message"):
        lines.append(f"Error           : {_safe_text(record['error_message'], 360)}")

    lines.append(
        f"Processing Time : {record['processing_ms']} ms"
        if record.get("processing_ms") is not None
        else "Processing Time : N/A"
    )
    lines.append(f"Job ID          : {record.get('job_id') or 'N/A'}")
    lines.append(_SEPARATOR)
    return "\n".join(lines)


def build_audit_record_from_db_row(
    row: dict[str, Any],
    *,
    tz_name: str = "America/New_York",
) -> dict[str, Any]:
    """Convert an extractor_jobs (optionally joined with stores) row into a readable audit record."""
    return build_audit_record(
        job_id=row.get("id"),
        source_type=row.get("source_type") or "unknown",
        status=row.get("status") or "unknown",
        filename=row.get("filename") or "unknown.pdf",
        file_sha256=row.get("file_sha256"),
        file_size_bytes=row.get("file_size_bytes"),
        report_type=row.get("report_type") or "unknown",
        store_code=row.get("store_code"),
        store_name=row.get("store_name"),
        shift_type=row.get("shift_type"),
        report_date=row.get("report_date"),
        target_daily_shift_id=row.get("target_daily_shift_id"),
        email_meta={
            "sender": row.get("email_sender"),
            "subject": row.get("email_subject"),
            "message_id": row.get("email_message_id"),
            "uid": row.get("email_uid"),
            "received_at": row.get("email_received_at"),
        },
        extracted_data=row.get("extracted_data") or {},
        mapped_shift=row.get("mapped_shift_payload") or {},
        warnings=row.get("warnings") or [],
        error_message=row.get("error_message"),
        processing_ms=row.get("processing_ms"),
        logged_at=row.get("created_at"),
        tz_name=tz_name,
    )


class ExtractionAuditLogger:
    """Thread-safe rotating file logger writing human-readable extraction audit entries."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._enabled = bool(settings.AUDIT_LOG_ENABLED and settings.ENV != "test")
        self._tz_name = settings.AUDIT_LOG_TIMEZONE
        self._log_path = Path(settings.AUDIT_LOG_FILE)
        self._file_logger: logging.Logger | None = None
        self._init_error_logged = False

    @property
    def log_path(self) -> Path:
        return self._log_path

    def _get_file_logger(self) -> logging.Logger | None:
        if not self._enabled:
            return None
        if self._file_logger is not None:
            return self._file_logger
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            resolved_path = str(self._log_path.resolve())
            audit_log = logging.getLogger(f"extraction.audit.{resolved_path}")
            audit_log.setLevel(logging.INFO)
            audit_log.propagate = False

            # Avoid attaching duplicate handlers if multiple pipeline instances share the same path
            has_handler = any(
                isinstance(h, RotatingFileHandler) and h.baseFilename == resolved_path
                for h in audit_log.handlers
            )
            if not has_handler:
                handler = RotatingFileHandler(
                    resolved_path,
                    maxBytes=self._settings.AUDIT_LOG_MAX_BYTES,
                    backupCount=self._settings.AUDIT_LOG_BACKUP_COUNT,
                    encoding="utf-8",
                )
                handler.setFormatter(logging.Formatter("%(message)s"))
                audit_log.addHandler(handler)

            self._file_logger = audit_log
            return audit_log
        except Exception as exc:
            if not self._init_error_logged:
                logger.warning("audit_log_file_init_failed", path=str(self._log_path), error=str(exc))
                self._init_error_logged = True
            return None

    def record_job(self, **kwargs: Any) -> dict[str, Any]:
        """Build audit record, append formatted block to the rotating log file, and emit summary."""
        record = build_audit_record(**kwargs, tz_name=self._tz_name)
        file_logger = self._get_file_logger()
        if file_logger is not None:
            try:
                file_logger.info(format_audit_entry(record))
            except Exception as exc:
                logger.warning("audit_log_write_failed", error=str(exc))
        return record
