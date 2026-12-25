
import sqlite3
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data/reference/woredalink_stage2.db"
HDX = ROOT / "data/processed/hdx_populated_places_ocha_context.parquet"

from backend.matching.service import WoredaLinkResolver

resolver = WoredaLinkResolver(DB, HDX)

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
    persist: bool = True


@app.get("/health")
def health():
    try:
        with sqlite3.connect(DB) as conn:
            integrity = conn.execute(
                "PRAGMA integrity_check"
            ).fetchone()[0]

        return {
            "status": "ok" if integrity == "ok" else "warning",
            "database_integrity": integrity,
            "api_version": "0.1.0"
        }
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc))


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
        return resolver.resolve(
            data,
            persist=data["persist"]
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


# Serve the plain HTML/CSS/JavaScript frontend from the same FastAPI origin.
WEB_DIR = ROOT / "frontend" / "web"
app.mount("/web", StaticFiles(directory=WEB_DIR), name="web")


@app.get("/", include_in_schema=False)
def website():
    return FileResponse(WEB_DIR / "index.html")
