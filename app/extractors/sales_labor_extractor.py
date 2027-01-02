"""Extractor for 'Sales and Labor Report by Hour' back-office PDFs."""

import re
from datetime import date
from typing import Any

from app.extractors.base import BaseReportExtractor
from app.extractors.pdf_reader import ParsedPdfDocument
from app.models.schemas import ExtractionResult, MappedShiftFields
from app.utils.parsers import (
    extract_store_header,
    filter_rows_by_shift_window,
    infer_shift_from_hourly_rows,
    parse_currency,
    parse_float,
    parse_int,
    parse_metric_shift_window,
    parse_percent,
    parse_report_date,
    parse_time_to_minutes,
)

# Matches rows like:
# Total   $3,754.12   301   $12.47   301   $12.47   61.22   $770.67   20.53%
_TOTAL_LINE_RE = re.compile(
    r"^Total\s+"
    r"(\$?[\d,]+\.\d{2})\s+"
    r"([\d,]+)\s+"
    r"(\$?[\d,]+\.\d{2})\s+"
    r"([\d,]+)\s+"
    r"(\$?[\d,]+\.\d{2})\s+"
    r"([\d,]+\.\d{2})\s+"
    r"(\$?[\d,]+\.\d{2})\s+"
    r"([\d.]+%?)",
    re.IGNORECASE,
)

# Matches hourly rows like:
# 10:00 AM   $131.27   9   $14.59   9   $14.59   7.25   $102.72   78.25%
_HOURLY_LINE_RE = re.compile(
    r"^(\d{1,2}:\d{2}\s*(?:AM|PM))\s+"
    r"(\$?[\d,]+\.\d{2})\s+"
    r"([\d,]+)\s+"
    r"(\$?[\d,]+\.\d{2})\s+"
    r"([\d,]+)\s+"
    r"(\$?[\d,]+\.\d{2})\s+"
    r"([\d,]+\.\d{2})\s+"
    r"(\$?[\d,]+\.\d{2})\s+"
    r"([\d.]+%?)",
    re.IGNORECASE,
)

_GENERATED_AT_RE = re.compile(
    r"(\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}:\d{2}\s*(?:AM|PM)(?:\s*\([^)]+\).*?)?)$",
    re.IGNORECASE | re.MULTILINE,
)


def compute_sales_labor_for_window(
    hourly_rows: list[dict[str, Any]],
    start_min: int,
    end_min: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Sum Net Sales, Labor Dollars, Labor Hours, Guests, Orders strictly within [start_min, end_min)."""
    matched_rows = filter_rows_by_shift_window(hourly_rows, start_min, end_min)
    net_sales = round(sum(float(r.get("net_sales") or 0.0) for r in matched_rows), 2)
    labor_cost = round(sum(float(r.get("labor_cost") or 0.0) for r in matched_rows), 2)
    labor_hours = round(sum(float(r.get("labor_hours") or 0.0) for r in matched_rows), 2)
    guests = sum(int(r.get("guests") or 0) for r in matched_rows)
    orders = sum(int(r.get("orders") or 0) for r in matched_rows)
    labor_percent = round((labor_cost / net_sales) * 100, 2) if net_sales > 0 else 0.0

    shift_totals = {
        "net_sales": net_sales,
        "labor_cost": labor_cost,
        "labor_hours": labor_hours,
        "labor_percent": labor_percent,
        "guests": guests,
        "orders": orders,
        "hours_included": [r.get("hour") for r in matched_rows],
    }
    return shift_totals, matched_rows


def compute_last_hour_sales(
    hourly_rows: list[dict[str, Any]],
    ns_start: int,
    ns_end: int,
    ns_enabled: bool = True,
) -> tuple[float, str | None]:
    """Return (last_hour_sales, matched_hour_label) for the final hour ending at ns_end.

    Example: if Net Sales Shift 2 ends at 10:00 PM (ns_end = 1320), the target hour bucket
    is 9:00 PM ([1260, 1320)). Returns (0.0, None) when disabled or no matching row exists.
    """
    if not ns_enabled or not hourly_rows or ns_end <= ns_start:
        return 0.0, None

    target_hour_start = ((ns_end - 1) // 60) * 60
    if target_hour_start < ns_start:
        target_hour_start = ns_start

    matched_total = 0.0
    matched_label: str | None = None

    for row in hourly_rows:
        hour_label = str(row.get("hour") or "").strip()
        h_min = parse_time_to_minutes(hour_label)
        if h_min is None:
            continue

        effective_min = h_min
        if ns_end > 1440 and h_min < ns_start:
            effective_min = h_min + 1440

        if target_hour_start <= effective_min < ns_end and ns_start <= effective_min:
            matched_total += float(row.get("net_sales") or 0.0)
            if matched_label is None:
                matched_label = hour_label

    return round(matched_total, 2), matched_label


def compute_sales_labor_for_windows(
    hourly_rows: list[dict[str, Any]],
    net_sales_window: tuple[int, int, bool] | tuple[int, int],
    labor_cost_window: tuple[int, int, bool] | tuple[int, int],
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Compute Net Sales (plus Guests/Orders) and Labor Cost (plus Labor Hours) using separate [start, end) windows.

    Labor Percent is always derived as (labor_cost / net_sales) * 100 when net_sales > 0, else 0.0.
    """
    ns_start, ns_end = net_sales_window[0], net_sales_window[1]
    ns_enabled = bool(net_sales_window[2]) if len(net_sales_window) > 2 else True
    lc_start, lc_end = labor_cost_window[0], labor_cost_window[1]
    lc_enabled = bool(labor_cost_window[2]) if len(labor_cost_window) > 2 else True

    ns_rows = filter_rows_by_shift_window(hourly_rows, ns_start, ns_end) if ns_enabled else []
    lc_rows = filter_rows_by_shift_window(hourly_rows, lc_start, lc_end) if lc_enabled else []

    net_sales = round(sum(float(r.get("net_sales") or 0.0) for r in ns_rows), 2)
    guests = sum(int(r.get("guests") or 0) for r in ns_rows)
    orders = sum(int(r.get("orders") or 0) for r in ns_rows)

    labor_cost = (
        round(sum(float(r.get("labor_cost") or 0.0) for r in lc_rows), 2)
        if lc_enabled
        else None
    )
    labor_hours = (
        round(sum(float(r.get("labor_hours") or 0.0) for r in lc_rows), 2)
        if lc_enabled
        else None
    )
    labor_percent = (
        round((labor_cost / net_sales) * 100, 2)
        if (lc_enabled and labor_cost is not None and net_sales > 0)
        else (0.0 if lc_enabled else None)
    )

    ns_hours = [r.get("hour") for r in ns_rows]
    lc_hours = [r.get("hour") for r in lc_rows]
    combined_hours: list[Any] = []
    for hour_label in ns_hours + lc_hours:
        if hour_label not in combined_hours:
            combined_hours.append(hour_label)

    shift_totals = {
        "net_sales": net_sales,
        "labor_cost": labor_cost,
        "labor_hours": labor_hours,
        "labor_percent": labor_percent,
        "guests": guests,
        "orders": orders,
        "hours_included": combined_hours,
        "net_sales_hours_included": ns_hours,
        "labor_cost_hours_included": lc_hours,
        "net_sales_enabled": ns_enabled,
        "labor_cost_enabled": lc_enabled,
    }
    return shift_totals, ns_rows, lc_rows


class SalesAndLaborExtractor(BaseReportExtractor):
    """Extracts hourly Sales & Labor rows and aggregates strictly per configured shift timings."""

    report_type = "sales_and_labor_by_hour"
    report_title = "Sales and Labor Report by Hour"

    def can_handle(self, doc: ParsedPdfDocument, filename: str = "") -> float:
        text_lower = doc.full_text.lower()
        score = 0.0
        if "sales and labor report by hour" in text_lower:
            score += 0.7
        elif "sales and labor" in text_lower:
            score += 0.45

        if "net sales" in text_lower and "labor dollars" in text_lower:
            score += 0.25
        if "labor percent" in text_lower:
            score += 0.05
        return round(min(score, 1.0), 4)

    def _extract_from_tables(self, doc: ParsedPdfDocument) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        totals: dict[str, Any] = {}
        hourly_rows: list[dict[str, Any]] = []

        for table in doc.tables:
            if not table:
                continue

            header_idx = None
            col_map: dict[str, int] = {}
            for idx, row in enumerate(table):
                joined = " ".join(c.lower() for c in row)
                if "net sales" in joined and ("labor" in joined or "guests" in joined):
                    header_idx = idx
                    for col_i, cell in enumerate(row):
                        key = cell.lower().strip()
                        if key == "hour" or key.startswith("hour"):
                            col_map["hour"] = col_i
                        elif "net sales" in key:
                            col_map["net_sales"] = col_i
                        elif key == "guests":
                            col_map["guests"] = col_i
                        elif "guest average" in key:
                            col_map["guest_average"] = col_i
                        elif key == "orders":
                            col_map["orders"] = col_i
                        elif "order average" in key:
                            col_map["order_average"] = col_i
                        elif "labor hours" in key:
                            col_map["labor_hours"] = col_i
                        elif "labor dollars" in key or "labor cost" in key:
                            col_map["labor_cost"] = col_i
                        elif "labor percent" in key:
                            col_map["labor_percent"] = col_i
                    break

            if header_idx is None or "net_sales" not in col_map:
                continue

            def _cell(row: list[str], field: str) -> str | None:
                pos = col_map.get(field)
                if pos is None or pos >= len(row):
                    return None
                return row[pos]

            for row in table[header_idx + 1 :]:
                label = (row[col_map.get("hour", 0)] if row else "").strip()
                if not label:
                    continue

                if label.lower() == "total":
                    totals = {
                        "net_sales": parse_currency(_cell(row, "net_sales")),
                        "guests": parse_int(_cell(row, "guests")),
                        "guest_average": parse_currency(_cell(row, "guest_average")),
                        "orders": parse_int(_cell(row, "orders")),
                        "order_average": parse_currency(_cell(row, "order_average")),
                        "labor_hours": parse_float(_cell(row, "labor_hours")),
                        "labor_cost": parse_currency(_cell(row, "labor_cost")),
                        "labor_percent": parse_percent(_cell(row, "labor_percent")),
                    }
                elif re.match(r"^\d{1,2}:\d{2}\s*(?:AM|PM)$", label, re.IGNORECASE):
                    hourly_rows.append(
                        {
                            "hour": label,
                            "net_sales": parse_currency(_cell(row, "net_sales")),
                            "guests": parse_int(_cell(row, "guests")),
                            "orders": parse_int(_cell(row, "orders")),
                            "labor_hours": parse_float(_cell(row, "labor_hours")),
                            "labor_cost": parse_currency(_cell(row, "labor_cost")),
                            "labor_percent": parse_percent(_cell(row, "labor_percent")),
                        }
                    )

        return totals, hourly_rows

    def _extract_from_lines(self, doc: ParsedPdfDocument) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        totals: dict[str, Any] = {}
        hourly_rows: list[dict[str, Any]] = []

        for line in doc.lines:
            normalized = " ".join(line.split())
            total_match = _TOTAL_LINE_RE.match(normalized)
            if total_match:
                totals = {
                    "net_sales": parse_currency(total_match.group(1)),
                    "guests": parse_int(total_match.group(2)),
                    "guest_average": parse_currency(total_match.group(3)),
                    "orders": parse_int(total_match.group(4)),
                    "order_average": parse_currency(total_match.group(5)),
                    "labor_hours": parse_float(total_match.group(6)),
                    "labor_cost": parse_currency(total_match.group(7)),
                    "labor_percent": parse_percent(total_match.group(8)),
                }
                continue

            hour_match = _HOURLY_LINE_RE.match(normalized)
            if hour_match:
                hourly_rows.append(
                    {
                        "hour": hour_match.group(1),
                        "net_sales": parse_currency(hour_match.group(2)),
                        "guests": parse_int(hour_match.group(3)),
                        "orders": parse_int(hour_match.group(5)),
                        "labor_hours": parse_float(hour_match.group(7)),
                        "labor_cost": parse_currency(hour_match.group(8)),
                        "labor_percent": parse_percent(hour_match.group(9)),
                    }
                )

        return totals, hourly_rows

    def extract(
        self,
        doc: ParsedPdfDocument,
        filename: str = "",
        default_shift_type: str | None = None,
    ) -> ExtractionResult:
        store_code, store_name = extract_store_header(doc.full_text)
        report_date = parse_report_date(doc.full_text) or parse_report_date(
            filename, allow_compact_mmddyy=True
        )
        gen_match = _GENERATED_AT_RE.search(doc.full_text)
        generated_at_raw = gen_match.group(1).strip() if gen_match else None

        # Prefer layout line regex first (fast & immune to borderless column split quirks),
        # then fallback to pdfplumber table extraction.
        line_totals, line_hourly = self._extract_from_lines(doc)
        table_totals, table_hourly = self._extract_from_tables(doc)

        totals = line_totals if line_totals.get("net_sales") is not None else table_totals
        hourly_rows = line_hourly or table_hourly
        warnings: list[str] = []

        # Compute shift-window preview totals using default Net Sales & Labor Cost windows
        # (ShiftImporter recomputes strictly using the store's PostgreSQL shift_schedule.)
        inferred_shift = infer_shift_from_hourly_rows(hourly_rows)
        effective_shift = default_shift_type or inferred_shift or "Shift 2"
        preview_date = report_date or date.today()
        ns_start, ns_end, ns_label, ns_enabled = parse_metric_shift_window(
            None, preview_date, effective_shift, "netSales"
        )
        lc_start, lc_end, lc_label, lc_enabled = parse_metric_shift_window(
            None, preview_date, effective_shift, "laborCost"
        )
        window_label = f"Net Sales: {ns_label} | Labor Cost: {lc_label}"

        if hourly_rows:
            shift_totals, _, _ = compute_sales_labor_for_windows(
                hourly_rows,
                (ns_start, ns_end, ns_enabled),
                (lc_start, lc_end, lc_enabled),
            )
            net_sales = shift_totals["net_sales"]
            labor_cost = shift_totals["labor_cost"]
            labor_percent = shift_totals["labor_percent"]
            if effective_shift == "Shift 2":
                last_hour_sales, last_hour_bucket = compute_last_hour_sales(
                    hourly_rows, ns_start, ns_end, ns_enabled
                )
                shift_totals["last_hour_sales"] = last_hour_sales
                shift_totals["last_hour_bucket"] = last_hour_bucket
            else:
                last_hour_sales = None
        else:
            shift_totals = None
            net_sales = totals.get("net_sales")
            labor_cost = totals.get("labor_cost") if lc_enabled else None
            labor_percent = totals.get("labor_percent") if lc_enabled else None
            last_hour_sales = None
            warnings.append(
                "Could not extract hourly rows from Sales and Labor report; falling back to report Total"
            )

        if net_sales is None:
            warnings.append("Could not locate Net Sales in Sales and Labor report")
        if lc_enabled and labor_cost is None:
            warnings.append("Could not locate Labor Dollars in Sales and Labor report")

        if store_code is None and store_name == "All DQ Locations":
            warnings.append(
                "Report header specifies 'All DQ Locations' without a specific 5-digit store code"
            )

        confidence = 0.98 if (hourly_rows or (net_sales is not None and labor_cost is not None)) else 0.55

        return ExtractionResult(
            report_type=self.report_type,
            report_title=self.report_title,
            confidence=confidence,
            store_code=store_code,
            store_name=store_name,
            report_date=report_date,
            generated_at_raw=generated_at_raw,
            extracted_data={
                "totals": totals,
                "shift_totals_preview": shift_totals,
                "shift_window_preview": window_label,
                "net_sales_window_preview": ns_label,
                "labor_cost_window_preview": lc_label,
                "hourly_rows": hourly_rows,
            },
            mapped_shift=MappedShiftFields(
                store_code=store_code,
                store_name_hint=store_name,
                shift_date=report_date,
                # Leave shift_type=None so pipeline applies Subject -> Body -> Filename -> PDF -> full-day=Shift 2
                shift_type=None,
                net_sales=net_sales,
                labor_cost=labor_cost,
                labor_percent=labor_percent,
                last_hour_sales=last_hour_sales,
            ),
            warnings=warnings,
        )
