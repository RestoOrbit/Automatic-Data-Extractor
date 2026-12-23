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
        ),
    )
    assert ShiftImporter.build_selective_updates(hme_extraction) == {
        "service_metrics": {
            "shiftMinutes": 3,
            "shiftSeconds": 15,
            "carsOver430": 8,
            "carsOver430Total": 220,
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
            "shift1": {"from": "10:00 AM", "to": "4:00 PM"},
            "shift2": {"from": "4:00 PM", "to": "10:00 PM"},
        }
    }

    # Sales & Labor recomputed strictly for Shift 2 (4 PM - 10 PM, excluding 10:00 PM)
    sales_ext = ExtractionResult(
        report_type="sales_and_labor_by_hour",
        report_title="Sales and Labor Report by Hour",
        confidence=0.98,
        extracted_data={
            "hourly_rows": [
                {"hour": "3:00 PM", "net_sales": 392.83, "labor_cost": 71.04},
                {"hour": "4:00 PM", "net_sales": 412.24, "labor_cost": 68.74},
                {"hour": "9:00 PM", "net_sales": 99.38, "labor_cost": 64.41},
                {"hour": "10:00 PM", "net_sales": 0.00, "labor_cost": 4.22},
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
    assert sales_ext.mapped_shift.net_sales == 511.62
    assert sales_ext.mapped_shift.labor_cost == 133.15
    assert sales_ext.mapped_shift.labor_percent == 26.03

    # Kitchen Speed recomputed strictly for Jasper (#13129) -> DT Expeditor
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
