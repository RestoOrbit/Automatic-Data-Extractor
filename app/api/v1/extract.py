"""PDF upload extraction, batch import, and audit job query endpoints."""

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Header, Query, Response, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse

from app.api.deps import (
    get_auth_context,
    get_db_pool,
    get_ingestor,
    get_pipeline,
    require_manager_or_above,
)
from app.core.config import Settings, get_settings
from app.core.exceptions import NotFoundError
from app.core.security import AuthContext
from app.db.pool import DatabasePool
from app.models.schemas import (
    ExtractionJobListItem,
    JobResponse,
    VerifyExtractionJobRequest,
)
from app.services.audit_logger import build_audit_record_from_db_row, format_audit_entry
from app.services.email_ingestor import EmailIngestor
from app.services.extraction_pipeline import ExtractionPipeline

router = APIRouter(prefix="/extract", tags=["PDF Extraction"])


@router.get("/supported-reports")
async def list_supported_reports(
    pipeline: ExtractionPipeline = Depends(get_pipeline),
    _: AuthContext = Depends(get_auth_context),
) -> dict:
    """List all built-in PDF report extractors registered in this microservice."""
    return {
        "success": True,
        "data": pipeline.registry.list_supported_types(),
    }


@router.post("/upload", response_model=dict)
async def extract_and_import_pdf(
    file: UploadFile = File(..., description="Back-office report PDF file"),
    auto_import: bool = Form(default=True),
    deduplicate: bool = Form(default=False),
    overwrite_submitted: bool | None = Form(default=None),
    store_id_override: UUID | None = Form(default=None),
    shift_date_override: date | None = Form(default=None),
    shift_type_override: Literal["Shift 1", "Shift 2"] | None = Form(default=None),
    auth: AuthContext = Depends(require_manager_or_above),
    pipeline: ExtractionPipeline = Depends(get_pipeline),
) -> dict:
    """Upload a single PDF report, extract selective fields, and optionally auto-import into daily_shifts."""
    pdf_bytes = await file.read()
    effective_store_override = store_id_override or (
        UUID(auth.store_id) if auth.store_id and auth.role.lower() not in {"admin", "superadmin", "system"} else None
    )

    result: JobResponse = await pipeline.process_pdf(
        pdf_bytes,
        filename=file.filename or "report.pdf",
        source_type="upload",
        organization_id=auth.organization_id,
        store_id_override=effective_store_override,
        shift_date_override=shift_date_override,
        shift_type_override=shift_type_override,
        auto_import=auto_import,
        deduplicate=deduplicate,
        overwrite_submitted=overwrite_submitted,
    )
    return {
        "success": True,
        "data": result.model_dump(mode="json"),
    }


@router.post("/batch", response_model=dict)
async def extract_and_import_batch(
    files: list[UploadFile] = File(..., description="Multiple back-office PDF reports"),
    auto_import: bool = Form(default=True),
    deduplicate: bool = Form(default=False),
    overwrite_submitted: bool | None = Form(default=None),
    store_id_override: UUID | None = Form(default=None),
    shift_date_override: date | None = Form(default=None),
    shift_type_override: Literal["Shift 1", "Shift 2"] | None = Form(default=None),
    auth: AuthContext = Depends(require_manager_or_above),
    pipeline: ExtractionPipeline = Depends(get_pipeline),
) -> dict:
    """Upload multiple PDF reports (e.g. Sales & Labor + Kitchen Speed) and merge them into shifts."""
    effective_store_override = store_id_override or (
        UUID(auth.store_id) if auth.store_id and auth.role.lower() not in {"admin", "superadmin", "system"} else None
    )
    documents = [
        (upload.filename or "report.pdf", await upload.read())
        for upload in files
    ]
    jobs, errors = await pipeline.process_batch_pdfs(
        documents,
        source_type="upload",
        organization_id=auth.organization_id,
        store_id_override=effective_store_override,
        shift_date_override=shift_date_override,
        shift_type_override=shift_type_override,
        auto_import=auto_import,
        deduplicate=deduplicate,
        overwrite_submitted=overwrite_submitted,
    )
    results = [job.model_dump(mode="json") for job in jobs]

    return {
        "success": len(errors) == 0,
        "data": {
            "processed_count": len(results),
            "error_count": len(errors),
            "results": results,
            "errors": errors,
        },
    }


@router.get("/jobs")
async def list_extraction_jobs(
    status_filter: str | None = Query(default=None, alias="status"),
    report_type: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db_pool: DatabasePool = Depends(get_db_pool),
) -> dict:
    """List recent PDF extraction and import audit jobs."""
    clauses: list[str] = ["1=1"]
    params: list = []

    if auth.organization_id and auth.role.lower() != "system":
        clauses.append("(organization_id IS NULL OR organization_id = %s)")
        params.append(auth.organization_id)
    if status_filter:
        clauses.append("status = %s")
        params.append(status_filter)
    if report_type:
        clauses.append("report_type = %s")
        params.append(report_type)

    params.append(limit)
    sql = f"""
        SELECT id, source_type, filename, report_type, report_date, shift_type,
               status, store_id, target_daily_shift_id, email_subject, email_sender,
               processing_ms, created_at
        FROM extractor_jobs
        WHERE {' AND '.join(clauses)}
        ORDER BY created_at DESC
        LIMIT %s
    """
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql, tuple(params))
            rows = await cur.fetchall()

    items = [ExtractionJobListItem.model_validate(r).model_dump(mode="json") for r in rows]
    return {"success": True, "data": items}


@router.get("/audit-logs", response_model=None)
async def get_extraction_audit_logs(
    store_code: str | None = Query(default=None, description="Filter by store code (e.g. 10912)"),
    shift_type: Literal["Shift 1", "Shift 2"] | None = Query(default=None),
    report_type: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    start_date: date | None = Query(default=None, description="Filter by business/report date >="),
    end_date: date | None = Query(default=None, description="Filter by business/report date <="),
    search: str | None = Query(default=None, description="Search filename, email subject, or sender"),
    output_format: Literal["json", "text"] = Query(default="json", alias="format"),
    limit: int = Query(default=50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db_pool: DatabasePool = Depends(get_db_pool),
    settings: Settings = Depends(get_settings),
):
    """Return a clean, human-readable audit log showing which data came from which PDF, email, and time."""
    clauses: list[str] = ["1=1"]
    params: list = []

    if auth.organization_id and auth.role.lower() != "system":
        clauses.append("(j.organization_id IS NULL OR j.organization_id = %s)")
        params.append(auth.organization_id)
    if store_code:
        clauses.append("(s.code = %s OR j.mapped_shift_payload->>'store_code' = %s)")
        params.extend([store_code.strip(), store_code.strip()])
    if shift_type:
        clauses.append("j.shift_type = %s")
        params.append(shift_type)
    if report_type:
        clauses.append("j.report_type = %s")
        params.append(report_type)
    if status_filter:
        clauses.append("j.status = %s")
        params.append(status_filter)
    if start_date:
        clauses.append("j.report_date >= %s")
        params.append(start_date)
    if end_date:
        clauses.append("j.report_date <= %s")
        params.append(end_date)
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        clauses.append(
            "(j.filename ILIKE %s OR j.email_subject ILIKE %s OR j.email_sender ILIKE %s)"
        )
        params.extend([pattern, pattern, pattern])

    params.append(limit)
    sql = f"""
        SELECT j.id, j.source_type, j.filename, j.file_sha256, j.file_size_bytes,
               j.report_type, j.report_date, j.shift_type, j.status,
               j.email_message_id, j.email_uid, j.email_subject, j.email_sender, j.email_received_at,
               j.extracted_data, j.mapped_shift_payload, j.target_daily_shift_id,
               j.warnings, j.error_message, j.processing_ms, j.created_at,
               s.code AS store_code, s.name AS store_name
        FROM extractor_jobs j
        LEFT JOIN stores s ON s.id = j.store_id
        WHERE {' AND '.join(clauses)}
        ORDER BY j.created_at DESC
        LIMIT %s
    """
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(sql, tuple(params))
            rows = await cur.fetchall()

    records = [
        build_audit_record_from_db_row(r, tz_name=settings.AUDIT_LOG_TIMEZONE)
        for r in rows
    ]

    if output_format == "text":
        body = "\n\n".join(format_audit_entry(rec) for rec in records) or "No extraction audit records found."
        return PlainTextResponse(
            content=body,
            headers={"Content-Disposition": 'inline; filename="extraction_audit.log"'},
        )

    return {
        "success": True,
        "count": len(records),
        "log_file": settings.AUDIT_LOG_FILE,
        "data": records,
    }


@router.get("/jobs/{job_id}")
async def get_extraction_job(
    job_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
    db_pool: DatabasePool = Depends(get_db_pool),
) -> dict:
    """Fetch complete details for a single extraction job."""
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT *
                FROM extractor_jobs
                WHERE id = %s
                LIMIT 1
                """,
                (str(job_id),),
            )
            row = await cur.fetchone()

    if not row:
        raise NotFoundError(f"Extraction job '{job_id}' not found")
    if (
        auth.organization_id
        and row.get("organization_id")
        and str(row["organization_id"]) != str(auth.organization_id)
    ):
        raise NotFoundError(f"Extraction job '{job_id}' not found")

    return {"success": True, "data": row}


@router.get("/shifts/{daily_shift_id}/sources")
async def get_shift_extraction_sources(
    daily_shift_id: UUID,
    auth: AuthContext = Depends(get_auth_context),
    db_pool: DatabasePool = Depends(get_db_pool),
    pipeline: ExtractionPipeline = Depends(get_pipeline),
) -> dict:
    """List extraction jobs (source reports + extracted breakdown) linked to a daily_shift."""
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT j.id, j.organization_id, j.store_id, j.source_type,
                       j.filename, j.file_sha256, j.file_size_bytes, j.file_storage_path,
                       j.report_type, j.report_date, j.shift_type, j.status,
                       j.email_subject, j.email_sender, j.email_received_at,
                       j.extracted_data, j.mapped_shift_payload, j.target_daily_shift_id,
                       j.warnings, j.processing_ms, j.created_at,
                       j.verified_by, j.verified_at, j.verification_note,
                       u.first_name AS verifier_first_name,
                       u.last_name AS verifier_last_name,
                       u.email AS verifier_email
                FROM extractor_jobs j
                LEFT JOIN users u ON u.id = j.verified_by
                WHERE j.target_daily_shift_id = %s
                  AND j.status IN ('imported', 'extracted')
                ORDER BY j.created_at DESC
                """,
                (str(daily_shift_id),),
            )
            rows = await cur.fetchall()

    sources = []
    for row in rows:
        if (
            auth.organization_id
            and row.get("organization_id")
            and str(row["organization_id"]) != str(auth.organization_id)
        ):
            continue
        has_pdf = bool(pipeline.pdf_storage.resolve_pdf_path(row.get("file_storage_path")))
        verifier_name = " ".join(
            part for part in (row.get("verifier_first_name"), row.get("verifier_last_name")) if part
        ).strip() or row.get("verifier_email")
        sources.append(
            {
                "id": str(row["id"]),
                "source_type": row["source_type"],
                "filename": row["filename"],
                "file_sha256": row["file_sha256"],
                "file_size_bytes": row["file_size_bytes"],
                "has_source_pdf": has_pdf,
                "report_type": row["report_type"],
                "report_date": row["report_date"].isoformat() if row.get("report_date") else None,
                "shift_type": row.get("shift_type"),
                "status": row["status"],
                "email_subject": row.get("email_subject"),
                "email_sender": row.get("email_sender"),
                "email_received_at": row["email_received_at"],
                "extracted_data": row.get("extracted_data") or {},
                "mapped_shift_payload": row.get("mapped_shift_payload") or {},
                "warnings": row.get("warnings") or [],
                "processing_ms": row.get("processing_ms"),
                "created_at": row["created_at"],
                "verified_at": row.get("verified_at"),
                "verified_by": str(row["verified_by"]) if row.get("verified_by") else None,
                "verified_by_name": verifier_name,
                "verification_note": row.get("verification_note"),
            }
        )

    return {"success": True, "data": sources}


@router.get("/jobs/{job_id}/source-pdf")
async def stream_job_source_pdf(
    job_id: UUID,
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
    auth: AuthContext = Depends(get_auth_context),
    db_pool: DatabasePool = Depends(get_db_pool),
    pipeline: ExtractionPipeline = Depends(get_pipeline),
):
    """Stream the archived original PDF file for a given extraction job."""
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT id, organization_id, filename, file_sha256, file_storage_path
                FROM extractor_jobs
                WHERE id = %s
                LIMIT 1
                """,
                (str(job_id),),
            )
            row = await cur.fetchone()

    if not row:
        raise NotFoundError(f"Extraction job '{job_id}' not found")
    if (
        auth.organization_id
        and row.get("organization_id")
        and str(row["organization_id"]) != str(auth.organization_id)
    ):
        raise NotFoundError(f"Extraction job '{job_id}' not found")

    pdf_path: Path | None = pipeline.pdf_storage.resolve_pdf_path(row.get("file_storage_path"))
    if not pdf_path:
        raise NotFoundError("Archived source PDF is not available for this extraction job")

    etag = f'"{row["file_sha256"]}"'
    if if_none_match and if_none_match.strip() == etag:
        return Response(
            status_code=304,
            headers={
                "ETag": etag,
                "Cache-Control": "private, max-age=3600",
            },
        )

    safe_filename = Path(row.get("filename") or "source-report.pdf").name.replace('"', "")
    return FileResponse(
        path=str(pdf_path),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{safe_filename}"',
            "ETag": etag,
            "Cache-Control": "private, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/jobs/{job_id}/verify")
async def verify_extraction_job(
    job_id: UUID,
    payload: VerifyExtractionJobRequest,
    auth: AuthContext = Depends(require_manager_or_above),
    db_pool: DatabasePool = Depends(get_db_pool),
) -> dict:
    """Manually mark or unmark an extraction job as verified by a manager/admin."""
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT id, organization_id
                FROM extractor_jobs
                WHERE id = %s
                LIMIT 1
                """,
                (str(job_id),),
            )
            existing = await cur.fetchone()
            if not existing:
                raise NotFoundError(f"Extraction job '{job_id}' not found")
            if (
                auth.organization_id
                and existing.get("organization_id")
                and str(existing["organization_id"]) != str(auth.organization_id)
            ):
                raise NotFoundError(f"Extraction job '{job_id}' not found")

            verified_by = (
                str(auth.subject)
                if payload.verified and auth.auth_type == "jwt"
                else None
            )
            verified_at = datetime.now(timezone.utc) if payload.verified else None
            note = (payload.note.strip() if payload.note else None) if payload.verified else None

            await cur.execute(
                """
                UPDATE extractor_jobs
                SET verified_by = %s,
                    verified_at = %s,
                    verification_note = %s
                WHERE id = %s
                RETURNING id, verified_by, verified_at, verification_note
                """,
                (verified_by, verified_at, note, str(job_id)),
            )
            updated = await cur.fetchone()

    return {"success": True, "data": updated}


@router.post("/jobs/{job_id}/recover-pdf")
async def recover_job_source_pdf(
    job_id: UUID,
    auth: AuthContext = Depends(require_manager_or_above),
    db_pool: DatabasePool = Depends(get_db_pool),
    pipeline: ExtractionPipeline = Depends(get_pipeline),
    ingestor: EmailIngestor = Depends(get_ingestor),
) -> dict:
    """Recover and archive a missing PDF from IMAP for legacy jobs using Message-ID & SHA-256."""
    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT id, organization_id, source_type, filename, file_sha256,
                       file_storage_path, report_date, email_message_id, email_subject
                FROM extractor_jobs
                WHERE id = %s
                LIMIT 1
                """,
                (str(job_id),),
            )
            row = await cur.fetchone()

    if not row:
        raise NotFoundError(f"Extraction job '{job_id}' not found")
    if (
        auth.organization_id
        and row.get("organization_id")
        and str(row["organization_id"]) != str(auth.organization_id)
    ):
        raise NotFoundError(f"Extraction job '{job_id}' not found")

    if pipeline.pdf_storage.resolve_pdf_path(row.get("file_storage_path")):
        return {
            "success": True,
            "data": {
                "id": str(row["id"]),
                "recovered": False,
                "has_source_pdf": True,
            },
        }

    if row.get("source_type") != "email":
        raise NotFoundError("PDF recovery from email is only available for email-ingested jobs")

    pdf_bytes = await ingestor.fetch_attachment_for_job(
        message_id=row.get("email_message_id"),
        email_subject=row.get("email_subject"),
        file_sha256=row["file_sha256"],
    )
    if not pdf_bytes:
        raise NotFoundError(
            "Original PDF was not found in the configured IMAP mailbox folders"
        )

    storage_path = pipeline.pdf_storage.save_pdf(
        pdf_bytes,
        file_sha256=row["file_sha256"],
        organization_id=row.get("organization_id"),
        report_date=row.get("report_date"),
    )
    if not storage_path:
        raise NotFoundError("Local PDF storage is disabled or file could not be archived")

    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute(
                """
                UPDATE extractor_jobs
                SET file_storage_path = %s
                WHERE id = %s
                """,
                (storage_path, str(job_id)),
            )

    return {
        "success": True,
        "data": {
            "id": str(row["id"]),
            "recovered": True,
            "has_source_pdf": True,
        },
    }
