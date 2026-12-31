import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
from tkinter import messagebox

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
Read-only utility that adds each content item's source URL to the supplied
file.

    GET /content/{id}  ->  data.attributes.url

All input rows and columns are kept. "content_url" and "url_lookup_status"
are added (an existing column with either name is kept and the new one gets
_1, _2, ...). For a one-row-per-ID summary with title, type and HTTP
details, with checkpoint/resume, use lookup_content_urls.py instead.

Uses the same shared steps as the other Get tools (load_input, run_lookups,
save_output, start_token_manager / stop_scheduler).
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Get Content URLs"
MAX_WORKERS = 6

ID_COLUMN = "content_id"
URL_COLUMN = "content_url"
STATUS_COLUMN = "url_lookup_status"
OUTPUT_COLUMNS = (URL_COLUMN, STATUS_COLUMN)
FAILURE_RESULT = {URL_COLUMN: "", STATUS_COLUMN: "FAILED"}
STATUSES = ("OK", "NO_URL", "NOT_FOUND", "FAILED")


def main():
    root, environment, api_base = init_tool()
    if not environment:
        return

    show_input_requirements(
        root,
        tool_name=TOOL_NAME,
        accepted_formats=(".xlsx", ".csv"),
        required_columns=(ID_COLUMN,),
        notes=(
            "Other columns are allowed and will be preserved.",
            "Duplicate content IDs are allowed and their rows are preserved.",
            f"Rows with a blank {ID_COLUMN} are preserved but not sent to the API.",
            "The selected environment must have API access to /content/{id}.",
            "If the file already has columns with the output names they are kept; "
            "the new ones get _1, _2, ... added.",
        ),
        output_changes=(
            f'Adds "{URL_COLUMN}" and "{STATUS_COLUMN}".',
            f"{STATUS_COLUMN} is OK, NO_URL, NOT_FOUND or FAILED.",
        ),
    )

    base_path = get_onedrive_path()
    file_path, df, columns = load_input(root, base_path, (ID_COLUMN,),
                                        title="Select content ID file")
    if df is None:
        return

    id_header = columns[ID_COLUMN]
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
        f"Input rows: {len(df)}\n"
        f"Unique content IDs to fetch: {len(ids)}\n"
        f"Rows with blank IDs (kept): {count_blank_ids(df[id_header])}\n"
        f"{rename_note}\n"
        "Every original row and column will be kept. Continue?",
        parent=root,
    ):
        return

    scheduler, token_manager = start_token_manager(root, environment)
    if token_manager is None:
        return

    def fetch_one(content_id):
        response = api_request(
            url=f"{api_base}/content/{content_id}",
            token_manager=token_manager,
            method="GET",
        )
        status = response.get("Status")
        payload = response.get("Data")

        if status == 404:
            return {URL_COLUMN: "", STATUS_COLUMN: "NOT_FOUND"}
        if status not in (200, 201) or not isinstance(payload, dict):
            logger.warning("URL lookup failed for %s (HTTP %s)", content_id, status)
            return dict(FAILURE_RESULT)

        attributes = (payload.get("data") or {}).get("attributes") or {}
        url = str(attributes.get("url") or "").strip()
        return {URL_COLUMN: url, STATUS_COLUMN: "OK" if url else "NO_URL"}

    try:
        results, failed_ids = run_lookups(
            root, ids, fetch_one,
            title=TOOL_NAME,
            failure_result=FAILURE_RESULT,
            max_workers=MAX_WORKERS,
        )
    finally:
        stop_scheduler(scheduler)

    if results is None:
        return

    new_columns = results_to_columns(df[id_header], results, OUTPUT_COLUMNS)
    statuses = list(new_columns[STATUS_COLUMN])
    output, added = add_result_columns(df, new_columns)
    save_path, notes = save_output(root, output, file_path, base_path, suffix="with_content_urls",
                                   added_columns=added.values())

    if save_path:
        show_completion_summary(
            root,
            original_rows=len(df),
            output_rows=len(output),
            unique_total=len(ids),
            failed_total=len(failed_ids),
            save_path=save_path,
            extra_lines=("", *(f"Rows {status}: {statuses.count(status)}" for status in STATUSES)),
            notes=(*renamed, *notes),
        )


if __name__ == "__main__":
    main()
