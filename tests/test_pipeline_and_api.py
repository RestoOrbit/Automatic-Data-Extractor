"""API and pipeline integration tests using FastAPI TestClient with mocked DB pool."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import jwt
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from tests.fixtures.pdf_factory import (
    build_hme_zoom_day_report_pdf,
    build_kitchen_speed_pdf,
    build_sales_and_labor_pdf,
)


def _make_test_app():
    settings = Settings(
        ENV="test",
        JWT_SECRET="test_jwt_secret_key_2026_restoorbit_32bytes",
        INTERNAL_API_KEY="test_internal_service_key_32bytes",
        IMAP_ENABLED=False,
    )
    app = create_app(custom_settings=settings)
    return app, settings


def _make_jwt(settings: Settings, role: str = "manager") -> str:
    return jwt.encode(
        {
            "id": str(uuid4()),
            "organizationId": str(uuid4()),
            "role": role,
            "email": "manager@restoorbit.com",
        },
        settings.JWT_SECRET,
        algorithm=settings.JWT_ALGORITHM,
    )


def test_health_live_and_auth_guard():
    app, _ = _make_test_app()
    with TestClient(app) as client:
        live = client.get("/api/v1/health/live")
        assert live.status_code == 200
        assert live.json()["status"] == "alive"

        unauth = client.get("/api/v1/extract/supported-reports")
        assert unauth.status_code == 401


def test_upload_extract_dry_run_sales_and_kitchen_reports():
    app, settings = _make_test_app()
    token = _make_jwt(settings, role="admin")

    with TestClient(app) as client:
        mock_db = MagicMock()
        mock_db.health_check = AsyncMock(return_value={"connected": False})
        mock_db.close = AsyncMock()
        app.state.db_pool = mock_db

        # 1. Sales and Labor PDF dry-run upload (daytime rows -> Shift 1)
        sales_pdf = build_sales_and_labor_pdf()
        res1 = client.post(
            "/api/v1/extract/upload",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("sales_labor.pdf", sales_pdf, "application/pdf")},
            data={"auto_import": "false"},
        )
        assert res1.status_code == 200
        body1 = res1.json()["data"]
        assert body1["report_type"] == "sales_and_labor_by_hour"
        assert body1["extraction"]["mapped_shift"]["net_sales"] == 3754.12
        assert body1["extraction"]["mapped_shift"]["labor_cost"] == 770.66
        assert body1["shift_import"]["action"] == "dry_run"

        # 2. Kitchen Speed of Service PDF batch dry-run upload (Shift 1 -> Front Timer from FC Expo)
        kitchen_pdf = build_kitchen_speed_pdf()
        res2 = client.post(
            "/api/v1/extract/batch",
            headers={"X-Service-Key": settings.INTERNAL_API_KEY},
            files=[
                ("files", ("sales.pdf", sales_pdf, "application/pdf")),
                ("files", ("kitchen.pdf", kitchen_pdf, "application/pdf")),
            ],
            data={"auto_import": "false", "shift_type_override": "Shift 1"},
        )
        assert res2.status_code == 200
        batch_data = res2.json()["data"]
        assert batch_data["processed_count"] == 2
        assert batch_data["error_count"] == 0
        sales_result = batch_data["results"][0]
        assert sales_result["extraction"]["mapped_shift"]["store_code"] == "10912"
        kitchen_result = batch_data["results"][1]
        assert kitchen_result["report_type"] == "kitchen_speed_of_service_by_hour"
        assert kitchen_result["extraction"]["mapped_shift"]["front_timer_minutes"] == 8
        assert kitchen_result["extraction"]["mapped_shift"]["front_timer_seconds"] == 33
        assert kitchen_result["extraction"]["mapped_shift"]["shift_minutes"] is None
        assert kitchen_result["extraction"]["store_code"] == "10912"

        # 3. HME ZOOM Nitro Day Report dry-run upload
        hme_pdf = build_hme_zoom_day_report_pdf(store_code="10912")
        res3 = client.post(
            "/api/v1/extract/upload",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("122226_10912_Summary_DP_Evening Shift .pdf", hme_pdf, "application/pdf")},
            data={"auto_import": "false"},
        )
        assert res3.status_code == 200
        body3 = res3.json()["data"]
        assert body3["report_type"] == "hme_zoom_nitro_day_report"
        assert body3["extraction"]["mapped_shift"]["shift_minutes"] == 3
        assert body3["extraction"]["mapped_shift"]["shift_seconds"] == 15
        assert body3["extraction"]["mapped_shift"]["cars_over_430"] == 8
        assert body3["extraction"]["mapped_shift"]["cars_over_430_total"] == 220


def test_upload_rejects_non_pdf_payload():
    app, settings = _make_test_app()
    token = _make_jwt(settings, role="admin")
    with TestClient(app) as client:
        res = client.post(
            "/api/v1/extract/upload",
            headers={"Authorization": f"Bearer {token}"},
            files={"file": ("fake.pdf", b"not a real pdf", "application/pdf")},
            data={"auto_import": "false"},
        )
        assert res.status_code == 400
        assert res.json()["error"]["code"] == "BAD_REQUEST"
