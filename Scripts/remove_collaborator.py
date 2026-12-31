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
    FAILED, SKIPPED, SUCCESS, RowResults, finish_run, group_rows, skip_blank_key_rows,
)
from utils.table_io import load_table_with_columns
from utils.tool_setup import init_tool, start_token_manager, stop_scheduler
from utils.user_lookup import UserLookup

"""
Remove collaborators from Degreed Pathways.

Each row is one pathway_id and ONE collaborator email. Rows are grouped by
pathway_id so each pathway gets a single request:

    DELETE /pathways/{id}/relationships/collaborators
           {"data": [{"id": ..., "type": "collaborators"}]}

Every row gets its own result: a row whose email cannot be resolved is
FAILED on its own; the other rows get the result of the DELETE.

Output: the input file with every row and column kept, plus result columns.
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Remove Pathway Collaborators"
PATHWAY_COLUMN = "pathway_id"
COLLABORATOR_COLUMN = "collaborator"
EXTRA_RESULT_COLUMNS = ("user_id",)


def plan_removals(dataframe, columns, results):
    """
    Group rows by pathway and skip rows that cannot be sent.

    Returns:
        (removals, skipped_with_data) where removals is
        OrderedDict pathway_id -> [row positions with an email].
    """
    groups, blank_key_rows = group_rows(dataframe, columns[PATHWAY_COLUMN])
    skipped_with_data = skip_blank_key_rows(results, dataframe, blank_key_rows, PATHWAY_COLUMN)

    removals = {}
    for pathway_id, positions in groups.items():
        with_email = []
        for position in positions:
            if safe_str(dataframe.iloc[position][columns[COLLABORATOR_COLUMN]]):
                with_email.append(position)
            else:
                results.set([position], result=SKIPPED, reason="collaborator is blank")
        if with_email:
            removals[pathway_id] = with_email
    return removals, skipped_with_data


def remove_for_pathway(pathway_id, positions, dataframe, columns, results, lookup,
                       pathways_url, token_manager):
    """Resolve each row's email, then send one DELETE for the pathway."""
    resolved_positions, user_ids = [], []
    for position in positions:
        email = safe_str(dataframe.iloc[position][columns[COLLABORATOR_COLUMN]])
        user_id, _, reason = lookup.resolve(email)
        if user_id:
            results.set([position], user_id=user_id)
            resolved_positions.append(position)
            if user_id not in user_ids:
                user_ids.append(user_id)
        else:
            results.set([position], result=FAILED, reason=reason)

    if not user_ids:
        return

    outcome = call_api(
        f"{pathways_url}/{pathway_id}/relationships/collaborators",
        token_manager, "DELETE", {"data": id_items(user_ids, "collaborators")},
    )
    results.set(resolved_positions, api_status_code=outcome["status"],
                api_detail=outcome["detail"])
    if outcome["ok"]:
        results.set(resolved_positions, result=SUCCESS, reason="")
    else:
        results.set(resolved_positions, result=FAILED, reason="Removing collaborators failed")


def main():
    root, environment, api_base = init_tool()
    if not environment:
        return
    base_path = get_onedrive_path()

    show_input_requirements(
        root,
        tool_name=TOOL_NAME,
        accepted_formats=[".xlsx", ".csv"],
        required_columns=[PATHWAY_COLUMN, COLLABORATOR_COLUMN],
        notes=[
            "collaborator: ONE email address per row. It is looked up in Degreed.",
            "Rows with the same pathway_id are removed in one request.",
            "Other columns are allowed and are kept.",
            "Rows with a blank pathway_id or collaborator are kept but not sent.",
            "This REMOVES collaborators in Degreed. It cannot be undone by this tool.",
        ],
        output_changes=[
            "Your file with every row and column kept, in the same order.",
            "Added columns: input_row, result, reason, api_status_code, api_detail, "
            "user_id (existing names get _1, _2, ...).",
            "result is SUCCESS, FAILED, SKIPPED or NOT_PROCESSED for each row.",
        ],
    )

    file_path, dataframe, columns, _ = load_table_with_columns(
        root, base_path, [PATHWAY_COLUMN, COLLABORATOR_COLUMN],
        title="Select collaborator removal file",
    )
    if dataframe is None:
        return

    results = RowResults(dataframe, EXTRA_RESULT_COLUMNS)
    removals, skipped_with_data = plan_removals(dataframe, columns, results)
    if not removals:
        messagebox.showerror(
            "Nothing to Do",
            "No rows have both a pathway_id and a collaborator. Nothing was sent.",
            parent=root,
        )
        return

    rows_to_send = sum(len(positions) for positions in removals.values())
    warning = (f"\nNote: {skipped_with_data} row(s) have data but a blank pathway_id "
               "and will not be used.\n" if skipped_with_data else "")
    if not messagebox.askyesno(
        "Confirm Removal",
        f"Tool: {TOOL_NAME}\nEnvironment: {environment}\n"
        f"File: {os.path.basename(file_path)}\n\n"
        f"Rows in file: {len(dataframe)}\n"
        f"Collaborator rows to remove: {rows_to_send}\n"
        f"Pathways: {len(removals)}\n{warning}\n"
        "This REMOVES collaborators and cannot be undone. Continue?",
        icon="warning", parent=root,
    ):
        return

    scheduler, token_manager = start_token_manager(root, environment)
    if token_manager is None:
        return

    lookup = UserLookup(api_base, token_manager)
    pathways_url = f"{api_base}/pathways"
    items = list(removals.items())

    def job(state):
        for done, (pathway_id, positions) in enumerate(items, start=1):
            state["label"] = f"Pathway {done} of {len(items)}\n{pathway_id}"
            remove_for_pathway(pathway_id, positions, dataframe, columns, results, lookup,
                               pathways_url, token_manager)
            state["current"] = done

    try:
        state = run_job_and_wait(root, TOOL_NAME, len(items), job)
    finally:
        stop_scheduler(scheduler)

    finish_run(
        root, dataframe=dataframe, results=results, input_path=file_path,
        base_path=base_path, suffix="remove_collaborators_results", title=TOOL_NAME,
        run_error=state["error"], extra_lines=(f"Pathways: {len(removals)}",),
    )


if __name__ == "__main__":
    main()
