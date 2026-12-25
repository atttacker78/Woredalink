
import sqlite3
import json
import re
import unicodedata
from collections import defaultdict
from rapidfuzz import process, fuzz


def normalize_name(value):
    if value is None:
        return ""

    value = unicodedata.normalize("NFKC", str(value)).casefold()
    value = "".join(
        " " if unicodedata.category(c).startswith(("P", "Z")) else c
        for c in value
    )
    return re.sub(r"\s+", " ", value).strip()


def normalize_code(value):
    if value is None:
        return ""
    return re.sub(r"\s+", "", str(value).strip().upper())


def load_reference_index(conn):

    entities = conn.execute("""
        SELECT entity_id, admin_level, preferred_name
        FROM geographic_entities
        WHERE admin_level IN (1, 2, 3)
    """).fetchall()

    if not entities:
        raise RuntimeError("No OCHA reference entities found.")

    names = conn.execute("""
        SELECT entity_id, name
        FROM geographic_names
    """).fetchall()

    identifiers = conn.execute("""
        SELECT entity_id, admin_level, source_code
        FROM geographic_identifiers
    """).fetchall()

    relationships = conn.execute("""
        SELECT child_entity_id, parent_entity_id
        FROM administrative_relationships
    """).fetchall()

    entity_level = {}
    name_map = {1: defaultdict(set), 2: defaultdict(set), 3: defaultdict(set)}
    code_map = {1: defaultdict(set), 2: defaultdict(set), 3: defaultdict(set)}
    entity_parents = defaultdict(set)

    for entity_id, level, preferred_name in entities:
        entity_level[entity_id] = level
        name = normalize_name(preferred_name)
        if name:
            name_map[level][name].add(entity_id)

    for entity_id, name in names:
        level = entity_level.get(entity_id)
        name = normalize_name(name)
        if level in (1, 2, 3) and name:
            name_map[level][name].add(entity_id)

    for entity_id, level, code in identifiers:
        code = normalize_code(code)
        if level in (1, 2, 3) and code:
            code_map[level][code].add(entity_id)

    for child, parent in relationships:
        entity_parents[child].add(parent)

    # Precompute fuzzy-search choices only once.
    name_choices = {
        level: list(name_map[level].keys())
        for level in (1, 2, 3)
    }

    return entity_level, name_map, code_map, entity_parents, name_choices


def retrieve_candidates(mention, indexes):

    entity_level, name_map, code_map, entity_parents, name_choices = indexes

    level = mention["admin_level"]
    source_name = normalize_name(mention["normalized_name"])
    source_code = normalize_code(mention["normalized_code"])
    parent_name = normalize_name(mention["parent_name"])
    parent_code = normalize_code(mention["parent_code"])
    grandparent_name = normalize_name(mention["grandparent_name"])
    grandparent_code = normalize_code(mention["grandparent_code"])

    code_hits = (
        set(code_map[level].get(source_code, set()))
        if source_code else set()
    )

    name_hits = (
        set(name_map[level].get(source_name, set()))
        if source_name else set()
    )

    # Important optimization:
    # Do not run fuzzy search if exact evidence already retrieved candidates.
    fuzzy_scores = defaultdict(int)

    if not code_hits and not name_hits and len(source_name) >= 4:

        matches = process.extract(
            source_name,
            name_choices[level],
            scorer=fuzz.WRatio,
            limit=10,
            score_cutoff=70
        )

        for matched_name, score, _ in matches:
            for entity_id in name_map[level][matched_name]:
                fuzzy_scores[entity_id] = max(
                    fuzzy_scores[entity_id], score
                )

    parent_code_hits = (
        set(code_map[level - 1].get(parent_code, set()))
        if level > 1 and parent_code else set()
    )

    parent_name_hits = (
        set(name_map[level - 1].get(parent_name, set()))
        if level > 1 and parent_name else set()
    )

    grandparent_code_hits = (
        set(code_map[level - 2].get(grandparent_code, set()))
        if level > 2 and grandparent_code else set()
    )

    grandparent_name_hits = (
        set(name_map[level - 2].get(grandparent_name, set()))
        if level > 2 and grandparent_name else set()
    )

    possible_ids = code_hits | name_hits | set(fuzzy_scores.keys())
    results = []

    for entity_id in possible_ids:

        parents = entity_parents.get(entity_id, set())

        parent_code_match = bool(parents & parent_code_hits)
        parent_name_match = bool(parents & parent_name_hits)

        grandparents = set()
        for parent_id in parents:
            grandparents.update(entity_parents.get(parent_id, set()))

        grandparent_code_match = bool(
            grandparents & grandparent_code_hits
        )
        grandparent_name_match = bool(
            grandparents & grandparent_name_hits
        )

        code_exact = entity_id in code_hits
        name_exact = entity_id in name_hits
        similarity = fuzzy_scores.get(entity_id, 0)

        eligible = (
            code_exact
            or name_exact
            or similarity >= 80
            or (
                similarity >= 70
                and (
                    parent_code_match
                    or parent_name_match
                    or grandparent_code_match
                    or grandparent_name_match
                )
            )
        )

        if not eligible:
            continue

        methods = []
        if code_exact:
            methods.append("CODE_EXACT")
        if name_exact:
            methods.append("NAME_EXACT")
        if similarity:
            methods.append("FUZZY_NAME")

        retrieval_score = (
            0.50 * float(code_exact)
            + 0.25 * float(name_exact)
            + 0.15 * (similarity / 100)
            + 0.05 * float(parent_code_match)
            + 0.03 * float(parent_name_match)
            + 0.01 * float(grandparent_code_match)
            + 0.01 * float(grandparent_name_match)
        )

        features = {
            "admin_level": level,
            "source_name": mention["original_name"],
            "source_code": mention["original_code"],
            "name_exact": float(name_exact),
            "code_exact": float(code_exact),
            "name_similarity": similarity,
            "parent_code_match": parent_code_match,
            "parent_name_match": parent_name_match,
            "grandparent_code_match": grandparent_code_match,
            "grandparent_name_match": grandparent_name_match,
            "retrieval_score": round(retrieval_score, 4)
        }

        results.append({
            "entity_id": entity_id,
            "methods": "|".join(methods),
            "features": features,
            "score": retrieval_score
        })

    results.sort(key=lambda x: x["score"], reverse=True)

    exact_code_results = [
        x for x in results if "CODE_EXACT" in x["methods"]
    ]
    other_results = [
        x for x in results if "CODE_EXACT" not in x["methods"]
    ]

    return exact_code_results + other_results[:10]


def run_candidate_generation(db_path):

    conn = sqlite3.connect(str(db_path), timeout=60)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 60000")

    try:
        indexes = load_reference_index(conn)

        total_mentions = conn.execute("""
            SELECT COUNT(*)
            FROM geographic_mentions m
            JOIN source_records sr ON sr.record_id = m.record_id
            JOIN source_provenance sp
                ON sp.provenance_id = sr.provenance_id
            WHERE sp.source_name IN (
                'Ethiopia 3W',
                'Ethiopia Health Facilities'
            )
        """).fetchone()[0]

        # Index existing candidate pairs for safe restart.
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_match_candidates_record
            ON match_candidates(record_id, candidate_entity_id)
        """)

        existing_pairs = set(
            conn.execute("""
                SELECT record_id, candidate_entity_id
                FROM match_candidates
            """).fetchall()
        )

        print("Geographic mentions:", total_mentions)
        print("Existing candidate pairs:", len(existing_pairs))
        print("Starting optimized retrieval...")

        cursor = conn.execute("""
            SELECT
                m.mention_id,
                m.record_id,
                m.source_name,
                m.admin_level,
                m.original_name,
                m.normalized_name,
                m.original_code,
                m.normalized_code,
                p.normalized_name,
                p.normalized_code,
                gp.normalized_name,
                gp.normalized_code
            FROM geographic_mentions m
            JOIN source_records sr
                ON sr.record_id = m.record_id
            JOIN source_provenance sp
                ON sp.provenance_id = sr.provenance_id
            LEFT JOIN geographic_mentions p
                ON p.mention_id = m.parent_mention_id
            LEFT JOIN geographic_mentions gp
                ON gp.mention_id = p.parent_mention_id
            WHERE sp.source_name IN (
                'Ethiopia 3W',
                'Ethiopia Health Facilities'
            )
            ORDER BY m.mention_id
        """)

        cache = {}
        batch = []
        inserted = 0
        processed = 0
        mentions_with_candidates = set()

        insert_sql = """
            INSERT INTO match_candidates (
                record_id,
                candidate_entity_id,
                generation_method,
                feature_values_json,
                model_prediction,
                decision_status
            )
            VALUES (?, ?, ?, ?, NULL, 'needs_review')
        """

        for row in cursor:

            (
                mention_id, record_id, source_name, level,
                original_name, normalized_name,
                original_code, normalized_code,
                parent_name, parent_code,
                grandparent_name, grandparent_code
            ) = row

            mention = {
                "mention_id": mention_id,
                "record_id": record_id,
                "source_name": source_name,
                "admin_level": level,
                "original_name": original_name,
                "normalized_name": normalized_name,
                "original_code": original_code,
                "normalized_code": normalized_code,
                "parent_name": parent_name,
                "parent_code": parent_code,
                "grandparent_name": grandparent_name,
                "grandparent_code": grandparent_code
            }

            signature = (
                level, normalized_name, normalized_code,
                parent_name, parent_code,
                grandparent_name, grandparent_code
            )

            if signature not in cache:
                cache[signature] = retrieve_candidates(mention, indexes)

            candidates = cache[signature]

            if candidates:
                mentions_with_candidates.add(mention_id)

            for candidate in candidates:

                pair = (record_id, candidate["entity_id"])

                if pair in existing_pairs:
                    continue

                feature_data = dict(candidate["features"])
                feature_data["source_mention_id"] = mention_id
                feature_data["source_dataset"] = source_name

                batch.append((
                    record_id,
                    candidate["entity_id"],
                    candidate["methods"],
                    json.dumps(feature_data, ensure_ascii=False)
                ))

                # Prevent duplicates within this run too.
                existing_pairs.add(pair)

            processed += 1

            # Save in small batches so interrupted runs can resume.
            if len(batch) >= 3000:
                conn.executemany(insert_sql, batch)
                conn.commit()
                inserted += len(batch)
                batch.clear()

            if processed % 10000 == 0:
                print(
                    f"Processed {processed:,}/{total_mentions:,} "
                    f"mentions | New candidates saved: {inserted:,}"
                )

        if batch:
            conn.executemany(insert_sql, batch)
            conn.commit()
            inserted += len(batch)
            batch.clear()

        summary = conn.execute("""
            SELECT
                sp.source_name,
                e.admin_level,
                COUNT(*) AS candidate_count
            FROM match_candidates mc
            JOIN source_records sr
                ON sr.record_id = mc.record_id
            JOIN source_provenance sp
                ON sp.provenance_id = sr.provenance_id
            JOIN geographic_entities e
                ON e.entity_id = mc.candidate_entity_id
            WHERE sp.source_name IN (
                'Ethiopia 3W',
                'Ethiopia Health Facilities'
            )
            GROUP BY sp.source_name, e.admin_level
            ORDER BY sp.source_name, e.admin_level
        """).fetchall()

        return {
            "source_mentions": total_mentions,
            "processed_mentions": processed,
            "unique_signatures": len(cache),
            "mentions_with_candidates": len(mentions_with_candidates),
            "new_candidates": inserted,
            "total_candidate_pairs": len(existing_pairs),
            "summary": summary
        }

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()
