
import json
import uuid
import re
from pathlib import Path

import pandas as pd
import gradio as gr

ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ROOT / "frontend" / "outputs"
OUTPUTS.mkdir(parents=True, exist_ok=True)

from api.main import resolver


LEVELS = [
    ("Region", 1),
    ("Zone", 2),
    ("Woreda, town or sub-city", 3)
]

NONE = "— Leave blank —"


def clean(value):
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    value = str(value).strip()
    return value if value else None


def number(value):
    value = clean(value)
    if value is None:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def simple_lookup(
    name, level, code,
    larger_area, larger_code,
    region, region_code,
    latitude, longitude
):
    if not clean(name):
        raise gr.Error("Please enter the name of the place.")

    if (latitude is None) != (longitude is None):
        raise gr.Error(
            "Enter both coordinates or leave both blank."
        )

    level = int(level)

    # Convert the user-friendly fields into matching context.
    if level == 1:
        parent_name = parent_code = None
        grandparent_name = grandparent_code = None
    elif level == 2:
        parent_name, parent_code = clean(region), clean(region_code)
        grandparent_name = grandparent_code = None
    else:
        parent_name, parent_code = clean(larger_area), clean(larger_code)
        grandparent_name = clean(region)
        grandparent_code = clean(region_code)

    data = {
        "source_name": "Manual lookup",
        "admin_level": level,
        "name": clean(name),
        "code": clean(code),
        "parent_name": parent_name,
        "parent_code": parent_code,
        "grandparent_name": grandparent_name,
        "grandparent_code": grandparent_code,
        "latitude": latitude,
        "longitude": longitude
    }

    result = resolver.resolve(data, persist=False)

    summary = (
        f'## Result: {result["decision"]}\n\n'
        f'**Why:** {result["reason"]}\n\n'
        f'**Possible matches found:** {len(result["candidates"])}\n\n'
        f'**Note:** A possible match is not automatically a verified match.'
    )

    table = pd.DataFrame([
        {
            "Possible OCHA match": c["name"],
            "Administrative level": c["admin_level"],
            "Matching evidence": c["generation_method"],
            "Decision": c["decision"],
            "Entity ID": c["entity_id"]
        }
        for c in result["candidates"]
    ])

    return summary, table, result


def read_upload(file_path, preview=False):
    if not file_path:
        raise ValueError("Please upload a file first.")

    path = Path(file_path)

    if path.suffix.lower() == ".csv":
        return pd.read_csv(path, dtype=str, nrows=8 if preview else None)

    if path.suffix.lower() == ".xlsx":
        return pd.read_excel(path, dtype=str, nrows=8 if preview else None)

    raise ValueError("Please upload a CSV or XLSX file.")


def guess_column(columns, aliases):
    normalized = {
        re.sub(r"[^a-z0-9]", "", str(c).lower()): c
        for c in columns
    }

    for alias in aliases:
        key = re.sub(r"[^a-z0-9]", "", alias.lower())
        if key in normalized:
            return normalized[key]

    return NONE


def dropdown_update(columns, aliases):
    choices = [NONE] + list(columns)
    guessed = guess_column(columns, aliases)
    value = guessed if guessed in choices else NONE
    return gr.update(choices=choices, value=value)


def show_file(file_path):

    if not file_path:
        empty = gr.update(choices=[NONE], value=NONE)
        return (
            pd.DataFrame(),
            "Upload a CSV or Excel file to begin.",
            *[empty for _ in range(8)]
        )

    try:
        df = read_upload(file_path, preview=True)
        columns = list(df.columns)

        updates = [
            dropdown_update(columns, ["woreda", "admin3name", "admin3_name",
                                      "place_name", "full_name", "name",
                                      "geo_value_reported"]),
            dropdown_update(columns, ["woreda_pcode", "admin3pcod",
                                      "admin3_pcode", "pcode", "code"]),
            dropdown_update(columns, ["zone", "admin2name", "admin2_name"]),
            dropdown_update(columns, ["zone_pcode", "admin2pcod",
                                      "admin2_pcode"]),
            dropdown_update(columns, ["region", "admin1name", "admin1_name"]),
            dropdown_update(columns, ["region_pcode", "admin1pcod",
                                      "admin1_pcode"]),
            dropdown_update(columns, ["latitude", "lat", "lat_dd"]),
            dropdown_update(columns, ["longitude", "long", "lon",
                                      "long_dd"])
        ]

        info = (
            f"File loaded. Found {len(columns)} columns. "
            "Check the suggested column selections below."
        )

        return df, info, *updates

    except Exception as exc:
        raise gr.Error(f"Could not read this file: {exc}")


def match_uploaded_file(
    file_path, source_name, level,
    name_col, code_col,
    larger_col, larger_code_col,
    region_col, region_code_col,
    lat_col, lon_col,
    progress=gr.Progress()
):
    if not file_path:
        raise gr.Error("Please upload a CSV or Excel file.")

    if name_col == NONE:
        raise gr.Error("Select the column containing place names.")

    if (lat_col == NONE) != (lon_col == NONE):
        raise gr.Error(
            "Select both latitude and longitude columns, or leave both blank."
        )

    try:
        df = read_upload(file_path)
    except Exception as exc:
        raise gr.Error(str(exc))

    if name_col not in df.columns:
        raise gr.Error("The selected place-name column was not found.")

    if len(df) == 0:
        raise gr.Error("The uploaded file has no data rows.")

    level = int(level)
    source_name = clean(source_name) or "Uploaded dataset"

    cache = {}
    results = []
    total = len(df)

    for i, (_, row) in enumerate(df.iterrows(), start=1):

        place_name = clean(row.get(name_col))

        if not place_name:
            results.append({
                "Input row": i + 1,
                "Place name": "",
                "Decision": "UNRESOLVED",
                "Reason": "EMPTY_PLACE_NAME",
                "Number of candidates": 0
            })
            continue

        # Only pass the appropriate administrative context.
        if level == 1:
            parent_name = parent_code = None
            grandparent_name = grandparent_code = None
        elif level == 2:
            parent_name = clean(row.get(region_col)) if region_col != NONE else None
            parent_code = clean(row.get(region_code_col)) if region_code_col != NONE else None
            grandparent_name = grandparent_code = None
        else:
            parent_name = clean(row.get(larger_col)) if larger_col != NONE else None
            parent_code = clean(row.get(larger_code_col)) if larger_code_col != NONE else None
            grandparent_name = clean(row.get(region_col)) if region_col != NONE else None
            grandparent_code = clean(row.get(region_code_col)) if region_code_col != NONE else None

        place_code = clean(row.get(code_col)) if code_col != NONE else None

        # Cache identical geographic references, so repeated rows
        # do not repeat the same name/code matching work.
        key = (
            level, place_name, place_code,
            parent_name, parent_code,
            grandparent_name, grandparent_code
        )

        if key not in cache:
            base_data = {
                "source_name": source_name,
                "admin_level": level,
                "name": place_name,
                "code": place_code,
                "parent_name": parent_name,
                "parent_code": parent_code,
                "grandparent_name": grandparent_name,
                "grandparent_code": grandparent_code
            }

            cache[key] = resolver.resolve(
                base_data, persist=False
            )

        result = dict(cache[key])

        latitude = number(row.get(lat_col)) if lat_col != NONE else None
        longitude = number(row.get(lon_col)) if lon_col != NONE else None

        # Geographic proximity is supporting context only.
        if latitude is not None and longitude is not None:
            result["spatial_context"] = resolver._spatial_evidence(
                latitude, longitude
            )
        else:
            result["spatial_context"] = []

        candidates = result["candidates"]
        best = candidates[0] if candidates else {}

        results.append({
            "Input row": i + 1,
            "Place name": place_name,
            "Input code": place_code or "",
            "Decision": result["decision"],
            "Reason": result["reason"],
            "Number of candidates": len(candidates),
            "Best candidate": best.get("name", ""),
            "Best candidate entity ID": best.get("entity_id", ""),
            "Retrieval score (not probability)": best.get("retrieval_score", ""),
            "All candidates (JSON)": json.dumps(
                candidates, ensure_ascii=False
            ),
            "Nearby geographic context (JSON)": json.dumps(
                result["spatial_context"], ensure_ascii=False
            )
        })

        if i % 10 == 0 or i == total:
            progress(
                i / total,
                desc=f"Matching row {i:,} of {total:,}"
            )

    output_df = pd.DataFrame(results)

    output_path = OUTPUTS / (
        f"woredalink_results_{uuid.uuid4().hex[:8]}.xlsx"
    )

    output_df.to_excel(output_path, index=False)

    counts = output_df["Decision"].value_counts().to_dict()

    summary = (
        f"## File matching complete\n\n"
        f"**Rows processed:** {total:,}\n\n"
        f"**Unique geographic references matched:** {len(cache):,}\n\n"
        + "\n".join(
            f"- **{label}:** {count:,}"
            for label, count in counts.items()
        )
        + "\n\nYour original file was not changed. "
          "Uploaded rows were not added to the main database."
    )

    return summary, output_df.head(20), str(output_path)


with gr.Blocks(
    title="WoredaLink",
    theme=gr.themes.Soft()
) as demo:

    gr.Markdown("""
    # WoredaLink
    ### Find and match Ethiopian place names

    WoredaLink helps you compare geographic names in your data
    with Ethiopia's OCHA administrative reference.

    **You do not need to understand technical matching terms to use it.**
    """)

    with gr.Tabs():

        # ==========================================
        # TAB 1: One place
        # ==========================================

        with gr.Tab("Find one place"):

            gr.Markdown(
                "Enter the place you want to identify. "
                "You can leave anything marked optional blank."
            )

            name = gr.Textbox(
                label="What is the place called?",
                placeholder="Example: Sululta"
            )

            level = gr.Dropdown(
                choices=LEVELS,
                value=3,
                label="What kind of place is it?"
            )

            code = gr.Textbox(
                label="Does your data have a code for this place? (Optional)",
                placeholder="Leave blank if you do not know"
            )

            with gr.Accordion(
                "Add more location details (optional)",
                open=False
            ):
                gr.Markdown(
                    "These details can help distinguish places with similar names. "
                    "You can skip this section."
                )

                larger_area = gr.Textbox(
                    label="Which zone or larger area is it in?",
                    placeholder="Example: North Shewa"
                )

                larger_code = gr.Textbox(
                    label="Code for that zone (optional)"
                )

                region = gr.Textbox(
                    label="Which region is it in?",
                    placeholder="Example: Oromia"
                )

                region_code = gr.Textbox(
                    label="Code for that region (optional)"
                )

                with gr.Row():
                    latitude = gr.Number(
                        label="Latitude (optional)"
                    )
                    longitude = gr.Number(
                        label="Longitude (optional)"
                    )

            lookup_button = gr.Button(
                "Find matching places",
                variant="primary"
            )

            single_summary = gr.Markdown()
            single_table = gr.Dataframe(
                label="Possible matches",
                interactive=False
            )
            single_evidence = gr.JSON(
                label="Evidence details"
            )

            lookup_button.click(
                fn=simple_lookup,
                inputs=[
                    name, level, code,
                    larger_area, larger_code,
                    region, region_code,
                    latitude, longitude
                ],
                outputs=[
                    single_summary,
                    single_table,
                    single_evidence
                ]
            )

        # ==========================================
        # TAB 2: Upload a file
        # ==========================================

        with gr.Tab("Match a file"):

            gr.Markdown("""
            Upload a CSV or Excel file with one place per row.

            **Example:** Your file might have columns named `woreda`,
            `woreda_pcode`, `zone` and `region`.

            WoredaLink will suggest which columns to use. You can change
            those suggestions before matching.
            """)

            upload = gr.File(
                label="Choose your CSV or Excel file",
                file_types=[".csv", ".xlsx"],
                type="filepath"
            )

            file_info = gr.Markdown(
                "No file uploaded yet."
            )

            preview = gr.Dataframe(
                label="Preview of your file",
                interactive=False
            )

            name_col = gr.Dropdown(
                choices=[NONE],
                value=NONE,
                label="Which column contains the place name?"
            )

            level_bulk = gr.Dropdown(
                choices=LEVELS,
                value=3,
                label="What kind of places are in this file?"
            )

            code_col = gr.Dropdown(
                choices=[NONE],
                value=NONE,
                label="Which column contains the place code? (Optional)"
            )

            with gr.Accordion(
                "More columns (optional)",
                open=False
            ):
                larger_col = gr.Dropdown(
                    choices=[NONE],
                    value=NONE,
                    label="Column with its zone or larger area"
                )

                larger_code_col = gr.Dropdown(
                    choices=[NONE],
                    value=NONE,
                    label="Column with that zone's code"
                )

                region_col = gr.Dropdown(
                    choices=[NONE],
                    value=NONE,
                    label="Column with its region"
                )

                region_code_col = gr.Dropdown(
                    choices=[NONE],
                    value=NONE,
                    label="Column with that region's code"
                )

                with gr.Row():
                    lat_col = gr.Dropdown(
                        choices=[NONE],
                        value=NONE,
                        label="Latitude column"
                    )
                    lon_col = gr.Dropdown(
                        choices=[NONE],
                        value=NONE,
                        label="Longitude column"
                    )

            match_button = gr.Button(
                "Match my file",
                variant="primary"
            )

            bulk_summary = gr.Markdown()
            bulk_preview = gr.Dataframe(
                label="Matching results (first 20 rows)",
                interactive=False
            )

            download = gr.File(
                label="Download your completed results"
            )

            upload.change(
                fn=show_file,
                inputs=[upload],
                outputs=[
                    preview, file_info,
                    name_col, code_col,
                    larger_col, larger_code_col,
                    region_col, region_code_col,
                    lat_col, lon_col
                ]
            )

            match_button.click(
                fn=match_uploaded_file,
                inputs=[
                    upload, gr.Textbox(value="Uploaded file", visible=False),
                    level_bulk, name_col, code_col,
                    larger_col, larger_code_col,
                    region_col, region_code_col,
                    lat_col, lon_col
                ],
                outputs=[
                    bulk_summary, bulk_preview, download
                ]
            )

    gr.Markdown("""
    ---
    **A note about results:** A possible match is not always a confirmed match.
    Some records will remain unresolved when the available evidence is insufficient.
    """)


demo.queue()
