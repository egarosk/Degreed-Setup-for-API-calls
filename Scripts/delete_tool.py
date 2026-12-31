"""
General-purpose Degreed bulk deletion tool.

The user chooses what to delete, reads the input requirements, selects an
Excel/CSV file and then chooses which column holds the ID (and, for Content,
which column holds the content type).

Supported deletion types and endpoints (preserved from the previous script):
    - Pathways:    DELETE /pathways/{id}
    - Skill Plans: DELETE /skill-plans/{id}
    - Users:       DELETE /users/{id}
    - Content:     DELETE /content/{content-type}/{id}

Content types are accepted case-insensitively in singular or plural form:
    article(s), assessment(s), book(s), course(s), event(s), podcast(s),
    video(s), post(s), task(s).

Rows:
    - Every input row and column is kept, in order, in the results file.
    - Blank IDs are kept but not sent (status 'skipped').
    - Duplicate IDs (same delete URL) are sent once and the result is copied
      to every matching row; 'duplicate_of_row' shows which row was sent.
    - Requests are sent one at a time in a background thread so the window
      stays responsive.

Status values: success (2xx), not_found (404), failed, skipped.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from utils.api_request import api_request
from utils.api_errors import api_details
from utils.background_job import run_job_and_wait
from utils.column_picker import choose_columns
from utils.common import safe_str
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.table_io import (
    add_result_columns, pick_and_load_table, renamed_columns, save_table,
    spreadsheet_row_numbers, timestamped_output_path,
)
from utils.tool_setup import init_tool
from scheduler import setup_scheduler

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Delete Tool"

DELETE_TYPES = {
    "Pathways": "pathways",
    "Skill Plans": "skill-plans",
    "Content": "content",
    "Users": "users",
}

# Deletion types that need the user to type a confirmation word.
TYPED_CONFIRMATION_TYPES = {"Pathways", "Users"}
CONFIRMATION_WORD = "DELETE"

CONTENT_TYPE_ALIASES = {
    "article": "articles", "articles": "articles",
    "assessment": "assessments", "assessments": "assessments",
    "book": "books", "books": "books",
    "course": "courses", "courses": "courses",
    "event": "events", "events": "events",
    "podcast": "podcasts", "podcasts": "podcasts",
    "video": "videos", "videos": "videos",
    "post": "posts", "posts": "posts",
    "task": "tasks", "tasks": "tasks",
}

SUCCESS_STATUS_CODES = {200, 202, 204}

SUCCESS = "success"
NOT_FOUND = "not_found"
FAILED = "failed"
SKIPPED = "skipped"
NOT_PROCESSED = "not_processed"

ID_LABELS = {"Pathways": "Pathway", "Skill Plans": "Skill Plan", "Content": "Content",
             "Users": "User"}


def fields_for(delete_type):
    label = f"{ID_LABELS[delete_type]} Id"
    snake = ID_LABELS[delete_type].lower().replace(" ", "_")
    fields = [{"key": "id", "label": label,
               "hints": ["id", label, f"{snake}_id", f"{snake.replace('_', '-')}-id"]}]
    if delete_type == "Content":
        fields.append({"key": "content_type", "label": "Content Type",
                       "hints": ["content-type", "Content Type", "content_type",
                                 "Content Item Type"],
                       "help": "Singular or plural, e.g. Video / videos."})
    return fields


def normalise_content_type(raw_type):
    return CONTENT_TYPE_ALIASES.get(safe_str(raw_type).lower())


def new_result(status=NOT_PROCESSED, code="", reason="", url="", duplicate_of=""):
    return {"status": status, "api_status_code": code, "failure_reason": reason,
            "delete_url": url, "duplicate_of_row": duplicate_of}


def build_delete_url(api_base, delete_type, item_id, raw_content_type):
    """Return (url, None) or (None, (status, reason)) for a row that cannot be sent."""
    if not item_id:
        return None, (SKIPPED, "Blank id")
    if delete_type != "Content":
        return f"{api_base}/{DELETE_TYPES[delete_type]}/{item_id}", None

    if not raw_content_type:
        return None, (SKIPPED, "Blank content type")
    content_type = normalise_content_type(raw_content_type)
    if not content_type:
        valid = ", ".join(sorted(CONTENT_TYPE_ALIASES))
        return None, (FAILED, f"Unsupported content type '{raw_content_type}'. Accepted: {valid}")
    return f"{api_base}/content/{content_type}/{item_id}", None


def plan_requests(dataframe, column_map, delete_type, api_base, row_numbers):
    """
    Build per-row results for unsendable rows and a de-duplicated request list.

    Returns (results, requests) where requests is an ordered list of
    {"url", "positions": [row positions], "first_row": spreadsheet row}.
    """
    results = [new_result() for _ in range(len(dataframe))]
    requests_by_url = {}
    for position, (_, row) in enumerate(dataframe.iterrows()):
        item_id = safe_str(row[column_map["id"]])
        raw_type = safe_str(row[column_map["content_type"]]) if "content_type" in column_map else ""
        url, problem = build_delete_url(api_base, delete_type, item_id, raw_type)
        if problem:
            results[position] = new_result(problem[0], "N/A", problem[1])
            continue
        if url not in requests_by_url:
            requests_by_url[url] = {"url": url, "positions": [],
                                    "first_row": row_numbers[position]}
        requests_by_url[url]["positions"].append(position)
    return results, list(requests_by_url.values())


def send_one(url, token_manager):
    """DELETE one URL and return (status, code, reason)."""
    response = api_request(url=url, token_manager=token_manager, method="DELETE")
    code = response.get("Status")
    detail = " | ".join(api_details(response))
    if code in SUCCESS_STATUS_CODES:
        return SUCCESS, code, detail
    if code == 404:
        return NOT_FOUND, code, detail or "Not found (may already be deleted)"
    if code is None:
        return FAILED, "N/A", detail or "No response from API"
    return FAILED, code, detail or "No error detail returned"


def run_deletions(requests, token_manager, results, state):
    total = len(requests)
    for number, request in enumerate(requests, start=1):
        state["current"] = number
        state["label"] = f"Deleting {number} of {total}"
        try:
            status, code, reason = send_one(request["url"], token_manager)
        except Exception as exc:
            logger.exception("DELETE %s raised", request["url"])
            status, code, reason = FAILED, "N/A", f"API request exception: {exc}"
        for index, position in enumerate(request["positions"]):
            results[position] = new_result(
                status, code, reason, request["url"],
                request["first_row"] if index > 0 else "")


def choose_delete_type(parent):
    """Modal dropdown; returns the chosen deletion type or None."""
    selected = {"value": None}
    window = tk.Toplevel(parent)
    window.title(TOOL_NAME)
    window.resizable(False, False)
    window.transient(parent)
    window.grab_set()

    frame = ttk.Frame(window, padding=20)
    frame.grid(row=0, column=0, sticky="nsew")
    ttk.Label(frame, text="What would you like to delete?",
              font=("Segoe UI", 11, "bold")).grid(row=0, column=0, columnspan=2,
                                                  sticky="w", pady=(0, 12))
    variable = tk.StringVar(value="Pathways")
    combo = ttk.Combobox(frame, textvariable=variable, values=list(DELETE_TYPES),
                         state="readonly", width=28)
    combo.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 16))
    combo.focus_set()

    def confirm():
        selected["value"] = variable.get()
        window.destroy()

    ttk.Button(frame, text="Cancel", command=window.destroy).grid(row=2, column=0, sticky="w")
    ttk.Button(frame, text="Continue", command=confirm).grid(row=2, column=1, sticky="e")
    window.protocol("WM_DELETE_WINDOW", window.destroy)
    parent.wait_window(window)
    return selected["value"]


def confirm_deletion(parent, delete_type, environment, row_count, request_count):
    message = (
        f"You are about to permanently delete {request_count} {delete_type.lower()} "
        f"in the {environment} environment ({row_count} row(s) in the file).\n\n"
        "This cannot be undone. Continue?"
    )
    if not messagebox.askyesno("Confirm Permanent Deletion", message, icon="warning",
                               parent=parent):
        return False
    if delete_type not in TYPED_CONFIRMATION_TYPES:
        return True
    typed = simpledialog.askstring(
        "Type to Confirm",
        f"Type {CONFIRMATION_WORD} to delete {request_count} {delete_type.lower()}:",
        parent=parent,
    )
    if (typed or "").strip() != CONFIRMATION_WORD:
        messagebox.showinfo("Cancelled", "Nothing was deleted.", parent=parent)
        return False
    return True


def build_summary(delete_type, results, total_rows, output_rows, request_count):
    counts = {}
    for item in results:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    lines = [f"Deletion type: {delete_type}", "",
             f"Rows in file:        {total_rows}",
             f"Rows in output:      {output_rows}",
             f"All input rows kept: {'YES' if total_rows == output_rows else 'NO'}",
             f"Unique deletions requested: {request_count}", ""]
    for label in (SUCCESS, NOT_FOUND, FAILED, SKIPPED, NOT_PROCESSED):
        if counts.get(label):
            lines.append(f"{label}: {counts[label]} row(s)")
    return "\n".join(lines)


def main():
    root, environment, api_base = init_tool()
    if not environment:
        return
    base_path = get_onedrive_path()

    delete_type = choose_delete_type(root)
    if not delete_type:
        return
    fields = fields_for(delete_type)

    show_input_requirements(
        root,
        tool_name=f"{TOOL_NAME} - {delete_type}",
        accepted_formats=[".xlsx", ".csv"],
        required_columns=[field["label"] for field in fields],
        columns_chosen_in_tool=True,
        notes=[
            "Other columns are allowed and are kept unchanged.",
            "Rows with a blank ID are kept but nothing is sent for them.",
            "Duplicate IDs are deleted once; the result is copied to every matching row.",
            "Content types may be singular or plural (e.g. Video or videos)."
            if delete_type == "Content" else "Only the ID column is used.",
        ],
        output_changes=[
            "A results file with every original row and column, in the same order.",
            "Added columns: input_row, delete_url, status, api_status_code, "
            "failure_reason, duplicate_of_row.",
            "Existing columns with those names are kept; the new ones get _1, _2, ... added.",
            "A second file lists only rows that were not successful.",
        ],
    )

    file_path, dataframe = pick_and_load_table(
        root, os.path.join(base_path, "inputs"), f"Select {delete_type} deletion file")
    if dataframe is None:
        return
    if dataframe.empty:
        messagebox.showerror("Empty File", "The selected file contains no rows.", parent=root)
        return

    column_map = choose_columns(root, dataframe, fields, title=f"{TOOL_NAME} - {delete_type}",
                                intro="Choose which column in your file holds each value.")
    if not column_map:
        return

    row_numbers = spreadsheet_row_numbers(dataframe)
    results, requests = plan_requests(dataframe, column_map, delete_type, api_base, row_numbers)
    if not requests:
        messagebox.showinfo("Nothing to Delete", "No rows contain a usable ID.", parent=root)
        return

    if not confirm_deletion(root, delete_type, environment, len(dataframe), len(requests)):
        return

    try:
        scheduler, token_manager = setup_scheduler(environment=environment)
    except Exception as exc:
        messagebox.showerror("Startup Error",
                             f"Failed to initialise the API token manager:\n\n{exc}", parent=root)
        return

    try:
        job = run_job_and_wait(root, f"Deleting {delete_type}", len(requests),
                               lambda state: run_deletions(requests, token_manager, results, state))
    finally:
        # Scheduler created by this run (setup_scheduler makes a new one per call).
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            logger.warning("Scheduler shutdown failed", exc_info=True)

    output, names_used = add_result_columns(dataframe, {
        "input_row": row_numbers,
        "delete_url": [r["delete_url"] for r in results],
        "status": [r["status"] for r in results],
        "api_status_code": [r["api_status_code"] for r in results],
        "failure_reason": [r["failure_reason"] for r in results],
        "duplicate_of_row": [r["duplicate_of_row"] for r in results],
    })
    type_name = DELETE_TYPES[delete_type].replace("-", "_")
    all_path = save_table(root, output, timestamped_output_path(
        base_path, file_path, f"{type_name}_deletion_results"),
        added_columns=names_used.values())

    unsuccessful = [r["status"] != SUCCESS for r in results]
    failed_path = None
    if any(unsuccessful):
        failed_path = save_table(root, output[unsuccessful], timestamped_output_path(
            base_path, file_path, f"{type_name}_deletion_failed"),
            added_columns=names_used.values())

    summary = build_summary(delete_type, results, len(dataframe), len(output), len(requests))
    for note in renamed_columns(names_used):
        summary += f"\nNote: {note}"
    if job["error"]:
        summary += (f"\n\nAn unexpected error stopped processing early: {job['error']}\n"
                    "Rows marked 'not_processed' were not attempted.")
    summary += (f"\n\nAll results:\n{all_path}" if all_path
                else "\n\nTHE RESULTS FILE COULD NOT BE SAVED. Check the log before re-running.")
    if any(unsuccessful):
        summary += (f"\n\nUnsuccessful rows:\n{failed_path}" if failed_path
                    else "\n\nThe unsuccessful-rows file could not be saved.")

    show = messagebox.showwarning if (job["error"] or not all_path) else messagebox.showinfo
    show("Deletion Complete", summary, parent=root)


if __name__ == "__main__":
    main()
