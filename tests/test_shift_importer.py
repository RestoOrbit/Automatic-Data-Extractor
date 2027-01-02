"""Unit tests for ShiftImporter selective field mapping, store schedule recompute, and shift inference."""

from datetime import date

from app.models.schemas import ExtractionResult, MappedShiftFields
from app.services.shift_importer import (
    ShiftImporter,
    infer_shift_type,
    recompute_extraction_for_store_schedule,
    resolve_shift_timing,
)


def test_infer_shift_type_priority():
    assert infer_shift_type("Shift 1", "Shift 2 Report", "Shift 2", "Shift 2") == "Shift 1"
    assert infer_shift_type(None, "Daily Report - Shift 1 Close", "Shift 2", "Shift 2") == "Shift 1"
    assert (
        infer_shift_type(
            None,
            "HME ZOOM Nitro: Summary Daypart Report for DQ Metter #43246",
            "Shift 2",
            "Shift 2",
            email_body="Please see the attached PDF for the Summary report by Daypart 1.",
            filename="122226_43246_Summary_DP_Evening Shift .pdf",
        )
        == "Shift 1"
    )
    assert (
        infer_shift_type(
            None,
            "HME Report",
            None,
            "Shift 1",
            email_body="Attached report.",
            filename="122226_43246_Summary_DP_Evening Shift .pdf",
        )
        == "Shift 2"
    )
    assert infer_shift_type(None, "Daily Report", "Shift 1", "Shift 2") == "Shift 1"
    assert infer_shift_type(None, "Daily Report", None, "Shift 2") == "Shift 2"


def test_build_selective_updates_only_non_null_fields():
    sales_extraction = ExtractionResult(
        report_type="sales_and_labor_by_hour",
        report_title="Sales and Labor Report by Hour",
        confidence=0.98,
        report_date=date(2026, 11, 24),
        mapped_shift=MappedShiftFields(
            shift_date=date(2026, 11, 24),
            net_sales=2167.94,
            labor_cost=424.56,
            labor_percent=19.58,
        ),
    )
    assert ShiftImporter.build_selective_updates(sales_extraction) == {
        "net_sales": 2167.94,
        "labor_cost": 424.56,
        "labor_percent": 19.58,
    }

    speed_extraction = ExtractionResult(
        report_type="kitchen_speed_of_service_by_hour",
        report_title="Kitchen Speed of Service by Hour",
        confidence=0.98,
        store_code="13129",
        report_date=date(2026, 12, 22),
        mapped_shift=MappedShiftFields(
            store_code="13129",
            shift_date=date(2026, 12, 22),
            shift_type="Shift 2",
            front_timer_minutes=2,
            front_timer_seconds=4,
        ),
    )
    assert ShiftImporter.build_selective_updates(speed_extraction) == {
        "service_metrics": {
            "frontTimerMinutes": 2,
            "frontTimerSeconds": 4,
        }
    }

    hme_extraction = ExtractionResult(
        report_type="hme_zoom_nitro_day_report",
        report_title="HME ZOOM Nitro Summary Daypart Report",
        confidence=0.99,
        store_code="10912",
        report_date=date(2026, 12, 22),
        mapped_shift=MappedShiftFields(
            store_code="10912",
            shift_date=date(2026, 12, 22),
            shift_type="Shift 2",
            shift_minutes=3,
            shift_seconds=15,
            cars_over_430=8,
            cars_over_430_total=220,
            cars_over_430_percent=3.0,
        ),
    )
    assert ShiftImporter.build_selective_updates(hme_extraction) == {
        "service_metrics": {
            "shiftMinutes": 3,
            "shiftSeconds": 15,
            "carsOver430": 8,
            "carsOver430Total": 220,
            "carsOver430Percent": 3,
        }
    }

    last_hour_extraction = ExtractionResult(
        report_type="custom_shift2",
        report_title="Custom Shift 2",
        confidence=0.95,
        mapped_shift=MappedShiftFields(
            shift_date=date(2026, 11, 24),
            shift_type="Shift 2",
            last_hour_sales=240.19,
        ),
    )
    assert ShiftImporter.build_selective_updates(last_hour_extraction) == {
        "last_hour_sales": 240.19,
    }


def test_recompute_extraction_for_store_schedule_sales_and_kitchen():
    schedule = {
        "tuesday": {
            "isOpen": True,
            "shift1": {"enabled": True, "from": "10:00 AM", "to": "4:00 PM"},
            "shift2": {"enabled": True, "from": "4:00 PM", "to": "10:00 PM"},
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

    # Sales & Labor recomputed separately: Net Sales (5 PM - 9 PM), Labor Cost (4 PM - 11 PM)
    sales_ext = ExtractionResult(
        report_type="sales_and_labor_by_hour",
        report_title="Sales and Labor Report by Hour",
        confidence=0.98,
        extracted_data={
            "hourly_rows": [
                {"hour": "3:00 PM", "net_sales": 392.83, "labor_cost": 71.04, "labor_hours": 4.58, "guests": 30, "orders": 30},
                {"hour": "4:00 PM", "net_sales": 412.24, "labor_cost": 68.74, "labor_hours": 5.47, "guests": 32, "orders": 32},
                {"hour": "5:00 PM", "net_sales": 369.93, "labor_cost": 68.51, "labor_hours": 5.22, "guests": 23, "orders": 23},
                {"hour": "6:00 PM", "net_sales": 545.13, "labor_cost": 76.83, "labor_hours": 5.35, "guests": 33, "orders": 33},
                {"hour": "7:00 PM", "net_sales": 544.06, "labor_cost": 73.61, "labor_hours": 5.37, "guests": 51, "orders": 51},
                {"hour": "8:00 PM", "net_sales": 197.20, "labor_cost": 72.46, "labor_hours": 5.50, "guests": 15, "orders": 15},
                {"hour": "9:00 PM", "net_sales": 99.38, "labor_cost": 64.41, "labor_hours": 4.98, "guests": 5, "orders": 5},
                {"hour": "10:00 PM", "net_sales": 0.00, "labor_cost": 4.22, "labor_hours": 0.25, "guests": 0, "orders": 0},
                {"hour": "11:00 PM", "net_sales": 0.00, "labor_cost": 99.99, "labor_hours": 1.00, "guests": 0, "orders": 0},
            ]
        },
    )
    recompute_extraction_for_store_schedule(
        sales_ext,
        store_code="10912",
        shift_schedule=schedule,
        target_date=date(2026, 12, 22),
        target_shift="Shift 2",
    )
    assert sales_ext.mapped_shift.net_sales == 1656.32
    assert sales_ext.mapped_shift.last_hour_sales == 197.20
    assert sales_ext.extracted_data["applied_last_hour_bucket"] == "8:00 PM"
    assert sales_ext.mapped_shift.labor_cost is None
    assert sales_ext.mapped_shift.labor_percent is None
    assert sales_ext.extracted_data["applied_net_sales_window"] == "5:00 PM – 9:00 PM"
    assert sales_ext.extracted_data["applied_labor_cost_window"] == "Disabled (Shift 2)"
    assert sales_ext.extracted_data["applied_shift_totals"]["net_sales_hours_included"] == [
        "5:00 PM",
        "6:00 PM",
        "7:00 PM",
        "8:00 PM",
    ]
    assert sales_ext.extracted_data["applied_shift_totals"]["labor_cost_hours_included"] == []
    assert sales_ext.extracted_data["applied_shift_totals"]["labor_hours"] is None

    # Fallback when a store schedule only has standard shift1/shift2 (no netSales/laborCost yet)
    legacy_schedule = {
        "tuesday": {
            "isOpen": True,
            "shift1": {"enabled": True, "from": "10:00 AM", "to": "4:00 PM"},
            "shift2": {"enabled": True, "from": "4:00 PM", "to": "10:00 PM"},
        }
    }
    legacy_ext = ExtractionResult(
        report_type="sales_and_labor_by_hour",
        report_title="Sales and Labor Report by Hour",
        confidence=0.98,
        extracted_data={"hourly_rows": sales_ext.extracted_data["hourly_rows"]},
    )
    recompute_extraction_for_store_schedule(
        legacy_ext,
        store_code="10912",
        shift_schedule=legacy_schedule,
        target_date=date(2026, 12, 22),
        target_shift="Shift 2",
    )
    # Default Net Sales Shift 2: 4 PM - 9 PM (excludes 9 PM); Labor Cost Shift 2 is disabled (not extracted)
    assert legacy_ext.mapped_shift.net_sales == 2068.56
    assert legacy_ext.mapped_shift.labor_cost is None

    # Disabled Shift 2 for Net Sales only yields 0.00 net_sales and warning while keeping Labor Cost
    disabled_ns_schedule = {
        "tuesday": {
            "isOpen": True,
            "netSales": {
                "shift1": {"enabled": True, "from": "10:00 AM", "to": "4:00 PM"},
                "shift2": {"enabled": False, "from": "4:00 PM", "to": "9:00 PM"},
            },
            "laborCost": {
                "shift1": {"enabled": True, "from": "9:00 AM", "to": "4:00 PM"},
                "shift2": {"enabled": True, "from": "4:00 PM", "to": "11:00 PM"},
            },
        }
    }
    disabled_ext = ExtractionResult(
        report_type="sales_and_labor_by_hour",
        report_title="Sales and Labor Report by Hour",
        confidence=0.98,
        extracted_data={"hourly_rows": sales_ext.extracted_data["hourly_rows"]},
    )
    recompute_extraction_for_store_schedule(
        disabled_ext,
        store_code="10912",
        shift_schedule=disabled_ns_schedule,
        target_date=date(2026, 12, 22),
        target_shift="Shift 2",
    )
    assert disabled_ext.mapped_shift.net_sales == 0.0
    assert disabled_ext.mapped_shift.last_hour_sales == 0.0
    assert disabled_ext.mapped_shift.labor_cost is None
    assert disabled_ext.mapped_shift.labor_percent is None
    assert any("Net Sales is closed/disabled" in w for w in disabled_ext.warnings)

    # Kitchen Speed recomputed strictly using standard Shift 2 (4 PM - 10 PM) for Jasper (#13129) -> DT Expeditor
    kitchen_ext = ExtractionResult(
        report_type="kitchen_speed_of_service_by_hour",
        report_title="Kitchen Speed of Service by Hour",
        confidence=0.98,
        extracted_data={
            "hourly_rows": [
                {"hour": "3:00 PM - 3:59 PM", "dt_expeditor": "9:00", "fc_expo": "1:00"},
                {"hour": "4:00 PM - 4:59 PM", "dt_expeditor": "2:00", "fc_expo": "10:00"},
                {"hour": "5:00 PM - 5:59 PM", "dt_expeditor": "4:00", "fc_expo": "10:00"},
                {"hour": "9:00 PM - 9:59 PM", "dt_expeditor": "0:00", "fc_expo": "10:00"},
            ]
        },
    )
    recompute_extraction_for_store_schedule(
        kitchen_ext,
        store_code="13129",
        shift_schedule=schedule,
        target_date=date(2026, 12, 22),
        target_shift="Shift 2",
    )
    assert kitchen_ext.mapped_shift.front_timer_minutes == 3
    assert kitchen_ext.mapped_shift.front_timer_seconds == 0


def test_resolve_shift_timing_from_store_schedule():
    schedule = {
        "tuesday": {
            "shift1": {"from": "7:00 AM", "to": "3:00 PM"},
            "shift2": {"from": "3:00 PM", "to": "11:00 PM"},
        }
    }
    assert resolve_shift_timing(schedule, date(2026, 11, 24), "Shift 2") == "3:00 PM – 11:00 PM"
    assert resolve_shift_timing(None, date(2026, 11, 24), "Shift 2") == "4:00 PM – 12:00 AM"


def test_recompute_last_hour_sales_matches_net_sales_shift2_end_time():
    # Friday 2027-01-01: Net Sales Shift 2 ends at 10:00 PM -> must fetch 9:00 PM ($150.89)
    schedule = {
        "friday": {
            "isOpen": True,
            "shift1": {"enabled": True, "from": "10:30 AM", "to": "4:00 PM"},
            "shift2": {"enabled": True, "from": "4:00 PM", "to": "10:00 PM"},
            "netSales": {
                "shift1": {"enabled": True, "from": "10:00 AM", "to": "4:00 PM"},
                "shift2": {"enabled": True, "from": "4:00 PM", "to": "10:00 PM"},
            },
        }
    }
    hourly_rows = [
        {"hour": "4:00 PM", "net_sales": 351.10, "labor_cost": 0.0, "labor_hours": 0.0, "guests": 25, "orders": 25},
        {"hour": "5:00 PM", "net_sales": 587.95, "labor_cost": 0.0, "labor_hours": 0.0, "guests": 37, "orders": 37},
        {"hour": "6:00 PM", "net_sales": 670.60, "labor_cost": 0.0, "labor_hours": 0.0, "guests": 44, "orders": 44},
        {"hour": "7:00 PM", "net_sales": 642.93, "labor_cost": 0.0, "labor_hours": 0.0, "guests": 42, "orders": 42},
        {"hour": "8:00 PM", "net_sales": 616.45, "labor_cost": 0.0, "labor_hours": 0.0, "guests": 38, "orders": 38},
        {"hour": "9:00 PM", "net_sales": 150.89, "labor_cost": 0.0, "labor_hours": 0.0, "guests": 12, "orders": 12},
        {"hour": "10:00 PM", "net_sales": 0.00, "labor_cost": 0.0, "labor_hours": 0.0, "guests": 0, "orders": 0},
        {"hour": "11:00 PM", "net_sales": 0.00, "labor_cost": 0.0, "labor_hours": 0.0, "guests": 0, "orders": 0},
    ]

    ext_s2 = ExtractionResult(
        report_type="sales_and_labor_by_hour",
        report_title="Sales and Labor Report by Hour",
        confidence=0.98,
        extracted_data={"hourly_rows": hourly_rows},
    )
    recompute_extraction_for_store_schedule(
        ext_s2,
        store_code="10912",
        shift_schedule=schedule,
        target_date=date(2027, 1, 1),
        target_shift="Shift 2",
    )
    assert ext_s2.mapped_shift.last_hour_sales == 150.89
    assert ext_s2.extracted_data["applied_last_hour_bucket"] == "9:00 PM"
    assert ext_s2.mapped_shift.net_sales == 3019.92

    # When end time is 9:30 PM, last hour bucket must be 9:00 PM ($150.89)
    schedule["friday"]["netSales"]["shift2"]["to"] = "9:30 PM"
    recompute_extraction_for_store_schedule(
        ext_s2,
        store_code="10912",
        shift_schedule=schedule,
        target_date=date(2027, 1, 1),
        target_shift="Shift 2",
    )
    assert ext_s2.mapped_shift.last_hour_sales == 150.89
    assert ext_s2.extracted_data["applied_last_hour_bucket"] == "9:00 PM"

    # When end time is 9:00 PM, last hour must be 8:00 PM ($616.45)
    schedule["friday"]["netSales"]["shift2"]["to"] = "9:00 PM"
    recompute_extraction_for_store_schedule(
        ext_s2,
        store_code="10912",
        shift_schedule=schedule,
        target_date=date(2027, 1, 1),
        target_shift="Shift 2",
    )
    assert ext_s2.mapped_shift.last_hour_sales == 616.45
    assert ext_s2.extracted_data["applied_last_hour_bucket"] == "8:00 PM"

    # Shift 1 must leave last_hour_sales as None
    ext_s1 = ExtractionResult(
        report_type="sales_and_labor_by_hour",
        report_title="Sales and Labor Report by Hour",
        confidence=0.98,
        extracted_data={"hourly_rows": hourly_rows},
    )
    recompute_extraction_for_store_schedule(
        ext_s1,
        store_code="10912",
        shift_schedule=schedule,
        target_date=date(2027, 1, 1),
        target_shift="Shift 1",
    )
    assert ext_s1.mapped_shift.last_hour_sales is None
