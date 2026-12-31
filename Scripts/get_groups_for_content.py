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
    run_lookups,
    results_to_columns,
    save_output,
    show_completion_summary,
)
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.table_io import add_result_columns, plan_result_column_names, renamed_columns
from utils.tool_setup import init_tool, start_token_manager, stop_scheduler

"""
Read-only utility that adds the group IDs assigned to each Pathway or
Skill Plan.

Pathways:    GET /pathways/{id}/groups?limit=1000
Skill Plans: GET /skill-plans/{id}

The two endpoints return different structures, so each has its own parser.
Group collections are assumed to contain fewer than 1,000 groups.

All input rows and columns are kept. "Group Ids" and "Lookup Status" are added.
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Get Groups for Content"
MAX_WORKERS = 5
GROUPS_COLUMN = "Group Ids"
STATUS_COLUMN = "Lookup Status"
OUTPUT_COLUMNS = (GROUPS_COLUMN, STATUS_COLUMN)
FAILURE_RESULT = {GROUPS_COLUMN: "", STATUS_COLUMN: "FETCH_FAILED"}


# ----------------------------------------------------------------------
# Parsers
# ----------------------------------------------------------------------

def parse_pathway_groups(payload):
    """Parse GET /pathways/{id}/groups: data[] -> relationships[] -> group.data.id"""
    data = payload.get("data", []) if isinstance(payload, dict) else []
    if isinstance(data, dict):
        data = [data]

    group_ids = []
    for item in data or []:
        if not isinstance(item, dict):
            continue
        for relationship in item.get("relationships", []) or []:
            if not isinstance(relationship, dict):
                continue
            group_id = ((relationship.get("group") or {}).get("data") or {}).get("id")
            if group_id:
                group_ids.append(str(group_id))

    return list(dict.fromkeys(group_ids))


def parse_skill_plan_groups(payload):
    """Parse GET /skill-plans/{id}: data -> relationships[] -> groups.data[] -> id"""
    data = payload.get("data", {}) if isinstance(payload, dict) else {}
    relationships = data.get("relationships", []) if isinstance(data, dict) else []

    group_ids = []
    for relationship in relationships or []:
        if not isinstance(relationship, dict):
            continue
        for group in (relationship.get("groups") or {}).get("data", []) or []:
            if isinstance(group, dict) and group.get("id"):
                group_ids.append(str(group["id"]))

    return list(dict.fromkeys(group_ids))


CONTENT_TYPES = {
    "Pathway": {
        "id_column": "Pathway Id",
        "url_template": "pathways/{id}/groups?limit=1000",
        "parser": parse_pathway_groups,
    },
    "Skill Plan": {
        "id_column": "Skill Plan Id",
        "url_template": "skill-plans/{id}",
        "parser": parse_skill_plan_groups,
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


def main():
    root, environment, api_base = init_tool()
    if not environment:
        return

    content_type = choose_content_type(root)
    if not content_type:
        return
    config = CONTENT_TYPES[content_type]
    id_column = config["id_column"]

    show_input_requirements(
        root,
        tool_name=TOOL_NAME,
        accepted_formats=(".xlsx", ".csv"),
        required_columns=(id_column,),
        notes=(
            "Other columns are allowed and will be preserved.",
            "Duplicate IDs are allowed and their rows are preserved.",
            f"Rows with a blank {id_column} are preserved but not sent to the API.",
            "The selected environment must have API access to the "
            f"{content_type} endpoint.",
            "Each item is assumed to have fewer than 1,000 groups.",
            "If the file already has columns with the output names they are kept; "
            "the new ones get _1, _2, ... added.",
        ),
        output_changes=(
            f'Adds "{GROUPS_COLUMN}" (comma-separated group IDs).',
            f'Adds "{STATUS_COLUMN}": OK, or FETCH_FAILED if the lookup failed.',
        ),
    )

    base_path = get_onedrive_path()
    file_path, df, columns = load_input(root, base_path, (id_column,),
                                        title=f"Select {content_type} input file")
    if df is None:
        return
    id_header = columns[id_column]

    ids = unique_ids(df[id_header])
    if not ids:
        messagebox.showerror(
            "Nothing to Do",
            f"No valid IDs were found in '{id_header}'.\n\nNo rows have been changed.",
            parent=root,
        )
        return

    renamed = renamed_columns(plan_result_column_names(df.columns, OUTPUT_COLUMNS))
    rename_note = ("\nAlready in your file (kept as-is):\n"
                   + "\n".join(f"- {note}" for note in renamed) + "\n") if renamed else ""

    if not messagebox.askyesno(
        "Confirm",
        f"Content type: {content_type}\n"
        f"Input rows: {len(df)}\n"
        f"Unique IDs to fetch: {len(ids)}\n"
        f"Rows with blank IDs (kept): {count_blank_ids(df[id_header])}\n"
        f"{rename_note}\n"
        "Every original row and column will be kept. Continue?",
        parent=root,
    ):
        return

    scheduler, token_manager = start_token_manager(root, environment)
    if token_manager is None:
        return

    parser = config["parser"]

    def fetch_one(item_id):
        url = f"{api_base}/{config['url_template'].format(id=item_id)}"
        response = api_request(url=url, token_manager=token_manager, method="GET")
        status = response.get("Status")
        payload = response.get("Data")
        if status not in (200, 201) or not isinstance(payload, dict):
            logger.warning("Group lookup failed for %s (HTTP %s)", item_id, status)
            return dict(FAILURE_RESULT)
        return {GROUPS_COLUMN: ", ".join(parser(payload)), STATUS_COLUMN: "OK"}

    try:
        results, failed_ids = run_lookups(
            root, ids, fetch_one,
            title=f"Get {content_type} Groups",
            failure_result=FAILURE_RESULT,
            max_workers=MAX_WORKERS,
        )
    finally:
        stop_scheduler(scheduler)
    if results is None:
        return

    output, added = add_result_columns(df, results_to_columns(df[id_header], results, OUTPUT_COLUMNS))
    save_path, notes = save_output(root, output, file_path, base_path, suffix="with_groups",
                                   added_columns=added.values())
    if save_path:
        show_completion_summary(
            root,
            original_rows=len(df),
            output_rows=len(output),
            unique_total=len(ids),
            failed_total=len(failed_ids),
            save_path=save_path,
            notes=(*renamed, *notes),
        )


if __name__ == "__main__":
    main()
