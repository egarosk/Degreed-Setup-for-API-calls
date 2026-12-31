import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
import tkinter as tk
from collections import OrderedDict

from tkinter import messagebox

from utils import pathway_content_removal as pathway_removal
from utils import skill_plan_content_removal as plan_removal
from utils.api_call import call_api
from utils.background_job import run_job_and_wait
from utils.common import safe_str
from utils.content_url_check import get_content_url, review_url_mismatches
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.row_results import (
    FAILED, PARTIAL, SKIPPED, SUCCESS, RowResults, describe_rows, finish_run,
)
from utils.table_io import is_blank_row, load_table_with_columns
from utils.tool_setup import init_tool, start_token_manager, stop_scheduler

"""
Content Clean Up Actions: act on the files from Content Clean Up (or any file
with the same column names).

Four actions:
    Delete content from Pathways      (utils/pathway_content_removal.py)
    Delete content from Skill Plans   (utils/skill_plan_content_removal.py)
    Hide Pathways                     PATCH /pathways/{id}
    Hide Skill Plans                  PATCH /skill-plans/{id}

Scope (asked after the file is loaded):
    Only the flagged rows (the 'issue' column):
        deletes:    DEAD, ERROR, REMOVED, NOT_FOUND
        visibility: AUTH_WALL, NO_ACCESS
    Everything in the file (ad hoc use; 'issue' is then not needed)

Deletes:
    - Each unique item (parent + section [+ lesson] + content) is removed once,
      however many rows it has (the emailing files have one row per
      collaborator). The result is written to every one of its rows.
    - URL safety check first, as in the old delete scripts: the file's URL must
      match /content/{id}. Mismatches are reviewed one by one at the end.
      If /content/{id} returns 404 (the content no longer exists) the check
      cannot compare URLs; the item is removed and the reason says so.
    - Items are processed one at a time (several can touch one lesson).

Visibility:
    - One PATCH per pathway / skill plan, setting HIDDEN_VISIBILITY. A parent is
      hidden if ANY of its rows is in scope, even if other rows are being deleted.

The input file is never changed. Results (every input row and column, plus
result columns) are saved to <base>/outputs.
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "-Pathway/Skill Plan Content Clean Up Actions-"
EMAIL_FOLDER = "For Emailing"      # same folder Content Clean Up writes to

HIDDEN_VISIBILITY = "ProfileVisible"
DELETE_ISSUES = {"DEAD", "ERROR", "REMOVED", "NOT_FOUND"}
VISIBILITY_ISSUES = {"AUTH_WALL", "NO_ACCESS"}
ISSUE_COLUMN = "issue"

# Old removal outcomes -> standard result values (the original outcome is kept
# in the 'removal_outcome' column).
OUTCOME_TO_RESULT = {
    pathway_removal.DELETED: SUCCESS,
    pathway_removal.DELETED_PLACEHOLDER_LEFT: PARTIAL,
    pathway_removal.NEEDS_ATTENTION: FAILED,
    pathway_removal.FAILED: FAILED,
    pathway_removal.SKIPPED: SKIPPED,
}

ACTIONS = OrderedDict([
    ("delete_pathways", {
        "button": "Delete content from Pathways",
        "parent": "Pathway",
        "required": ["parent_id", "section_id", "lesson_id", "content_id", "url"],
        "optional": [ISSUE_COLUMN],
        "issues": DELETE_ISSUES,
        "extra_columns": ("removal_outcome", "needs_re_adding"),
    }),
    ("delete_skill_plans", {
        "button": "Delete content from Skill Plans",
        "parent": "Skill Plan",
        "required": ["parent_id", "section_id", "content_id", "url"],
        "optional": [ISSUE_COLUMN, "content_type", "resource_type"],
        "issues": DELETE_ISSUES,
        "extra_columns": ("removal_outcome", "content_type_sent"),
    }),
    ("hide_pathways", {
        "button": "Hide Pathways (change visibility)",
        "parent": "Pathway",
        "endpoint": "pathways",
        "payload_type": "pathway",
        "required": ["parent_id"],
        "optional": [ISSUE_COLUMN],
        "issues": VISIBILITY_ISSUES,
        "extra_columns": (),
    }),
    ("hide_skill_plans", {
        "button": "Hide Skill Plans (change visibility)",
        "parent": "Skill Plan",
        "endpoint": "skill-plans",
        "payload_type": "skill-plan",
        "required": ["parent_id"],
        "optional": [ISSUE_COLUMN],
        "issues": VISIBILITY_ISSUES,
        "extra_columns": (),
    }),
])


# ── Choosing what to do ──────────────────────────────────────────────────────

def choose_action(root):
    """Window with the four actions. Returns an ACTIONS key, or None."""
    window = tk.Toplevel(root)
    window.title(TOOL_NAME)
    window.grab_set()
    selected = {"action": None}

    tk.Label(window, text="What would you like to do?",
             font=("Segoe UI", 10, "bold")).pack(pady=(15, 10), padx=20)

    def pick(key):
        selected["action"] = key
        window.destroy()

    for key, action in ACTIONS.items():
        tk.Button(window, text=action["button"], width=36,
                  command=lambda k=key: pick(k)).pack(pady=3, padx=20)
    tk.Button(window, text="Cancel", width=12, command=window.destroy).pack(pady=(10, 15))
    root.wait_window(window)
    return selected["action"]


def choose_scope(root, action, has_issue_column):
    """
    True = only flagged rows, False = everything, None = cancelled.
    """
    issues = ", ".join(sorted(action["issues"]))
    if not has_issue_column:
        if messagebox.askyesno(
                "Act On Every Row?",
                f"This file has no '{ISSUE_COLUMN}' column, so it cannot be limited to "
                f"{issues}.\n\nAct on EVERY row in the file?",
                icon="warning", parent=root):
            return False
        return None
    answer = messagebox.askyesnocancel(
        "Which Rows?",
        f"Yes = only rows where {ISSUE_COLUMN} is {issues}\n"
        "No = EVERY row in the file\n"
        "Cancel = stop",
        parent=root,
    )
    return answer


def load_input(root, base_path, action):
    """
    Pick a file (the picker opens in the For Emailing folder) and find its
    columns. Uses table_io.load_table_with_columns, so required columns must
    exist, optional ones may be missing, and ambiguous headers are an error.

    Returns (file_path, dataframe, columns) or (None, None, None).
    """
    file_path, dataframe, columns, _ = load_table_with_columns(
        root, base_path, action["required"], action["optional"],
        title=f"{TOOL_NAME} - select file",
        start_dir=os.path.join(base_path, EMAIL_FOLDER),
    )
    if dataframe is None:
        return None, None, None
    return file_path, dataframe, columns


def cell(dataframe, columns, position, name):
    if name not in columns:
        return ""
    return safe_str(dataframe.iloc[position][columns[name]])


def mark_out_of_scope(dataframe, columns, results, action, only_flagged):
    """Mark blank / out-of-scope rows SKIPPED. Returns positions still in scope."""
    in_scope = []
    for position in range(len(dataframe)):
        if is_blank_row(dataframe.iloc[position].values):
            results.set([position], result=SKIPPED, reason="Blank row")
            continue
        if not cell(dataframe, columns, position, "parent_id"):
            results.set([position], result=SKIPPED, reason="parent_id is blank")
            continue
        issue = cell(dataframe, columns, position, ISSUE_COLUMN).upper()
        if only_flagged and issue not in action["issues"]:
            results.set([position], result=SKIPPED,
                        reason=f"Not in scope ({ISSUE_COLUMN}: {issue or 'blank'})")
            continue
        in_scope.append(position)
    return in_scope


# ── Deletes ──────────────────────────────────────────────────────────────────

def group_delete_items(dataframe, columns, results, positions, action):
    """
    One item per unique location + content. Rows missing an ID are SKIPPED.

    Returns OrderedDict key -> {"positions": [...], "fields": {...}}.
    """
    is_pathway = action["parent"] == "Pathway"
    items = OrderedDict()
    for position in positions:
        get = lambda name: cell(dataframe, columns, position, name)  # noqa: E731
        if is_pathway:
            fields = {"pathway_id": get("parent_id"), "section_id": get("section_id"),
                      "lesson_id": get("lesson_id"), "content_id": get("content_id")}
        else:
            fields = {"plan_id": get("parent_id"), "section_id": get("section_id"),
                      "content_id": get("content_id"),
                      # The content's own type; deleted content has none, so fall
                      # back to the type the skill plan gives the resource.
                      "content_type": get("content_type") or get("resource_type")}
        missing = [name for name, value in fields.items() if not value]
        if missing:
            results.set([position], result=SKIPPED,
                        reason="Missing value(s): " + ", ".join(missing))
            continue
        key = tuple(fields.values())
        item = items.setdefault(key, {"positions": [], "fields": fields, "url": get("url")})
        item["positions"].append(position)
    return items


def url_safety_check(item, token_manager, api_base):
    """
    Returns ("ok", note) / ("mismatch", actual_url) / ("failed", reason).

    Same comparison as the old delete scripts (get_content_url). A 404 means
    the content no longer exists in Degreed, so there is nothing to compare.
    """
    content_id = item["fields"]["content_id"]
    actual_url = get_content_url(content_id, token_manager, api_base)
    if actual_url is None:
        outcome = call_api(f"{api_base}/content/{content_id}", token_manager, "GET",
                           success_statuses=(200, 201))
        if outcome["status"] == 404:
            return "ok", "Content no longer exists in Degreed (404); URL check not possible"
        return "failed", f"Could not fetch content details for {content_id}"
    if actual_url != item["url"]:
        return "mismatch", actual_url
    return "ok", ""


def record_removal(results, positions, outcome, note="", content_type=""):
    result = OUTCOME_TO_RESULT.get(outcome["result"], FAILED)
    reason = " | ".join(filter(None, [note, outcome.get("reason", "")]))
    values = dict(result=result, reason=reason, api_detail=outcome.get("api_detail", ""),
                  removal_outcome=outcome["result"])
    if "needs_re_adding" in outcome:
        values["needs_re_adding"] = outcome["needs_re_adding"]
    if "api_status" in outcome:
        values["api_status_code"] = outcome["api_status"]
        values["content_type_sent"] = content_type
    results.set(positions, **values)


def remove_item(item, action, token_manager, api_base):
    if action["parent"] == "Pathway":
        return pathway_removal.remove_content(item["fields"], token_manager, api_base)
    return plan_removal.delete_content(item["fields"], token_manager, api_base)


def run_deletes(root, action, items, results, row_numbers, token_manager, api_base):
    """Main pass, URL-mismatch review, approved overrides. Returns errors."""
    errors = []
    is_pathway = action["parent"] == "Pathway"
    item_list = list(items.values())

    def remove_and_record(item, note):
        try:
            outcome = remove_item(item, action, token_manager, api_base)
        except Exception as error:
            logger.exception("Removal failed unexpectedly for %s", item["fields"])
            outcome = {"result": pathway_removal.NEEDS_ATTENTION if is_pathway else plan_removal.FAILED,
                       "reason": f"Unexpected error - check manually: {error}", "api_detail": ""}
        record_removal(results, item["positions"], outcome, note,
                       item["fields"].get("content_type", ""))

    def main_pass(state):
        pending = []
        for number, item in enumerate(item_list, start=1):
            state["current"] = number
            state["label"] = f"Item {number} of {len(item_list)}"
            check, detail = url_safety_check(item, token_manager, api_base)
            if check == "failed":
                results.set(item["positions"], result=SKIPPED, reason=detail)
            elif check == "mismatch":
                item["actual_url"] = detail
                results.set(item["positions"], result=SKIPPED,
                            reason="URL mismatch (pending review)")
                pending.append(item)
            else:
                remove_and_record(item, detail)
        return pending

    scan = run_job_and_wait(root, f"{action['button']} - main pass", len(item_list), main_pass)
    if scan["error"] is not None:
        errors.append(scan["error"])
    pending = scan["result"] or []

    approved, declined = review_url_mismatches(
        root, pending, lambda item: describe_mismatch(item, action, row_numbers))
    for item in declined:
        results.set(item["positions"], result=SKIPPED,
                    reason="URL mismatch - not removed. " + mismatch_text(item))

    if approved:
        def override_pass(state):
            for number, item in enumerate(approved, start=1):
                state["current"] = number
                state["label"] = f"Approved override {number} of {len(approved)}"
                remove_and_record(item, "URL override approved. " + mismatch_text(item))

        second = run_job_and_wait(root, f"{action['button']} - approved overrides",
                                  len(approved), override_pass)
        if second["error"] is not None:
            errors.append(second["error"])
    return errors, len(approved)


def mismatch_text(item):
    return f"URL mismatch. File: {item['url']} | Degreed: {item.get('actual_url', '')}"


def describe_mismatch(item, action, row_numbers):
    fields = item["fields"]
    where = (f"Pathway {fields['pathway_id']}, Lesson {fields['lesson_id']}"
             if action["parent"] == "Pathway"
             else f"Skill Plan {fields['plan_id']}, Section {fields['section_id']}")
    return (
        f"Spreadsheet {describe_rows(item['positions'], row_numbers)}\n"
        f"{where}, Content {fields['content_id']}\n\n"
        f"URL in file:\n{item['url'] or '(blank)'}\n\n"
        f"URL in Degreed:\n{item.get('actual_url') or '(blank)'}"
    )


# ── Visibility ───────────────────────────────────────────────────────────────

def group_parents(dataframe, columns, positions):
    """OrderedDict parent_id -> in-scope row positions."""
    parents = OrderedDict()
    for position in positions:
        parents.setdefault(cell(dataframe, columns, position, "parent_id"), []).append(position)
    return parents


def hide_parents(root, action, parents, results, token_manager, api_base):
    """One PATCH per parent. Returns errors."""
    items = list(parents.items())

    def job(state):
        for number, (parent_id, positions) in enumerate(items, start=1):
            state["current"] = number
            state["label"] = f"{action['parent']} {number} of {len(items)}\n{parent_id}"
            payload = {"data": {"type": action["payload_type"],
                                "attributes": {"visibility": HIDDEN_VISIBILITY}}}
            outcome = call_api(f"{api_base}/{action['endpoint']}/{parent_id}", token_manager,
                               "PATCH", payload)
            results.set(positions, api_status_code=outcome["status"],
                        api_detail=outcome["detail"],
                        result=SUCCESS if outcome["ok"] else FAILED,
                        reason=(f"Visibility set to {HIDDEN_VISIBILITY}" if outcome["ok"]
                                else "Visibility PATCH failed"))

    state = run_job_and_wait(root, action["button"], len(items), job)
    return [state["error"]] if state["error"] is not None else []


# ── Main ─────────────────────────────────────────────────────────────────────

def requirements_for(action):
    is_delete = action["button"].startswith("Delete")
    issues = ", ".join(sorted(action["issues"]))
    notes = [
        f"The file picker opens in the '{EMAIL_FOLDER}' folder; you can choose any file.",
        f"You then choose: only rows where {ISSUE_COLUMN} is {issues}, or every row "
        f"(for ad hoc files, which do not need the {ISSUE_COLUMN} column).",
        "Other columns are allowed and are kept. Duplicate rows are allowed.",
        "Rows with a blank ID are kept in the output but not processed.",
    ]
    if is_delete:
        notes += [
            "Each item is removed once, however many rows it has.",
            "Before removing, the url in the file is compared with Degreed. Mismatches are "
            "reviewed one by one at the end. Content that no longer exists (404) is removed.",
            "Items are processed one at a time.",
            "This REMOVES content from its " + action["parent"].lower() + ". It cannot be undone "
            "by this tool.",
        ]
        if action["parent"] == "Skill Plan":
            notes.append("content_type is sent with the DELETE (resource_type is used if "
                         "content_type is blank). At least one of them must be filled in.")
    else:
        notes += [
            f"Each {action['parent'].lower()} is changed once, setting visibility to "
            f"{HIDDEN_VISIBILITY}.",
            f"A {action['parent'].lower()} is hidden if ANY of its rows is in scope.",
        ]
    added = ["input_row", "result", "reason", "api_status_code", "api_detail",
             *action["extra_columns"]]
    return notes, [
        "A results file in outputs with every row and column of your file, in the same order.",
        "Added columns: " + ", ".join(added) + " (existing names get _1, _2, ...).",
        "Your input file is not changed.",
    ]


def main():
    root, environment, api_base = init_tool()
    if not environment:
        return
    base_path = get_onedrive_path()

    key = choose_action(root)
    if not key:
        return
    action = ACTIONS[key]

    notes, output_changes = requirements_for(action)
    show_input_requirements(
        root, tool_name=f"{TOOL_NAME} - {action['button']}",
        accepted_formats=[".xlsx", ".csv"],
        required_columns=action["required"],
        optional_columns=action["optional"],
        notes=notes, output_changes=output_changes,
    )

    file_path, dataframe, columns = load_input(root, base_path, action)
    if file_path is None or dataframe is None or columns is None:
        return

    only_flagged = choose_scope(root, action, ISSUE_COLUMN in columns)
    if only_flagged is None:
        return

    results = RowResults(dataframe, action["extra_columns"])
    in_scope = mark_out_of_scope(dataframe, columns, results, action, only_flagged)
    is_delete = key.startswith("delete")
    if is_delete:
        work = group_delete_items(dataframe, columns, results, in_scope, action)
        what = f"{len(work)} unique item(s) to remove from {action['parent'].lower()}s"
    else:
        work = group_parents(dataframe, columns, in_scope)
        what = f"{len(work)} {action['parent'].lower()}(s) to hide ({HIDDEN_VISIBILITY})"

    if not work:
        messagebox.showinfo("Nothing To Do", "No rows in scope. Nothing was changed.",
                            parent=root)
        return

    scope_text = (f"Only rows where {ISSUE_COLUMN} is {', '.join(sorted(action['issues']))}"
                  if only_flagged else "EVERY row in the file")
    if not messagebox.askyesno(
        "Confirm",
        f"Action: {action['button']}\nEnvironment: {environment}\n"
        f"File: {os.path.basename(file_path)}\nRows in file: {len(dataframe)}\n"
        f"Scope: {scope_text}\n\n{what}\n\nThis cannot be undone. Continue?",
        icon="warning", parent=root,
    ):
        return

    scheduler, token_manager = start_token_manager(root, environment)
    if token_manager is None:
        return

    errors, overrides = [], 0
    try:
        if is_delete:
            errors, overrides = run_deletes(root, action, work, results, results.row_numbers,
                                            token_manager, api_base)
        else:
            errors = hide_parents(root, action, work, results, token_manager, api_base)
    finally:
        stop_scheduler(scheduler)

    extra = [f"Scope: {scope_text}", what]
    if overrides:
        extra.append(f"URL overrides approved: {overrides}")
    needs_attention = sum(1 for row in results.rows
                          if row.get("removal_outcome") == pathway_removal.NEEDS_ATTENTION)
    if needs_attention:
        extra += ["", f"IMPORTANT: {needs_attention} row(s) need attention - other lesson "
                      "content may have been lost. See needs_re_adding and api_detail."]
    finish_run(root, dataframe=dataframe, results=results, input_path=file_path,
               base_path=base_path, suffix=f"{key}_results", title=action["button"],
               run_error=errors[0] if errors else None, extra_lines=extra)


if __name__ == "__main__":
    main()
