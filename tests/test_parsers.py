"""Unit tests for deterministic parsers, shift windows, and identification hierarchy."""

from datetime import date

from app.utils.parsers import (
    average_durations,
    extract_email_context,
    extract_shift_type_from_text,
    extract_store_code_from_text,
    extract_store_header,
    get_front_timer_column_for_store,
    infer_shift_from_hourly_rows,
    infer_shift_from_time_range,
    is_hour_in_shift_window,
    parse_currency,
    parse_duration,
    parse_int,
    parse_metric_shift_window,
    parse_percent,
    parse_report_date,
    parse_shift_window,
    parse_time_to_minutes,
    resolve_identifier_by_priority,
)


def test_parse_currency_handles_commas_and_negatives():
    assert parse_currency("$3,754.12") == 3754.12
    assert parse_currency("$770.67") == 770.67
    assert parse_currency("($12.50)") == -12.50
    assert parse_currency(None) is None


def test_parse_duration_handles_mm_ss_and_h_mm_ss():
    short = parse_duration("5:39")
    assert short is not None
    assert short.minutes == 5
    assert short.seconds == 39
    assert short.total_seconds == 339

    long_dur = parse_duration("1:02:25")
    assert long_dur is not None
    assert long_dur.minutes == 62
    assert long_dur.seconds == 25
    assert long_dur.total_seconds == 3745


def test_average_durations_excludes_zero_by_default():
    avg = average_durations(["2:57", "1:42", "2:20", "2:38", "0:42", "0:00"], exclude_zero=True)
    assert avg is not None
    assert avg.minutes == 2
    assert avg.seconds == 4
    assert average_durations(["0:00", "00:00"], exclude_zero=True) is None


def test_shift_window_half_open_boundaries():
    schedule = {
        "tuesday": {
            "shift1": {"from": "10:00 AM", "to": "4:00 PM"},
            "shift2": {"from": "4:00 PM", "to": "10:00 PM"},
        }
    }
    s1_start, s1_end, _ = parse_shift_window(schedule, date(2026, 12, 22), "Shift 1")
    assert (s1_start, s1_end) == (600, 960)
    assert is_hour_in_shift_window("9:00 AM", s1_start, s1_end) is False
    assert is_hour_in_shift_window("10:00 AM", s1_start, s1_end) is True
    assert is_hour_in_shift_window("3:00 PM - 3:59 PM", s1_start, s1_end) is True
    assert is_hour_in_shift_window("4:00 PM", s1_start, s1_end) is False

    s2_start, s2_end, _ = parse_shift_window(schedule, date(2026, 12, 22), "Shift 2")
    assert (s2_start, s2_end) == (960, 1320)
    assert is_hour_in_shift_window("3:00 PM", s2_start, s2_end) is False
    assert is_hour_in_shift_window("4:00 PM", s2_start, s2_end) is True
    assert is_hour_in_shift_window("9:00 PM - 9:59 PM", s2_start, s2_end) is True
    assert is_hour_in_shift_window("10:00 PM", s2_start, s2_end) is False

    assert parse_time_to_minutes("16:00") == 960
    assert parse_time_to_minutes("12:00 AM") == 0


def test_parse_metric_shift_window_defaults_and_toggles():
    # Defaults when no store schedule is configured yet
    assert parse_metric_shift_window(None, date(2026, 12, 22), "Shift 1", "netSales") == (
        600,
        960,
        "10:00 AM – 4:00 PM",
        True,
    )
    assert parse_metric_shift_window(None, date(2026, 12, 22), "Shift 2", "netSales") == (
        960,
        1260,
        "4:00 PM – 9:00 PM",
        True,
    )
    assert parse_metric_shift_window(None, date(2026, 12, 22), "Shift 1", "laborCost") == (
        540,
        960,
        "9:00 AM – 4:00 PM",
        True,
    )
    assert parse_metric_shift_window(None, date(2026, 12, 22), "Shift 2", "laborCost") == (
        0,
        0,
        "Disabled (Shift 2)",
        False,
    )

    schedule = {
        "sunday": {
            "isOpen": False,
            "netSales": {
                "shift1": {"enabled": True, "from": "10:00 AM", "to": "4:00 PM"},
                "shift2": {"enabled": True, "from": "4:00 PM", "to": "9:00 PM"},
            },
            "laborCost": {
                "shift1": {"enabled": True, "from": "9:00 AM", "to": "4:00 PM"},
                "shift2": {"enabled": True, "from": "4:00 PM", "to": "11:00 PM"},
            },
        },
        "tuesday": {
            "isOpen": True,
            "netSales": {
                "shift1": {"enabled": True, "from": "10:00 AM", "to": "4:00 PM"},
                "shift2": {"enabled": False, "from": "5:00 PM", "to": "9:00 PM"},
            },
            "laborCost": {
                "shift1": {"enabled": True, "from": "9:00 AM", "to": "4:00 PM"},
                "shift2": {"enabled": True, "from": "4:00 PM", "to": "12:00 AM"},
            },
        },
    }
    # Closed day disables both metrics
    assert parse_metric_shift_window(schedule, date(2026, 12, 20), "Shift 1", "netSales")[3] is False
    assert parse_metric_shift_window(schedule, date(2026, 12, 20), "Shift 2", "laborCost")[3] is False

    # Independent Shift 2 toggle on Tuesday
    ns_s2 = parse_metric_shift_window(schedule, date(2026, 12, 22), "Shift 2", "netSales")
    lc_s2 = parse_metric_shift_window(schedule, date(2026, 12, 22), "Shift 2", "laborCost")
    assert ns_s2 == (1020, 1260, "5:00 PM – 9:00 PM (Disabled)", False)
    assert lc_s2 == (0, 0, "Disabled (Shift 2)", False)


def test_store_column_mapping_and_aliases():
    assert get_front_timer_column_for_store("10912") == "fc_expo"
    assert get_front_timer_column_for_store("43246") == "fc_expo"
    assert get_front_timer_column_for_store("13129") == "dt_expeditor"
    assert extract_store_code_from_text("Elijay Store Report") == "10912"
    assert extract_store_code_from_text("Ellijay, GA 30540", allow_bare_five_digit=False) == "10912"
    assert extract_store_code_from_text("Office Zip 30540", allow_bare_five_digit=False) is None


def test_resolve_identifier_strict_priority_order():
    # Subject beats Body beats Filename beats PDF
    res = resolve_identifier_by_priority(
        subject="HME ZOOM Nitro: Summary Daypart Report for DQ Metter #43246",
        body="Please see the attached PDF for the Summary report by Daypart 1.",
        filename="122226_43246_Summary_DP_Evening Shift .pdf",
        pdf_store_code="10912",
        pdf_shift_type="Shift 2",
    )
    assert res["store_code"] == "43246"
    assert res["store_source"] == "subject"
    assert res["shift_type"] == "Shift 1"
    assert res["shift_source"] == "body"

    # When subject/body omit shift, filename wins (including trailing space before .pdf)
    res_fn = resolve_identifier_by_priority(
        subject="HME Report",
        body="Attached.",
        filename="122226_13129_Summary_DP_Evening Shift .pdf",
    )
    assert res_fn["store_code"] == "13129"
    assert res_fn["shift_type"] == "Shift 2"
    assert res_fn["report_date"] == date(2026, 12, 22)


def test_infer_shift_from_hourly_rows():
    daytime = [
        {"hour": "10:00 AM", "net_sales": 50.0, "labor_cost": 20.0},
        {"hour": "2:00 PM", "net_sales": 120.0, "labor_cost": 30.0},
    ]
    full_day = daytime + [{"hour": "9:00 PM", "net_sales": 80.0, "labor_cost": 25.0}]
    assert infer_shift_from_hourly_rows(daytime, shift2_start_min=960) == "Shift 1"
    assert infer_shift_from_hourly_rows(full_day, shift2_start_min=960) == "Shift 2"


def test_parse_report_date_long_and_numeric():
    assert parse_report_date("Tuesday, November 24, 2026") == date(2026, 11, 24)
    assert parse_report_date("11/24/2026 2:15:04 PM") == date(2026, 11, 24)
    assert parse_report_date("2026-11-24") == date(2026, 11, 24)
    assert parse_report_date("Date Range: 12/22/2026 10:30:00 AM to 12/22/2026 9:29:59 PM") == date(2026, 12, 22)
    assert parse_report_date("122226_43246_Summary_DP_Morning Shift.pdf", allow_compact_mmddyy=True) == date(2026, 12, 22)


def test_extract_store_header():
    code, name = extract_store_header("Kitchen Speed of Service by Hour\n10912 - Ellijay, GA - GC-B")
    assert code == "10912"
    assert name == "10912 - Ellijay, GA - GC-B"

    code_hme, _ = extract_store_header("Day Report\nStore: #43246\nPrint Date: 12/22/2026 9:30:01 PM")
    assert code_hme == "43246"

    code_all, name_all = extract_store_header("Sales and Labor Report by Hour\nAll DQ Locations")
    assert code_all is None
    assert name_all == "All DQ Locations"


def test_parse_int_and_percent():
    assert parse_int("1,301") == 1301
    assert parse_percent("20.53%") == 20.53


def test_extract_email_context():
    ctx = extract_email_context(
        subject="[10912] Daily Back Office Reports - Shift 2 - 2026-11-24",
        sender="reports@dq.com",
    )
    assert ctx["store_code"] == "10912"
    assert ctx["shift_type"] == "Shift 2"
    assert ctx["report_date"] == date(2026, 11, 24)

    ctx_alias = extract_email_context(
        subject="Shift 1 Closeout",
        recipients=["inbox+10912@restoorbit.com"],
    )
    assert ctx_alias["store_code"] == "10912"
    assert ctx_alias["shift_type"] == "Shift 1"


def test_hme_shift_and_store_identification_edge_cases():
    # Metter / Jasper body phrasing for Shift 1/2 and Daypart 1/2
    assert (
        extract_shift_type_from_text("Please see the attached PDF for the Summary report by Shift 1.")
        == "Shift 1"
    )
    assert (
        extract_shift_type_from_text("Please see the attached PDF for the Summary report by Shift 2.")
        == "Shift 2"
    )
    assert (
        extract_shift_type_from_text("Please see the attached PDF for the Summary report by Daypart 1.")
        == "Shift 1"
    )
    assert (
        extract_shift_type_from_text("Please see the attached PDF for the Summary report by Daypart 2.")
        == "Shift 2"
    )
    # Explicit Shift 2 beats soft "morning" greeting
    assert (
        extract_shift_type_from_text("Good morning, please see the attached PDF for Summary report by Shift 2.")
        == "Shift 2"
    )
    # Ambiguous generic "Shift Report" in subject returns None
    assert extract_shift_type_from_text("HME ZOOM: Dairy Queen #10912 - Shift Report") is None
    assert extract_shift_type_from_text("1st Shift Summary") == "Shift 1"
    assert extract_shift_type_from_text("2nd Shift Summary") == "Shift 2"

    # Store # : 10912 (hash before colon) and subject formats
    assert extract_store_code_from_text("Store # :      10912", allow_bare_five_digit=False) == "10912"
    assert extract_store_code_from_text("HME ZOOM: Dairy Queen #10912 - Shift Report") == "10912"
    assert extract_store_code_from_text("HME ZOOM Nitro: Summary Shift Report for DQ Metter #43246") == "43246"
    assert extract_store_code_from_text("HME ZOOM Nitro: Summary Shift Report for DQ Jasper #13129") == "13129"

    # Short date + single-letter A/P meridiem + time range inference
    assert parse_report_date("THU 12/31/26   09:30:10P") == date(2026, 12, 31)
    assert parse_time_to_minutes("10:30A") == 630
    assert parse_time_to_minutes("04:00P") == 960
    assert infer_shift_from_time_range("THU 12/31/26 10:30A", "THU 12/31/26 03:59P") == "Shift 1"
    assert infer_shift_from_time_range("THU 12/31/26 04:00P", "THU 12/31/26 10:29P") == "Shift 2"
