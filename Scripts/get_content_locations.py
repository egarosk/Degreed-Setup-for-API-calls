import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging

from tkinter import messagebox, simpledialog

from utils.api_request import api_request
from utils.bulk_get import (
    load_input,
    unique_ids,
    count_blank_ids,
    normalise_id,
    run_lookups,
    results_to_columns,
    save_output,
    show_completion_summary,
)
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.table_io import add_result_columns, clean_text, plan_result_column_names, renamed_columns
from utils.tool_setup import init_tool, start_token_manager, stop_scheduler

"""
Read-only utility that finds where each content item sits inside a
Pathway or Skill Plan.

Pathways:    GET /pathways/{id}     sections -> lessons -> resources (content-id)
Skill Plans: GET /skill-plans/{id}  sections -> resources (id)

The structures differ, so each type has its own index builder. Each parent
is fetched once, however many rows reference it.

All input rows and columns are kept. Location columns, "Location Count" and
"Lookup Status" are added. If content appears in several places, values are
joined with " | ".
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Get Content Locations"
MAX_WORKERS = 5
CONTENT_COLUMN = "content_id"
COUNT_COLUMN = "Location Count"
STATUS_COLUMN = "Lookup Status"
FAILURE_RESULT = {"ok": False}

# ----------------------------------------------------------------------
# Index builders: content_id -> list of locations
# ----------------------------------------------------------------------

def build_pathway_content_index(data):
    """Walk sections -> lessons -> resources, keyed by resource content-id."""
    index = {}
    attributes = (data or {}).get("attributes", {}) or {}

    for section in attributes.get("sections", []) or []:
        for lesson in section.get("lessons", []) or []:
            location = {
                "section_id": normalise_id(section.get("section-id")),
                "section_title": clean_text(section.get("title") or ""),
                "lesson_id": normalise_id(lesson.get("lesson-id")),
                "lesson_title": clean_text(lesson.get("title") or ""),
            }
            for resource in lesson.get("resources", []) or []:
                content_id = normalise_id(resource.get("content-id"))
                if content_id:
                    index.setdefault(content_id, []).append(dict(location))

    return index


def build_skill_plan_content_index(data):
    """Walk sections -> resources, keyed by resource id."""
    index = {}
    attributes = (data or {}).get("attributes", {}) or {}

    for section in attributes.get("sections", []) or []:
        for resource in section.get("resources", []) or []:
            content_id = normalise_id(resource.get("id"))
            if content_id:
                index.setdefault(content_id, []).append({
                    "section_id": normalise_id(section.get("section-id")),
                    "section_title": clean_text(section.get("title") or ""),
                    "section_resource_id": normalise_id(resource.get("section-resource-id")),
                })

    return index


CONTENT_TYPES = {
    "Pathway": {
        "id_column": "Pathway Id",
        "endpoint": "pathways",
        "location_columns": ["section_id", "section_title", "lesson_id", "lesson_title"],
        "index_builder": build_pathway_content_index,
    },
    "Skill Plan": {
        "id_column": "Skill Plan Id",
        "endpoint": "skill-plans",
        "location_columns": ["section_id", "section_title", "section_resource_id"],
        "index_builder": build_skill_plan_content_index,
    },
}


def choose_content_type(parent):
    """Ask whether the input contains Pathways or Skill Plans."""
    while True:
        choice = simpledialog.askstring(
            "Choose Content Type",
            "Enter the content type to process:\n\n1 = Pathway\n2 = Skill Plan",
            parent=parent,
        )
        if choice is None:
            return None
        choice = choice.strip().lower()
        if choice in {"1", "pathway", "pathways"}:
            return "Pathway"
        if choice in {"2", "skill plan", "skill plans", "skill-plan", "skill-plans"}:
            return "Skill Plan"
        messagebox.showerror("Invalid Choice", "Enter 1 for Pathway or 2 for Skill Plan.", parent=parent)


def build_location_columns(df, id_header, content_header, location_columns, parent_results):
    """
    Work out location results for every row, without changing the rows.

    Lookup Status per row:
        FOUND         content found in the parent
        NOT_FOUND     parent fetched, content not in it
        FETCH_FAILED  parent could not be fetched
        (blank)       parent ID or content_id is blank, so not looked up

    Returns:
        {column: [value per row]} ready for table_io.add_result_columns.
    """
    output_columns = [*location_columns, COUNT_COLUMN, STATUS_COLUMN]
    values = {column: [] for column in output_columns}

    for parent_value, content_value in zip(df[id_header], df[content_header]):
        row = {column: "" for column in output_columns}

        parent_id = normalise_id(parent_value)
        content_id = normalise_id(content_value)

        if parent_id and content_id:
            result = parent_results.get(parent_id, FAILURE_RESULT)
            if not result.get("ok"):
                row[STATUS_COLUMN] = "FETCH_FAILED"
            else:
                locations = result["index"].get(content_id, [])
                if locations:
                    for column in location_columns:
                        row[column] = " | ".join(str(loc.get(column, "")) for loc in locations)
                    row[COUNT_COLUMN] = len(locations)
                    row[STATUS_COLUMN] = "FOUND"
                else:
                    row[COUNT_COLUMN] = 0
                    row[STATUS_COLUMN] = "NOT_FOUND"

        for column in output_columns:
            values[column].append(row[column])

    return values


def main():
    root, environment, api_base = init_tool()
    if not environment:
        return

    content_type = choose_content_type(root)
    if not content_type:
        return
    config = CONTENT_TYPES[content_type]
    id_column = config["id_column"]
    location_columns = config["location_columns"]

    show_input_requirements(
        root,
        tool_name=TOOL_NAME,
        accepted_formats=(".xlsx", ".csv"),
        required_columns=(id_column, CONTENT_COLUMN),
        notes=(
            "Other columns are allowed and will be preserved.",
            "Duplicate rows are allowed and preserved.",
            f"Rows with a blank {id_column} or {CONTENT_COLUMN} are preserved but not looked up.",
            f"The selected environment must have API access to /{config['endpoint']}/{{id}}.",
            "If the file already has columns with the output names they are kept; "
            "the new ones get _1, _2, ... added.",
        ),
        output_changes=(
            "Adds " + ", ".join(location_columns) + f", {COUNT_COLUMN} and {STATUS_COLUMN}.",
            f"{STATUS_COLUMN} is FOUND, NOT_FOUND or FETCH_FAILED.",
            'Content found in several places has its values joined with " | ".',
        ),
    )

    base_path = get_onedrive_path()
    file_path, df, columns = load_input(root, base_path, (id_column, CONTENT_COLUMN),
                                        title=f"Select {content_type} content file")
    if df is None:
        return
    id_header = columns[id_column]
    content_header = columns[CONTENT_COLUMN]

    ids = unique_ids(df[id_header])
    if not ids:
        messagebox.showerror(
            "Nothing to Do",
            f"No valid IDs were found in '{id_header}'.\n\nNo rows have been changed.",
            parent=root,
        )
        return

    output_columns = [*location_columns, COUNT_COLUMN, STATUS_COLUMN]
    renamed = renamed_columns(plan_result_column_names(df.columns, output_columns))
    rename_note = ("\nAlready in your file (kept as-is):\n"
                   + "\n".join(f"- {note}" for note in renamed) + "\n") if renamed else ""

    if not messagebox.askyesno(
        "Confirm",
        f"Content type: {content_type}\n"
        f"Input rows: {len(df)}\n"
        f"Unique {content_type} IDs to fetch: {len(ids)}\n"
        f"Rows with blank {id_header} (kept): {count_blank_ids(df[id_header])}\n"
        f"{rename_note}\n"
        "Every original row and column will be kept. Continue?",
        parent=root,
    ):
        return

    scheduler, token_manager = start_token_manager(root, environment)
    if token_manager is None:
        return

    builder = config["index_builder"]

    def fetch_one(item_id):
        url = f"{api_base}/{config['endpoint']}/{item_id}"
        response = api_request(url=url, token_manager=token_manager, method="GET")
        status = response.get("Status")
        payload = response.get("Data")
        if status not in (200, 201) or not isinstance(payload, dict):
            logger.warning("Fetch failed for %s %s (HTTP %s)", content_type, item_id, status)
            return dict(FAILURE_RESULT)
        return {"ok": True, "index": builder(payload.get("data") or {})}

    try:
        results, failed_ids = run_lookups(
            root, ids, fetch_one,
            title=f"Get {content_type} Content Locations",
            failure_result=FAILURE_RESULT,
            max_workers=MAX_WORKERS,
        )
    finally:
        stop_scheduler(scheduler)
    if results is None:
        return

    new_columns = build_location_columns(df, id_header, content_header, location_columns, results)
    statuses = new_columns[STATUS_COLUMN]
    output, added = add_result_columns(df, new_columns)
    save_path, notes = save_output(root, output, file_path, base_path, suffix="with_locations",
                                   added_columns=added.values())
    if save_path:
        show_completion_summary(
            root,
            original_rows=len(df),
            output_rows=len(output),
            unique_total=len(ids),
            failed_total=len(failed_ids),
            save_path=save_path,
            extra_lines=(
                "",
                f"Rows FOUND: {statuses.count('FOUND')}",
                f"Rows NOT_FOUND: {statuses.count('NOT_FOUND')}",
                f"Rows FETCH_FAILED: {statuses.count('FETCH_FAILED')}",
            ),
            notes=(*renamed, *notes),
        )


if __name__ == "__main__":
    main()
