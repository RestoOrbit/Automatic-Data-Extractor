"""Tests verifying exact PDF extraction for back-office and HME ZOOM Nitro reports."""

from datetime import date

from app.extractors import build_default_registry
from app.extractors.kitchen_speed_extractor import compute_front_timer_for_window
from app.extractors.pdf_reader import read_pdf_document
from app.extractors.sales_labor_extractor import (
    compute_sales_labor_for_window,
    compute_sales_labor_for_windows,
)
from app.utils.parsers import parse_metric_shift_window, parse_shift_window
from tests.fixtures.pdf_factory import (
    build_ellijay_sales_labor_full_day_pdf,
    build_hme_zoom_day_report_pdf,
    build_hme_zoom_metter_daypart_pdf,
    build_jasper_kitchen_speed_pdf,
    build_kitchen_speed_pdf,
    build_sales_and_labor_pdf,
)

_SCHEDULE_10_TO_10 = {
    "tuesday": {
        "shift1": {"from": "10:00 AM", "to": "4:00 PM"},
        "shift2": {"from": "4:00 PM", "to": "10:00 PM"},
    }
}


def test_sales_and_labor_pdf_extraction_daytime_shift1():
    pdf_bytes = build_sales_and_labor_pdf()
    doc = read_pdf_document(pdf_bytes, filename="sales_labor.pdf")
    registry = build_default_registry()

    extractor, score = registry.resolve(doc, "sales_labor.pdf")
    assert extractor is not None
    assert extractor.report_type == "sales_and_labor_by_hour"
    assert score >= 0.7

    result = extractor.extract(doc, filename="sales_labor.pdf", default_shift_type="Shift 1")
    assert result.report_date == date(2026, 11, 24)
    assert result.store_name == "All DQ Locations"
    # Daytime rows inferred as Shift 1; default window 8 AM - 4 PM sums all 6 rows
    assert result.mapped_shift.net_sales == 3754.12
    assert result.mapped_shift.labor_cost == 770.66
    assert result.mapped_shift.labor_percent == 20.53
    assert result.extracted_data["totals"]["net_sales"] == 3754.12
    assert result.extracted_data["totals"]["labor_cost"] == 770.67
    assert len(result.extracted_data["hourly_rows"]) == 6


def test_sales_and_labor_ellijay_full_day_strict_shift_windows():
    pdf_bytes = build_ellijay_sales_labor_full_day_pdf()
    doc = read_pdf_document(pdf_bytes, filename="ellijay_sales_labor.pdf")
    registry = build_default_registry()

    extractor, score = registry.resolve(doc, "ellijay_sales_labor.pdf")
    assert extractor is not None
    assert score >= 0.9

    result = extractor.extract(doc, filename="ellijay_sales_labor.pdf")
    assert result.store_code == "10912"
    assert result.report_date == date(2026, 12, 22)
    rows = result.extracted_data["hourly_rows"]

    # Shift 2: 4:00 PM - 10:00 PM EXCLUDES the 10:00 PM row ($0.00 / $4.22)
    s2_start, s2_end, _ = parse_shift_window(_SCHEDULE_10_TO_10, date(2026, 12, 22), "Shift 2")
    s2_totals, s2_rows = compute_sales_labor_for_window(rows, s2_start, s2_end)
    assert len(s2_rows) == 6
    assert s2_totals["hours_included"] == [
        "4:00 PM",
        "5:00 PM",
        "6:00 PM",
        "7:00 PM",
        "8:00 PM",
        "9:00 PM",
    ]
    assert s2_totals["net_sales"] == 2167.94
    assert s2_totals["labor_cost"] == 424.56
    assert s2_totals["labor_percent"] == 19.58

    # Shift 1: 10:00 AM - 4:00 PM EXCLUDES 9:00 AM ($9.18) and 4:00 PM ($412.24)
    s1_start, s1_end, _ = parse_shift_window(_SCHEDULE_10_TO_10, date(2026, 12, 22), "Shift 1")
    s1_totals, s1_rows = compute_sales_labor_for_window(rows, s1_start, s1_end)
    assert len(s1_rows) == 6
    assert s1_totals["net_sales"] == 2137.93
    assert s1_totals["labor_cost"] == 362.47

    # Exact shift-wise example: 5:00 PM - 9:00 PM sums 5 PM, 6 PM, 7 PM, 8 PM and excludes 9 PM ($99.38)
    example_schedule = {
        "tuesday": {
            "isOpen": True,
            "netSales": {
                "shift1": {"enabled": True, "from": "10:00 AM", "to": "4:00 PM"},
                "shift2": {"enabled": True, "from": "5:00 PM", "to": "9:00 PM"},
            },
            "laborCost": {
                "shift1": {"enabled": True, "from": "9:00 AM", "to": "4:00 PM"},
                "shift2": {"enabled": True, "from": "4:00 PM", "to": "11:00 PM"},
            },
        }
    }
    ns_win = parse_metric_shift_window(example_schedule, date(2026, 12, 22), "Shift 2", "netSales")
    lc_win = parse_metric_shift_window(example_schedule, date(2026, 12, 22), "Shift 2", "laborCost")
    assert lc_win[3] is False
    split_totals, ns_rows, lc_rows = compute_sales_labor_for_windows(
        rows,
        (ns_win[0], ns_win[1], ns_win[3]),
        (lc_win[0], lc_win[1], lc_win[3]),
    )
    assert [r["hour"] for r in ns_rows] == ["5:00 PM", "6:00 PM", "7:00 PM", "8:00 PM"]
    assert split_totals["net_sales"] == 1656.32
    assert lc_rows == []
    assert split_totals["labor_cost"] is None
    assert split_totals["labor_percent"] is None

    # Shift 1 Labor Cost continues to extract normally
    lc_s1_win = parse_metric_shift_window(example_schedule, date(2026, 12, 22), "Shift 1", "laborCost")
    assert lc_s1_win[3] is True
    assert lc_s1_win[0] == 9 * 60
    assert lc_s1_win[1] == 16 * 60


def test_kitchen_speed_ellijay_uses_fc_expo_for_front_timer():
    pdf_bytes = build_kitchen_speed_pdf()
    doc = read_pdf_document(pdf_bytes, filename="kitchen_speed.pdf")
    registry = build_default_registry()

    extractor, score = registry.resolve(doc, "kitchen_speed.pdf")
    assert extractor is not None
    assert extractor.report_type == "kitchen_speed_of_service_by_hour"
    assert score >= 0.7

    result = extractor.extract(doc, filename="kitchen_speed.pdf")
    assert result.report_date == date(2026, 11, 24)
    assert result.store_code == "10912"
    assert result.extracted_data["front_timer_column"] == "fc_expo"
    # Front Timer is avg of FC Expo: 14:07(847) + 5:47(347) + 8:37(517) + 5:39(339) = 2050/4 = 512.5 -> 513s = 08:33
    assert result.mapped_shift.front_timer_minutes == 8
    assert result.mapped_shift.front_timer_seconds == 33
    # Shift overall time must NOT come from Kitchen Speed (it comes from HME ZOOM Nitro)
    assert result.mapped_shift.shift_minutes is None
    assert result.mapped_shift.shift_seconds is None
    assert len(result.extracted_data["hourly_rows"]) == 4


def test_kitchen_speed_jasper_uses_dt_expeditor_and_excludes_zero():
    pdf_bytes = build_jasper_kitchen_speed_pdf()
    doc = read_pdf_document(pdf_bytes, filename="jasper_kitchen_speed.pdf")
    registry = build_default_registry()

    extractor, score = registry.resolve(doc, "jasper_kitchen_speed.pdf")
    assert extractor is not None
    assert extractor.report_type == "kitchen_speed_of_service_by_hour"
    assert score >= 0.9

    result = extractor.extract(doc, filename="jasper_kitchen_speed.pdf")
    assert result.store_code == "13129"
    assert result.report_date == date(2026, 12, 22)
    assert result.extracted_data["front_timer_column"] == "dt_expeditor"
    rows = result.extracted_data["hourly_rows"]
    assert len(rows) == 12
    assert rows[0]["dt_expo_window"] == "3:28"
    assert rows[0]["dt_expeditor"] == "0:47"

    # Shift 2 (4:00 PM - 10:00 PM): 2:57, 1:42, 2:20, 2:38, 0:42 (9:00 PM is 0:00 -> excluded!)
    # (177 + 102 + 140 + 158 + 42) / 5 = 619 / 5 = 123.8 -> 124s = 02:04
    s2_start, s2_end, _ = parse_shift_window(_SCHEDULE_10_TO_10, date(2026, 12, 22), "Shift 2")
    s2_avg, s2_rows, col = compute_front_timer_for_window(rows, "dt_expeditor", s2_start, s2_end)
    assert col == "dt_expeditor"
    assert len(s2_rows) == 6
    assert s2_avg is not None
    assert s2_avg.minutes == 2
    assert s2_avg.seconds == 4

    # Shift 1 (10:00 AM - 4:00 PM): 0:47, 7:19, 3:54, 3:18, 7:32, 2:47
    # (47 + 439 + 234 + 198 + 452 + 167) / 6 = 1537 / 6 = 256.17 -> 256s = 04:16
    s1_start, s1_end, _ = parse_shift_window(_SCHEDULE_10_TO_10, date(2026, 12, 22), "Shift 1")
    s1_avg, s1_rows, _ = compute_front_timer_for_window(rows, "dt_expeditor", s1_start, s1_end)
    assert len(s1_rows) == 6
    assert s1_avg is not None
    assert s1_avg.minutes == 4
    assert s1_avg.seconds == 16


def test_hme_zoom_nitro_day_report_extraction():
    pdf_bytes = build_hme_zoom_day_report_pdf(store_code="10912")
    doc = read_pdf_document(pdf_bytes, filename="122226_10912_Summary_DP_Evening Shift .pdf")
    registry = build_default_registry()

    extractor, score = registry.resolve(doc, "122226_10912_Summary_DP_Evening Shift .pdf")
    assert extractor is not None
    assert extractor.report_type == "hme_zoom_nitro_day_report"
    assert score >= 0.85

    result = extractor.extract(doc, filename="122226_10912_Summary_DP_Evening Shift .pdf")
    assert result.store_code == "10912"
    assert result.report_date == date(2026, 12, 22)
    assert result.mapped_shift.shift_type == "Shift 2"
    assert result.mapped_shift.shift_minutes == 3
    assert result.mapped_shift.shift_seconds == 15
    assert result.mapped_shift.cars_over_430 == 8
    assert result.mapped_shift.cars_over_430_total == 220
    assert result.mapped_shift.cars_over_430_percent == 3.0
    assert result.mapped_shift.front_timer_minutes is None
    assert result.extracted_data["goal_d_threshold"] == "04:30"
    assert result.extracted_data["cars_over_goal_percent"] == 3.0
    assert result.extracted_data["goal_430_source_group"] == "Cars >= Goal D"


def test_hme_zoom_nitro_extracts_0430_from_any_goal_column_and_percent():
    pdf_bytes = build_hme_zoom_metter_daypart_pdf(store_code="43246")
    doc = read_pdf_document(pdf_bytes, filename="122326_43246_Summary_DP_Evening Shift.pdf")
    registry = build_default_registry()

    extractor, score = registry.resolve(doc, "122326_43246_Summary_DP_Evening Shift.pdf")
    assert extractor is not None
    assert extractor.report_type == "hme_zoom_nitro_day_report"
    assert score >= 0.85

    result = extractor.extract(doc, filename="122326_43246_Summary_DP_Evening Shift.pdf")
    assert result.store_code == "43246"
    assert result.report_date == date(2026, 12, 23)
    assert result.mapped_shift.shift_minutes == 2
    assert result.mapped_shift.shift_seconds == 40
    assert result.mapped_shift.cars_over_430 == 6
    assert result.mapped_shift.cars_over_430_total == 54
    assert result.mapped_shift.cars_over_430_percent == 11.0
    assert result.extracted_data["goal_d_threshold"] == "04:30"
    assert result.extracted_data["cars_over_goal_percent"] == 11.0
    assert result.extracted_data["goal_430_source_group"] == "Cars < Goal B"


def test_hme_zoom_classic_shift_report_text_extraction():
    from app.extractors.hme_zoom_extractor import HmeZoomNitroExtractor
    from app.extractors.pdf_reader import ParsedPdfDocument

    text = (
        "Shift 2 Report\n"
        "--------------------\n"
        "THU 12/31/26   09:30:10P\n"
        "Store # :      10912\n"
        "From:THU 12/31/26 04:00P\n"
        "To  :THU 12/31/26 10:29P\n\n"
        "Lane Total\n"
        "------\n"
        "Average Time =     3:49\n"
        "Total Cars   =    107\n"
        "Cars < A    = 22%    24\n"
        "Cars < B    = 14%    15\n"
        "Cars < C    = 15%    16\n"
        "Cars < 04:30= 20%    21\n"
        "Cars >= 04:30= 29%    31\n"
        "Longest Times:\n"
        "12/31/26 05:28:01P 7:04\n"
    )
    doc = ParsedPdfDocument(
        page_count=1,
        full_text=text,
        pages_text=[text],
        tables=[],
        lines=[line.strip() for line in text.splitlines() if line.strip()],
    )
    extractor = HmeZoomNitroExtractor()
    score = extractor.can_handle(doc, "email_shift_report.txt")
    assert score >= 0.7

    res = extractor.extract(doc, filename="email_shift_report.txt")
    assert res.report_type == "hme_zoom_nitro_day_report"
    assert res.store_code == "10912"
    assert res.report_date == date(2026, 12, 31)
    assert res.mapped_shift.shift_type == "Shift 2"
    assert res.mapped_shift.shift_minutes == 3
    assert res.mapped_shift.shift_seconds == 49
    assert res.mapped_shift.cars_over_430 == 31
    assert res.mapped_shift.cars_over_430_total == 107
    assert res.mapped_shift.cars_over_430_percent == 29.0
