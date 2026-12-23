"""Tests for the human-readable structured audit log file writer and /audit-logs API."""

from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import jwt
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.services.audit_logger import (
    ExtractionAuditLogger,
    build_audit_record,
    format_audit_entry,
)


def test_audit_logger_writes_human_readable_entries_for_all_reports(tmp_path: Path):
    log_file = tmp_path / "extraction_audit.log"
    settings = Settings(
        ENV="development",
        AUDIT_LOG_ENABLED=True,
        AUDIT_LOG_FILE=str(log_file),
        AUDIT_LOG_TIMEZONE="America/New_York",
    )
    audit = ExtractionAuditLogger(settings)
    now_utc = datetime(2026, 12, 23, 3, 6, 12, tzinfo=timezone.utc)

    # 1. Sales and Labor Report
    sales_job_id = uuid4()
    shift_id = uuid4()
    audit.record_job(
        job_id=sales_job_id,
        source_type="email",
        status="imported",
        import_action="updated_existing",
        import_message="Updated Shift 2 (2026-12-22) for store 10912 - Ellijay, GA - GC-B",
        filename="Hourly Sales And Labor.pdf",
        file_sha256="abcdef1234567890abcdef",
        file_size_bytes=152_400,
        report_type="sales_and_labor_by_hour",
        store_code="10912",
        store_name="10912 - Ellijay, GA - GC-B",
        store_source="pdf_header",
        shift_type="Shift 2",
        shift_source="hourly_rows",
        shift_window="4:00 PM – 10:00 PM",
        report_date=date(2026, 12, 22),
        target_daily_shift_id=shift_id,
        email_meta={
            "sender": "PAR POS <noreply@parpos.com>",
            "subject": "10912 Sales & Labor\r\nFAKE LINE",
            "message_id": "<msg-sales@parpos.com>",
            "uid": "401",
            "received_at": datetime(2026, 12, 23, 3, 5, 46, tzinfo=timezone.utc),
        },
        extracted_data={
            "applied_shift_totals": {
                "hours_included": ["4:00 PM", "5:00 PM", "6:00 PM", "7:00 PM", "8:00 PM", "9:00 PM"],
                "guests": 159,
                "orders": 159,
            },
            "totals": {"net_sales": 4305.87, "labor_cost": 800.43},
        },
        mapped_shift={"net_sales": 2167.94, "labor_cost": 424.56, "labor_percent": 19.58},
        processing_ms=142,
        logged_at=now_utc,
    )

    # 2. Kitchen Speed (Jasper DT Expeditor)
    audit.record_job(
        job_id=uuid4(),
        source_type="email",
        status="imported",
        import_action="updated_existing",
        filename="Kitchen Speed.pdf",
        file_sha256="1111222233334444",
        file_size_bytes=98_100,
        report_type="kitchen_speed_of_service_by_hour",
        store_code="13129",
        store_name="13129 - Jasper, GA - GC",
        shift_type="Shift 2",
        shift_window="4:00 PM – 10:00 PM",
        report_date=date(2026, 12, 22),
        extracted_data={"front_timer_column": "dt_expeditor", "applied_shift_rows_count": 6},
        mapped_shift={"front_timer_minutes": 2, "front_timer_seconds": 4},
        processing_ms=96,
        logged_at=now_utc,
    )

    # 3. HME ZOOM Nitro
    audit.record_job(
        job_id=uuid4(),
        source_type="email",
        status="imported",
        import_action="updated_existing",
        filename="122226_43246_Summary_DP_Evening Shift .pdf",
        file_sha256="9999888877776666",
        file_size_bytes=20_480,
        report_type="hme_zoom_nitro_day_report",
        store_code="43246",
        store_name="Store #43246",
        store_source="subject",
        shift_type="Shift 2",
        shift_source="body",
        report_date=date(2026, 12, 22),
        email_meta={
            "sender": "HME ZOOM Nitro <zoom@hmeqsr.com>",
            "subject": "HME ZOOM Nitro: Summary Daypart Report for DQ Metter #43246",
        },
        extracted_data={
            "goal_d_threshold": "04:30",
            "date_range_start": "12/22/2026 10:30:00 AM",
            "date_range_end": "12/22/2026 9:29:59 PM",
        },
        mapped_shift={
            "shift_minutes": 3,
            "shift_seconds": 15,
            "cars_over_430": 8,
            "cars_over_430_total": 220,
        },
        processing_ms=78,
        logged_at=now_utc,
    )

    content = log_file.read_text(encoding="utf-8")
    assert "[EXTRACTION AUDIT]" in content
    assert "STATUS: IMPORTED (updated_existing)" in content
    assert "PAR POS <noreply@parpos.com>" in content
    assert "Hourly Sales And Labor.pdf" in content
    assert "$2,167.94" in content
    assert "$424.56" in content
    assert "19.58%" in content
    assert "4:00 PM, 5:00 PM, 6:00 PM, 7:00 PM, 8:00 PM, 9:00 PM" in content
    # Log-injection newline must be stripped
    assert "\nFAKE LINE" not in content
    assert "10912 Sales & Labor FAKE LINE" in content
    # Jasper Front Timer
    assert "02:04  [column: DT Expeditor]" in content
    # HME ZOOM Nitro
    assert "03:15  [Row: Lane Total, Col: Avg Time]" in content
    assert "8 / 220  [Goal >= 04:30]" in content
    assert "[matched via: subject]" in content
    assert "[matched via: body]" in content

    # Close file handler cleanly so Windows tmp_path cleanup succeeds
    audit_logger = audit._get_file_logger()
    if audit_logger:
        for h in list(audit_logger.handlers):
            h.close()
            audit_logger.removeHandler(h)


def test_audit_logs_api_supports_json_and_text_formats():
    settings = Settings(
        ENV="test",
        JWT_SECRET="test_jwt_secret_key_2026_restoorbit_32bytes",
        INTERNAL_API_KEY="test_internal_service_key_32bytes",
        IMAP_ENABLED=False,
    )
    app = create_app(custom_settings=settings)
    token = jwt.encode(
        {
            "id": str(uuid4()),
            "organizationId": str(uuid4()),
            "role": "admin",
            "email": "admin@restoorbit.com",
        },
        settings.JWT_SECRET,
        algorithm=settings.JWT_ALGORITHM,
    )

    sample_row = {
        "id": uuid4(),
        "source_type": "email",
        "filename": "122226_43246_Summary_DP_Evening Shift .pdf",
        "file_sha256": "abc123def4567890",
        "file_size_bytes": 20480,
        "report_type": "hme_zoom_nitro_day_report",
        "report_date": date(2026, 12, 22),
        "shift_type": "Shift 2",
        "status": "imported",
        "email_message_id": "<hme-1@hmeqsr.com>",
        "email_uid": "77",
        "email_subject": "HME ZOOM Nitro: Summary Daypart Report for DQ Metter #43246",
        "email_sender": "zoom@hmeqsr.com",
        "email_received_at": datetime(2026, 12, 23, 2, 30, 0, tzinfo=timezone.utc),
        "extracted_data": {"goal_d_threshold": "04:30"},
        "mapped_shift_payload": {
            "store_code": "43246",
            "shift_minutes": 3,
            "shift_seconds": 15,
            "cars_over_430": 8,
            "cars_over_430_total": 220,
        },
        "target_daily_shift_id": uuid4(),
        "warnings": [],
        "error_message": None,
        "processing_ms": 65,
        "created_at": datetime(2026, 12, 23, 2, 31, 0, tzinfo=timezone.utc),
        "store_code": "43246",
        "store_name": "43246 - Metter",
    }

    fake_cursor = MagicMock()
    fake_cursor.execute = AsyncMock()
    fake_cursor.fetchall = AsyncMock(return_value=[sample_row])
    fake_cursor.__aenter__ = AsyncMock(return_value=fake_cursor)
    fake_cursor.__aexit__ = AsyncMock(return_value=None)

    fake_conn = MagicMock()
    fake_conn.cursor = MagicMock(return_value=fake_cursor)
    fake_conn.__aenter__ = AsyncMock(return_value=fake_conn)
    fake_conn.__aexit__ = AsyncMock(return_value=None)

    fake_pool = MagicMock()
    fake_pool.connection = MagicMock(return_value=fake_conn)
    fake_pool.health_check = AsyncMock(return_value={"connected": True})
    fake_pool.close = AsyncMock()

    with TestClient(app) as client:
        app.state.db_pool = fake_pool

        json_res = client.get(
            "/api/v1/extract/audit-logs?store_code=43246&shift_type=Shift%202",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert json_res.status_code == 200
        payload = json_res.json()
        assert payload["success"] is True
        assert payload["count"] == 1
        assert payload["log_file"] == "logs/extraction_audit.log"
        rec = payload["data"][0]
        assert rec["email"]["sender"] == "zoom@hmeqsr.com"
        assert rec["pdf"]["filename"] == "122226_43246_Summary_DP_Evening Shift .pdf"
        assert any(m["label"] == "Cars Over 4:30" and "8 / 220" in m["value"] for m in rec["metrics"])

        txt_res = client.get(
            "/api/v1/extract/audit-logs?format=text",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert txt_res.status_code == 200
        assert "text/plain" in txt_res.headers["content-type"]
        assert "zoom@hmeqsr.com" in txt_res.text
        assert "8 / 220" in txt_res.text
        assert "03:15" in txt_res.text
