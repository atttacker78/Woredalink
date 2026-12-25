
import sqlite3
import json
import uuid
from pathlib import Path
from collections import defaultdict

import pandas as pd
import numpy as np
from sklearn.neighbors import BallTree

from backend.matching.candidate_generator import (
    load_reference_index,
    retrieve_candidates,
    normalize_name,
    normalize_code
)


class WoredaLinkResolver:

    def __init__(self, db_path, hdx_path=None):
        self.db_path = Path(db_path)
        self.hdx_path = Path(hdx_path) if hdx_path else None

        with sqlite3.connect(self.db_path) as conn:
            self.indexes = load_reference_index(conn)

            rows = conn.execute("""
                SELECT entity_id, entity_type, admin_level,
                       preferred_name, lifecycle_status
                FROM geographic_entities
            """).fetchall()

            self.entities = {
                row[0]: {
                    "entity_id": row[0],
                    "entity_type": row[1],
                    "admin_level": row[2],
                    "name": row[3],
                    "lifecycle_status": row[4]
                }
                for row in rows
            }

            ids = conn.execute("""
                SELECT entity_id, source_name, source_code,
                       admin_level, verification_status
                FROM geographic_identifiers
            """).fetchall()

            self.identifiers = defaultdict(list)
            for entity_id, source, code, level, status in ids:
                self.identifiers[entity_id].append({
                    "source": source,
                    "code": code,
                    "admin_level": level,
                    "verification_status": status
                })

            parents = conn.execute("""
                SELECT r.child_entity_id, r.parent_entity_id,
                       r.relationship_type, r.source_name,
                       e.preferred_name, e.admin_level
                FROM administrative_relationships r
                JOIN geographic_entities e
                    ON e.entity_id = r.parent_entity_id
            """).fetchall()

            self.parents = defaultdict(list)
            for row in parents:
                self.parents[row[0]].append({
                    "entity_id": row[1],
                    "name": row[4],
                    "admin_level": row[5],
                    "relationship_type": row[2],
                    "source": row[3]
                })

            history_rows = conn.execute("""
                SELECT from_entity_id, to_entity_id,
                       relationship_type, effective_date,
                       source_name, verification_status
                FROM historical_relationships
            """).fetchall()

            self.history = defaultdict(list)

            for row in history_rows:
                self.history[row[0]].append(row)
                if row[1] != row[0]:
                    self.history[row[1]].append(row)

        self.spatial_tree = None
        self.spatial_points = None
        self.earth_radius_km = 6371.0088

        self._load_spatial_context()

    def _load_spatial_context(self):
        if not self.hdx_path or not self.hdx_path.exists():
            return

        df = pd.read_parquet(self.hdx_path)

        required = {
            "latitude", "longitude",
            "full_name", "ocha_name", "ocha_entity_id"
        }

        if not required.issubset(df.columns):
            return

        df["latitude"] = pd.to_numeric(df["latitude"], errors="coerce")
        df["longitude"] = pd.to_numeric(df["longitude"], errors="coerce")

        df = df[
            df["ocha_entity_id"].notna()
            & df["latitude"].between(-90, 90)
            & df["longitude"].between(-180, 180)
        ].reset_index(drop=True)

        if df.empty:
            return

        coordinates = np.radians(
            df[["latitude", "longitude"]].to_numpy()
        )

        self.spatial_tree = BallTree(
            coordinates, metric="haversine"
        )
        self.spatial_points = df

    def _spatial_evidence(self, latitude, longitude):
        if self.spatial_tree is None:
            return []

        coordinates = np.radians(
            np.array([[latitude, longitude]], dtype=float)
        )

        k = min(5, len(self.spatial_points))
        distances, indices = self.spatial_tree.query(
            coordinates, k=k
        )

        results = []

        for distance, index in zip(distances[0], indices[0]):
            point = self.spatial_points.iloc[int(index)]

            results.append({
                "place_name": str(point["full_name"]),
                "ocha_admin3_name": str(point["ocha_name"]),
                "ocha_entity_id": str(point["ocha_entity_id"]),
                "distance_km": round(
                    float(distance) * self.earth_radius_km, 3
                )
            })

        return results

    def _candidate_details(self, candidate, decision):
        entity_id = candidate["entity_id"]
        entity = self.entities.get(entity_id, {})

        history = self.history.get(entity_id, [])

        return {
            "entity_id": entity_id,
            "name": entity.get("name"),
            "entity_type": entity.get("entity_type"),
            "admin_level": entity.get("admin_level"),
            "lifecycle_status": entity.get("lifecycle_status"),
            "identifiers": self.identifiers.get(entity_id, []),
            "administrative_parents": self.parents.get(entity_id, []),
            "generation_method": candidate["methods"],
            "retrieval_score": round(
                float(candidate["score"]), 4
            ),
            "retrieval_score_is_probability": False,
            "decision": decision,
            "evidence": candidate["features"],
            "known_historical_relationships": [
                {
                    "from_entity_id": row[0],
                    "to_entity_id": row[1],
                    "relationship_type": row[2],
                    "effective_date": row[3],
                    "source": row[4],
                    "verification_status": row[5]
                }
                for row in history
            ]
        }

    def resolve(self, data, persist=True):

        level = int(data["admin_level"])

        mention = {
            "admin_level": level,
            "original_name": data["name"],
            "normalized_name": data["name"],
            "original_code": data.get("code"),
            "normalized_code": data.get("code"),
            "parent_name": data.get("parent_name"),
            "parent_code": data.get("parent_code"),
            "grandparent_name": data.get("grandparent_name"),
            "grandparent_code": data.get("grandparent_code")
        }

        raw_candidates = retrieve_candidates(
            mention, self.indexes
        )

        strong = []

        for candidate in raw_candidates:
            features = candidate["features"]

            if not (
                features.get("code_exact")
                and features.get("name_exact")
            ):
                continue

            parent_ok = True
            grandparent_ok = True

            # When both parent code and name are supplied,
            # require both to agree.
            if data.get("parent_code"):
                parent_ok = bool(
                    features.get("parent_code_match")
                )

            if data.get("parent_name"):
                parent_ok = (
                    parent_ok
                    and bool(features.get("parent_name_match"))
                )

            if data.get("grandparent_code"):
                grandparent_ok = bool(
                    features.get("grandparent_code_match")
                )

            if data.get("grandparent_name"):
                grandparent_ok = (
                    grandparent_ok
                    and bool(features.get("grandparent_name_match"))
                )

            if parent_ok and grandparent_ok:
                strong.append(candidate)

        selected_id = (
            strong[0]["entity_id"]
            if len(strong) == 1 else None
        )

        candidate_results = []

        for candidate in raw_candidates:
            candidate_decision = (
                "SAME_ENTITY"
                if selected_id == candidate["entity_id"]
                else "UNRESOLVED"
            )

            candidate_results.append(
                self._candidate_details(
                    candidate, candidate_decision
                )
            )

        overall_decision = (
            "SAME_ENTITY"
            if selected_id else "UNRESOLVED"
        )

        if not raw_candidates:
            reason = "NO_CANDIDATES_FOUND"
        elif len(strong) > 1:
            reason = "MULTIPLE_STRONG_CANDIDATES"
        elif len(strong) == 1:
            reason = "UNIQUE_EXACT_CODE_NAME_AND_CONTEXT_MATCH"
        else:
            reason = "INSUFFICIENT_INDEPENDENT_EVIDENCE"

        spatial = []
        if data.get("latitude") is not None:
            spatial = self._spatial_evidence(
                data["latitude"], data["longitude"]
            )

        result = {
            "decision": overall_decision,
            "reason": reason,
            "source": {
                "source_name": data["source_name"],
                "admin_level": level,
                "name": data["name"],
                "code": data.get("code")
            },
            "strong_candidate_count": len(strong),
            "candidates": candidate_results,
            "spatial_context": spatial,
            "spatial_context_used_as_identity_proof": False,
            "historical_relationships_require_review": True,
            "persisted": False
        }

        if persist:
            record_id, mention_id = self._persist(
                data, result
            )
            result["record_id"] = record_id
            result["mention_id"] = mention_id
            result["persisted"] = True

        return result

    def _persist(self, data, result):

        level = int(data["admin_level"])

        if level == 1:
            hierarchy = [
                (1, data["name"], data.get("code"))
            ]
        elif level == 2:
            hierarchy = [
                (1, data.get("parent_name"), data.get("parent_code")),
                (2, data["name"], data.get("code"))
            ]
        else:
            hierarchy = [
                (1, data.get("grandparent_name"), data.get("grandparent_code")),
                (2, data.get("parent_name"), data.get("parent_code")),
                (3, data["name"], data.get("code"))
            ]

        admin_values = {
            1: hierarchy[0] if len(hierarchy) > 0 else (1, None, None),
            2: next((x for x in hierarchy if x[0] == 2), (2, None, None)),
            3: next((x for x in hierarchy if x[0] == 3), (3, None, None))
        }

        def safe(value):
            return str(value).strip() if value is not None else None

        admin_values = {
            key: (key, safe(name), safe(code))
            for key, (_, name, code) in admin_values.items()
        }

        raw_json = json.dumps(data, ensure_ascii=False)

        conn = sqlite3.connect(self.db_path, timeout=60)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 60000")

        try:
            conn.execute("BEGIN IMMEDIATE")

            source_name = data["source_name"]
            source_version = "API submission v1"

            provenance = conn.execute("""
                SELECT provenance_id
                FROM source_provenance
                WHERE source_name = ? AND source_version = ?
            """, (source_name, source_version)).fetchone()

            if provenance:
                provenance_id = provenance[0]
            else:
                cur = conn.execute("""
                    INSERT INTO source_provenance (
                        source_name, source_version,
                        source_url, notes
                    )
                    VALUES (?, ?, ?, ?)
                """, (
                    source_name, source_version,
                    "WoredaLink API",
                    "Record submitted through the WoredaLink resolution API."
                ))
                provenance_id = cur.lastrowid

            record_key = "api:" + str(uuid.uuid4())

            cur = conn.execute("""
                INSERT INTO source_records (
                    provenance_id, source_record_key,
                    original_admin1_name, original_admin1_code,
                    original_admin2_name, original_admin2_code,
                    original_admin3_name, original_admin3_code,
                    original_record_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                provenance_id, record_key,
                admin_values[1][1], admin_values[1][2],
                admin_values[2][1], admin_values[2][2],
                admin_values[3][1], admin_values[3][2],
                raw_json
            ))

            record_id = cur.lastrowid
            parent_ids = {}
            mention_id = None

            for mention_level, name, code in hierarchy:
                if not name and not code:
                    continue

                parent_id = parent_ids.get(mention_level - 1)

                cur = conn.execute("""
                    INSERT INTO geographic_mentions (
                        record_id, source_name, admin_level,
                        original_name, normalized_name,
                        original_code, normalized_code,
                        parent_mention_id
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    record_id,
                    source_name,
                    mention_level,
                    safe(name),
                    normalize_name(name) or None,
                    safe(code),
                    normalize_code(code) or None,
                    parent_id
                ))

                current_mention_id = cur.lastrowid
                parent_ids[mention_level] = current_mention_id

                if mention_level == level:
                    mention_id = current_mention_id

            if mention_id is None:
                raise ValueError("Could not create target geographic mention.")

            for candidate in result["candidates"]:
                candidate_id = candidate["entity_id"]
                decision = candidate["decision"]

                features = dict(candidate["evidence"])
                features["source_mention_id"] = mention_id
                features["source_dataset"] = source_name

                cur = conn.execute("""
                    INSERT INTO match_candidates (
                        record_id, candidate_entity_id,
                        generation_method, feature_values_json,
                        model_prediction, decision_status
                    )
                    VALUES (?, ?, ?, ?, NULL, ?)
                """, (
                    record_id,
                    candidate_id,
                    candidate["generation_method"],
                    json.dumps(features, ensure_ascii=False),
                    decision
                ))

                notes = {
                    "source_mention_id": mention_id,
                    "reason": result["reason"],
                    "candidate_evidence": features,
                    "spatial_context": result["spatial_context"]
                }

                conn.execute("""
                    INSERT INTO matching_decisions (
                        record_id, candidate_entity_id,
                        decision_label, reviewer_type,
                        evidence_notes
                    )
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    record_id,
                    candidate_id,
                    decision,
                    "woredalink_api_v1",
                    json.dumps(notes, ensure_ascii=False)
                ))

            if not result["candidates"]:
                conn.execute("""
                    INSERT INTO matching_decisions (
                        record_id, candidate_entity_id,
                        decision_label, reviewer_type,
                        evidence_notes
                    )
                    VALUES (?, NULL, 'UNRESOLVED', ?, ?)
                """, (
                    record_id,
                    "woredalink_api_v1",
                    json.dumps({
                        "source_mention_id": mention_id,
                        "reason": result["reason"]
                    })
                ))

            conn.commit()
            return record_id, mention_id

        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
