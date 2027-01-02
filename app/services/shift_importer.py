"""Atomic selective importer that merges extracted PDF metrics into daily_shifts."""

import json
from datetime import date, timedelta
from typing import Any, Literal
from uuid import UUID

from app.core.config import Settings
from app.core.logging import get_logger
from app.db.pool import DatabasePool
from app.extractors.kitchen_speed_extractor import compute_front_timer_for_window
from app.extractors.sales_labor_extractor import (
    compute_last_hour_sales,
    compute_sales_labor_for_windows,
)
from app.models.schemas import ExtractionResult, ShiftImportOutcome
from app.utils.parsers import (
    STORE_NAME_ALIASES,
    extract_shift_type_from_text,
    extract_store_code_from_text,
    get_front_timer_column_for_store,
    infer_shift_from_hourly_rows,
    parse_front_timer_column_map,
    parse_metric_shift_window,
    parse_shift_window,
)

logger = get_logger(__name__)

_DEFAULT_SERVICE_METRICS = {
    "carsOver430": 0,
    "carsOver430Total": 0,
    "carsOver430Percent": 0,
    "frontTimerMinutes": 0,
    "frontTimerSeconds": 0,
    "shiftMinutes": 0,
    "shiftSeconds": 0,
}


def resolve_shift_timing(
    shift_schedule: dict[str, Any] | None,
    shift_date: date,
    shift_type: str,
) -> str:
    """Resolve dynamic shift window string matching RestoOrbit backend conventions."""
    _, _, label = parse_shift_window(shift_schedule, shift_date, shift_type)
    return label


def infer_shift_type(
    explicit_override: Literal["Shift 1", "Shift 2"] | None,
    email_subject: str | None,
    mapped_shift_type: Literal["Shift 1", "Shift 2"] | None,
    default_shift_type: Literal["Shift 1", "Shift 2"],
    *,
    email_body: str | None = None,
    filename: str | None = None,
    hourly_rows: list[dict[str, Any]] | None = None,
    shift2_start_min: int = 960,
) -> Literal["Shift 1", "Shift 2"]:
    """Determine Shift 1 vs Shift 2 following strict priority:
    1. Explicit API override
    2. Email Subject
    3. Email Body
    4. PDF Filename / Title
    5. Inside PDF explicit hint (mapped_shift_type)
    6. Hourly row span (full-day / >= Shift 2 start -> Shift 2; daytime only -> Shift 1)
    7. Configured default_shift_type
    """
    if explicit_override:
        return explicit_override

    for candidate in (email_subject, email_body, filename):
        detected = extract_shift_type_from_text(candidate)
        if detected in ("Shift 1", "Shift 2"):
            return detected  # type: ignore[return-value]

    if mapped_shift_type in ("Shift 1", "Shift 2"):
        return mapped_shift_type

    if hourly_rows:
        inferred = infer_shift_from_hourly_rows(hourly_rows, shift2_start_min=shift2_start_min)
        if inferred in ("Shift 1", "Shift 2"):
            return inferred  # type: ignore[return-value]

    return default_shift_type


def recompute_extraction_for_store_schedule(
    extraction: ExtractionResult,
    *,
    store_code: str | None,
    shift_schedule: dict[str, Any] | None,
    target_date: date,
    target_shift: str,
    front_timer_col_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Recompute shift-scoped metrics strictly against the store's configured shift_schedule.

    Returns a dictionary of window metadata recorded for audit logging.
    """
    hourly_rows = extraction.extracted_data.get("hourly_rows")
    if not isinstance(hourly_rows, list) or not hourly_rows:
        return {}

    if extraction.report_type == "sales_and_labor_by_hour":
        ns_start, ns_end, ns_label, ns_enabled = parse_metric_shift_window(
            shift_schedule, target_date, target_shift, "netSales"
        )
        lc_start, lc_end, lc_label, lc_enabled = parse_metric_shift_window(
            shift_schedule, target_date, target_shift, "laborCost"
        )
        combined_label = f"Net Sales: {ns_label} | Labor Cost: {lc_label}"

        shift_totals, ns_rows, lc_rows = compute_sales_labor_for_windows(
            hourly_rows,
            (ns_start, ns_end, ns_enabled),
            (lc_start, lc_end, lc_enabled),
        )
        extraction.mapped_shift.net_sales = shift_totals["net_sales"]
        extraction.mapped_shift.labor_cost = shift_totals["labor_cost"]
        extraction.mapped_shift.labor_percent = shift_totals["labor_percent"]
        if target_shift == "Shift 2":
            last_hour_sales, last_hour_bucket = compute_last_hour_sales(
                hourly_rows, ns_start, ns_end, ns_enabled
            )
            extraction.mapped_shift.last_hour_sales = last_hour_sales
            shift_totals["last_hour_sales"] = last_hour_sales
            shift_totals["last_hour_bucket"] = last_hour_bucket
            extraction.extracted_data["applied_last_hour_bucket"] = last_hour_bucket
        else:
            extraction.mapped_shift.last_hour_sales = None
            extraction.extracted_data.pop("applied_last_hour_bucket", None)
        extraction.extracted_data["applied_shift_window"] = combined_label
        extraction.extracted_data["applied_net_sales_window"] = ns_label
        extraction.extracted_data["applied_labor_cost_window"] = lc_label
        extraction.extracted_data["applied_shift_type"] = target_shift
        extraction.extracted_data["applied_shift_totals"] = shift_totals

        day_label = target_date.strftime("%A")
        if not ns_enabled:
            extraction.warnings.append(
                f"Net Sales is closed/disabled for {target_shift} on {day_label} ({ns_label})"
            )
        elif not ns_rows:
            extraction.warnings.append(
                f"No hourly rows matched Net Sales {target_shift} window ({ns_label})"
            )

        if not lc_enabled:
            extraction.warnings.append(
                f"Labor Cost is closed/disabled for {target_shift} on {day_label} ({lc_label})"
            )
        elif not lc_rows:
            extraction.warnings.append(
                f"No hourly rows matched Labor Cost {target_shift} window ({lc_label})"
            )

        return {
            "shift_window": combined_label,
            "net_sales_window": ns_label,
            "labor_cost_window": lc_label,
            "net_sales_rows_matched": len(ns_rows),
            "labor_cost_rows_matched": len(lc_rows),
            "rows_matched": len(shift_totals["hours_included"]),
        }

    start_min, end_min, window_label = parse_shift_window(shift_schedule, target_date, target_shift)

    if extraction.report_type == "kitchen_speed_of_service_by_hour":
        target_col = get_front_timer_column_for_store(store_code, custom_map=front_timer_col_map)
        avg_dur, matched_rows, resolved_col = compute_front_timer_for_window(
            hourly_rows,
            target_col,
            start_min,
            end_min,
            exclude_zero=True,
        )
        extraction.extracted_data["front_timer_column"] = resolved_col
        extraction.extracted_data["applied_shift_window"] = window_label
        extraction.extracted_data["applied_shift_type"] = target_shift
        extraction.extracted_data["applied_shift_rows_count"] = len(matched_rows)
        extraction.extracted_data["front_timer_shift_average"] = (
            avg_dur.model_dump() if avg_dur else None
        )
        if avg_dur is not None:
            extraction.mapped_shift.front_timer_minutes = avg_dur.minutes
            extraction.mapped_shift.front_timer_seconds = avg_dur.seconds
        else:
            extraction.mapped_shift.front_timer_minutes = None
            extraction.mapped_shift.front_timer_seconds = None
            extraction.warnings.append(
                f"No non-zero '{resolved_col}' durations found in {target_shift} window ({window_label})"
            )
        return {
            "shift_window": window_label,
            "front_timer_column": resolved_col,
            "rows_matched": len(matched_rows),
        }

    return {}


class ShiftImporter:
    """Safely merges selective extracted fields into RestoOrbit's daily_shifts table."""

    def __init__(self, db_pool: DatabasePool, settings: Settings) -> None:
        self._db = db_pool
        self._settings = settings
        self._has_last_hour_sales_col: bool | None = None
        self._front_timer_col_map = parse_front_timer_column_map(
            getattr(settings, "STORE_FRONT_TIMER_COLUMNS", None)
        )

    async def _supports_last_hour_sales(self, conn: Any) -> bool:
        """Check once whether daily_shifts.last_hour_sales column exists."""
        if self._has_last_hour_sales_col is not None:
            return self._has_last_hour_sales_col
        try:
            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT 1 AS exists_flag
                    FROM information_schema.columns
                    WHERE table_name = 'daily_shifts'
                      AND column_name = 'last_hour_sales'
                    LIMIT 1
                    """
                )
                row = await cur.fetchone()
                self._has_last_hour_sales_col = bool(row)
        except Exception:
            self._has_last_hour_sales_col = False
        return self._has_last_hour_sales_col

    async def _resolve_store(
        self,
        conn: Any,
        organization_id: UUID | str | None,
        store_id_override: UUID | str | None,
        store_code: str | None,
        store_name_hint: str | None,
    ) -> dict[str, Any] | None:
        async with conn.cursor() as cur:
            if store_id_override:
                if organization_id:
                    await cur.execute(
                        """
                        SELECT id, organization_id, name, code, shift_schedule
                        FROM stores
                        WHERE id = %s AND organization_id = %s AND deleted_at IS NULL
                        LIMIT 1
                        """,
                        (str(store_id_override), str(organization_id)),
                    )
                else:
                    await cur.execute(
                        """
                        SELECT id, organization_id, name, code, shift_schedule
                        FROM stores
                        WHERE id = %s AND deleted_at IS NULL
                        LIMIT 1
                        """,
                        (str(store_id_override),),
                    )
                row = await cur.fetchone()
                if row:
                    return row

            if store_code:
                if organization_id:
                    await cur.execute(
                        """
                        SELECT id, organization_id, name, code, shift_schedule
                        FROM stores
                        WHERE code = %s AND organization_id = %s AND deleted_at IS NULL AND is_active = 1
                        LIMIT 1
                        """,
                        (store_code, str(organization_id)),
                    )
                else:
                    await cur.execute(
                        """
                        SELECT id, organization_id, name, code, shift_schedule
                        FROM stores
                        WHERE code = %s AND deleted_at IS NULL AND is_active = 1
                        LIMIT 2
                        """,
                        (store_code,),
                    )
                    rows = await cur.fetchall()
                    if len(rows) == 1:
                        return rows[0]
                    if len(rows) > 1:
                        return None
                row = await cur.fetchone() if organization_id else None
                if row:
                    return row

            if store_code and store_code in STORE_NAME_ALIASES:
                for alias in STORE_NAME_ALIASES[store_code]:
                    alias_pattern = f"%{alias}%"
                    if organization_id:
                        await cur.execute(
                            """
                            SELECT id, organization_id, name, code, shift_schedule
                            FROM stores
                            WHERE name ILIKE %s AND organization_id = %s AND deleted_at IS NULL AND is_active = 1
                            LIMIT 2
                            """,
                            (alias_pattern, str(organization_id)),
                        )
                    else:
                        await cur.execute(
                            """
                            SELECT id, organization_id, name, code, shift_schedule
                            FROM stores
                            WHERE name ILIKE %s AND deleted_at IS NULL AND is_active = 1
                            LIMIT 2
                            """,
                            (alias_pattern,),
                        )
                    rows = await cur.fetchall()
                    if len(rows) == 1:
                        return rows[0]

            if store_name_hint and store_name_hint.lower() != "all dq locations":
                pattern = f"%{store_name_hint}%"
                if organization_id:
                    await cur.execute(
                        """
                        SELECT id, organization_id, name, code, shift_schedule
                        FROM stores
                        WHERE name ILIKE %s AND organization_id = %s AND deleted_at IS NULL AND is_active = 1
                        LIMIT 2
                        """,
                        (pattern, str(organization_id)),
                    )
                else:
                    await cur.execute(
                        """
                        SELECT id, organization_id, name, code, shift_schedule
                        FROM stores
                        WHERE name ILIKE %s AND deleted_at IS NULL AND is_active = 1
                        LIMIT 2
                        """,
                        (pattern,),
                    )
                rows = await cur.fetchall()
                if len(rows) == 1:
                    return rows[0]

            # If org has exactly one active store, resolve unambiguously when report says "All DQ Locations"
            if organization_id:
                await cur.execute(
                    """
                    SELECT id, organization_id, name, code, shift_schedule
                    FROM stores
                    WHERE organization_id = %s AND deleted_at IS NULL AND is_active = 1
                    LIMIT 2
                    """,
                    (str(organization_id),),
                )
                rows = await cur.fetchall()
                if len(rows) == 1:
                    return rows[0]

        return None

    async def _get_prior_safe_baseline(
        self,
        conn: Any,
        store_id: str,
        shift_date: date,
        shift_type: str,
    ) -> float:
        if shift_type == "Shift 1":
            prior_date = shift_date - timedelta(days=1)
            prior_type = "Shift 2"
        else:
            prior_date = shift_date
            prior_type = "Shift 1"

        async with conn.cursor() as cur:
            await cur.execute(
                """
                SELECT safe_count_total
                FROM daily_shifts
                WHERE store_id = %s
                  AND shift_date = %s
                  AND shift_type = %s
                  AND deleted_at IS NULL
                LIMIT 1
                """,
                (store_id, prior_date, prior_type),
            )
            row = await cur.fetchone()
            if row and row.get("safe_count_total") is not None:
                return float(row["safe_count_total"])
        return 0.0

    @staticmethod
    def build_selective_updates(extraction: ExtractionResult) -> dict[str, Any]:
        """Build dictionary of only non-null extracted shift fields."""
        mapped = extraction.mapped_shift
        updates: dict[str, Any] = {}

        if mapped.net_sales is not None:
            updates["net_sales"] = round(float(mapped.net_sales), 2)
        if mapped.labor_cost is not None:
            updates["labor_cost"] = round(float(mapped.labor_cost), 2)
        if mapped.labor_percent is not None:
            updates["labor_percent"] = round(float(mapped.labor_percent), 2)
        if mapped.last_hour_sales is not None:
            updates["last_hour_sales"] = round(float(mapped.last_hour_sales), 2)
        if mapped.trainees_count is not None:
            updates["trainees_count"] = int(mapped.trainees_count)
        if mapped.pulled_cars is not None:
            updates["pulled_cars"] = int(mapped.pulled_cars)

        service_patch: dict[str, int | float] = {}
        if mapped.front_timer_minutes is not None:
            service_patch["frontTimerMinutes"] = int(mapped.front_timer_minutes)
        if mapped.front_timer_seconds is not None:
            service_patch["frontTimerSeconds"] = int(mapped.front_timer_seconds)
        if mapped.shift_minutes is not None:
            service_patch["shiftMinutes"] = int(mapped.shift_minutes)
        if mapped.shift_seconds is not None:
            service_patch["shiftSeconds"] = int(mapped.shift_seconds)
        if mapped.cars_over_430 is not None:
            service_patch["carsOver430"] = int(mapped.cars_over_430)
        if mapped.cars_over_430_total is not None:
            service_patch["carsOver430Total"] = int(mapped.cars_over_430_total)
        if mapped.cars_over_430_percent is not None:
            pct = round(float(mapped.cars_over_430_percent), 2)
            service_patch["carsOver430Percent"] = int(pct) if pct.is_integer() else pct
        if mapped.peak_minutes is not None:
            service_patch["peakMinutes"] = int(mapped.peak_minutes)
        if mapped.peak_seconds is not None:
            service_patch["peakSeconds"] = int(mapped.peak_seconds)
        if mapped.perfect_time_seconds is not None:
            service_patch["perfectTimeSeconds"] = int(mapped.perfect_time_seconds)
        if service_patch:
            updates["service_metrics"] = service_patch

        if mapped.this_year_sales is not None or mapped.last_year_sales is not None:
            updates["yearly_sales"] = {
                "thisYear": mapped.this_year_sales or 0.0,
                "lastYear": mapped.last_year_sales or 0.0,
            }

        if mapped.notes:
            updates["notes"] = mapped.notes

        return updates

    async def apply_extraction(
        self,
        extraction: ExtractionResult,
        *,
        organization_id: UUID | str | None = None,
        store_id_override: UUID | str | None = None,
        shift_date_override: date | None = None,
        shift_type_override: Literal["Shift 1", "Shift 2"] | None = None,
        email_subject: str | None = None,
        email_body: str | None = None,
        filename: str | None = None,
        dry_run: bool = False,
        overwrite_submitted: bool | None = None,
    ) -> ShiftImportOutcome:
        """Upsert or selectively patch daily_shifts without clobbering existing drawer/safe data."""
        target_date = shift_date_override or extraction.mapped_shift.shift_date or extraction.report_date
        hourly_rows = extraction.extracted_data.get("hourly_rows")

        # Strict Subject -> Body -> Filename -> PDF store code resolution
        resolved_store_code = (
            extract_store_code_from_text(email_subject, allow_bare_five_digit=True)
            or extract_store_code_from_text(email_body, allow_bare_five_digit=False)
            or extract_store_code_from_text(filename, allow_bare_five_digit=True)
            or extraction.mapped_shift.store_code
            or extraction.store_code
        )
        if resolved_store_code and not extraction.mapped_shift.store_code:
            extraction.mapped_shift.store_code = resolved_store_code
            if not extraction.store_code:
                extraction.store_code = resolved_store_code

        target_shift = infer_shift_type(
            shift_type_override,
            email_subject,
            extraction.mapped_shift.shift_type,
            self._settings.DEFAULT_SHIFT_TYPE,
            email_body=email_body,
            filename=filename,
            hourly_rows=hourly_rows if isinstance(hourly_rows, list) else None,
        )

        if target_date is None:
            selective_updates = self.build_selective_updates(extraction)
            return ShiftImportOutcome(
                imported=False,
                action="skipped_no_store",
                shift_type=target_shift,
                updated_fields=selective_updates,
                message="Report date could not be determined; pass shift_date_override to import",
            )

        if dry_run:
            # Ensure dry-run preview reflects the resolved store_code & shift_type even without DB
            recompute_extraction_for_store_schedule(
                extraction,
                store_code=resolved_store_code,
                shift_schedule=None,
                target_date=target_date,
                target_shift=target_shift,
                front_timer_col_map=self._front_timer_col_map,
            )
            selective_updates = self.build_selective_updates(extraction)
            return ShiftImportOutcome(
                imported=False,
                action="dry_run",
                shift_date=target_date,
                shift_type=target_shift,
                updated_fields=selective_updates,
                message="Dry-run extraction succeeded; database was not modified",
            )

        allow_overwrite = (
            overwrite_submitted
            if overwrite_submitted is not None
            else self._settings.OVERWRITE_SUBMITTED_SHIFTS
        )

        async with self._db.connection() as conn:
            store = await self._resolve_store(
                conn,
                organization_id=organization_id,
                store_id_override=store_id_override,
                store_code=resolved_store_code,
                store_name_hint=extraction.mapped_shift.store_name_hint,
            )

            if not store:
                selective_updates = self.build_selective_updates(extraction)
                return ShiftImportOutcome(
                    imported=False,
                    action="skipped_no_store",
                    shift_date=target_date,
                    shift_type=target_shift,
                    updated_fields=selective_updates,
                    message=(
                        f"Could not uniquely resolve RestoOrbit store "
                        f"(code={resolved_store_code!r}, "
                        f"hint={extraction.mapped_shift.store_name_hint!r}). "
                        "Provide store_id_override or configure single-store mapping."
                    ),
                )

            store_id = str(store["id"])
            org_id = str(store["organization_id"])
            store_schedule = store.get("shift_schedule")
            store_db_code = store.get("code") or resolved_store_code

            # Re-infer shift if no explicit hint was present, using the store's actual Shift 2 start time
            s2_start_min, _, _ = parse_shift_window(store_schedule, target_date, "Shift 2")
            target_shift = infer_shift_type(
                shift_type_override,
                email_subject,
                extraction.mapped_shift.shift_type,
                self._settings.DEFAULT_SHIFT_TYPE,
                email_body=email_body,
                filename=filename,
                hourly_rows=hourly_rows if isinstance(hourly_rows, list) else None,
                shift2_start_min=s2_start_min,
            )
            if not extraction.extracted_data.get("shift_matched_via") and not shift_type_override:
                if extraction.mapped_shift.shift_type == target_shift:
                    extraction.extracted_data["shift_matched_via"] = "pdf_shift"
                elif isinstance(hourly_rows, list) and hourly_rows and infer_shift_from_hourly_rows(
                    hourly_rows, shift2_start_min=s2_start_min
                ) == target_shift:
                    extraction.extracted_data["shift_matched_via"] = "hourly_rows"
                else:
                    extraction.extracted_data["shift_matched_via"] = "default"

            # Recompute shift-window totals & Front Timer strictly using the store's configured shift_schedule
            recompute_extraction_for_store_schedule(
                extraction,
                store_code=store_db_code,
                shift_schedule=store_schedule,
                target_date=target_date,
                target_shift=target_shift,
                front_timer_col_map=self._front_timer_col_map,
            )
            selective_updates = self.build_selective_updates(extraction)

            async with conn.cursor() as cur:
                await cur.execute(
                    """
                    SELECT id, status, net_sales, labor_cost, labor_percent, service_metrics, yearly_sales
                    FROM daily_shifts
                    WHERE store_id = %s
                      AND shift_date = %s
                      AND shift_type = %s
                      AND deleted_at IS NULL
                    FOR UPDATE
                    """,
                    (store_id, target_date, target_shift),
                )
                existing = await cur.fetchone()

                if existing:
                    if existing["status"] == "Submitted" and not allow_overwrite:
                        return ShiftImportOutcome(
                            imported=False,
                            action="skipped_submitted",
                            daily_shift_id=existing["id"],
                            store_id=store["id"],
                            store_name=store["name"],
                            shift_date=target_date,
                            shift_type=target_shift,
                            updated_fields=selective_updates,
                            message=(
                                f"Shift {target_shift} on {target_date} is already Submitted; "
                                "skipped overwrite (set overwrite_submitted=true to force)."
                            ),
                        )

                    new_net_sales = selective_updates.get(
                        "net_sales",
                        float(existing["net_sales"] or 0.0),
                    )
                    new_labor_cost = selective_updates.get(
                        "labor_cost",
                        float(existing["labor_cost"] or 0.0),
                    )
                    if new_net_sales > 0 and (
                        "net_sales" in selective_updates or "labor_cost" in selective_updates
                    ):
                        new_labor_percent = round((new_labor_cost / new_net_sales) * 100, 2)
                    else:
                        new_labor_percent = selective_updates.get(
                            "labor_percent",
                            float(existing["labor_percent"] or 0.0),
                        )

                    merged_service = {
                        **_DEFAULT_SERVICE_METRICS,
                        **(existing.get("service_metrics") or {}),
                        **(selective_updates.get("service_metrics") or {}),
                    }

                    new_yearly = existing.get("yearly_sales")
                    if "yearly_sales" in selective_updates:
                        y_in = selective_updates["yearly_sales"]
                        new_yearly = {
                            **(new_yearly or {}),
                            **y_in,
                            "variance": round(
                                (y_in.get("thisYear", 0.0) - y_in.get("lastYear", 0.0)), 2
                            ),
                        }

                    shift_time = resolve_shift_timing(store_schedule, target_date, target_shift)
                    await cur.execute(
                        """
                        UPDATE daily_shifts SET
                          status = CASE WHEN status = 'Pending' THEN 'In Progress' ELSE status END,
                          shift_time = CASE WHEN status = 'Submitted' THEN shift_time ELSE %s END,
                          net_sales = %s,
                          labor_cost = %s,
                          labor_percent = %s,
                          trainees_count = COALESCE(%s, trainees_count),
                          pulled_cars = COALESCE(%s, pulled_cars),
                          service_metrics = %s::jsonb,
                          yearly_sales = COALESCE(%s::jsonb, yearly_sales),
                          notes = COALESCE(%s, notes),
                          last_sync_by = 'Auto-Data-Extractor',
                          last_sync_at = CURRENT_TIMESTAMP,
                          updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                        RETURNING id
                        """,
                        (
                            shift_time,
                            new_net_sales,
                            new_labor_cost,
                            new_labor_percent,
                            selective_updates.get("trainees_count"),
                            selective_updates.get("pulled_cars"),
                            json.dumps(merged_service),
                            json.dumps(new_yearly) if new_yearly is not None else None,
                            selective_updates.get("notes"),
                            str(existing["id"]),
                        ),
                    )
                    updated_row = await cur.fetchone()
                    if (
                        target_shift == "Shift 2"
                        and "last_hour_sales" in selective_updates
                        and await self._supports_last_hour_sales(conn)
                    ):
                        await cur.execute(
                            """
                            UPDATE daily_shifts
                            SET last_hour_sales = %s
                            WHERE id = %s
                            """,
                            (selective_updates["last_hour_sales"], str(updated_row["id"])),
                        )
                    return ShiftImportOutcome(
                        imported=True,
                        action="updated_existing",
                        daily_shift_id=updated_row["id"],
                        store_id=store["id"],
                        store_name=store["name"],
                        shift_date=target_date,
                        shift_type=target_shift,
                        updated_fields=selective_updates,
                        message=(
                            f"Updated {target_shift} ({target_date}) for store {store['name']} "
                            "with extracted PDF metrics"
                        ),
                    )

                # Create new 'In Progress' shift record with safe defaults + extracted fields
                prior_baseline = await self._get_prior_safe_baseline(
                    conn, store_id, target_date, target_shift
                )
                shift_time = resolve_shift_timing(store_schedule, target_date, target_shift)
                net_sales = selective_updates.get("net_sales", 0.0)
                labor_cost = selective_updates.get("labor_cost", 0.0)
                labor_percent = (
                    round((labor_cost / net_sales) * 100, 2)
                    if net_sales > 0
                    else selective_updates.get("labor_percent", 0.0)
                )
                service_metrics = {
                    **_DEFAULT_SERVICE_METRICS,
                    **(selective_updates.get("service_metrics") or {}),
                }
                yearly_sales = None
                if target_shift == "Shift 2" and "yearly_sales" in selective_updates:
                    y_in = selective_updates["yearly_sales"]
                    yearly_sales = {
                        **y_in,
                        "variance": round(
                            (y_in.get("thisYear", 0.0) - y_in.get("lastYear", 0.0)), 2
                        ),
                    }

                await cur.execute(
                    """
                    INSERT INTO daily_shifts (
                      organization_id,
                      store_id,
                      shift_type,
                      shift_date,
                      shift_time,
                      status,
                      last_sync_by,
                      last_sync_at,
                      net_sales,
                      labor_cost,
                      labor_percent,
                      trainees_count,
                      pulled_cars,
                      service_metrics,
                      prior_safe_count,
                      safe_count_variance,
                      yearly_sales,
                      notes
                    ) VALUES (
                      %s, %s, %s, %s, %s, 'In Progress', 'Auto-Data-Extractor', CURRENT_TIMESTAMP,
                      %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s
                    )
                    RETURNING id
                    """,
                    (
                        org_id,
                        store_id,
                        target_shift,
                        target_date,
                        shift_time,
                        net_sales,
                        labor_cost,
                        labor_percent,
                        selective_updates.get("trainees_count", 0),
                        selective_updates.get("pulled_cars", 0),
                        json.dumps(service_metrics),
                        prior_baseline,
                        round(-prior_baseline, 2),
                        json.dumps(yearly_sales) if yearly_sales is not None else None,
                        selective_updates.get("notes"),
                    ),
                )
                inserted = await cur.fetchone()
                if (
                    target_shift == "Shift 2"
                    and "last_hour_sales" in selective_updates
                    and await self._supports_last_hour_sales(conn)
                ):
                    await cur.execute(
                        """
                        UPDATE daily_shifts
                        SET last_hour_sales = %s
                        WHERE id = %s
                        """,
                        (selective_updates["last_hour_sales"], str(inserted["id"])),
                    )
                return ShiftImportOutcome(
                    imported=True,
                    action="created_draft",
                    daily_shift_id=inserted["id"],
                    store_id=store["id"],
                    store_name=store["name"],
                    shift_date=target_date,
                    shift_type=target_shift,
                    updated_fields=selective_updates,
                    message=(
                        f"Created {target_shift} ({target_date}) draft for store {store['name']} "
                        "from extracted PDF metrics"
                    ),
                )
