
import csv
import io
import json
import sqlite3
import threading
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data/reference/woredalink_stage2.db"
HDX = ROOT / "data/processed/hdx_populated_places_ocha_context.parquet"

# Load the matching engine only when a user submits a lookup or file.
# This lets Render start the web server before loading the full reference index.
_resolver = None
_resolver_lock = threading.Lock()


def get_resolver():
    global _resolver
    if _resolver is None:
        with _resolver_lock:
            if _resolver is None:
                from backend.matching.service import WoredaLinkResolver
                _resolver = WoredaLinkResolver(DB, HDX)
    return _resolver

app = FastAPI(
    title="WoredaLink API",
    description="Ethiopian geographic entity resolution service",
    version="0.1.0"
)


class ResolveRequest(BaseModel):
    source_name: str = Field(
        default="External API", min_length=1, max_length=120
    )
    admin_level: int = Field(ge=1, le=3)
    name: str = Field(min_length=1, max_length=300)
    code: Optional[str] = Field(default=None, max_length=100)

    parent_name: Optional[str] = Field(default=None, max_length=300)
    parent_code: Optional[str] = Field(default=None, max_length=100)

    grandparent_name: Optional[str] = Field(default=None, max_length=300)
    grandparent_code: Optional[str] = Field(default=None, max_length=100)

    latitude: Optional[float] = Field(default=None, ge=-90, le=90)
    longitude: Optional[float] = Field(default=None, ge=-180, le=180)

    # Defaults to saving the submission and its evidence.
    persist: bool = False


@app.get("/health")
def health():
    try:
        with sqlite3.connect(DB, timeout=2) as conn:
            conn.execute("SELECT 1")

        return {
            "status": "ok",
            "database": "connected",
            "api_version": "0.1.0"
        }

    except Exception:
        raise HTTPException(
            status_code=503,
            detail="Database unavailable"
        )

@app.get("/stats")
def stats():
    try:
        with sqlite3.connect(DB) as conn:
            entities = conn.execute(
                "SELECT COUNT(*) FROM geographic_entities"
            ).fetchone()[0]

            source_records = conn.execute(
                "SELECT COUNT(*) FROM source_records"
            ).fetchone()[0]

            candidates = conn.execute(
                "SELECT COUNT(*) FROM match_candidates"
            ).fetchone()[0]

            decisions = conn.execute(
                "SELECT COUNT(*) FROM matching_decisions"
            ).fetchone()[0]

        return {
            "geographic_entities": entities,
            "source_records": source_records,
            "candidate_pairs": candidates,
            "matching_decisions": decisions
        }
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/resolve")
def resolve(request: ResolveRequest):
    data = request.dict()

    if (data["latitude"] is None) != (data["longitude"] is None):
        raise HTTPException(
            status_code=422,
            detail="Latitude and longitude must be supplied together."
        )

    try:
        return get_resolver().resolve(
            data,
            persist=False
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))



# CSV batch matching ---------------------------------------------------------
BATCH_MAX_BYTES = 5 * 1024 * 1024
BATCH_MAX_ROWS = 1000

BATCH_ALIASES = {
    "name": ("name", "place_name", "location_name", "admin_name", "place"),
    "admin_level": ("admin_level", "administrative_level", "level"),
    "source_name": ("source_name", "source", "dataset"),
    "code": ("code", "place_code", "admin_code", "source_code"),
    "parent_name": ("parent_name", "parent_area", "parent_area_name", "zone_name"),
    "parent_code": ("parent_code", "parent_area_code", "zone_code", "admin2_code"),
    "grandparent_name": ("grandparent_name", "grandparent_area", "region_name"),
    "grandparent_code": ("grandparent_code", "grandparent_area_code", "region_code", "admin1_code"),
    "latitude": ("latitude", "lat"),
    "longitude": ("longitude", "lon", "lng"),
}


def _batch_header(value):
    return str(value or "").strip().lower().replace(" ", "_").replace("-", "_")


def _batch_pick(row, field):
    for key in BATCH_ALIASES[field]:
        value = row.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _batch_admin_level(value):
    text = str(value or "").strip().lower().replace("_", " ")
    mapping = {
        "1": 1, "admin1": 1, "admin 1": 1, "region": 1,
        "2": 2, "admin2": 2, "admin 2": 2, "zone": 2,
        "3": 3, "admin3": 3, "admin 3": 3, "woreda": 3,
    }
    if text not in mapping:
        raise ValueError("Use Region, Zone, Woreda, or admin level 1, 2, 3.")
    return mapping[text]


def _batch_coordinate(value, field, minimum, maximum):
    if value is None or not str(value).strip():
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a number.")
    if not minimum <= number <= maximum:
        raise ValueError(f"{field} must be between {minimum} and {maximum}.")
    return number


def _batch_safe_cell(value):
    if not isinstance(value, str):
        return value
    candidate = value.lstrip()
    if candidate.startswith(("=", "+", "-", "@")):
        try:
            float(candidate)
        except ValueError:
            return "'" + value
    return value


@app.post("/batch-resolve")
async def batch_resolve(
    file: UploadFile = File(...),
    default_admin_level: int = Form(3),
):
    if default_admin_level not in (1, 2, 3):
        raise HTTPException(status_code=422, detail="Choose Region, Zone, or Woreda.")

    filename = file.filename or "upload.csv"
    if Path(filename).suffix.lower() != ".csv":
        raise HTTPException(status_code=415, detail="Please upload a CSV file. Excel files are not supported yet.")

    raw = await file.read(BATCH_MAX_BYTES + 1)
    await file.close()
    if len(raw) > BATCH_MAX_BYTES:
        raise HTTPException(status_code=413, detail="The CSV must be 5 MB or smaller.")

    try:
        csv_text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="The CSV must use UTF-8 encoding.")

    try:
        reader = csv.DictReader(io.StringIO(csv_text))
        if not reader.fieldnames:
            raise HTTPException(status_code=400, detail="The CSV is empty or has no header row.")

        original_headers = [str(header or "").strip() for header in reader.fieldnames]
        normalized_headers = {_batch_header(header) for header in original_headers}
        if not any(alias in normalized_headers for alias in BATCH_ALIASES["name"]):
            raise HTTPException(
                status_code=400,
                detail="Your CSV needs a place-name column named 'name' or 'place_name'."
            )
        rows = list(reader)
    except csv.Error:
        raise HTTPException(status_code=400, detail="The CSV format could not be read.")

    if len(rows) > BATCH_MAX_ROWS:
        raise HTTPException(status_code=413, detail=f"This demo supports up to {BATCH_MAX_ROWS} data rows per file.")

    output = io.StringIO()
    result_fields = [
        "woredalink_row_number",
        "woredalink_decision",
        "woredalink_reason",
        "woredalink_candidate_count",
        "woredalink_top_candidate",
        "woredalink_top_candidate_level",
        "woredalink_top_candidate_id",
        "woredalink_top_candidate_score",
        "woredalink_candidate_suggestions",
        "woredalink_error",
    ]
    output_headers = ["woredalink_row_number"] + original_headers + result_fields[1:]
    writer = csv.DictWriter(output, fieldnames=output_headers, extrasaction="ignore")
    writer.writeheader()

    processed = matched = unresolved = invalid = 0

    for row_number, raw_row in enumerate(rows, start=2):
        normalized_row = {
            _batch_header(key): (value or "").strip()
            for key, value in raw_row.items()
            if key is not None
        }
        if not any(normalized_row.values()):
            continue

        processed += 1
        original_values = {
            header: _batch_safe_cell(raw_row.get(header, "") or "")
            for header in original_headers
        }
        result_row = {
            "woredalink_row_number": row_number,
            **original_values,
            "woredalink_decision": "INVALID_INPUT",
            "woredalink_reason": "",
            "woredalink_candidate_count": 0,
            "woredalink_top_candidate": "",
            "woredalink_top_candidate_level": "",
            "woredalink_top_candidate_id": "",
            "woredalink_top_candidate_score": "",
            "woredalink_candidate_suggestions": "[]",
            "woredalink_error": "",
        }

        try:
            name = _batch_pick(normalized_row, "name")
            if not name:
                raise ValueError("Place name is missing.")

            level_value = _batch_pick(normalized_row, "admin_level") or default_admin_level
            level = _batch_admin_level(level_value)

            latitude = _batch_coordinate(_batch_pick(normalized_row, "latitude"), "Latitude", -90, 90)
            longitude = _batch_coordinate(_batch_pick(normalized_row, "longitude"), "Longitude", -180, 180)
            if (latitude is None) != (longitude is None):
                raise ValueError("Latitude and longitude must both be supplied, or both left blank.")

            payload = {
                "source_name": _batch_pick(normalized_row, "source_name") or "WoredaLink Batch Upload",
                "admin_level": level,
                "name": name,
                "code": _batch_pick(normalized_row, "code"),
                "parent_name": _batch_pick(normalized_row, "parent_name"),
                "parent_code": _batch_pick(normalized_row, "parent_code"),
                "grandparent_name": _batch_pick(normalized_row, "grandparent_name"),
                "grandparent_code": _batch_pick(normalized_row, "grandparent_code"),
                "latitude": latitude,
                "longitude": longitude,
            }

            result = get_resolver().resolve(payload, persist=False)
            candidates = result.get("candidates", []) or []
            suggestions = [
                {
                    "name": item.get("name"),
                    "admin_level": item.get("admin_level"),
                    "entity_id": item.get("entity_id"),
                    "decision": item.get("decision"),
                    "retrieval_score": item.get("retrieval_score"),
                }
                for item in candidates[:5]
            ]

            decision = result.get("decision", "UNRESOLVED")
            if decision == "SAME_ENTITY":
                matched += 1
            else:
                unresolved += 1

            top = candidates[0] if candidates else {}
            result_row.update({
                "woredalink_decision": decision,
                "woredalink_reason": result.get("reason", ""),
                "woredalink_candidate_count": len(candidates),
                "woredalink_top_candidate": top.get("name") or "",
                "woredalink_top_candidate_level": top.get("admin_level") or "",
                "woredalink_top_candidate_id": top.get("entity_id") or "",
                "woredalink_top_candidate_score": top.get("retrieval_score", ""),
                "woredalink_candidate_suggestions": json.dumps(suggestions, ensure_ascii=False),
            })
        except ValueError as exc:
            invalid += 1
            result_row["woredalink_error"] = str(exc)
        except Exception:
            invalid += 1
            result_row["woredalink_error"] = "This row could not be processed."

        for key, value in list(result_row.items()):
            result_row[key] = _batch_safe_cell(value)
        writer.writerow(result_row)

    if processed == 0:
        raise HTTPException(status_code=400, detail="The CSV has no data rows to process.")

    csv_output = "\ufeff" + output.getvalue()
    headers = {
        "Content-Disposition": 'attachment; filename="woredalink_batch_results.csv"',
        "X-WoredaLink-Processed": str(processed),
        "X-WoredaLink-Matched": str(matched),
        "X-WoredaLink-Unresolved": str(unresolved),
        "X-WoredaLink-Invalid": str(invalid),
    }
    return StreamingResponse(iter([csv_output]), media_type="text/csv", headers=headers)




# Compare two CSV datasets ---------------------------------------------------
async def _compare_read_csv(upload: UploadFile, label: str):
    filename = upload.filename or f"{label.lower().replace(' ', '_')}.csv"
    if Path(filename).suffix.lower() != ".csv":
        await upload.close()
        raise HTTPException(
            status_code=415,
            detail=f"{label} must be a CSV file. Excel files are not supported yet."
        )

    raw = await upload.read(BATCH_MAX_BYTES + 1)
    await upload.close()

    if len(raw) > BATCH_MAX_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"{label} must be 5 MB or smaller."
        )

    try:
        csv_text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(
            status_code=400,
            detail=f"{label} must use UTF-8 encoding."
        )

    try:
        reader = csv.DictReader(io.StringIO(csv_text))
        if not reader.fieldnames:
            raise HTTPException(
                status_code=400,
                detail=f"{label} is empty or has no header row."
            )

        normalized_headers = {
            _batch_header(header) for header in reader.fieldnames
        }
        if not any(
            alias in normalized_headers
            for alias in BATCH_ALIASES["name"]
        ):
            raise HTTPException(
                status_code=400,
                detail=f"{label} needs a place-name column named 'name' or 'place_name'."
            )

        rows = []
        for row_number, row in enumerate(reader, start=2):
            if any(
                str(value or "").strip()
                for key, value in row.items()
                if key is not None
            ):
                rows.append((row_number, row))
    except csv.Error:
        raise HTTPException(
            status_code=400,
            detail=f"{label} could not be read as a valid CSV file."
        )

    if len(rows) > BATCH_MAX_ROWS:
        raise HTTPException(
            status_code=413,
            detail=f"{label} supports up to {BATCH_MAX_ROWS} data rows."
        )
    if not rows:
        raise HTTPException(
            status_code=400,
            detail=f"{label} has no data rows to compare."
        )

    return filename, rows


@app.post("/compare-files")
async def compare_files(
    file_a: UploadFile = File(...),
    file_b: UploadFile = File(...),
    default_admin_level_a: int = Form(3),
    default_admin_level_b: int = Form(3),
):
    if default_admin_level_a not in (1, 2, 3):
        raise HTTPException(
            status_code=422,
            detail="Choose a valid default place type for File A."
        )
    if default_admin_level_b not in (1, 2, 3):
        raise HTTPException(
            status_code=422,
            detail="Choose a valid default place type for File B."
        )

    filename_a, rows_a = await _compare_read_csv(file_a, "File A")
    filename_b, rows_b = await _compare_read_csv(file_b, "File B")

    try:
        resolver = get_resolver()
    except Exception:
        raise HTTPException(
            status_code=503,
            detail="The matching engine could not be initialized. Please try again."
        )

    def resolve_rows(rows, default_level, source_label):
        resolved = []
        for row_number, raw_row in rows:
            normalized = {
                _batch_header(key): (value or "").strip()
                for key, value in raw_row.items()
                if key is not None
            }
            name = _batch_pick(normalized, "name")
            item = {
                "row_number": row_number,
                "name": name or "",
                "decision": "INVALID_INPUT",
                "entity_id": None,
                "canonical_name": "",
                "reason": "",
                "candidate_count": 0,
                "error": "",
            }

            try:
                if not name:
                    raise ValueError("Place name is missing.")
                if len(name) > 300:
                    raise ValueError("Place name must be 300 characters or fewer.")

                level_value = (
                    _batch_pick(normalized, "admin_level")
                    or default_level
                )
                level = _batch_admin_level(level_value)

                latitude = _batch_coordinate(
                    _batch_pick(normalized, "latitude"),
                    "Latitude", -90, 90
                )
                longitude = _batch_coordinate(
                    _batch_pick(normalized, "longitude"),
                    "Longitude", -180, 180
                )
                if (latitude is None) != (longitude is None):
                    raise ValueError(
                        "Latitude and longitude must both be supplied, or both left blank."
                    )

                payload = {
                    "source_name": f"WoredaLink Compare {source_label}",
                    "admin_level": level,
                    "name": name,
                    "code": _batch_pick(normalized, "code"),
                    "parent_name": _batch_pick(normalized, "parent_name"),
                    "parent_code": _batch_pick(normalized, "parent_code"),
                    "grandparent_name": _batch_pick(normalized, "grandparent_name"),
                    "grandparent_code": _batch_pick(normalized, "grandparent_code"),
                    "latitude": latitude,
                    "longitude": longitude,
                }

                result = resolver.resolve(payload, persist=False)
                candidates = result.get("candidates", []) or []
                item["candidate_count"] = len(candidates)
                item["reason"] = result.get("reason", "")
                confirmed = [
                    candidate for candidate in candidates
                    if candidate.get("decision") == "SAME_ENTITY"
                    and candidate.get("entity_id")
                ]

                if result.get("decision") == "SAME_ENTITY" and len(confirmed) == 1:
                    item["decision"] = "SAME_ENTITY"
                    item["entity_id"] = confirmed[0]["entity_id"]
                    item["canonical_name"] = confirmed[0].get("name") or ""
                else:
                    item["decision"] = "UNRESOLVED"

            except ValueError as exc:
                item["error"] = str(exc)
            except Exception:
                item["error"] = "This row could not be processed."

            resolved.append(item)
        return resolved

    results_a = resolve_rows(rows_a, default_admin_level_a, "File A")
    results_b = resolve_rows(rows_b, default_admin_level_b, "File B")

    groups_a = {}
    groups_b = {}
    for item in results_a:
        if item["entity_id"]:
            groups_a.setdefault(item["entity_id"], []).append(item)
    for item in results_b:
        if item["entity_id"]:
            groups_b.setdefault(item["entity_id"], []).append(item)

    output_fields = [
        "comparison_status",
        "entity_id",
        "canonical_name",
        "file_a_filename",
        "file_a_rows",
        "file_a_place_names",
        "file_b_filename",
        "file_b_rows",
        "file_b_place_names",
        "side",
        "row_number",
        "input_place_name",
        "decision",
        "reason",
        "candidate_count",
        "error",
    ]

    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=output_fields)
    writer.writeheader()

    shared_count = only_a_count = only_b_count = 0

    for entity_id in sorted(set(groups_a) | set(groups_b)):
        a_items = groups_a.get(entity_id, [])
        b_items = groups_b.get(entity_id, [])

        if a_items and b_items:
            status = "IN_BOTH_FILES"
            shared_count += 1
        elif a_items:
            status = "ONLY_IN_FILE_A"
            only_a_count += 1
        else:
            status = "ONLY_IN_FILE_B"
            only_b_count += 1

        canonical_name = (
            (a_items or b_items)[0].get("canonical_name") or ""
        )
        row = {
            "comparison_status": status,
            "entity_id": entity_id,
            "canonical_name": canonical_name,
            "file_a_filename": filename_a,
            "file_a_rows": ", ".join(str(x["row_number"]) for x in a_items),
            "file_a_place_names": " | ".join(x["name"] for x in a_items),
            "file_b_filename": filename_b,
            "file_b_rows": ", ".join(str(x["row_number"]) for x in b_items),
            "file_b_place_names": " | ".join(x["name"] for x in b_items),
            "side": "",
            "row_number": "",
            "input_place_name": "",
            "decision": "SAME_ENTITY",
            "reason": "Same confirmed canonical entity ID appears in both files."
                if a_items and b_items
                else "Confirmed canonical entity appears in only one file.",
            "candidate_count": "",
            "error": "",
        }
        writer.writerow({
            key: _batch_safe_cell(value)
            for key, value in row.items()
        })

    unresolved_count = invalid_count = 0
    for side, filename, items in (
        ("File A", filename_a, results_a),
        ("File B", filename_b, results_b),
    ):
        for item in items:
            if item["entity_id"]:
                continue

            is_invalid = bool(item["error"])
            status = (
                f"INVALID_{side.upper().replace(' ', '_')}"
                if is_invalid
                else f"UNRESOLVED_{side.upper().replace(' ', '_')}"
            )
            if is_invalid:
                invalid_count += 1
            else:
                unresolved_count += 1

            row = {
                "comparison_status": status,
                "entity_id": "",
                "canonical_name": "",
                "file_a_filename": filename_a,
                "file_a_rows": "",
                "file_a_place_names": "",
                "file_b_filename": filename_b,
                "file_b_rows": "",
                "file_b_place_names": "",
                "side": side,
                "row_number": item["row_number"],
                "input_place_name": item["name"],
                "decision": item["decision"],
                "reason": item["reason"],
                "candidate_count": item["candidate_count"],
                "error": item["error"],
            }
            writer.writerow({
                key: _batch_safe_cell(value)
                for key, value in row.items()
            })

    csv_output = "\ufeff" + output.getvalue()
    headers = {
        "Content-Disposition": 'attachment; filename="woredalink_file_comparison.csv"',
        "X-WoredaLink-Shared-Entities": str(shared_count),
        "X-WoredaLink-Only-File-A": str(only_a_count),
        "X-WoredaLink-Only-File-B": str(only_b_count),
        "X-WoredaLink-Unresolved": str(unresolved_count),
        "X-WoredaLink-Invalid": str(invalid_count),
    }
    return StreamingResponse(
        iter([csv_output]),
        media_type="text/csv",
        headers=headers
    )


# Serve the WoredaLink HTML, CSS and JavaScript frontend
from pathlib import Path as _WoredaPath
from fastapi.staticfiles import StaticFiles as _WoredaStaticFiles

_WOREDALINK_WEB_DIR = (
    _WoredaPath(__file__).resolve().parent.parent
    / "frontend"
    / "web"
)

app.mount(
    "/",
    _WoredaStaticFiles(
        directory=str(_WOREDALINK_WEB_DIR),
        html=True
    ),
    name="woredalink_frontend"
)
