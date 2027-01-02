"""End-to-end extraction orchestrator: validate -> deduplicate -> parse -> extract -> import -> audit."""

import json
import time
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal
from uuid import UUID

from app.core.config import Settings
from app.core.exceptions import BadRequestError, UnsupportedReportError
from app.core.logging import get_logger
from app.core.security import PDF_MAGIC_HEADER, validate_pdf_bytes
from app.db.pool import DatabasePool
from app.extractors import (
    GenericRuleExtractor,
    ReportExtractorRegistry,
    build_default_registry,
)
from app.extractors.pdf_reader import ParsedPdfDocument, read_pdf_document
from app.models.schemas import ExtractionResult, JobResponse, ShiftImportOutcome
from app.services.audit_logger import ExtractionAuditLogger
from app.services.email_ingestor import EmailIngestor
from app.services.pdf_storage import LocalPdfStorage
from app.services.shift_importer import ShiftImporter
from app.utils.hashing import sha256_bytes
from app.utils.parsers import resolve_identifier_by_priority

logger = get_logger(__name__)


@dataclass
class _PreparedPdf:
    """Intermediate extracted state prior to sibling context enrichment & DB import."""

    filename: str
    pdf_bytes: bytes
    digest: str
    started_perf: float
    extraction: ExtractionResult | None = None
    duplicate_job: JobResponse | None = None


class ExtractionPipeline:
    """Coordinates PDF extraction, dynamic rules, audit persistence, and shift auto-import."""

    def __init__(
        self,
        db_pool: DatabasePool,
        settings: Settings,
        registry: ReportExtractorRegistry | None = None,
    ) -> None:
        self._db = db_pool
        self._settings = settings
        self._registry = registry or build_default_registry()
        self._generic_extractor = GenericRuleExtractor()
        self._shift_importer = ShiftImporter(db_pool, settings)
        self._audit_logger = ExtractionAuditLogger(settings)
        self._pdf_storage = LocalPdfStorage(settings)

    @property
    def audit_log_path(self) -> str:
        return str(self._audit_logger.log_path)

    @property
    def pdf_storage(self) -> LocalPdfStorage:
        return self._pdf_storage

    def _archive_pdf_safely(
        self,
        pdf_bytes: bytes,
        *,
        file_sha256: str,
        organization_id: UUID | str | None,
        report_date: date | None,
    ) -> str | None:
        """Archive original PDF bytes to local disk without letting I/O errors block imports."""
        try:
            return self._pdf_storage.save_pdf(
                pdf_bytes,
                file_sha256=file_sha256,
                organization_id=organization_id,
                report_date=report_date,
            )
        except Exception as exc:
            logger.warning("pdf_archive_failed", error=str(exc), sha256=file_sha256)
            return None

    @property
    def registry(self) -> ReportExtractorRegistry:
        return self._registry

    async def _find_duplicate_job(self, file_sha256: str) -> dict[str, Any] | None:
        try:
            async with self._db.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT id, report_type, status, target_daily_shift_id,
                               extracted_data, mapped_shift_payload, store_id, report_date, shift_type
                        FROM extractor_jobs
                        WHERE file_sha256 = %s
                          AND status IN ('imported', 'extracted')
                        ORDER BY created_at DESC
                        LIMIT 1
                        """,
                        (file_sha256,),
                    )
                    return await cur.fetchone()
        except Exception as exc:
            logger.debug("dedup_lookup_skipped", error=str(exc))
            return None

    async def _find_matching_rule(
        self,
        doc: ParsedPdfDocument,
        organization_id: UUID | str | None,
        filename: str = "",
        email_sender: str | None = None,
        email_subject: str | None = None,
    ) -> dict[str, Any] | None:
        try:
            async with self._db.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        SELECT id, organization_id, name, report_key, match_keywords,
                               sender_pattern, subject_pattern, filename_pattern,
                               target_entity, default_shift_type, field_mappings
                        FROM extractor_rules
                        WHERE is_active = 1
                          AND (organization_id IS NULL OR organization_id = %s)
                        ORDER BY organization_id NULLS LAST, updated_at DESC
                        """,
                        (str(organization_id) if organization_id else None,),
                    )
                    rules = await cur.fetchall()
        except Exception as exc:
            logger.debug("rule_lookup_skipped", error=str(exc))
            return None

        text_lower = doc.full_text.lower()
        filename_lower = filename.lower()
        for rule in rules:
            keywords = rule.get("match_keywords") or []
            if keywords and not all(str(kw).lower() in text_lower for kw in keywords):
                continue
            if rule.get("filename_pattern"):
                if str(rule["filename_pattern"]).lower() not in filename_lower:
                    continue
            if rule.get("sender_pattern"):
                if not email_sender or str(rule["sender_pattern"]).lower() not in email_sender.lower():
                    continue
            if rule.get("subject_pattern"):
                if not email_subject or str(rule["subject_pattern"]).lower() not in email_subject.lower():
                    continue
            return rule
        return None

    async def _record_job(
        self,
        *,
        organization_id: UUID | str | None,
        store_id: UUID | str | None,
        source_type: str,
        filename: str,
        file_sha256: str,
        file_size_bytes: int,
        report_type: str,
        report_date: date | None,
        shift_type: str | None,
        status: str,
        extracted_data: dict[str, Any],
        mapped_shift_payload: dict[str, Any],
        target_daily_shift_id: UUID | None,
        warnings: list[str],
        error_message: str | None,
        processing_ms: int,
        file_storage_path: str | None = None,
        email_meta: dict[str, Any] | None = None,
    ) -> UUID | None:
        meta = email_meta or {}
        try:
            async with self._db.connection() as conn:
                async with conn.cursor() as cur:
                    await cur.execute(
                        """
                        INSERT INTO extractor_jobs (
                          organization_id, store_id, source_type,
                          email_message_id, email_uid, email_subject, email_sender, email_received_at,
                          filename, file_sha256, file_size_bytes, file_storage_path,
                          report_type, report_date, shift_type, status,
                          extracted_data, mapped_shift_payload, target_daily_shift_id,
                          warnings, error_message, processing_ms
                        ) VALUES (
                          %s, %s, %s,
                          %s, %s, %s, %s, %s,
                          %s, %s, %s, %s,
                          %s, %s, %s, %s,
                          %s::jsonb, %s::jsonb, %s,
                          %s::jsonb, %s, %s
                        )
                        RETURNING id
                        """,
                        (
                            str(organization_id) if organization_id else None,
                            str(store_id) if store_id else None,
                            source_type,
                            meta.get("message_id"),
                            meta.get("uid"),
                            meta.get("subject"),
                            meta.get("sender"),
                            meta.get("received_at"),
                            filename,
                            file_sha256,
                            file_size_bytes,
                            file_storage_path,
                            report_type,
                            report_date,
                            shift_type,
                            status,
                            json.dumps(extracted_data, default=str),
                            json.dumps(mapped_shift_payload, default=str),
                            str(target_daily_shift_id) if target_daily_shift_id else None,
                            json.dumps(warnings),
                            error_message,
                            processing_ms,
                        ),
                    )
                    row = await cur.fetchone()
                    return row["id"] if row else None
        except Exception as exc:
            logger.warning("job_audit_insert_failed", error=str(exc), filename=filename)
            return None

    async def _record_email_notification(
        self,
        *,
        results: list[JobResponse],
        email_subject: str,
        organization_id: UUID | str | None = None,
    ) -> None:
        """Create a single store-scoped notification when an email's reports are extracted/imported."""
        active_results = [r for r in results if r.status in ("imported", "extracted")]
        if not active_results:
            return

        store_id: UUID | None = None
        store_name: str | None = None
        store_code: str | None = None
        shift_type: str | None = None
        shift_date: date | None = None
        daily_shift_id: UUID | None = None
        any_imported = False

        for res in active_results:
            if res.shift_import:
                if res.shift_import.imported:
                    any_imported = True
                store_id = store_id or res.shift_import.store_id
                store_name = store_name or res.shift_import.store_name
                shift_type = shift_type or res.shift_import.shift_type
                shift_date = shift_date or res.shift_import.shift_date
                daily_shift_id = daily_shift_id or res.shift_import.daily_shift_id
            mapped = res.extraction.mapped_shift
            store_code = store_code or mapped.store_code
            shift_type = shift_type or mapped.shift_type
            shift_date = shift_date or mapped.report_date

        org_id_str = str(organization_id) if organization_id else None

        try:
            async with self._db.connection() as conn:
                async with conn.cursor() as cur:
                    if store_id:
                        await cur.execute(
                            "SELECT organization_id, code, name FROM stores WHERE id = %s LIMIT 1",
                            (str(store_id),),
                        )
                        store_row = await cur.fetchone()
                        if store_row:
                            org_id_str = org_id_str or str(store_row["organization_id"])
                            store_code = store_code or store_row.get("code")
                            store_name = store_name or store_row.get("name")

                    if not org_id_str:
                        return

                    if store_code and store_name:
                        store_label = f"{store_code} - {store_name}"
                    else:
                        store_label = store_name or store_code or "Store"

                    shift_label = shift_type or "Shift"
                    date_str = shift_date.strftime("%m/%d/%Y") if shift_date else "N/A"
                    report_label = (email_subject or "").strip() or f"{store_label} - {shift_label} Report"

                    if any_imported:
                        title = f"POS Report Synced — {store_label} ({shift_label})"
                        message = (
                            f"Email arrived and reports were extracted and added to the system "
                            f"for {report_label} (Business Date: {date_str})."
                        )
                    else:
                        title = f"POS Report Extracted — {store_label} ({shift_label})"
                        message = (
                            f"Email arrived and reports were extracted for {report_label} "
                            f"(Business Date: {date_str})."
                        )

                    metadata = {
                        "storeCode": store_code,
                        "storeName": store_name,
                        "shiftType": shift_type,
                        "shiftDate": shift_date.isoformat() if shift_date else None,
                        "dailyShiftId": str(daily_shift_id) if daily_shift_id else None,
                        "emailSubject": email_subject,
                        "filenames": [r.filename for r in active_results],
                        "imported": any_imported,
                    }

                    await cur.execute(
                        """
                        INSERT INTO notifications (
                          organization_id, store_id, title, message, event_type, metadata
                        )
                        VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                        """,
                        (
                            org_id_str,
                            str(store_id) if store_id else None,
                            title[:255],
                            message,
                            "report_imported" if any_imported else "report_extracted",
                            json.dumps(metadata),
                        ),
                    )
        except Exception as exc:
            logger.debug("email_notification_insert_skipped", error=str(exc))

    @staticmethod
    def _is_plain_text_payload(content: bytes, filename: str) -> bool:
        if content[:64].lstrip().startswith(PDF_MAGIC_HEADER):
            return False
        return filename.lower().endswith(".txt")

    def _parse_document_bytes(self, content: bytes, filename: str) -> ParsedPdfDocument:
        if self._is_plain_text_payload(content, filename):
            if not content:
                raise BadRequestError(f"Text report '{filename}' is empty")
            if len(content) > self._settings.max_pdf_size_bytes:
                raise BadRequestError(f"Text report '{filename}' exceeds maximum allowed size")
            text = content.decode("utf-8", errors="replace").strip()
            if not text:
                raise BadRequestError(f"Text report '{filename}' contains no extractable text")
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            return ParsedPdfDocument(
                page_count=1,
                full_text=text,
                pages_text=[text],
                tables=[],
                lines=lines,
            )

        validate_pdf_bytes(content, filename, self._settings.max_pdf_size_bytes)
        return read_pdf_document(content, filename=filename)

    async def _prepare_pdf(
        self,
        pdf_bytes: bytes,
        filename: str,
        *,
        source_type: Literal["email", "upload", "api"],
        organization_id: UUID | str | None,
        store_id_override: UUID | str | None,
        shift_type_override: Literal["Shift 1", "Shift 2"] | None,
        deduplicate: bool,
        persist_job: bool,
        email_meta: dict[str, Any] | None,
    ) -> _PreparedPdf:
        """Validate, deduplicate, parse PDF/text report, and run matching extractor."""
        started = time.perf_counter()
        if not self._is_plain_text_payload(pdf_bytes, filename):
            validate_pdf_bytes(pdf_bytes, filename, self._settings.max_pdf_size_bytes)
        digest = sha256_bytes(pdf_bytes)

        if deduplicate and persist_job:
            dup = await self._find_duplicate_job(digest)
            if dup:
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                dup_msg = "Skipped duplicate PDF already processed with identical SHA-256"
                self._audit_logger.record_job(
                    job_id=dup["id"],
                    source_type=source_type,
                    status="skipped_duplicate",
                    import_action="skipped_duplicate",
                    import_message=dup_msg,
                    filename=filename,
                    file_sha256=digest,
                    file_size_bytes=len(pdf_bytes),
                    report_type=dup["report_type"],
                    shift_type=dup.get("shift_type"),
                    report_date=dup.get("report_date"),
                    target_daily_shift_id=dup.get("target_daily_shift_id"),
                    email_meta=email_meta,
                    extracted_data=dup.get("extracted_data") or {},
                    mapped_shift=dup.get("mapped_shift_payload") or {},
                    processing_ms=elapsed_ms,
                )
                return _PreparedPdf(
                    filename=filename,
                    pdf_bytes=pdf_bytes,
                    digest=digest,
                    started_perf=started,
                    duplicate_job=JobResponse(
                        job_id=dup["id"],
                        status="skipped_duplicate",
                        source_type=source_type,
                        filename=filename,
                        file_sha256=digest,
                        report_type=dup["report_type"],
                        processing_ms=elapsed_ms,
                        extraction=ExtractionResult(
                            report_type=dup["report_type"],
                            report_title=dup["report_type"],
                            confidence=1.0,
                            report_date=dup.get("report_date"),
                            extracted_data=dup.get("extracted_data") or {},
                        ),
                        shift_import=ShiftImportOutcome(
                            imported=False,
                            action="dry_run",
                            daily_shift_id=dup.get("target_daily_shift_id"),
                            store_id=dup.get("store_id"),
                            shift_date=dup.get("report_date"),
                            shift_type=dup.get("shift_type"),
                            message=dup_msg,
                        ),
                    ),
                )

        doc = self._parse_document_bytes(pdf_bytes, filename=filename)
        extractor, score = self._registry.resolve(doc, filename)
        extraction: ExtractionResult | None = None

        if extractor is not None and score >= 0.45:
            extraction = extractor.extract(
                doc,
                filename=filename,
                default_shift_type=shift_type_override,
            )
        else:
            rule = await self._find_matching_rule(
                doc,
                organization_id=organization_id,
                filename=filename,
                email_sender=(email_meta or {}).get("sender"),
                email_subject=(email_meta or {}).get("subject"),
            )
            if rule:
                extraction = self._generic_extractor.extract_with_rule(
                    doc,
                    rule=rule,
                    default_shift_type=shift_type_override,
                )

        if extraction is None:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            err_msg = "Unrecognized PDF report format"
            failed_job_id: UUID | None = None
            if persist_job:
                failed_storage_path = self._archive_pdf_safely(
                    pdf_bytes,
                    file_sha256=digest,
                    organization_id=organization_id,
                    report_date=None,
                )
                failed_job_id = await self._record_job(
                    organization_id=organization_id,
                    store_id=store_id_override,
                    source_type=source_type,
                    filename=filename,
                    file_sha256=digest,
                    file_size_bytes=len(pdf_bytes),
                    file_storage_path=failed_storage_path,
                    report_type="unknown",
                    report_date=None,
                    shift_type=shift_type_override,
                    status="failed",
                    extracted_data={},
                    mapped_shift_payload={},
                    target_daily_shift_id=None,
                    warnings=[],
                    error_message=err_msg,
                    processing_ms=elapsed_ms,
                    email_meta=email_meta,
                )
            self._audit_logger.record_job(
                job_id=failed_job_id,
                source_type=source_type,
                status="failed",
                filename=filename,
                file_sha256=digest,
                file_size_bytes=len(pdf_bytes),
                report_type="unknown",
                shift_type=shift_type_override,
                email_meta=email_meta,
                error_message=err_msg,
                processing_ms=elapsed_ms,
            )
            raise UnsupportedReportError(
                f"PDF '{filename}' did not match any built-in report extractor or active rule"
            )

        return _PreparedPdf(
            filename=filename,
            pdf_bytes=pdf_bytes,
            digest=digest,
            started_perf=started,
            extraction=extraction,
        )

    @staticmethod
    def _enrich_batch_context(
        prepared_items: list[_PreparedPdf],
        email_meta: dict[str, Any] | None = None,
    ) -> None:
        """Apply strict identification hierarchy (Subject -> Body -> Filename -> Inside PDF)
        and propagate unambiguous store_code / report_date across sibling PDFs in a batch."""
        subject = (email_meta or {}).get("subject")
        body = (email_meta or {}).get("body")
        recipients = (email_meta or {}).get("recipients")

        sibling_store_codes = {
            item.extraction.mapped_shift.store_code
            for item in prepared_items
            if item.extraction and item.extraction.mapped_shift.store_code
        }
        unique_sibling_store = (
            next(iter(sibling_store_codes)) if len(sibling_store_codes) == 1 else None
        )

        sibling_dates = {
            item.extraction.mapped_shift.shift_date or item.extraction.report_date
            for item in prepared_items
            if item.extraction and (item.extraction.mapped_shift.shift_date or item.extraction.report_date)
        }
        unique_sibling_date = next(iter(sibling_dates)) if len(sibling_dates) == 1 else None

        for item in prepared_items:
            ext = item.extraction
            if not ext:
                continue

            resolved = resolve_identifier_by_priority(
                subject=subject,
                body=body,
                filename=item.filename,
                pdf_store_code=ext.mapped_shift.store_code or ext.store_code,
                pdf_shift_type=ext.mapped_shift.shift_type,
                recipients=recipients,
            )

            resolved_store = resolved["store_code"] or unique_sibling_store
            if resolved_store:
                ext.extracted_data["store_matched_via"] = (
                    resolved["store_source"] if resolved["store_code"] else "sibling_report"
                )
            if resolved_store and resolved_store != ext.mapped_shift.store_code:
                prev_code = ext.mapped_shift.store_code
                ext.mapped_shift.store_code = resolved_store
                if not ext.store_code or resolved["store_source"] in ("subject", "body", "filename"):
                    ext.store_code = resolved_store
                if not prev_code:
                    source_label = resolved["store_source"] or "sibling report"
                    ext.warnings.append(
                        f"Store code '{resolved_store}' resolved from {source_label}"
                    )

            resolved_shift = resolved["shift_type"]
            if resolved_shift:
                ext.mapped_shift.shift_type = resolved_shift  # type: ignore[assignment]
                ext.extracted_data["shift_matched_via"] = resolved["shift_source"]

            # Keep PDF's own report date when present; otherwise fall back to Subject/Body/Filename/sibling
            if not ext.mapped_shift.shift_date and not ext.report_date:
                fallback_date = resolved["report_date"] or unique_sibling_date
                if fallback_date:
                    ext.mapped_shift.shift_date = fallback_date
                    ext.report_date = fallback_date

    async def _finalize_prepared_pdf(
        self,
        prepared: _PreparedPdf,
        *,
        source_type: Literal["email", "upload", "api"],
        organization_id: UUID | str | None,
        store_id_override: UUID | str | None,
        shift_date_override: date | None,
        shift_type_override: Literal["Shift 1", "Shift 2"] | None,
        auto_import: bool,
        overwrite_submitted: bool | None,
        persist_job: bool,
        email_meta: dict[str, Any] | None,
    ) -> JobResponse:
        if prepared.duplicate_job is not None:
            return prepared.duplicate_job

        assert prepared.extraction is not None
        extraction = prepared.extraction

        shift_outcome = await self._shift_importer.apply_extraction(
            extraction,
            organization_id=organization_id,
            store_id_override=store_id_override,
            shift_date_override=shift_date_override,
            shift_type_override=shift_type_override,
            email_subject=(email_meta or {}).get("subject"),
            email_body=(email_meta or {}).get("body"),
            filename=prepared.filename,
            dry_run=not auto_import,
            overwrite_submitted=overwrite_submitted,
        )

        job_status = "imported" if (shift_outcome and shift_outcome.imported) else "extracted"
        elapsed_ms = int((time.perf_counter() - prepared.started_perf) * 1000)

        job_id: UUID | None = None
        if persist_job:
            effective_org_id = organization_id
            effective_report_date = (
                shift_outcome.shift_date if shift_outcome else extraction.report_date
            )
            storage_path = self._archive_pdf_safely(
                prepared.pdf_bytes,
                file_sha256=prepared.digest,
                organization_id=effective_org_id,
                report_date=effective_report_date,
            )
            job_id = await self._record_job(
                organization_id=organization_id,
                store_id=shift_outcome.store_id if shift_outcome else store_id_override,
                source_type=source_type,
                filename=prepared.filename,
                file_sha256=prepared.digest,
                file_size_bytes=len(prepared.pdf_bytes),
                file_storage_path=storage_path,
                report_type=extraction.report_type,
                report_date=effective_report_date,
                shift_type=shift_outcome.shift_type if shift_outcome else extraction.mapped_shift.shift_type,
                status=job_status,
                extracted_data=extraction.extracted_data,
                mapped_shift_payload=extraction.mapped_shift.model_dump(mode="json"),
                target_daily_shift_id=shift_outcome.daily_shift_id if shift_outcome else None,
                warnings=extraction.warnings,
                error_message=None,
                processing_ms=elapsed_ms,
                email_meta=email_meta,
            )

        self._audit_logger.record_job(
            job_id=job_id,
            source_type=source_type,
            status=job_status,
            import_action=shift_outcome.action if shift_outcome else None,
            import_message=shift_outcome.message if shift_outcome else None,
            filename=prepared.filename,
            file_sha256=prepared.digest,
            file_size_bytes=len(prepared.pdf_bytes),
            report_type=extraction.report_type,
            report_title=extraction.report_title,
            store_code=extraction.mapped_shift.store_code or extraction.store_code,
            store_name=(shift_outcome.store_name if shift_outcome and shift_outcome.store_name else extraction.store_name),
            store_source=extraction.extracted_data.get("store_matched_via"),
            shift_type=shift_outcome.shift_type if shift_outcome else extraction.mapped_shift.shift_type,
            shift_source=(
                "override"
                if shift_type_override
                else extraction.extracted_data.get("shift_matched_via")
            ),
            shift_window=extraction.extracted_data.get("applied_shift_window"),
            report_date=shift_outcome.shift_date if shift_outcome else extraction.report_date,
            target_daily_shift_id=shift_outcome.daily_shift_id if shift_outcome else None,
            email_meta=email_meta,
            extracted_data=extraction.extracted_data,
            mapped_shift=extraction.mapped_shift.model_dump(mode="json"),
            warnings=extraction.warnings,
            processing_ms=elapsed_ms,
        )

        logger.info(
            "pdf_processed",
            filename=prepared.filename,
            report_type=extraction.report_type,
            status=job_status,
            processing_ms=elapsed_ms,
            imported=shift_outcome.imported if shift_outcome else False,
            store_code=extraction.mapped_shift.store_code or extraction.store_code,
            shift_type=shift_outcome.shift_type if shift_outcome else extraction.mapped_shift.shift_type,
            email_sender=(email_meta or {}).get("sender"),
            email_subject=(email_meta or {}).get("subject"),
        )

        return JobResponse(
            job_id=job_id,
            status=job_status,
            source_type=source_type,
            filename=prepared.filename,
            file_sha256=prepared.digest,
            report_type=extraction.report_type,
            processing_ms=elapsed_ms,
            extraction=extraction,
            shift_import=shift_outcome,
        )

    async def process_pdf(
        self,
        pdf_bytes: bytes,
        filename: str,
        *,
        source_type: Literal["email", "upload", "api"] = "upload",
        organization_id: UUID | str | None = None,
        store_id_override: UUID | str | None = None,
        shift_date_override: date | None = None,
        shift_type_override: Literal["Shift 1", "Shift 2"] | None = None,
        auto_import: bool = True,
        deduplicate: bool = True,
        overwrite_submitted: bool | None = None,
        persist_job: bool = True,
        email_meta: dict[str, Any] | None = None,
    ) -> JobResponse:
        """Process a single PDF document end-to-end."""
        prepared = await self._prepare_pdf(
            pdf_bytes,
            filename,
            source_type=source_type,
            organization_id=organization_id,
            store_id_override=store_id_override,
            shift_type_override=shift_type_override,
            deduplicate=deduplicate,
            persist_job=persist_job,
            email_meta=email_meta,
        )
        if email_meta or prepared.filename:
            self._enrich_batch_context([prepared], email_meta=email_meta)

        return await self._finalize_prepared_pdf(
            prepared,
            source_type=source_type,
            organization_id=organization_id,
            store_id_override=store_id_override,
            shift_date_override=shift_date_override,
            shift_type_override=shift_type_override,
            auto_import=auto_import,
            overwrite_submitted=overwrite_submitted,
            persist_job=persist_job,
            email_meta=email_meta,
        )

    async def process_batch_pdfs(
        self,
        documents: list[tuple[str, bytes]],
        *,
        source_type: Literal["email", "upload", "api"] = "upload",
        organization_id: UUID | str | None = None,
        store_id_override: UUID | str | None = None,
        shift_date_override: date | None = None,
        shift_type_override: Literal["Shift 1", "Shift 2"] | None = None,
        auto_import: bool = True,
        deduplicate: bool = True,
        overwrite_submitted: bool | None = None,
        persist_job: bool = True,
        email_meta: dict[str, Any] | None = None,
    ) -> tuple[list[JobResponse], list[dict[str, str]]]:
        """Process multiple sibling PDFs together so store/date context propagates across them."""
        prepared_items: list[_PreparedPdf] = []
        errors: list[dict[str, str]] = []

        for filename, content in documents:
            try:
                prepared = await self._prepare_pdf(
                    content,
                    filename,
                    source_type=source_type,
                    organization_id=organization_id,
                    store_id_override=store_id_override,
                    shift_type_override=shift_type_override,
                    deduplicate=deduplicate,
                    persist_job=persist_job,
                    email_meta=email_meta,
                )
                prepared_items.append(prepared)
            except UnsupportedReportError as exc:
                if source_type == "email":
                    logger.info(
                        "email_unsupported_pdf_skipped",
                        filename=filename,
                        reason=str(exc),
                    )
                    continue
                logger.error("batch_pdf_prepare_failed", filename=filename, error=str(exc))
                errors.append({"filename": filename, "error": str(exc)})
            except Exception as exc:
                logger.error("batch_pdf_prepare_failed", filename=filename, error=str(exc))
                errors.append({"filename": filename, "error": str(exc)})

        self._enrich_batch_context(prepared_items, email_meta=email_meta)

        results: list[JobResponse] = []
        for prepared in prepared_items:
            try:
                job = await self._finalize_prepared_pdf(
                    prepared,
                    source_type=source_type,
                    organization_id=organization_id,
                    store_id_override=store_id_override,
                    shift_date_override=shift_date_override,
                    shift_type_override=shift_type_override,
                    auto_import=auto_import,
                    overwrite_submitted=overwrite_submitted,
                    persist_job=persist_job,
                    email_meta=email_meta,
                )
                results.append(job)
            except Exception as exc:
                logger.error("batch_pdf_import_failed", filename=prepared.filename, error=str(exc))
                self._audit_logger.record_job(
                    job_id=None,
                    source_type=source_type,
                    status="failed",
                    filename=prepared.filename,
                    file_sha256=prepared.digest,
                    file_size_bytes=len(prepared.pdf_bytes),
                    report_type=prepared.extraction.report_type if prepared.extraction else "unknown",
                    report_title=prepared.extraction.report_title if prepared.extraction else None,
                    store_code=(
                        prepared.extraction.mapped_shift.store_code
                        if prepared.extraction
                        else None
                    ),
                    shift_type=(
                        prepared.extraction.mapped_shift.shift_type
                        if prepared.extraction
                        else shift_type_override
                    ),
                    report_date=(
                        prepared.extraction.report_date if prepared.extraction else shift_date_override
                    ),
                    email_meta=email_meta,
                    extracted_data=(
                        prepared.extraction.extracted_data if prepared.extraction else {}
                    ),
                    mapped_shift=(
                        prepared.extraction.mapped_shift.model_dump(mode="json")
                        if prepared.extraction
                        else {}
                    ),
                    error_message=str(exc),
                    processing_ms=int((time.perf_counter() - prepared.started_perf) * 1000),
                )
                errors.append({"filename": prepared.filename, "error": str(exc)})

        return results, errors

    async def poll_and_process_inbox(
        self,
        ingestor: EmailIngestor,
        *,
        organization_id: UUID | str | None = None,
        mailbox: str | None = None,
        search_criteria: str | None = None,
        max_messages: int | None = None,
        auto_import: bool = True,
        shift_type_override: Literal["Shift 1", "Shift 2"] | None = None,
        store_id_override: UUID | str | None = None,
    ) -> dict[str, Any]:
        """Poll IMAP mailbox for PDFs, propagate sibling context per email, and auto-import."""
        messages = await ingestor.fetch_pdf_emails(
            mailbox=mailbox,
            search_criteria=search_criteria,
            max_messages=max_messages,
        )

        pdfs_found = sum(len(m.attachments) for m in messages)
        pdfs_processed = 0
        pdfs_imported = 0
        pdfs_skipped_duplicate = 0
        pdfs_failed = 0
        jobs_summary: list[dict[str, Any]] = []
        processed_uids: list[str] = []

        for msg in messages:
            docs = [(att.filename, att.content) for att in msg.attachments]
            results, errors = await self.process_batch_pdfs(
                docs,
                source_type="email",
                organization_id=organization_id,
                store_id_override=store_id_override,
                shift_type_override=shift_type_override,
                auto_import=auto_import,
                deduplicate=True,
                email_meta={
                    "uid": msg.uid,
                    "message_id": msg.message_id,
                    "subject": msg.subject,
                    "body": msg.body,
                    "sender": msg.sender,
                    "recipients": msg.recipients,
                    "received_at": msg.received_at,
                },
            )

            for result in results:
                if result.status == "skipped_duplicate":
                    pdfs_skipped_duplicate += 1
                else:
                    pdfs_processed += 1
                    if result.shift_import and result.shift_import.imported:
                        pdfs_imported += 1

                jobs_summary.append(
                    {
                        "job_id": str(result.job_id) if result.job_id else None,
                        "filename": result.filename,
                        "report_type": result.report_type,
                        "status": result.status,
                        "store_code": result.extraction.mapped_shift.store_code,
                        "shift_import_action": (
                            result.shift_import.action if result.shift_import else None
                        ),
                    }
                )

            for err in errors:
                pdfs_failed += 1
                jobs_summary.append(
                    {
                        "filename": err["filename"],
                        "status": "failed",
                        "error": err["error"],
                    }
                )

            if not errors:
                processed_uids.append(msg.uid)

            await self._record_email_notification(
                results=results,
                email_subject=msg.subject,
                organization_id=organization_id,
            )

        if processed_uids:
            await ingestor.mark_messages_processed(processed_uids, mailbox=mailbox)

        return {
            "messages_scanned": len(messages),
            "pdfs_found": pdfs_found,
            "pdfs_processed": pdfs_processed,
            "pdfs_imported": pdfs_imported,
            "pdfs_skipped_duplicate": pdfs_skipped_duplicate,
            "pdfs_failed": pdfs_failed,
            "jobs": jobs_summary,
        }
