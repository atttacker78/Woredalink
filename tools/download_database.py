import os
import sqlite3
import urllib.request
import shutil

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DB_PATH = ROOT / "data/reference/woredalink_stage2.db"
TEMP_PATH = DB_PATH.with_suffix(".download")

REQUIRED_TABLES = {
    "geographic_entities",
    "geographic_names",
    "geographic_identifiers",
    "administrative_relationships",
    "historical_relationships"
}

def valid_database(path):
    if not path.exists() or path.stat().st_size == 0:
        return False

    try:
        conn = sqlite3.connect(
            f"file:{path}?mode=ro",
            uri=True
        )

        integrity = conn.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0]

        tables = {
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }

        count = conn.execute(
            "SELECT COUNT(*) FROM geographic_entities"
        ).fetchone()[0]

        conn.close()

        return (
            integrity == "ok"
            and REQUIRED_TABLES.issubset(tables)
            and count > 0
        )

    except Exception:
        return False


DB_PATH.parent.mkdir(parents=True, exist_ok=True)

if valid_database(DB_PATH):
    print("Existing WoredaLink database is valid.")

else:
    url = os.environ.get("WOREDALINK_DB_URL")

    if not url:
        raise RuntimeError(
            "Set WOREDALINK_DB_URL in the hosting environment."
        )

    print("Downloading WoredaLink database...")

    request = urllib.request.Request(
        url,
        headers={"User-Agent": "WoredaLink"}
    )

    try:
        with urllib.request.urlopen(
            request, timeout=300
        ) as response, open(TEMP_PATH, "wb") as target:
            shutil.copyfileobj(response, target)

        if not valid_database(TEMP_PATH):
            raise RuntimeError(
                "Downloaded file is not a valid WoredaLink database."
            )

        TEMP_PATH.replace(DB_PATH)

        print("Database downloaded and verified.")

    finally:
        if TEMP_PATH.exists():
            TEMP_PATH.unlink()
