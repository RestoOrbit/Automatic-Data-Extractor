"""Extractor for 'Kitchen Speed of Service by Hour' back-office PDFs (Elijay, Metter, and Jasper layouts)."""

import re
from datetime import date
from typing import Any

from app.extractors.base import BaseReportExtractor
from app.extractors.pdf_reader import ParsedPdfDocument
from app.models.schemas import DurationParts, ExtractionResult, MappedShiftFields
from app.utils.parsers import (
    average_durations,
    extract_store_header,
    filter_rows_by_shift_window,
    get_front_timer_column_for_store,
    infer_shift_from_hourly_rows,
    parse_duration,
    parse_report_date,
    parse_shift_window,
)

_DURATION_TOKEN_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_HOUR_RANGE_RE = re.compile(
    r"^(\d{1,2}:\d{2}\s*(?:AM|PM)\s*-\s*\d{1,2}:\d{2}\s*(?:AM|PM))\s+(.*)$",
    re.IGNORECASE,
)
_GENERATED_AT_RE = re.compile(
    r"(\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}:\d{2}\s*(?:AM|PM)(?:\s*\([^)]+\).*?)?)$",
    re.IGNORECASE | re.MULTILINE,
)

# Canonical column order for Elijay (#10912) and Metter (#43246)
_CANONICAL_STANDARD_COLUMNS = [
    "dt_chill",
    "dt_hot",
    "dt_expo",
    "fc_hot",
    "fc_chill",
    "fc_dt_fryer",
    "fc_dt_oj",
    "spare_queue",
    "fc_expo",
    "menu_item_header",
    "spare_1",
    "spare_2",
    "spare_3",
    "spare_4",
    "average",
]

# Canonical column order for Jasper (#13129)
_CANONICAL_JASPER_COLUMNS = [
    "blizzard_station",
    "burger_station",
    "dt_expo_window",
    "sandwich_other_station",
    "other_treats_chill_station",
    "fryer_station",
    "spare",
    "spare_queue",
    "dt_expeditor",
    "menu_item_header",
    "popcorn",
    "spare_1",
    "spare_2",
    "spare_3",
    "spare_4",
    "average",
]

# Ordered from most specific (longest) to shortest so prefixes never steal matches
_HEADER_TOKEN_SPECS: list[tuple[str, str]] = [
    ("other treats/chill station", "other_treats_chill_station"),
    ("other treats/chill", "other_treats_chill_station"),
    ("sandwich/other station", "sandwich_other_station"),
    ("sandwich/other", "sandwich_other_station"),
    ("menu item header", "menu_item_header"),
    ("blizzard station", "blizzard_station"),
    ("burger station", "burger_station"),
    ("dt expo window", "dt_expo_window"),
    ("fryer station", "fryer_station"),
    ("dt expeditor", "dt_expeditor"),
    ("fc/dt fryer", "fc_dt_fryer"),
    ("spare queue", "spare_queue"),
    ("fc/dt oj", "fc_dt_oj"),
    ("menu item", "menu_item_header"),
    ("dt chill", "dt_chill"),
    ("dt hot", "dt_hot"),
    ("dt expo", "dt_expo"),
    ("fc hot", "fc_hot"),
    ("fc chill", "fc_chill"),
    ("fc expo", "fc_expo"),
    ("popcorn", "popcorn"),
    ("spare 1", "spare_1"),
    ("spare 2", "spare_2"),
    ("spare 3", "spare_3"),
    ("spare 4", "spare_4"),
    ("average", "average"),
    ("blizzard", "blizzard_station"),
    ("burger", "burger_station"),
    ("fryer", "fryer_station"),
    ("spare", "spare"),
]

_COL_ALIASES: dict[str, str] = {
    "dt_chill": "dt_chill",
    "dt_hot": "dt_hot",
    "dt_expo": "dt_expo",
    "dt_expo_window": "dt_expo_window",
    "dt_expeditor": "dt_expeditor",
    "fc_hot": "fc_hot",
    "fc_chill": "fc_chill",
    "fc_dt_fryer": "fc_dt_fryer",
    "fc_dt_oj": "fc_dt_oj",
    "spare_queue": "spare_queue",
    "fc_expo": "fc_expo",
    "blizzard_station": "blizzard_station",
    "burger_station": "burger_station",
    "sandwich_other_station": "sandwich_other_station",
    "sandwich_other": "sandwich_other_station",
    "other_treats_chill_station": "other_treats_chill_station",
    "other_treats_chill": "other_treats_chill_station",
    "fryer_station": "fryer_station",
    "spare": "spare",
    "popcorn": "popcorn",
    "menu_item_header": "menu_item_header",
    "spare_1": "spare_1",
    "spare_2": "spare_2",
    "spare_3": "spare_3",
    "spare_4": "spare_4",
    "average": "average",
}


def _normalize_col_key(header: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "_", header.lower()).strip("_")
    return _COL_ALIASES.get(clean, clean)


def _span_overlaps(start: int, end: int, used: list[tuple[int, int]]) -> bool:
    return any(not (end <= u_start or start >= u_end) for u_start, u_end in used)


def _detect_columns_from_header_line(line: str) -> list[str] | None:
    """Detect ordered column keys from a single header line without substring collisions."""
    lower = line.lower()
    if "average" not in lower:
        return None
    if not (
        "fc expo" in lower
        or "dt expeditor" in lower
        or "dt expo" in lower
        or "blizzard" in lower
    ):
        return None

    used_spans: list[tuple[int, int]] = []
    found: list[tuple[int, str]] = []
    seen_keys: set[str] = set()

    for phrase, key in _HEADER_TOKEN_SPECS:
        if key in seen_keys:
            continue
        pattern = re.compile(r"\b" + re.escape(phrase) + r"\b")
        for match in pattern.finditer(lower):
            if _span_overlaps(match.start(), match.end(), used_spans):
                continue
            used_spans.append((match.start(), match.end()))
            found.append((match.start(), key))
            seen_keys.add(key)
            break

    # Handle wrapped "Spare\nQueue" line 1 where only "spare" appears before "fc expo" / "dt expeditor"
    if "spare_queue" not in seen_keys:
        anchor_pos = next((pos for pos, k in found if k in ("fc_expo", "dt_expeditor")), None)
        if anchor_pos is not None:
            for match in re.finditer(r"\bspare\b", lower[:anchor_pos]):
                if not _span_overlaps(match.start(), match.end(), used_spans):
                    used_spans.append((match.start(), match.end()))
                    found.append((match.start(), "spare_queue"))
                    seen_keys.add("spare_queue")
                    break

    if len(found) < 10:
        return None

    found.sort(key=lambda item: item[0])
    return [key for _, key in found]


def compute_front_timer_for_window(
    hourly_rows: list[dict[str, Any]],
    column_key: str,
    start_min: int,
    end_min: int,
    *,
    exclude_zero: bool = True,
) -> tuple[DurationParts | None, list[dict[str, Any]], str]:
    """Compute Front Timer average (mm:ss) strictly within [start_min, end_min).

    Returns (average_duration, matched_rows, resolved_column_key).
    """
    filtered_rows = filter_rows_by_shift_window(hourly_rows, start_min, end_min)
    resolved_col = column_key

    raw_values = [row.get(resolved_col) for row in filtered_rows if row.get(resolved_col) is not None]
    avg = average_durations([str(v) for v in raw_values], exclude_zero=exclude_zero)
    return avg, filtered_rows, resolved_col


class KitchenSpeedExtractor(BaseReportExtractor):
    """Extracts store-specific Front Timer (FC Expo or DT Expeditor) averaged per shift timing."""

    report_type = "kitchen_speed_of_service_by_hour"
    report_title = "Kitchen Speed of Service by Hour"

    def can_handle(self, doc: ParsedPdfDocument, filename: str = "") -> float:
        text_lower = doc.full_text.lower()
        score = 0.0
        if "kitchen speed of service by hour" in text_lower:
            score += 0.7
        elif "kitchen speed of service" in text_lower:
            score += 0.45

        if "dt expeditor" in text_lower or "fc expo" in text_lower:
            score += 0.2
        elif "dt expo" in text_lower or "dt expo window" in text_lower:
            score += 0.15

        if "spare queue" in text_lower or "dt chill" in text_lower or "blizzard station" in text_lower:
            score += 0.1

        return round(min(score, 1.0), 4)

    def _default_columns(self, doc: ParsedPdfDocument, store_code: str | None) -> list[str]:
        text_lower = doc.full_text.lower()
        if (
            store_code == "13129"
            or "dt expeditor" in text_lower
            or "blizzard station" in text_lower
            or "popcorn" in text_lower
        ):
            return list(_CANONICAL_JASPER_COLUMNS)
        return list(_CANONICAL_STANDARD_COLUMNS)

    def _extract_from_tables(
        self, doc: ParsedPdfDocument
    ) -> tuple[dict[str, str], list[dict[str, Any]]]:
        averages: dict[str, str] = {}
        hourly_rows: list[dict[str, Any]] = []

        for table in doc.tables:
            if not table:
                continue

            header_idx = None
            col_indices: dict[str, int] = {}
            for idx, row in enumerate(table):
                joined = " ".join(c.lower() for c in row)
                if ("dt expo" in joined or "dt expeditor" in joined or "fc expo" in joined) and (
                    "dt chill" in joined
                    or "fc hot" in joined
                    or "blizzard" in joined
                    or "fryer" in joined
                ):
                    header_idx = idx
                    for col_i, cell in enumerate(row):
                        norm = _normalize_col_key(cell)
                        if norm:
                            col_indices[norm] = col_i
                    break

            if header_idx is None or not (
                "fc_expo" in col_indices or "dt_expeditor" in col_indices or "dt_expo" in col_indices
            ):
                continue

            hour_col = col_indices.get("hour", 0)
            for row in table[header_idx + 1 :]:
                label = (row[hour_col] if hour_col < len(row) else "").strip()
                if not label:
                    continue

                if label.lower() == "average":
                    for key, col_i in col_indices.items():
                        if key == "hour" or col_i >= len(row):
                            continue
                        val = row[col_i].strip()
                        if val:
                            averages[key] = val
                elif _HOUR_RANGE_RE.match(label + " x"):
                    row_data: dict[str, Any] = {"hour": label}
                    for key, col_i in col_indices.items():
                        if key == "hour" or col_i >= len(row):
                            continue
                        if row[col_i].strip():
                            row_data[key] = row[col_i].strip()
                    hourly_rows.append(row_data)

        return averages, hourly_rows

    def _extract_from_lines(
        self, doc: ParsedPdfDocument, store_code: str | None
    ) -> tuple[dict[str, str], list[dict[str, Any]], list[str]]:
        averages: dict[str, str] = {}
        hourly_rows: list[dict[str, Any]] = []

        col_order = self._default_columns(doc, store_code)
        for line in doc.lines[:20]:
            detected = _detect_columns_from_header_line(line)
            if detected:
                col_order = detected
                break

        # Reconcile if a wrapped header line dropped 'spare' or another column vs token count
        sample_row_len = None
        for line in doc.lines:
            normalized = " ".join(line.split())
            hour_match = _HOUR_RANGE_RE.match(normalized)
            if hour_match:
                sample_row_len = len(_DURATION_TOKEN_RE.findall(hour_match.group(2)))
                break

        if sample_row_len is not None and len(col_order) != sample_row_len:
            fallback = (
                list(_CANONICAL_JASPER_COLUMNS)
                if sample_row_len == len(_CANONICAL_JASPER_COLUMNS)
                else list(_CANONICAL_STANDARD_COLUMNS)
            )
            if len(fallback) == sample_row_len:
                col_order = fallback

        for line in doc.lines:
            normalized = " ".join(line.split())
            if normalized.lower().startswith("average"):
                tokens = _DURATION_TOKEN_RE.findall(normalized)
                if len(tokens) >= 3:
                    for key, tok in zip(col_order, tokens):
                        averages[key] = tok
                continue

            hour_match = _HOUR_RANGE_RE.match(normalized)
            if hour_match:
                tokens = _DURATION_TOKEN_RE.findall(hour_match.group(2))
                row_data: dict[str, Any] = {"hour": hour_match.group(1)}
                for key, tok in zip(col_order, tokens):
                    row_data[key] = tok
                hourly_rows.append(row_data)

        return averages, hourly_rows, col_order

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

        line_averages, line_hourly, col_order = self._extract_from_lines(doc, store_code)
        table_averages, table_hourly = self._extract_from_tables(doc)

        target_col = get_front_timer_column_for_store(store_code)
        has_line_target = bool(line_hourly and any(target_col in r for r in line_hourly))
        has_table_target = bool(table_hourly and any(target_col in r for r in table_hourly))

        if has_line_target:
            hourly_rows = line_hourly
            averages = line_averages or table_averages
        elif has_table_target:
            hourly_rows = table_hourly
            averages = table_averages or line_averages
        else:
            hourly_rows = line_hourly or table_hourly
            averages = line_averages or table_averages

        # Compute preliminary Front Timer average using inferred shift & default window
        # (ShiftImporter recomputes strictly using the store's PostgreSQL shift_schedule.)
        inferred_shift = infer_shift_from_hourly_rows(hourly_rows)
        effective_shift = default_shift_type or inferred_shift or "Shift 2"
        preview_date = report_date or date.today()
        start_min, end_min, window_label = parse_shift_window(None, preview_date, effective_shift)

        front_timer_avg, matched_rows, resolved_col = compute_front_timer_for_window(
            hourly_rows,
            target_col,
            start_min,
            end_min,
            exclude_zero=True,
        )

        warnings: list[str] = []
        if not hourly_rows:
            warnings.append("Could not extract any hourly rows from Kitchen Speed report")
        elif front_timer_avg is None:
            warnings.append(
                f"No non-zero '{resolved_col}' values found in default window ({window_label})"
            )

        parsed_averages = {}
        for key, raw_val in averages.items():
            parts = parse_duration(raw_val)
            parsed_averages[key] = parts.model_dump() if parts else raw_val

        dt_expo_raw = averages.get("dt_expo") or averages.get("dt_expo_window")
        dt_expo_parts = parse_duration(dt_expo_raw)

        confidence = 0.98 if (hourly_rows and (front_timer_avg is not None or any(target_col in r for r in hourly_rows))) else 0.55

        return ExtractionResult(
            report_type=self.report_type,
            report_title=self.report_title,
            confidence=confidence,
            store_code=store_code,
            store_name=store_name,
            report_date=report_date,
            generated_at_raw=generated_at_raw,
            extracted_data={
                "columns": col_order,
                "front_timer_column": resolved_col,
                "front_timer_shift_average": (
                    front_timer_avg.model_dump() if front_timer_avg else None
                ),
                "shift_window_preview": window_label,
                "shift_rows_count": len(matched_rows),
                "averages": parsed_averages,
                "dt_expo_average": dt_expo_parts.model_dump() if dt_expo_parts else None,
                "hourly_rows": hourly_rows,
            },
            mapped_shift=MappedShiftFields(
                store_code=store_code,
                store_name_hint=store_name,
                shift_date=report_date,
                # Leave shift_type=None unless explicitly identified by email/filename/caller
                # so ShiftImporter applies strict Subject -> Body -> Filename -> PDF -> full-day=Shift 2
                shift_type=None,
                front_timer_minutes=front_timer_avg.minutes if front_timer_avg else None,
                front_timer_seconds=front_timer_avg.seconds if front_timer_avg else None,
            ),
            warnings=warnings,
        )
