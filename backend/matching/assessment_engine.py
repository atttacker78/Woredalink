
import sqlite3
import json
from collections import defaultdict


SYSTEM = "woredalink_rules_v1"


def assess_candidates(db_path):

    conn = sqlite3.connect(str(db_path), timeout=60)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 60000")

    try:
        # Remove only previous decisions made by this rules version.
        # Human decisions and other reviewers are preserved.
        conn.execute(
            "DELETE FROM matching_decisions WHERE reviewer_type = ?",
            (SYSTEM,)
        )

        # Reset candidates without an existing human/other decision.
        conn.execute("""
            UPDATE match_candidates
            SET decision_status = 'needs_review'
            WHERE NOT EXISTS (
                SELECT 1
                FROM matching_decisions d
                WHERE d.record_id = match_candidates.record_id
                  AND d.candidate_entity_id =
                      match_candidates.candidate_entity_id
            )
        """)

        # Get source mention context, including its parent and grandparent.
        mentions = conn.execute("""
            SELECT
                m.mention_id,
                m.record_id,
                m.admin_level,
                pm.normalized_name,
                pm.normalized_code,
                gm.normalized_name,
                gm.normalized_code
            FROM geographic_mentions m
            JOIN source_records sr
                ON sr.record_id = m.record_id
            JOIN source_provenance sp
                ON sp.provenance_id = sr.provenance_id
            LEFT JOIN geographic_mentions pm
                ON pm.mention_id = m.parent_mention_id
            LEFT JOIN geographic_mentions gm
                ON gm.mention_id = pm.parent_mention_id
            WHERE sp.source_name IN (
                'Ethiopia 3W',
                'Ethiopia Health Facilities'
            )
        """).fetchall()

        context = {}

        for row in mentions:
            mention_id, record_id, level, pn, pc, gn, gc = row

            context[mention_id] = {
                "record_id": record_id,
                "level": level,
                "parent_available": bool(pn or pc),
                "grandparent_available": bool(gn or gc)
            }

        # Retrieve generated candidates and their evidence.
        candidates = conn.execute("""
            SELECT
                mc.candidate_id,
                mc.record_id,
                mc.candidate_entity_id,
                mc.feature_values_json,
                ge.admin_level
            FROM match_candidates mc
            JOIN source_records sr
                ON sr.record_id = mc.record_id
            JOIN source_provenance sp
                ON sp.provenance_id = sr.provenance_id
            JOIN geographic_entities ge
                ON ge.entity_id = mc.candidate_entity_id
            WHERE sp.source_name IN (
                'Ethiopia 3W',
                'Ethiopia Health Facilities'
            )
        """).fetchall()

        grouped = defaultdict(list)

        for candidate in candidates:
            candidate_id, record_id, entity_id, raw, candidate_level = candidate

            try:
                features = json.loads(raw) if raw else {}
                mention_id = int(features["source_mention_id"])
            except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                continue

            if mention_id not in context:
                continue

            grouped[mention_id].append({
                "candidate_id": candidate_id,
                "record_id": record_id,
                "entity_id": entity_id,
                "candidate_level": candidate_level,
                "features": features
            })

        # Preserve existing decisions from human reviewers or other systems.
        existing = set(
            conn.execute("""
                SELECT record_id, candidate_entity_id
                FROM matching_decisions
                WHERE candidate_entity_id IS NOT NULL
            """).fetchall()
        )

        decisions = []
        status_updates = []

        counts = defaultdict(int)

        for mention_id, info in context.items():

            group = grouped.get(mention_id, [])

            if not group:
                counts["mentions_without_candidates"] += 1

                notes = json.dumps({
                    "source_mention_id": mention_id,
                    "reason": "NO_CANDIDATE_RETRIEVED"
                })

                decisions.append((
                    info["record_id"],
                    None,
                    "UNRESOLVED",
                    SYSTEM,
                    notes
                ))
                continue

            counts["mentions_with_candidates"] += 1

            strong = []

            for item in group:

                f = item["features"]

                level_ok = item["candidate_level"] == info["level"]

                code_exact = bool(f.get("code_exact"))
                name_exact = bool(f.get("name_exact"))

                parent_ok = (
                    not info["parent_available"]
                    or bool(
                        f.get("parent_code_match")
                        or f.get("parent_name_match")
                    )
                )

                grandparent_ok = (
                    not info["grandparent_available"]
                    or bool(
                        f.get("grandparent_code_match")
                        or f.get("grandparent_name_match")
                    )
                )

                if (
                    level_ok
                    and code_exact
                    and name_exact
                    and parent_ok
                    and grandparent_ok
                ):
                    strong.append(item)

            # A unique strong candidate is required.
            selected_id = (
                strong[0]["entity_id"]
                if len(strong) == 1
                else None
            )

            if len(strong) == 1:
                counts["unique_strong_matches"] += 1
            elif len(strong) > 1:
                counts["ambiguous_strong_matches"] += 1

            for item in group:

                if selected_id is not None:
                    if item["entity_id"] == selected_id:
                        label = "SAME_ENTITY"
                        reason = "UNIQUE_STRONG_CODE_NAME_HIERARCHY_MATCH"
                    else:
                        label = "UNRESOLVED"
                        reason = "ALTERNATIVE_CANDIDATE_NOT_INDEPENDENTLY_PROVEN_DIFFERENT"
                else:
                    label = "UNRESOLVED"
                    reason = (
                        "MULTIPLE_STRONG_CANDIDATES"
                        if len(strong) > 1
                        else "INSUFFICIENT_MATCHING_EVIDENCE"
                    )

                key = (item["record_id"], item["entity_id"])

                if key in existing:
                    counts["existing_decisions_preserved"] += 1
                    continue

                notes = json.dumps({
                    "source_mention_id": mention_id,
                    "reason": reason,
                    "features": item["features"]
                }, ensure_ascii=False)

                decisions.append((
                    item["record_id"],
                    item["entity_id"],
                    label,
                    SYSTEM,
                    notes
                ))

                status_updates.append((
                    label,
                    item["candidate_id"]
                ))

                counts[label] += 1

        # Save all automated assessment decisions.
        conn.executemany("""
            INSERT INTO matching_decisions (
                record_id,
                candidate_entity_id,
                decision_label,
                reviewer_type,
                evidence_notes
            )
            VALUES (?, ?, ?, ?, ?)
        """, decisions)

        # Keep candidate statuses consistent with the assessment.
        conn.executemany("""
            UPDATE match_candidates
            SET decision_status = ?
            WHERE candidate_id = ?
        """, status_updates)

        conn.commit()

        total = conn.execute("""
            SELECT COUNT(*)
            FROM matching_decisions
            WHERE reviewer_type = ?
        """, (SYSTEM,)).fetchone()[0]

        distribution = conn.execute("""
            SELECT decision_label, COUNT(*)
            FROM matching_decisions
            WHERE reviewer_type = ?
            GROUP BY decision_label
            ORDER BY decision_label
        """, (SYSTEM,)).fetchall()

        return {
            "candidate_pairs": len(candidates),
            "source_mentions": len(context),
            "decisions_written": len(decisions),
            "total_system_decisions": total,
            "counts": dict(counts),
            "distribution": distribution
        }

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()
