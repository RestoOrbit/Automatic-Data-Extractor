"""Extractor for HME ZOOM Nitro 'Summary Daypart Report' (Day Report) PDFs from zoom@hmeqsr.com."""

import re

from app.extractors.base import BaseReportExtractor
from app.extractors.pdf_reader import ParsedPdfDocument
from app.models.schemas import ExtractionResult, MappedShiftFields
from app.utils.parsers import (
    extract_shift_type_from_text,
    extract_store_code_from_text,
    infer_shift_from_time_range,
    parse_duration,
    parse_int,
    parse_percent,
    parse_report_date,
)

# Row in Summary table:
# Lane Total   220   03:15   12/22/2026 7:50:17 PM   05:07
_LANE_TOTAL_SUMMARY_RE = re.compile(
    r"^Lane\s+Total\s+(?!2\b)(\d[\d,]*)\s+(\d{1,2}:\d{2}(?::\d{2})?)\b",
    re.IGNORECASE,
)

# Matches explicit "04:30 <cars> <pct>%" triples anywhere in a Goal Statistics Lane Total row
_GOAL_430_TRIPLE_RE = re.compile(
    r"\b(0?4:30)\s+(\d[\d,]*)\s+(\d+(?:\.\d+)?)%",
    re.IGNORECASE,
)

# Classic HME ZOOM text Shift Report (e.g. Store #10912):
# Average Time =     3:49
# Total Cars   =    107
# Cars >= 04:30= 29%    31
_TEXT_AVG_TIME_RE = re.compile(
    r"\bAverage\s+Time\s*=\s*(\d{1,2}:\d{2}(?::\d{2})?)\b",
    re.IGNORECASE,
)
_TEXT_TOTAL_CARS_RE = re.compile(
    r"\bTotal\s+Cars\s*=\s*(\d[\d,]*)\b",
    re.IGNORECASE,
)
_TEXT_CARS_GE_430_RE = re.compile(
    r"\bCars\s*>=\s*(0?4:30)\s*=\s*(\d+(?:\.\d+)?)%\s+(\d[\d,]*)\b",
    re.IGNORECASE,
)

_GOAL_430_TOKEN_RE = re.compile(r"^0?4:30$")
_STORE_HEADER_RE = re.compile(r"\bStore\s*#?\s*:?\s*#?\s*(\d{4,6})\b", re.IGNORECASE)
_DATE_RANGE_RE = re.compile(
    r"Date(?:\s+Range)?\s*:?\s*(\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM))"
    r"\s+to\s+"
    r"(\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM))",
    re.IGNORECASE,
)
_FROM_LINE_RE = re.compile(
    r"\bFrom\s*:\s*(?:[A-Za-z]{3}\s+)?(\d{1,2}/\d{1,2}/\d{2,4}\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM|A|P))",
    re.IGNORECASE,
)
_TO_LINE_RE = re.compile(
    r"\bTo\s*:\s*(?:[A-Za-z]{3}\s+)?(\d{1,2}/\d{1,2}/\d{2,4}\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM|A|P))",
    re.IGNORECASE,
)
_PRINT_DATE_RE = re.compile(
    r"Print\s+Date\s*:?\s*(\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM))",
    re.IGNORECASE,
)


def _is_lane_total_label(label: str) -> bool:
    """Strictly match 'Lane Total' and never 'Lane Total 2'."""
    normalized = " ".join(label.lower().split())
    return normalized == "lane total"


def _is_goal_430(value: str | None) -> bool:
    """Return True if value represents the 04:30 / 4:30 goal threshold."""
    if not value:
        return False
    return bool(_GOAL_430_TOKEN_RE.match(value.strip()))


class HmeZoomNitroExtractor(BaseReportExtractor):
    """Extracts Shift Service Time (Avg Time) and 04:30 Goal stats from HME ZOOM Nitro PDFs."""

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
        if "total cars" in text_lower and ("avg time" in text_lower or "average time" in text_lower):
            score += 0.2
        if "cars >= goal d" in text_lower or "cars >=goal d" in text_lower:
            score += 0.1
        if "cars >= 04:30" in text_lower or "cars >= 4:30" in text_lower:
            score += 0.25
        if (
            "day report" in text_lower
            or "daypart summary report" in text_lower
            or "shift summary report" in text_lower
        ) and (
            "menu board" in text_lower or "menu" in text_lower or "lane statistics" in text_lower
        ):
            score += 0.15
        if re.search(r"\bshift\s*[12]\s+report\b", text_lower):
            score += 0.15
        if "summary_dp" in name_lower or "summary_shift" in name_lower or "zoom" in name_lower:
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

    def _extract_goal_430_from_tables(
        self, doc: ParsedPdfDocument
    ) -> tuple[int | None, float | None, str | None, str | None]:
        """Find (cars, percent, goal_time_raw, group_label) for whichever Goal column has 04:30 on 'Lane Total'.

        Searches across all Goal Statistics columns (Goal A, B, C, D, >= Goal D). If 04:30 appears in
        multiple columns (e.g. both '< Goal D' and '>= Goal D'), the last match (>= Goal D) is selected.
        """
        for table in doc.tables:
            if not table:
                continue
            joined_all = " ".join(" ".join(r).lower() for r in table[:5])
            if "goal" not in joined_all:
                continue

            event_col = 0
            data_start_idx = 0
            sub_header_idx: int | None = None
            group_header_idx: int | None = None

            for r_i, row in enumerate(table[:6]):
                row_lower = " ".join(c.lower() for c in row)
                if "cars < goal" in row_lower or "cars >= goal" in row_lower or "cars >=goal" in row_lower:
                    group_header_idx = r_i
                for c_i, cell in enumerate(row):
                    if cell.strip().lower() == "event":
                        event_col = c_i
                        sub_header_idx = r_i
                        data_start_idx = r_i + 1
                        break
                if sub_header_idx is not None:
                    break

            # Build (goal_col, cars_col, pct_col, group_label) triples from sub-header row
            triples: list[tuple[int, int, int, str | None]] = []
            if sub_header_idx is not None:
                sub_header = table[sub_header_idx]
                group_row = table[group_header_idx] if group_header_idx is not None else []
                c_i = 0
                while c_i < len(sub_header):
                    sh = sub_header[c_i].strip().lower()
                    if sh.startswith("goal"):
                        cars_col: int | None = None
                        pct_col: int | None = None
                        for look in range(c_i + 1, min(c_i + 5, len(sub_header))):
                            lsh = sub_header[look].strip().lower()
                            lsh_alpha = re.sub(r"[^a-z]", "", lsh)
                            if "%" in lsh and pct_col is None:
                                pct_col = look
                            elif ("cars" in lsh_alpha or look == c_i + 1) and cars_col is None:
                                cars_col = look
                            elif lsh.startswith("goal"):
                                break

                        group_label: str | None = None
                        for g_idx in range(c_i, -1, -1):
                            if g_idx < len(group_row) and group_row[g_idx].strip():
                                group_label = " ".join(group_row[g_idx].split())
                                break

                        if cars_col is not None and pct_col is not None:
                            triples.append((c_i, cars_col, pct_col, group_label))
                            c_i = pct_col + 1
                            continue
                    c_i += 1

            for row in table[data_start_idx:]:
                if event_col >= len(row) or not _is_lane_total_label(row[event_col]):
                    continue

                matches: list[tuple[int, float | None, str, str | None]] = []
                for g_col, c_col, p_col, g_label in triples:
                    if g_col >= len(row) or c_col >= len(row):
                        continue
                    goal_val = row[g_col].strip()
                    if _is_goal_430(goal_val):
                        cars_val = parse_int(row[c_col])
                        pct_val = parse_percent(row[p_col]) if p_col < len(row) else None
                        if cars_val is not None:
                            matches.append((cars_val, pct_val, goal_val, g_label))

                if matches:
                    return matches[-1]

                # Fallback: scan non-empty cells sequentially for <04:30, cars, pct%>
                non_empty = [c.strip() for c in row[event_col + 1 :] if c.strip()]
                for idx in range(len(non_empty) - 1):
                    if _is_goal_430(non_empty[idx]):
                        cars_val = parse_int(non_empty[idx + 1])
                        pct_val = (
                            parse_percent(non_empty[idx + 2])
                            if idx + 2 < len(non_empty) and "%" in non_empty[idx + 2]
                            else None
                        )
                        if cars_val is not None:
                            matches.append((cars_val, pct_val, non_empty[idx], None))

                if matches:
                    return matches[-1]

        return None, None, None, None

    @staticmethod
    def _extract_lane_total_block(doc: ParsedPdfDocument) -> str:
        """Return text within the 'Lane Total' block (excluding 'Lane Total 2' / 'Longest Times')."""
        lines = doc.lines
        for idx, line in enumerate(lines):
            if _is_lane_total_label(line):
                block: list[str] = []
                for sub in lines[idx + 1 :]:
                    low = sub.strip().lower()
                    if re.match(
                        r"^(?:lane\s+total\s+2|longest\s+times|menu(?:\s+board)?|greet|service|window)\b",
                        low,
                    ):
                        break
                    block.append(sub)
                return "\n".join(block)
        return doc.full_text

    def _extract_summary_from_lines(
        self, doc: ParsedPdfDocument
    ) -> tuple[int | None, str | None]:
        for line in doc.lines:
            normalized = " ".join(line.split())
            match = _LANE_TOTAL_SUMMARY_RE.match(normalized)
            if match:
                return parse_int(match.group(1)), match.group(2).strip()

        # Classic text HME Shift Report fallback (key = value across multiple lines)
        block = self._extract_lane_total_block(doc)
        avg_m = _TEXT_AVG_TIME_RE.search(block)
        cars_m = _TEXT_TOTAL_CARS_RE.search(block)
        if avg_m or cars_m:
            return (
                parse_int(cars_m.group(1)) if cars_m else None,
                avg_m.group(1).strip() if avg_m else None,
            )
        return None, None

    def _extract_goal_430_from_lines(
        self, doc: ParsedPdfDocument
    ) -> tuple[int | None, float | None, str | None, str | None]:
        for line in doc.lines:
            normalized = " ".join(line.split())
            if not normalized.lower().startswith("lane total"):
                continue
            if re.match(r"^lane\s+total\s+2\b", normalized, re.IGNORECASE):
                continue

            matches = _GOAL_430_TRIPLE_RE.findall(normalized)
            if matches:
                goal_raw, cars_raw, pct_raw = matches[-1]
                return parse_int(cars_raw), parse_percent(pct_raw), goal_raw.strip(), None

        # Classic text HME Shift Report: "Cars >= 04:30= 29%    31"
        block = self._extract_lane_total_block(doc)
        text_m = _TEXT_CARS_GE_430_RE.search(block)
        if text_m:
            goal_raw, pct_raw, cars_raw = text_m.group(1), text_m.group(2), text_m.group(3)
            return (
                parse_int(cars_raw),
                parse_percent(pct_raw),
                goal_raw.strip(),
                "Cars >= 04:30",
            )

        return None, None, None, None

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
        if range_match:
            date_range_start = range_match.group(1).strip()
            date_range_end = range_match.group(2).strip()
        else:
            from_m = _FROM_LINE_RE.search(doc.full_text)
            to_m = _TO_LINE_RE.search(doc.full_text)
            date_range_start = from_m.group(1).strip() if from_m else None
            date_range_end = to_m.group(1).strip() if to_m else None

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

        cars_over_430, cars_over_430_pct, goal_threshold, goal_group = self._extract_goal_430_from_tables(doc)
        if cars_over_430 is None:
            line_over, line_pct, line_goal, line_group = self._extract_goal_430_from_lines(doc)
            cars_over_430 = line_over
            cars_over_430_pct = cars_over_430_pct if cars_over_430_pct is not None else line_pct
            goal_threshold = goal_threshold or line_goal
            goal_group = goal_group or line_group

        avg_parts = parse_duration(avg_time_raw)

        # Infer shift from filename, PDF content, or Date Range/From-To timestamps
        pdf_shift = (
            extract_shift_type_from_text(filename)
            or extract_shift_type_from_text(doc.full_text)
            or infer_shift_from_time_range(date_range_start, date_range_end)
        )

        text_lower = doc.full_text.lower()
        if "shift summary report" in text_lower:
            report_title = "HME ZOOM Nitro Summary Shift Report"
        elif re.search(r"\bshift\s*[12]\s+report\b", text_lower) and "goal statistics" not in text_lower:
            report_title = "HME ZOOM Shift Report"
        else:
            report_title = self.report_title

        warnings: list[str] = []
        if avg_parts is None:
            warnings.append("Could not extract 'Avg Time (mm:ss)' from Lane Total row")
        if total_cars is None:
            warnings.append("Could not extract 'Total Cars' from Lane Total row")
        if cars_over_430 is None:
            warnings.append("Could not locate 04:30 goal column on Lane Total row in Goal Statistics table")

        matched_count = sum(x is not None for x in (avg_parts, total_cars, cars_over_430))
        confidence = 0.99 if matched_count == 3 else (0.75 if matched_count >= 2 else 0.45)

        return ExtractionResult(
            report_type=self.report_type,
            report_title=report_title,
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
                "cars_over_goal_percent": cars_over_430_pct,
                "goal_d_threshold": goal_threshold,
                "goal_430_source_group": goal_group,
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
                cars_over_430_percent=cars_over_430_pct,
            ),
            warnings=warnings,
        )
