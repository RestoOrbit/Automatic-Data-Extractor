"""Tests for local PDF archiving, source PDF streaming, and manual job verification."""

from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import jwt
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.services.pdf_storage import LocalPdfStorage
from app.utils.hashing import sha256_bytes
from tests.fixtures.pdf_factory import build_sales_and_labor_pdf


def _make_jwt(settings: Settings, user_id: str, org_id: str, role: str = "manager") -> str:
    return jwt.encode(
        {
            "id": user_id,
            "organizationId": org_id,
            "role": role,
            "email": "manager@restoorbit.com",
        },
        settings.JWT_SECRET,
        algorithm=settings.JWT_ALGORITHM,
    )


def _mock_db_with_cursor(cursor):
    mock_db = MagicMock()
    mock_db.health_check = AsyncMock(return_value={"connected": True})
    mock_db.close = AsyncMock()

    conn = MagicMock()

    @asynccontextmanager
    async def _cursor_ctx():
        yield cursor

    @asynccontextmanager
    async def _conn_ctx():
        yield conn

    conn.cursor = _cursor_ctx
    mock_db.connection = _conn_ctx
    return mock_db


def test_local_pdf_storage_saves_deduplicates_and_blocks_traversal(tmp_path):
    settings = Settings(
        ENV="test",
        PDF_STORAGE_ENABLED=True,
        PDF_STORAGE_DIR=str(tmp_path),
    )
    storage = LocalPdfStorage(settings)
    pdf_bytes = build_sales_and_labor_pdf()
    digest = sha256_bytes(pdf_bytes)
    org_id = uuid4()

    rel_path = storage.save_pdf(
        pdf_bytes,
        file_sha256=digest,
        organization_id=org_id,
        report_date=date(2026, 12, 22),
    )
    assert rel_path == f"{org_id}/2026-12/{digest}.pdf"

    resolved = storage.resolve_pdf_path(rel_path)
    assert resolved is not None
    assert resolved.read_bytes() == pdf_bytes

    # Deduplicated second save returns identical path
    rel_path_2 = storage.save_pdf(
        pdf_bytes,
        file_sha256=digest,
        organization_id=org_id,
        report_date=date(2026, 12, 22),
    )
    assert rel_path_2 == rel_path

    # Traversal attempt is blocked
    assert storage.resolve_pdf_path("../../etc/passwd") is None

    # Non-PDF bytes are ignored
    assert (
        storage.save_pdf(
            b"plain text report",
            file_sha256=sha256_bytes(b"plain text report"),
            organization_id=org_id,
        )
        is None
    )


def test_source_pdf_stream_with_etag_and_verify_endpoints(tmp_path):
    settings = Settings(
        ENV="test",
        JWT_SECRET="test_jwt_secret_key_2026_restoorbit_32bytes",
        INTERNAL_API_KEY="test_internal_service_key_32bytes",
        IMAP_ENABLED=False,
        PDF_STORAGE_ENABLED=True,
        PDF_STORAGE_DIR=str(tmp_path),
    )
    app = create_app(custom_settings=settings)
    user_id = str(uuid4())
    org_id = str(uuid4())
    job_id = str(uuid4())
    shift_id = str(uuid4())
    token = _make_jwt(settings, user_id=user_id, org_id=org_id, role="manager")

    pdf_bytes = build_sales_and_labor_pdf()
    digest = sha256_bytes(pdf_bytes)

    with TestClient(app) as client:
        rel_path = app.state.pipeline.pdf_storage.save_pdf(
            pdf_bytes,
            file_sha256=digest,
            organization_id=org_id,
            report_date=date(2026, 12, 22),
        )

        cursor = AsyncMock()
        cursor.fetchone = AsyncMock(
            side_effect=[
                # 1. stream_job_source_pdf lookup
                {
                    "id": job_id,
                    "organization_id": org_id,
                    "filename": "sales_labor.pdf",
                    "file_sha256": digest,
                    "file_storage_path": rel_path,
                },
                # 2. stream_job_source_pdf 304 ETag lookup
                {
                    "id": job_id,
                    "organization_id": org_id,
                    "filename": "sales_labor.pdf",
                    "file_sha256": digest,
                    "file_storage_path": rel_path,
                },
                # 3. verify_extraction_job existing check
                {"id": job_id, "organization_id": org_id},
                # 4. verify_extraction_job RETURNING
                {
                    "id": job_id,
                    "verified_by": user_id,
                    "verified_at": datetime.now(timezone.utc),
                    "verification_note": "Matched PDF totals",
                },
            ]
        )
        cursor.fetchall = AsyncMock(
            return_value=[
                {
                    "id": job_id,
                    "organization_id": org_id,
                    "store_id": str(uuid4()),
                    "source_type": "email",
                    "filename": "sales_labor.pdf",
                    "file_sha256": digest,
                    "file_size_bytes": len(pdf_bytes),
                    "file_storage_path": rel_path,
                    "report_type": "sales_and_labor_by_hour",
                    "report_date": date(2026, 12, 22),
                    "shift_type": "Shift 1",
                    "status": "imported",
                    "email_subject": "10912 Shift 1 Reports",
                    "email_sender": "reports@pos.example.com",
                    "email_received_at": datetime.now(timezone.utc),
                    "extracted_data": {"hourly_rows": []},
                    "mapped_shift_payload": {"net_sales": 3754.12},
                    "target_daily_shift_id": shift_id,
                    "warnings": [],
                    "processing_ms": 42,
                    "created_at": datetime.now(timezone.utc),
                    "verified_by": user_id,
                    "verified_at": datetime.now(timezone.utc),
                    "verification_note": "Matched PDF totals",
                    "verifier_first_name": "Ali",
                    "verifier_last_name": "Khan",
                    "verifier_email": "ali@restoorbit.com",
                }
            ]
        )
        app.state.db_pool = _mock_db_with_cursor(cursor)

        # 1. Stream PDF
        pdf_res = client.get(
            f"/api/v1/extract/jobs/{job_id}/source-pdf",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert pdf_res.status_code == 200
        assert pdf_res.headers["content-type"] == "application/pdf"
        assert pdf_res.headers["etag"] == f'"{digest}"'
        assert pdf_res.content == pdf_bytes

        # 2. Conditional 304 Not Modified via If-None-Match
        cached_res = client.get(
            f"/api/v1/extract/jobs/{job_id}/source-pdf",
            headers={
                "Authorization": f"Bearer {token}",
                "If-None-Match": f'"{digest}"',
            },
        )
        assert cached_res.status_code == 304

        # 3. Verify job
        verify_res = client.post(
            f"/api/v1/extract/jobs/{job_id}/verify",
            headers={"Authorization": f"Bearer {token}"},
            json={"verified": True, "note": "Matched PDF totals"},
        )
        assert verify_res.status_code == 200
        assert verify_res.json()["data"]["verification_note"] == "Matched PDF totals"

        # 4. List shift sources
        sources_res = client.get(
            f"/api/v1/extract/shifts/{shift_id}/sources",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert sources_res.status_code == 200
        sources = sources_res.json()["data"]
        assert len(sources) == 1
        assert sources[0]["has_source_pdf"] is True
        assert sources[0]["verified_by_name"] == "Ali Khan"


def test_recover_pdf_from_imap_archives_and_updates_job(tmp_path):
    settings = Settings(
        ENV="test",
        JWT_SECRET="test_jwt_secret_key_2026_restoorbit_32bytes",
        INTERNAL_API_KEY="test_internal_service_key_32bytes",
        IMAP_ENABLED=True,
        PDF_STORAGE_ENABLED=True,
        PDF_STORAGE_DIR=str(tmp_path),
    )
    app = create_app(custom_settings=settings)
    user_id = str(uuid4())
    org_id = str(uuid4())
    job_id = str(uuid4())
    token = _make_jwt(settings, user_id=user_id, org_id=org_id, role="manager")

    pdf_bytes = build_sales_and_labor_pdf()
    digest = sha256_bytes(pdf_bytes)

    with TestClient(app) as client:
        cursor = AsyncMock()
        cursor.fetchone = AsyncMock(
            return_value={
                "id": job_id,
                "organization_id": org_id,
                "source_type": "email",
                "filename": "sales_labor.pdf",
                "file_sha256": digest,
                "file_storage_path": None,
                "report_date": date(2026, 12, 28),
                "email_message_id": "<msg-123@parpos.com>",
                "email_subject": "10912 Ellijay - Shift 2 Report",
            }
        )
        app.state.db_pool = _mock_db_with_cursor(cursor)
        app.state.ingestor.fetch_attachment_for_job = AsyncMock(return_value=pdf_bytes)

        res = client.post(
            f"/api/v1/extract/jobs/{job_id}/recover-pdf",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 200
        body = res.json()["data"]
        assert body["recovered"] is True
        assert body["has_source_pdf"] is True

        expected_rel = f"{org_id}/2026-12/{digest}.pdf"
        resolved = app.state.pipeline.pdf_storage.resolve_pdf_path(expected_rel)
        assert resolved is not None
        assert resolved.read_bytes() == pdf_bytes
