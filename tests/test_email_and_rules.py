"""Tests for dynamic GenericRuleExtractor, MIME/IMAP EmailIngestor, and ShiftImporter DB protection. test"""

from datetime import date
from email.message import EmailMessage
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.extractors.generic_rule_extractor import GenericRuleExtractor
from app.extractors.pdf_reader import read_pdf_document
from app.models.schemas import ExtractionResult, MappedShiftFields
from app.services.email_ingestor import EmailIngestor
from app.services.extraction_pipeline import ExtractionPipeline
from app.services.shift_importer import ShiftImporter
from tests.fixtures.pdf_factory import (
    build_hme_zoom_day_report_pdf,
    build_kitchen_speed_pdf,
    build_sales_and_labor_pdf,
)


def test_generic_rule_extractor_selects_custom_fields():
    pdf_bytes = build_sales_and_labor_pdf()
    doc = read_pdf_document(pdf_bytes, filename="custom_sales.pdf")

    rule = {
        "report_key": "custom_dq_sales",
        "name": "Custom DQ Sales Rule",
        "default_shift_type": "Shift 2",
        "field_mappings": [
            {
                "target_field": "net_sales",
                "strategy": "regex",
                "pattern": r"Total\s+(\$[\d,]+\.\d{2})",
                "value_type": "currency",
            },
            {
                "target_field": "labor_percent",
                "strategy": "regex",
                "pattern": r"Total.*?(\d+\.\d{2}%)",
                "value_type": "percent",
            },
        ],
    }

    extractor = GenericRuleExtractor()
    result = extractor.extract_with_rule(doc, rule)
    assert result.report_type == "custom_dq_sales"
    assert result.mapped_shift.net_sales == 3754.12
    assert result.mapped_shift.labor_percent == 20.53
    assert result.mapped_shift.shift_type == "Shift 2"


@pytest.mark.asyncio
async def test_email_ingestor_extracts_pdf_attachments_and_polls_pipeline():
    settings = Settings(
        ENV="test",
        IMAP_ENABLED=True,
        IMAP_USER="reports@restoorbit.com",
        IMAP_PASSWORD="app-password",
        IMAP_SENDER_FILTER="",
        IMAP_MOVE_PROCESSED_FOLDER="",
    )

    # Build a real RFC822 MIME message containing two back-office PDF attachments
    mime_msg = EmailMessage()
    mime_msg["Subject"] = "Daily Back Office Reports - Shift 2"
    mime_msg["From"] = "backoffice@dq-pos.com"
    mime_msg["Message-ID"] = "<msg-001@dq-pos.com>"
    mime_msg.set_content("Attached are today's Sales & Labor and Kitchen Speed reports.")
    mime_msg.add_attachment(
        build_sales_and_labor_pdf(),
        maintype="application",
        subtype="pdf",
        filename="Sales_and_Labor_2026-11-24.pdf",
    )
    mime_msg.add_attachment(
        build_kitchen_speed_pdf(),
        maintype="application",
        subtype="pdf",
        filename="Kitchen_Speed_10912_2026-11-24.pdf",
    )
    raw_bytes = mime_msg.as_bytes()

    class FakeImapClient:
        def select(self, mailbox, readonly=False):
            return "OK", [b"1"]

        def uid(self, command, *args):
            if command == "search":
                return "OK", [b"101"]
            if command == "fetch":
                return "OK", [(b"101 (RFC822)", raw_bytes)]
            return "OK", []

        def close(self):
            return "OK", []

        def logout(self):
            return "BYE", []

    ingestor = EmailIngestor(settings)
    ingestor._connect = MagicMock(return_value=FakeImapClient())  # type: ignore[method-assign]

    mock_db = MagicMock()
    pipeline = ExtractionPipeline(mock_db, settings)
    # Bypass DB persistence in unit test by disabling persist_job or mocking _find_duplicate_job/_record_job
    pipeline._find_duplicate_job = AsyncMock(return_value=None)  # type: ignore[method-assign]
    pipeline._record_job = AsyncMock(return_value=uuid4())  # type: ignore[method-assign]

    summary = await pipeline.poll_and_process_inbox(ingestor, auto_import=False)
    assert summary["messages_scanned"] == 1
    assert summary["pdfs_found"] == 2
    assert summary["pdfs_processed"] == 2
    assert summary["pdfs_failed"] == 0
    assert summary["jobs"][0]["report_type"] == "sales_and_labor_by_hour"
    assert summary["jobs"][0]["store_code"] == "10912"
    assert summary["jobs"][1]["report_type"] == "kitchen_speed_of_service_by_hour"
    assert summary["jobs"][1]["store_code"] == "10912"


@pytest.mark.asyncio
async def test_email_ingestor_supports_comma_separated_sender_filter():
    settings = Settings(
        ENV="test",
        IMAP_ENABLED=True,
        IMAP_USER="reports@restoorbit.com",
        IMAP_PASSWORD="app-password",
        IMAP_SENDER_FILTER="noreply@parpos.com, no-reply@hmeqsr.com",
    )

    def _make_raw(sender: str, subject: str) -> bytes:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = sender
        msg.set_content("Report attached.")
        msg.add_attachment(
            build_sales_and_labor_pdf(),
            maintype="application",
            subtype="pdf",
            filename="report.pdf",
        )
        return msg.as_bytes()

    raw_par = _make_raw("PAR POS Software <noreply@parpos.com>", "PAR Report")
    raw_hme = _make_raw("HME QSR <no-reply@hmeqsr.com>", "HME Report")
    raw_spam = _make_raw("YouTube <no-reply@youtube.com>", "Terms update")

    class FakeImapClient:
        def select(self, mailbox, readonly=False):
            return "OK", [b"1"]

        def uid(self, command, *args):
            if command == "search":
                return "OK", [b"1 2 3"]
            if command == "fetch":
                uid = args[0]
                mapping = {b"1": raw_par, b"2": raw_hme, b"3": raw_spam}
                return "OK", [(b"fetch", mapping[uid])]
            return "OK", []

        def close(self):
            return "OK", []

        def logout(self):
            return "BYE", []

    ingestor = EmailIngestor(settings)
    ingestor._connect = MagicMock(return_value=FakeImapClient())  # type: ignore[method-assign]

    messages = await ingestor.fetch_pdf_emails()
    assert len(messages) == 2
    assert [m.subject for m in messages] == ["PAR Report", "HME Report"]


@pytest.mark.asyncio
async def test_email_poll_skips_unsupported_pdf_like_refund_detail_and_marks_processed():
    settings = Settings(
        ENV="test",
        IMAP_ENABLED=True,
        IMAP_USER="reports@restoorbit.com",
        IMAP_PASSWORD="app-password",
        IMAP_SENDER_FILTER="",
        IMAP_MOVE_PROCESSED_FOLDER="",
    )

    mime_msg = EmailMessage()
    mime_msg["Subject"] = "13129 - Jasper - Shift 1 Report"
    mime_msg["From"] = "noreply@parpos.com"
    mime_msg.set_content("Your requested reports are attached.")
    mime_msg.add_attachment(
        build_sales_and_labor_pdf(),
        maintype="application",
        subtype="pdf",
        filename="Hourly Sales And Labor.pdf",
    )
    # Valid PDF that isn't a supported report type yet (e.g. Refund Detail.pdf)
    import io
    from reportlab.pdfgen import canvas as rl_canvas

    refund_buf = io.BytesIO()
    c = rl_canvas.Canvas(refund_buf)
    c.drawString(50, 750, "Refund Detail")
    c.drawString(50, 730, "Order Id  Employee  Refund Time  Amount")
    c.save()

    mime_msg.add_attachment(
        refund_buf.getvalue(),
        maintype="application",
        subtype="pdf",
        filename="Refund Detail.pdf",
    )
    raw_bytes = mime_msg.as_bytes()

    marked_uids = []

    class FakeImapClient:
        def select(self, mailbox, readonly=False):
            return "OK", [b"1"]

        def uid(self, command, *args):
            if command == "search":
                return "OK", [b"55"]
            if command == "fetch":
                return "OK", [(b"55 (RFC822)", raw_bytes)]
            return "OK", []

        def close(self):
            return "OK", []

        def logout(self):
            return "BYE", []

    ingestor = EmailIngestor(settings)
    ingestor._connect = MagicMock(return_value=FakeImapClient())  # type: ignore[method-assign]

    async def fake_mark(uids, mailbox=None):
        marked_uids.extend(uids)

    ingestor.mark_messages_processed = fake_mark  # type: ignore[method-assign]

    mock_db = MagicMock()
    pipeline = ExtractionPipeline(mock_db, settings)
    pipeline._find_duplicate_job = AsyncMock(return_value=None)  # type: ignore[method-assign]
    pipeline._record_job = AsyncMock(return_value=uuid4())  # type: ignore[method-assign]

    summary = await pipeline.poll_and_process_inbox(ingestor, auto_import=False)
    assert summary["pdfs_processed"] == 1
    assert summary["pdfs_failed"] == 0
    assert marked_uids == ["55"]


@pytest.mark.asyncio
async def test_email_subject_store_code_applies_to_all_locations_pdf():
    settings = Settings(
        ENV="test",
        IMAP_ENABLED=True,
        IMAP_USER="reports@restoorbit.com",
        IMAP_PASSWORD="app-password",
        IMAP_SENDER_FILTER="",
        IMAP_MOVE_PROCESSED_FOLDER="",
    )
    mime_msg = EmailMessage()
    mime_msg["Subject"] = "Store #10912 Daily Sales & Labor - Shift 2"
    mime_msg["From"] = "backoffice@dq-pos.com"
    mime_msg["To"] = "reports+10912@restoorbit.com"
    mime_msg.set_content("Sales report attached.")
    mime_msg.add_attachment(
        build_sales_and_labor_pdf(),
        maintype="application",
        subtype="pdf",
        filename="Sales_and_Labor.pdf",
    )
    raw_bytes = mime_msg.as_bytes()

    class SingleImapClient:
        def select(self, mailbox, readonly=False):
            return "OK", [b"1"]

        def uid(self, command, *args):
            if command == "search":
                return "OK", [b"202"]
            if command == "fetch":
                return "OK", [(b"202 (RFC822)", raw_bytes)]
            return "OK", []

        def close(self):
            return "OK", []

        def logout(self):
            return "BYE", []

    ingestor = EmailIngestor(settings)
    ingestor._connect = MagicMock(return_value=SingleImapClient())  # type: ignore[method-assign]

    pipeline = ExtractionPipeline(MagicMock(), settings)
    pipeline._find_duplicate_job = AsyncMock(return_value=None)  # type: ignore[method-assign]
    pipeline._record_job = AsyncMock(return_value=uuid4())  # type: ignore[method-assign]

    summary = await pipeline.poll_and_process_inbox(ingestor, auto_import=False)
    assert summary["pdfs_processed"] == 1
    assert summary["jobs"][0]["store_code"] == "10912"


@pytest.mark.asyncio
async def test_shift_importer_skips_submitted_shift_by_default():
    settings = Settings(ENV="test", OVERWRITE_SUBMITTED_SHIFTS=False)

    fake_store = {
        "id": uuid4(),
        "organization_id": uuid4(),
        "name": "10912 - Ellijay, GA - GC-B",
        "code": "10912",
        "shift_schedule": None,
    }
    fake_existing_shift = {
        "id": uuid4(),
        "status": "Submitted",
        "net_sales": 3000.00,
        "labor_cost": 600.00,
        "labor_percent": 20.00,
        "service_metrics": {"shiftMinutes": 5, "shiftSeconds": 10},
        "yearly_sales": None,
    }

    fake_cursor = MagicMock()
    fake_cursor.execute = AsyncMock()
    fake_cursor.fetchall = AsyncMock(return_value=[fake_store])
    fake_cursor.fetchone = AsyncMock(return_value=fake_existing_shift)
    fake_cursor.__aenter__ = AsyncMock(return_value=fake_cursor)
    fake_cursor.__aexit__ = AsyncMock(return_value=None)

    fake_conn = MagicMock()
    fake_conn.cursor = MagicMock(return_value=fake_cursor)
    fake_conn.__aenter__ = AsyncMock(return_value=fake_conn)
    fake_conn.__aexit__ = AsyncMock(return_value=None)

    fake_pool = MagicMock()
    fake_pool.connection = MagicMock(return_value=fake_conn)

    importer = ShiftImporter(fake_pool, settings)
    extraction = ExtractionResult(
        report_type="kitchen_speed_of_service_by_hour",
        report_title="Kitchen Speed of Service by Hour",
        confidence=0.98,
        store_code="10912",
        report_date=date(2026, 11, 24),
        mapped_shift=MappedShiftFields(
            store_code="10912",
            shift_date=date(2026, 11, 24),
            shift_type="Shift 2",
            shift_minutes=5,
            shift_seconds=39,
        ),
    )

    outcome = await importer.apply_extraction(extraction)
    assert outcome.imported is False
    assert outcome.action == "skipped_submitted"
    assert outcome.daily_shift_id == fake_existing_shift["id"]


@pytest.mark.asyncio
async def test_hme_zoom_email_uses_subject_then_body_then_filename_hierarchy():
    settings = Settings(
        ENV="test",
        IMAP_ENABLED=True,
        IMAP_USER="reports@restoorbit.com",
        IMAP_PASSWORD="app-password",
        IMAP_SENDER_FILTER="noreply@parpos.com, zoom@hmeqsr.com",
        IMAP_MOVE_PROCESSED_FOLDER="",
    )

    def _make_hme_email(daypart_num: int, filename: str) -> bytes:
        msg = EmailMessage()
        msg["Subject"] = "HME ZOOM Nitro: Summary Daypart Report for DQ Metter #43246"
        msg["From"] = "HME ZOOM Nitro <zoom@hmeqsr.com>"
        msg.set_content(f"Please see the attached PDF for the Summary report by Daypart {daypart_num}.")
        msg.add_attachment(
            build_hme_zoom_day_report_pdf(store_code="43246"),
            maintype="application",
            subtype="pdf",
            filename=filename,
        )
        return msg.as_bytes()

    raw_dp1 = _make_hme_email(1, "122226_43246_Summary_DP_Morning Shift.pdf")
    raw_dp2 = _make_hme_email(2, "122226_43246_Summary_DP_Evening Shift .pdf")

    class HmeImapClient:
        def select(self, mailbox, readonly=False):
            return "OK", [b"1"]

        def uid(self, command, *args):
            if command == "search":
                return "OK", [b"10 11"]
            if command == "fetch":
                mapping = {b"10": raw_dp1, b"11": raw_dp2}
                return "OK", [(b"fetch", mapping[args[0]])]
            return "OK", []

        def close(self):
            return "OK", []

        def logout(self):
            return "BYE", []

    ingestor = EmailIngestor(settings)
    ingestor._connect = MagicMock(return_value=HmeImapClient())  # type: ignore[method-assign]

    pipeline = ExtractionPipeline(MagicMock(), settings)
    pipeline._find_duplicate_job = AsyncMock(return_value=None)  # type: ignore[method-assign]
    recorded_jobs: list[dict] = []

    async def _capture_job(**kwargs):
        recorded_jobs.append(kwargs)
        return uuid4()

    pipeline._record_job = _capture_job  # type: ignore[method-assign]

    summary = await pipeline.poll_and_process_inbox(ingestor, auto_import=False)
    assert summary["messages_scanned"] == 2
    assert summary["pdfs_processed"] == 2
    assert summary["pdfs_failed"] == 0
    assert [j["shift_type"] for j in recorded_jobs] == ["Shift 1", "Shift 2"]
    assert all(j["mapped_shift_payload"]["store_code"] == "43246" for j in recorded_jobs)
    assert all(j["mapped_shift_payload"]["shift_minutes"] == 3 for j in recorded_jobs)
    assert all(j["mapped_shift_payload"]["shift_seconds"] == 15 for j in recorded_jobs)
    assert all(j["mapped_shift_payload"]["cars_over_430"] == 8 for j in recorded_jobs)
    assert all(j["mapped_shift_payload"]["cars_over_430_total"] == 220 for j in recorded_jobs)
