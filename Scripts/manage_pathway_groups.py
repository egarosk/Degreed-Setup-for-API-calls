import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
import tkinter as tk

from tkinter import messagebox

from utils.api_call import call_api, id_items
from utils.background_job import run_job_and_wait
from utils.common import safe_str
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.row_results import (
    FAILED, PARTIAL, SUCCESS, RowResults, describe_rows, finish_run, group_rows,
    skip_blank_key_rows,
)
from utils.table_io import load_table_with_columns
from utils.tool_setup import init_tool, start_token_manager, stop_scheduler

"""
Manage groups on Degreed Pathways: Add, Remove or Replace.

Endpoints:
    GET    /pathways/{id}/relationships/groups?limit=1000
    POST   /pathways/{id}/relationships/groups   {"data": [{"id", "type": "groups"}]}
    DELETE /pathways/{id}/relationships/groups   (same body)

Rows are grouped by pathway_id. group_id may hold several IDs separated by
spaces; all IDs for a pathway are combined.

Actions:
    add      POST the listed groups.
    remove   GET current groups, DELETE the listed ones that are attached.
             If EVERY row for a pathway has a blank group_id, ALL of its
             groups are removed (the confirm message says how many pathways).
    replace  GET current groups, then:
               1. POST the listed groups that are not attached yet
               2. only if that worked, DELETE attached groups not in the list
             Groups in both lists are never touched, and the pathway is never
             left with no groups (the list cannot be empty and new groups are
             added before old ones are removed).

ASSUMPTION: a pathway has fewer than 1,000 groups, so the GET uses
?limit=1000 without paging. Remove/Replace only see what that GET returns.

Output: the input file with every row and column kept, plus result columns.
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Manage Pathway Groups"
PATHWAY_COLUMN = "pathway_id"
GROUP_COLUMN = "group_id"
GROUPS_PAGE_LIMIT = 1000
EXTRA_RESULT_COLUMNS = ("groups_added", "groups_removed", "groups_not_found")


# ── Action chooser (unchanged) ───────────────────────────────────────────────

def choose_action(root):
    """
    Show a small window with Add / Remove / Replace buttons.

    Returns:
        str: 'add', 'remove', 'replace', or None if the user cancelled.
    """
    chooser = tk.Toplevel(root)
    chooser.title("Manage Pathway Groups")
    chooser.grab_set()  # modal

    selected = {"action": None}

    tk.Label(
        chooser,
        text="What would you like to do to the pathway groups?",
        font=("Segoe UI", 10, "bold"),
    ).pack(pady=(15, 5), padx=20)

    tk.Label(
        chooser,
        text=(
            "Add      – add the listed groups to the pathway\n"
            "Remove   – remove the listed groups (or all groups)\n"
            "Replace  – make the pathway's groups exactly the listed groups"
        ),
        justify="left",
        font=("Segoe UI", 9),
    ).pack(pady=(0, 10), padx=20)

    def pick(action):
        selected["action"] = action
        chooser.destroy()

    button_frame = tk.Frame(chooser)
    button_frame.pack(pady=(0, 15))

    tk.Button(button_frame, text="Add", width=12,
              command=lambda: pick("add")).grid(row=0, column=0, padx=5)
    tk.Button(button_frame, text="Remove", width=12,
              command=lambda: pick("remove")).grid(row=0, column=1, padx=5)
    tk.Button(button_frame, text="Replace", width=12,
              command=lambda: pick("replace")).grid(row=0, column=2, padx=5)

    tk.Button(chooser, text="Cancel", width=12,
              command=chooser.destroy).pack(pady=(0, 15))

    root.wait_window(chooser)
    return selected["action"]


# ── Planning ─────────────────────────────────────────────────────────────────

def plan_operations(dataframe, columns, results):
    """
    Group rows by pathway and combine their group IDs.

    Returns:
        (operations, skipped_with_data, rows_missing_groups)
        operations:          OrderedDict pathway_id -> (positions, [group ids])
        rows_missing_groups: positions with a pathway_id but blank group_id
    """
    groups, blank_key_rows = group_rows(dataframe, columns[PATHWAY_COLUMN])
    skipped_with_data = skip_blank_key_rows(results, dataframe, blank_key_rows, PATHWAY_COLUMN)

    operations, rows_missing_groups = {}, []
    for pathway_id, positions in groups.items():
        group_ids = []
        for position in positions:
            cell = safe_str(dataframe.iloc[position][columns[GROUP_COLUMN]])
            if not cell:
                rows_missing_groups.append(position)
            for group_id in cell.split():
                if group_id not in group_ids:
                    group_ids.append(group_id)
        operations[pathway_id] = (positions, group_ids)
    return operations, skipped_with_data, rows_missing_groups


# ── API helpers ──────────────────────────────────────────────────────────────

def parse_pathway_group_ids(payload):
    """
    Group IDs from GET /pathways/{id}/relationships/groups.

    Reads data[].id, as the previous script did. Returns None if the body is
    not that shape, so 'unexpected response' is never mistaken for 'no groups'.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("data", []), list):
        return None
    return [str(item.get("id")) for item in payload.get("data", [])
            if isinstance(item, dict) and item.get("id")]


def get_current_groups(groups_url, token_manager):
    """(group_ids or None, outcome)."""
    outcome = call_api(f"{groups_url}?limit={GROUPS_PAGE_LIMIT}", token_manager, "GET",
                       success_statuses=(200, 201))
    if not outcome["ok"]:
        return None, outcome
    return parse_pathway_group_ids(outcome["data"]), outcome


def change_groups(groups_url, token_manager, method, group_ids):
    return call_api(groups_url, token_manager, method, {"data": id_items(group_ids, "groups")})


# ── Per-pathway actions ──────────────────────────────────────────────────────

def apply_action(action, pathway_id, positions, group_ids, results, pathways_url, token_manager):
    """Run the chosen action for one pathway and record it on all its rows."""
    groups_url = f"{pathways_url}/{pathway_id}/relationships/groups"

    def record(result, reason, outcome=None, **extra):
        values = dict(result=result, reason=reason, **extra)
        if outcome is not None:
            values.update(api_status_code=outcome["status"], api_detail=outcome["detail"])
        results.set(positions, **values)

    if action == "add":
        outcome = change_groups(groups_url, token_manager, "POST", group_ids)
        if outcome["ok"]:
            record(SUCCESS, "", outcome, groups_added=" ".join(group_ids))
        else:
            record(FAILED, "Adding groups failed", outcome)
        return

    current, outcome = get_current_groups(groups_url, token_manager)
    if current is None:
        why = ("Could not read the pathway's current groups" if not outcome["ok"]
               else "Unexpected response when reading current groups")
        record(FAILED, f"{why}; nothing was changed", outcome)
        return

    if action == "remove":
        if group_ids:
            to_remove = [g for g in group_ids if g in current]
            not_found = [g for g in group_ids if g not in current]
        else:
            to_remove, not_found = list(current), []
        if not to_remove:
            record(SUCCESS, "No matching groups to remove", outcome,
                   groups_not_found=" ".join(not_found))
            return
        outcome = change_groups(groups_url, token_manager, "DELETE", to_remove)
        if outcome["ok"]:
            record(SUCCESS, "", outcome, groups_removed=" ".join(to_remove),
                   groups_not_found=" ".join(not_found))
        else:
            record(FAILED, "Removing groups failed", outcome,
                   groups_not_found=" ".join(not_found))
        return

    # replace
    to_add = [g for g in group_ids if g not in current]
    to_remove = [g for g in current if g not in group_ids]
    if to_add:
        outcome = change_groups(groups_url, token_manager, "POST", to_add)
        if not outcome["ok"]:
            record(FAILED, "Adding the new groups failed; existing groups were left "
                           "unchanged", outcome)
            return
    if to_remove:
        remove_outcome = change_groups(groups_url, token_manager, "DELETE", to_remove)
        if not remove_outcome["ok"]:
            record(PARTIAL, "New groups were added but the old groups could not be "
                            "removed", remove_outcome, groups_added=" ".join(to_add))
            return
        outcome = remove_outcome
    reason = "" if (to_add or to_remove) else "Groups already matched; nothing changed"
    record(SUCCESS, reason, outcome, groups_added=" ".join(to_add),
           groups_removed=" ".join(to_remove))


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    root, environment, api_base = init_tool()
    if not environment:
        return
    base_path = get_onedrive_path()

    action = choose_action(root)
    if not action:
        return
    logger.info("Selected action: %s", action)

    group_note = {
        "add": "group_id is required on every row with a pathway_id.",
        "replace": "group_id is required on every row with a pathway_id. The pathway's "
                   "groups become exactly the listed groups.",
        "remove": "group_id lists the groups to remove. If EVERY row for a pathway has a "
                  "blank group_id, ALL of that pathway's groups are removed.",
    }[action]
    show_input_requirements(
        root,
        tool_name=f"{TOOL_NAME} - {action.capitalize()}",
        accepted_formats=[".xlsx", ".csv"],
        required_columns=[PATHWAY_COLUMN, GROUP_COLUMN],
        notes=[
            "group_id: one or more Degreed group IDs separated by spaces.",
            group_note,
            "Rows with the same pathway_id are combined into one change.",
            "Each pathway is assumed to have fewer than 1,000 groups.",
            "Other columns are allowed and are kept.",
            "Rows with a blank pathway_id are kept but not sent.",
            "This changes groups in Degreed. It cannot be undone by this tool.",
        ],
        output_changes=[
            "Your file with every row and column kept, in the same order.",
            "Added columns: input_row, result, reason, api_status_code, api_detail, "
            "groups_added, groups_removed, groups_not_found (existing names get _1, _2, ...).",
        ],
    )

    file_path, dataframe, columns, _ = load_table_with_columns(
        root, base_path, [PATHWAY_COLUMN, GROUP_COLUMN],
        title="Select pathway groups file",
    )
    if dataframe is None:
        return

    results = RowResults(dataframe, EXTRA_RESULT_COLUMNS)
    operations, skipped_with_data, rows_missing_groups = plan_operations(
        dataframe, columns, results)

    if action in ("add", "replace") and rows_missing_groups:
        messagebox.showerror(
            "Missing Group IDs",
            f"The '{action}' action needs a group_id on every row with a pathway_id.\n\n"
            f"Blank group_id on {describe_rows(rows_missing_groups, results.row_numbers)}.\n\n"
            "Nothing was sent.",
            parent=root,
        )
        return
    if not operations:
        messagebox.showerror("Nothing to Do", "No rows have a pathway_id. Nothing was sent.",
                             parent=root)
        return

    warnings = []
    if action == "remove":
        remove_all = [pid for pid, (_, gids) in operations.items() if not gids]
        if remove_all:
            warnings.append(f"ALL groups will be removed from {len(remove_all)} pathway(s) "
                            "because every row for them has a blank group_id.")
    if skipped_with_data:
        warnings.append(f"{skipped_with_data} row(s) have data but a blank pathway_id "
                        "and will not be used.")
    warning_text = "".join(f"\nNote: {w}" for w in warnings)

    if not messagebox.askyesno(
        "Confirm",
        f"Tool: {TOOL_NAME}\nAction: {action.capitalize()}\nEnvironment: {environment}\n"
        f"File: {os.path.basename(file_path)}\n\n"
        f"Rows in file: {len(dataframe)}\n"
        f"Pathways to change: {len(operations)}\n{warning_text}\n\n"
        "This cannot be undone. Continue?",
        icon="warning", parent=root,
    ):
        return

    scheduler, token_manager = start_token_manager(root, environment)
    if token_manager is None:
        return

    pathways_url = f"{api_base}/pathways"
    items = list(operations.items())

    def job(state):
        for done, (pathway_id, (positions, group_ids)) in enumerate(items, start=1):
            state["label"] = f"Pathway {done} of {len(items)}\n{pathway_id}"
            apply_action(action, pathway_id, positions, group_ids, results,
                         pathways_url, token_manager)
            state["current"] = done

    try:
        state = run_job_and_wait(root, f"{TOOL_NAME} - {action.capitalize()}", len(items), job)
    finally:
        stop_scheduler(scheduler)

    finish_run(
        root, dataframe=dataframe, results=results, input_path=file_path,
        base_path=base_path, suffix=f"groups_{action}_results",
        title=f"{TOOL_NAME} - {action.capitalize()}", run_error=state["error"],
        extra_lines=(f"Pathways: {len(operations)}",),
    )


if __name__ == "__main__":
    main()
