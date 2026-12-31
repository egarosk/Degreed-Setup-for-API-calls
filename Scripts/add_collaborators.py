import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging

from tkinter import messagebox

from utils.api_call import call_api, id_items
from utils.background_job import run_job_and_wait
from utils.common import safe_str
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.row_results import (
    FAILED, PARTIAL, SKIPPED, SUCCESS, RowResults, finish_run,
)
from utils.table_io import is_blank_row, load_table_with_columns
from utils.tool_setup import init_tool, start_token_manager, stop_scheduler
from utils.user_lookup import UserLookup, is_email

"""
Add collaborators to EXISTING Degreed Pathways.

Each row is one pathway_id plus a list of collaborators (user IDs and/or
emails, separated by spaces or commas). Emails are resolved to user IDs
(cached). One POST per ROW:

    POST /pathways/{id}/relationships/collaborators   {"data": [{"id": ...}]}

Rows are not grouped, so two rows for the same pathway send two requests
(same as before).

Output: the input file with every row and column kept, plus result columns.
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Add Pathway Collaborators"
PATHWAY_COLUMN = "pathway_id"
COLLABORATORS_COLUMN = "collaborators"
EXTRA_RESULT_COLUMNS = ("resolved_ids", "unresolved")


def parse_collaborators(raw):
    """Split a collaborators cell on spaces, tabs, newlines and commas."""
    if not raw:
        return []
    return [token for token in raw.replace(",", " ").split() if token.strip()]


def plan_rows(dataframe, columns, results):
    """Mark rows that cannot be sent as SKIPPED. Returns positions to process."""
    to_process = []
    for position in range(len(dataframe)):
        row = dataframe.iloc[position]
        pathway_id = safe_str(row[columns[PATHWAY_COLUMN]])
        collaborators = safe_str(row[columns[COLLABORATORS_COLUMN]])
        if is_blank_row(row.values):
            results.set([position], result=SKIPPED, reason="Blank row")
        elif not pathway_id:
            results.set([position], result=SKIPPED, reason="pathway_id is blank")
        elif not collaborators:
            results.set([position], result=SKIPPED, reason="collaborators is blank")
        else:
            to_process.append(position)
    return to_process


def add_row(position, dataframe, columns, results, lookup, pathways_url, token_manager):
    """Resolve one row's collaborators and POST them to its pathway."""
    row = dataframe.iloc[position]
    pathway_id = safe_str(row[columns[PATHWAY_COLUMN]])
    tokens = parse_collaborators(safe_str(row[columns[COLLABORATORS_COLUMN]]))

    resolved_ids, problems = [], []
    for token in tokens:
        if is_email(token):
            user_id, _, reason = lookup.resolve(token)
            if user_id:
                resolved_ids.append(user_id)
            else:
                problems.append(reason)
        else:
            resolved_ids.append(token)  # treated as a user id, as before
    resolved_ids = list(dict.fromkeys(resolved_ids))

    results.set([position], resolved_ids=" ".join(resolved_ids),
                unresolved="; ".join(problems))
    if not resolved_ids:
        results.set([position], result=FAILED,
                    reason="No collaborators could be resolved: " + "; ".join(problems))
        return

    outcome = call_api(
        f"{pathways_url}/{pathway_id}/relationships/collaborators",
        token_manager, "POST", {"data": id_items(resolved_ids)},
    )
    results.set([position], api_status_code=outcome["status"], api_detail=outcome["detail"])
    if not outcome["ok"]:
        results.set([position], result=FAILED, reason="Adding collaborators failed")
    elif problems:
        results.set([position], result=PARTIAL,
                    reason="Added the resolved collaborators; some could not be resolved: "
                           + "; ".join(problems))
    else:
        results.set([position], result=SUCCESS, reason="")


def main():
    root, environment, api_base = init_tool()
    if not environment:
        return
    base_path = get_onedrive_path()

    show_input_requirements(
        root,
        tool_name=TOOL_NAME,
        accepted_formats=[".xlsx", ".csv"],
        required_columns=[PATHWAY_COLUMN, COLLABORATORS_COLUMN],
        notes=[
            "collaborators: Degreed user IDs and/or email addresses, separated by "
            "spaces or commas. Emails are looked up in Degreed.",
            "One request is sent per row. Rows for the same pathway are sent separately.",
            "Other columns are allowed and are kept.",
            "Rows with a blank pathway_id or collaborators are kept but not sent.",
            "This ADDS collaborators in Degreed. It cannot be undone by this tool.",
        ],
        output_changes=[
            "Your file with every row and column kept, in the same order.",
            "Added columns: input_row, result, reason, api_status_code, api_detail, "
            "resolved_ids, unresolved (existing names get _1, _2, ...).",
            "result is SUCCESS, PARTIAL (some emails not found), FAILED, SKIPPED or "
            "NOT_PROCESSED.",
        ],
    )

    file_path, dataframe, columns, _ = load_table_with_columns(
        root, base_path, [PATHWAY_COLUMN, COLLABORATORS_COLUMN],
        title="Select pathway collaborators file",
    )
    if dataframe is None:
        return

    results = RowResults(dataframe, EXTRA_RESULT_COLUMNS)
    to_process = plan_rows(dataframe, columns, results)
    if not to_process:
        messagebox.showerror(
            "Nothing to Do",
            "No rows have both a pathway_id and collaborators. Nothing was sent.",
            parent=root,
        )
        return

    if not messagebox.askyesno(
        "Confirm",
        f"Tool: {TOOL_NAME}\nEnvironment: {environment}\n"
        f"File: {os.path.basename(file_path)}\n\n"
        f"Rows in file: {len(dataframe)}\n"
        f"Rows to send: {len(to_process)}\n"
        f"Rows skipped (kept in output): {len(dataframe) - len(to_process)}\n\n"
        "This will ADD collaborators to pathways in Degreed. Continue?",
        icon="warning", parent=root,
    ):
        return

    scheduler, token_manager = start_token_manager(root, environment)
    if token_manager is None:
        return

    lookup = UserLookup(api_base, token_manager)
    pathways_url = f"{api_base}/pathways"

    def job(state):
        for done, position in enumerate(to_process, start=1):
            state["label"] = f"Row {done} of {len(to_process)}"
            add_row(position, dataframe, columns, results, lookup, pathways_url, token_manager)
            state["current"] = done

    try:
        state = run_job_and_wait(root, TOOL_NAME, len(to_process), job)
    finally:
        stop_scheduler(scheduler)

    finish_run(
        root, dataframe=dataframe, results=results, input_path=file_path,
        base_path=base_path, suffix="add_collaborators_results", title=TOOL_NAME,
        run_error=state["error"],
    )


if __name__ == "__main__":
    main()
