"""Extractor for HME ZOOM Nitro 'Summary Daypart Report' (Day Report) PDFs from zoom@hmeqsr.com."""

import re
from typing import Any

from app.extractors.base import BaseReportExtractor
from app.extractors.pdf_reader import ParsedPdfDocument
from app.models.schemas import ExtractionResult, MappedShiftFields
from app.utils.parsers import (
    extract_shift_type_from_text,
    extract_store_code_from_text,
    parse_duration,
    parse_int,
    parse_report_date,
)

# Row in Summary table:
# Lane Total   220   03:15   12/22/2026 7:50:17 PM   05:07
_LANE_TOTAL_SUMMARY_RE = re.compile(
    r"^Lane\s+Total\s+(?!2\b)(\d[\d,]*)\s+(\d{1,2}:\d{2}(?::\d{2})?)\b",
    re.IGNORECASE,
)

# Row in Goal Statistics table:
# Lane Total   A 54 25%   B 51 23%   C 33 15%   04:30 74 34%   04:30 8 3%
_LANE_TOTAL_GOAL_RE = re.compile(
    r"^Lane\s+Total\s+(?!2\b).*?"
    r"(?:0?4:30|\d{1,2}:\d{2})\s+(\d[\d,]*)\s+\d+%\s+"
    r"(0?4:30|\d{1,2}:\d{2})\s+(\d[\d,]*)\s+(\d+%)",
    re.IGNORECASE,
)

# Matches explicit "04:30 <cars> <pct>" pairs (used as fallback when line wraps differently)
_GOAL_430_PAIR_RE = re.compile(r"\b0?4:30\s+(\d[\d,]*)\s+\d+%", re.IGNORECASE)

_STORE_HEADER_RE = re.compile(r"\bStore\s*:\s*#?\s*(\d{4,6})\b", re.IGNORECASE)
_DATE_RANGE_RE = re.compile(
    r"Date\s+Range\s*:\s*(\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}:\d{2}\s*(?:AM|PM))"
    r"\s+to\s+"
    r"(\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}:\d{2}\s*(?:AM|PM))",
    re.IGNORECASE,
)
_PRINT_DATE_RE = re.compile(
    r"Print\s+Date\s*:\s*(\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}:\d{2}\s*(?:AM|PM))",
    re.IGNORECASE,
)


def _is_lane_total_label(label: str) -> bool:
    """Strictly match 'Lane Total' and never 'Lane Total 2'."""
    normalized = " ".join(label.lower().split())
    return normalized == "lane total"


class HmeZoomNitroExtractor(BaseReportExtractor):
    """Extracts Shift Service Time (Avg Time) and Cars Over 4:30 from HME ZOOM Nitro PDFs."""

    report_type = "hme_zoom_nitro_day_report"
    report_title = "HME ZOOM Nitro Summary Daypart Report"

    def can_handle(self, doc: ParsedPdfDocument, filename: str = "") -> float:
        text_lower = doc.full_text.lower()
        name_lower = filename.lower()
        score = 0.0

        if "goal statistics" in text_lower:
            score += 0.45
        if "lane total" in text_lower:
            score += 0.25
        if "total cars" in text_lower and "avg time" in text_lower:
            score += 0.2
        if "cars >= goal d" in text_lower or "cars >=goal d" in text_lower:
            score += 0.1
        if "day report" in text_lower and ("menu board" in text_lower or "lane statistics" in text_lower):
            score += 0.15
        if "summary_dp" in name_lower or "zoom" in name_lower:
            score += 0.1

        return round(min(score, 1.0), 4)

    def _extract_summary_from_tables(
        self, doc: ParsedPdfDocument
    ) -> tuple[int | None, str | None]:
        """Extract (total_cars, avg_time_raw) from bordered Event summary table, row 'Lane Total'."""
        for table in doc.tables:
            if not table:
                continue
            header_idx: int | None = None
            event_col = 0
            cars_col: int | None = None
            avg_col: int | None = None

            for idx, row in enumerate(table[:4]):
                joined = " ".join(c.lower() for c in row)
                if "total cars" in joined and "avg time" in joined:
                    header_idx = idx
                    for c_i, cell in enumerate(row):
                        cl = cell.lower()
                        if "event" in cl:
                            event_col = c_i
                        elif "total cars" in cl:
                            cars_col = c_i
                        elif "avg time" in cl:
                            avg_col = c_i
                    break

            if header_idx is None or cars_col is None or avg_col is None:
                continue

            for row in table[header_idx + 1 :]:
                if event_col >= len(row):
                    continue
                if _is_lane_total_label(row[event_col]):
                    total_cars = parse_int(row[cars_col]) if cars_col < len(row) else None
                    avg_raw = row[avg_col].strip() if avg_col < len(row) else None
                    if total_cars is not None and avg_raw:
                        return total_cars, avg_raw

        return None, None

    def _extract_goal_d_from_tables(
        self, doc: ParsedPdfDocument
    ) -> tuple[int | None, str | None]:
        """Extract (cars_over_goal, goal_time_raw) from 'Goal Statistics', row 'Lane Total', 'Cars >= Goal D'."""
        for table in doc.tables:
            if not table:
                continue
            joined_all = " ".join(" ".join(r).lower() for r in table[:4])
            if "goal" not in joined_all or ("cars >= goal d" not in joined_all and "goal d" not in joined_all):
                continue

            # Determine column index of 'Cars >= Goal D' -> 'Cars' subcolumn
            target_goal_col: int | None = None
            target_cars_col: int | None = None
            event_col = 0

            # Scan header rows to find 'Cars >= Goal D' group start column
            group_start: int | None = None
            for row in table[:4]:
                for c_i, cell in enumerate(row):
                    cl = " ".join(cell.lower().split())
                    if "cars >= goal d" in cl or "cars >=goal d" in cl:
                        group_start = c_i
                        break
                if group_start is not None:
                    break

            # Find data start row (first row after 'event' header)
            data_start_idx = 0
            for r_i, row in enumerate(table[:6]):
                for c_i, cell in enumerate(row):
                    if cell.strip().lower() == "event":
                        event_col = c_i
                        data_start_idx = r_i + 1
                        break

            # If group_start was located, look for the 'Goal' and 'Cars' subcolumns from there onward
            if group_start is not None and data_start_idx > 0:
                sub_header = table[data_start_idx - 1]
                for c_i in range(group_start, min(group_start + 3, len(sub_header))):
                    sh = sub_header[c_i].strip().lower()
                    if sh.startswith("goal") and target_goal_col is None:
                        target_goal_col = c_i
                    elif sh == "cars" and target_cars_col is None:
                        target_cars_col = c_i

            for row in table[data_start_idx:]:
                if event_col >= len(row):
                    continue
                if not _is_lane_total_label(row[event_col]):
                    continue

                if target_cars_col is not None and target_cars_col < len(row):
                    cars_val = parse_int(row[target_cars_col])
                    goal_val = (
                        row[target_goal_col].strip()
                        if target_goal_col is not None and target_goal_col < len(row)
                        else None
                    )
                    if cars_val is not None:
                        return cars_val, goal_val

                # Structural fallback: standard Goal Statistics table has 16 columns;
                # last triple is (Goal >= D, Cars >= D, % >= D).
                if len(row) >= 15:
                    goal_val = row[-3].strip()
                    cars_val = parse_int(row[-2])
                    if cars_val is not None and parse_duration(goal_val) is not None:
                        return cars_val, goal_val

        return None, None

    def _extract_summary_from_lines(
        self, doc: ParsedPdfDocument
    ) -> tuple[int | None, str | None]:
        for line in doc.lines:
            normalized = " ".join(line.split())
            match = _LANE_TOTAL_SUMMARY_RE.match(normalized)
            if match:
                return parse_int(match.group(1)), match.group(2).strip()
        return None, None

    def _extract_goal_d_from_lines(
        self, doc: ParsedPdfDocument
    ) -> tuple[int | None, str | None]:
        for line in doc.lines:
            normalized = " ".join(line.split())
            if not normalized.lower().startswith("lane total"):
                continue
            if re.match(r"^lane\s+total\s+2\b", normalized, re.IGNORECASE):
                continue

            match = _LANE_TOTAL_GOAL_RE.match(normalized)
            if match:
                return parse_int(match.group(3)), match.group(2).strip()

            # Check if line has at least two "04:30 <cars> <pct>" segments (< Goal D and >= Goal D)
            pairs = _GOAL_430_PAIR_RE.findall(normalized)
            if len(pairs) >= 2:
                return parse_int(pairs[-1]), "04:30"

        return None, None

    def extract(
        self,
        doc: ParsedPdfDocument,
        filename: str = "",
        default_shift_type: str | None = None,
    ) -> ExtractionResult:
        store_match = _STORE_HEADER_RE.search(doc.full_text)
        store_code = store_match.group(1) if store_match else extract_store_code_from_text(doc.full_text)
        store_name = f"Store #{store_code}" if store_code else None

        range_match = _DATE_RANGE_RE.search(doc.full_text)
        date_range_start = range_match.group(1).strip() if range_match else None
        date_range_end = range_match.group(2).strip() if range_match else None

        print_match = _PRINT_DATE_RE.search(doc.full_text)
        print_date_raw = print_match.group(1).strip() if print_match else None

        # Prefer Date Range start date, then full PDF text, then filename MMDDYY fallback
        report_date = (
            parse_report_date(date_range_start or "")
            or parse_report_date(doc.full_text)
            or parse_report_date(filename, allow_compact_mmddyy=True)
        )

        # Prefer table extraction for bordered HME Day Reports, fall back to regex on lines
        total_cars, avg_time_raw = self._extract_summary_from_tables(doc)
        if total_cars is None or not avg_time_raw:
            line_cars, line_avg = self._extract_summary_from_lines(doc)
            total_cars = total_cars if total_cars is not None else line_cars
            avg_time_raw = avg_time_raw or line_avg

        cars_over_430, goal_threshold = self._extract_goal_d_from_tables(doc)
        if cars_over_430 is None:
            line_over, line_goal = self._extract_goal_d_from_lines(doc)
            cars_over_430 = line_over
            goal_threshold = goal_threshold or line_goal

        avg_parts = parse_duration(avg_time_raw)

        # Infer shift from filename or PDF content only (leave None so Subject->Body->Filename->PDF works)
        pdf_shift = extract_shift_type_from_text(filename) or extract_shift_type_from_text(doc.full_text)

        warnings: list[str] = []
        if avg_parts is None:
            warnings.append("Could not extract 'Avg Time (mm:ss)' from Lane Total row")
        if total_cars is None:
            warnings.append("Could not extract 'Total Cars' from Lane Total row")
        if cars_over_430 is None:
            warnings.append("Could not extract 'Cars >= Goal D' from Goal Statistics Lane Total row")
        if goal_threshold and goal_threshold not in ("04:30", "4:30"):
            warnings.append(
                f"Expected Goal D threshold 04:30 but found '{goal_threshold}' in Goal Statistics table"
            )

        matched_count = sum(x is not None for x in (avg_parts, total_cars, cars_over_430))
        confidence = 0.99 if matched_count == 3 else (0.75 if matched_count >= 2 else 0.45)

        return ExtractionResult(
            report_type=self.report_type,
            report_title=self.report_title,
            confidence=confidence,
            store_code=store_code,
            store_name=store_name,
            report_date=report_date,
            generated_at_raw=print_date_raw,
            extracted_data={
                "date_range_start": date_range_start,
                "date_range_end": date_range_end,
                "lane_total_cars": total_cars,
                "lane_total_avg_time": avg_parts.model_dump() if avg_parts else None,
                "cars_over_goal_d": cars_over_430,
                "goal_d_threshold": goal_threshold,
            },
            mapped_shift=MappedShiftFields(
                store_code=store_code,
                store_name_hint=store_name,
                shift_date=report_date,
                shift_type=pdf_shift,  # type: ignore[arg-type]
                shift_minutes=avg_parts.minutes if avg_parts else None,
                shift_seconds=avg_parts.seconds if avg_parts else None,
                cars_over_430=cars_over_430,
                cars_over_430_total=total_cars,
            ),
            warnings=warnings,
        )
