"""Content-addressed local disk storage for archived source PDF reports."""

import os
import re
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import UUID

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.security import PDF_MAGIC_HEADER

logger = get_logger(__name__)

_SAFE_SEGMENT_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_SHA256_RE = re.compile(r"^[a-fA-F0-9]{64}$")


def _sanitize_segment(value: str | UUID | None, fallback: str) -> str:
    if value is None:
        return fallback
    cleaned = _SAFE_SEGMENT_RE.sub("_", str(value).strip()).strip("_")
    return cleaned[:64] if cleaned else fallback


class LocalPdfStorage:
    """Stores and safely resolves archived PDFs under a configured base directory."""

    def __init__(self, settings: Settings) -> None:
        self._enabled = bool(settings.PDF_STORAGE_ENABLED)
        self._base_dir = Path(settings.PDF_STORAGE_DIR).resolve()

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def base_dir(self) -> Path:
        return self._base_dir

    def save_pdf(
        self,
        pdf_bytes: bytes,
        *,
        file_sha256: str,
        organization_id: UUID | str | None = None,
        report_date: date | None = None,
    ) -> str | None:
        """Persist PDF bytes atomically on local disk and return relative POSIX path.

        Uses content-addressed filenames (`{sha256}.pdf`) partitioned by org and YYYY-MM
        so identical attachments are stored once without duplication.
        """
        if not self._enabled or not pdf_bytes:
            return None

        if not pdf_bytes[:64].lstrip().startswith(PDF_MAGIC_HEADER):
            return None

        digest = file_sha256.lower().strip()
        if not _SHA256_RE.match(digest):
            raise ValueError("Invalid SHA-256 digest for PDF storage")

        org_seg = _sanitize_segment(organization_id, "global")
        effective_date = report_date or datetime.now(timezone.utc).date()
        month_seg = effective_date.strftime("%Y-%m")

        rel_path = Path(org_seg) / month_seg / f"{digest}.pdf"
        dest_path = (self._base_dir / rel_path).resolve()

        if not dest_path.is_relative_to(self._base_dir):
            raise ValueError("Resolved PDF destination escapes storage root")

        if dest_path.exists() and dest_path.is_file():
            return rel_path.as_posix()

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_pdf_", suffix=".pdf", dir=str(dest_path.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(pdf_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, dest_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

        logger.debug("pdf_archived", path=rel_path.as_posix(), size_bytes=len(pdf_bytes))
        return rel_path.as_posix()

    def resolve_pdf_path(self, relative_path: str | None) -> Path | None:
        """Resolve a stored relative path safely within base_dir, returning None if missing."""
        if not relative_path or not isinstance(relative_path, str):
            return None

        cleaned = relative_path.strip().lstrip("/\\")
        if not cleaned:
            return None

        candidate = (self._base_dir / cleaned).resolve()
        if not candidate.is_relative_to(self._base_dir):
            logger.warning("pdf_storage_traversal_blocked", requested=relative_path)
            return None

        if not candidate.is_file():
            return None

        return candidate
