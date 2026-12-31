"""
Bulk-remove content items from Degreed Pathway lessons.

Two removal scenarios (behaviour preserved from the previous scripts):
    1) The target is the lesson's only resource:
       Degreed will not delete the only resource directly, so the tool PATCHes
       a temporary placeholder in (replacing the target), then DELETEs the
       placeholder, retrying the DELETE with increasing delays.
    2) The lesson has other resources:
       The tool PATCHes the lesson's resource list with every resource except
       the target. PATCH replaces the whole list, so:
         - if any other resource lacks a content-id or type the row is REFUSED
           (that resource could not be sent back and would be lost);
         - after every PATCH the lesson is re-read and compared with what it
           should now contain. Anything missing is listed in 'needs_re_adding'
           with the API's error detail, so it can be put back.

Content type is not needed from the input: the type sent back to Degreed comes
from the lesson itself.

The removal itself is done by utils/pathway_content_removal.py, which Content
Clean Up Actions also uses, so both tools always remove content the same way.

URL check: before anything changes, the URL in the file is compared with the
URL Degreed holds for /content/{id}. Mismatched rows are skipped during the
main pass; at the end the user is told how many there were and may review and
approve them one by one. Approved rows are re-read from the lesson first.

Rows are processed sequentially (several rows can touch the same lesson, so
parallel PATCHes would overwrite each other).

Output: every input row and column, in the original order, plus result columns
(never overwriting existing columns), saved to <OneDrive>/outputs.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
from tkinter import messagebox

from utils.background_job import run_job_and_wait
from utils.column_picker import choose_columns
from utils.common import safe_str
from utils.content_url_check import get_content_url, review_url_mismatches
from utils.pathway_content_removal import (
    DELETED, DELETED_PLACEHOLDER_LEFT, FAILED, NEEDS_ATTENTION, NOT_PROCESSED, SKIPPED,
    new_result, remove_content,
)
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.table_io import (
    add_result_columns, is_blank_row, pick_and_load_table, renamed_columns,
    save_table, spreadsheet_row_numbers, timestamped_output_path,
)
from utils.tool_setup import init_tool
from scheduler import setup_scheduler

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Bulk Remove Pathway Content"

FIELDS = [
    {"key": "pathway_id", "label": "Pathway Id", "hints": ["Pathway Id", "pathway_id", "pathway-id"]},
    {"key": "section_id", "label": "Section Id", "hints": ["Section Id", "section_id", "section-id"]},
    {"key": "lesson_id", "label": "Lesson Id", "hints": ["Lesson Id", "lesson_id", "lesson-id"]},
    {"key": "content_id", "label": "Content Id (item to remove)",
     "hints": ["content_id", "Content Id", "content-id"]},
    {"key": "content_url", "label": "Content URL (safety check)",
     "hints": ["url", "Content URL", "ContentURL", "content_url"],
     "help": "Compared with the URL Degreed holds for this content before removal."},
]
ID_FIELDS = ["pathway_id", "section_id", "lesson_id", "content_id"]


# ── Small helpers ────────────────────────────────────────────────────────────

def read_row_fields(row, column_map):
    return {key: safe_str(row[column]) for key, column in column_map.items()}


# ── Processing passes ────────────────────────────────────────────────────────

def validate_fields(fields):
    """Return a reason string if a required ID is blank, else None."""
    labels = {field["key"]: field["label"] for field in FIELDS}
    missing = [labels[key] for key in ID_FIELDS if not fields[key]]
    return f"Missing value(s): {', '.join(missing)}" if missing else None


def scan_rows(dataframe, column_map, row_numbers, token_manager, base_url, results, state):
    """
    Main pass. URL-matching rows are processed immediately; mismatches are
    returned as pending items for review.
    """
    pending = []
    total = len(dataframe)
    for position, (_, row) in enumerate(dataframe.iterrows()):
        state["current"] = position + 1
        state["label"] = f"Row {position + 1} of {total}"

        if is_blank_row(row.values):
            results[position] = new_result(SKIPPED, "Blank row")
            continue

        fields = read_row_fields(row, column_map)
        problem = validate_fields(fields)
        if problem:
            results[position] = new_result(SKIPPED, problem)
            continue

        actual_url = get_content_url(fields["content_id"], token_manager, base_url)
        if actual_url is None:
            results[position] = new_result(
                SKIPPED, f"Could not fetch content details for {fields['content_id']}")
            continue

        if actual_url != fields["content_url"]:
            pending.append({"position": position, "row_number": row_numbers[position],
                            "fields": fields, "actual_url": actual_url})
            results[position] = new_result(SKIPPED, "URL mismatch (pending review)")
            continue

        try:
            results[position] = remove_content(fields, token_manager, base_url)
        except Exception as exc:
            logger.exception("Row %s failed unexpectedly", row_numbers[position])
            results[position] = new_result(
                NEEDS_ATTENTION, f"Unexpected error - check this lesson manually: {exc}")
    return pending


def mismatch_text(item):
    return (f"URL mismatch. File: {item['fields']['content_url']} | "
            f"Degreed: {item['actual_url']}")


def run_approved(approved, token_manager, base_url, results, state):
    """Second pass: remove URL-mismatched rows the user approved."""
    for number, item in enumerate(approved, start=1):
        state["current"] = number
        state["label"] = f"Approved override {number} of {len(approved)} (row {item['row_number']})"
        try:
            outcome = remove_content(item["fields"], token_manager, base_url)
        except Exception as exc:
            logger.exception("Override row %s failed unexpectedly", item["row_number"])
            outcome = new_result(NEEDS_ATTENTION,
                                 f"Unexpected error - check this lesson manually: {exc}")
        outcome["reason"] = f"URL override approved. {mismatch_text(item)} | {outcome['reason']}"
        results[item["position"]] = outcome


def describe_mismatch(item):
    fields = item["fields"]
    return (
        f"Spreadsheet row {item['row_number']}\n"
        f"Pathway {fields['pathway_id']}, Lesson {fields['lesson_id']}, "
        f"Content {fields['content_id']}\n\n"
        f"URL in file:\n{fields['content_url'] or '(blank)'}\n\n"
        f"URL in Degreed:\n{item['actual_url'] or '(blank)'}"
    )


def build_summary(results, total_rows, output_rows, overridden):
    counts = {}
    for item in results:
        counts[item["result"]] = counts.get(item["result"], 0) + 1
    lines = ["Processing complete.", "", f"Rows in file:        {total_rows}",
             f"Rows in output:      {output_rows}",
             f"All input rows kept: {'YES' if total_rows == output_rows else 'NO'}", ""]
    for label in (DELETED, DELETED_PLACEHOLDER_LEFT, NEEDS_ATTENTION, FAILED, SKIPPED,
                  NOT_PROCESSED):
        if counts.get(label):
            lines.append(f"{label}: {counts[label]}")
    if overridden:
        lines.append(f"  (URL overrides approved: {overridden})")
    if counts.get(NEEDS_ATTENTION):
        lines += ["", "IMPORTANT: 'Needs attention' rows may have lost other lesson content.",
                  "See the needs_re_adding and api_detail columns."]
    return "\n".join(lines)


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    root, environment, api_base = init_tool()
    if not environment:
        return
    base_path = get_onedrive_path()

    show_input_requirements(
        root,
        tool_name=TOOL_NAME,
        accepted_formats=[".xlsx", ".csv"],
        required_columns=[field["label"] for field in FIELDS],
        columns_chosen_in_tool=True,
        notes=[
            "Other columns are allowed and are kept unchanged.",
            "Content type is not needed - it is taken from the lesson itself.",
            "Rows with a blank ID are kept in the output but not processed.",
            "Rows whose URL does not match Degreed are skipped first; at the end you can "
            "review them one by one.",
            "A lesson containing a resource without an id/type is refused, not changed.",
            "Rows are processed one at a time.",
        ],
        output_changes=[
            "A results file with every original row and column, in the same order.",
            "Added columns: input_row, result, reason, api_detail, needs_re_adding.",
            "Existing columns with those names are kept; the new ones get _1, _2, ... added.",
            "needs_re_adding lists any other lesson content that a PATCH removed.",
        ],
    )

    file_path, dataframe = pick_and_load_table(
        root, os.path.join(base_path, "inputs"), "Select pathway content removal file")
    if dataframe is None:
        return
    if dataframe.empty:
        messagebox.showerror("Empty File", "The file contains no data rows.", parent=root)
        return

    column_map = choose_columns(
        root, dataframe, FIELDS, title=TOOL_NAME,
        intro="Choose which column in your file holds each value.")
    if not column_map:
        return

    total = len(dataframe)
    if not messagebox.askyesno(
        "Confirm",
        f"Tool: {TOOL_NAME}\nEnvironment: {environment}\n"
        f"File: {os.path.basename(file_path)}\nRows: {total}\n\n"
        "This will PATCH and DELETE pathway lesson resources.\nContinue?",
        icon="warning", parent=root,
    ):
        return

    try:
        scheduler, token_manager = setup_scheduler(environment=environment)
    except Exception as exc:
        messagebox.showerror("Startup Error",
                             f"Failed to initialise the API token manager:\n\n{exc}", parent=root)
        return

    row_numbers = spreadsheet_row_numbers(dataframe)
    results = [new_result() for _ in range(total)]
    approved = []
    errors = []
    try:
        scan = run_job_and_wait(
            root, f"{TOOL_NAME} - main pass", total,
            lambda state: scan_rows(dataframe, column_map, row_numbers, token_manager,
                                    api_base, results, state))
        if scan["error"]:
            errors.append(scan["error"])
        pending = scan["result"] or []

        approved, declined = review_url_mismatches(root, pending, describe_mismatch)
        for item in declined:
            results[item["position"]] = new_result(
                SKIPPED, "URL mismatch - not removed. " + mismatch_text(item))

        if approved:
            second = run_job_and_wait(
                root, f"{TOOL_NAME} - approved overrides", len(approved),
                lambda state: run_approved(approved, token_manager, api_base, results, state))
            if second["error"]:
                errors.append(second["error"])
    finally:
        # This scheduler was created by this tool run (setup_scheduler creates a
        # new one each call), so it is stopped here to avoid leaving token-refresh
        # threads running in the launcher.
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            logger.warning("Scheduler shutdown failed", exc_info=True)

    output, names_used = add_result_columns(dataframe, {
        "input_row": row_numbers,
        "result": [r["result"] for r in results],
        "reason": [r["reason"] for r in results],
        "api_detail": [r["api_detail"] for r in results],
        "needs_re_adding": [r["needs_re_adding"] for r in results],
    })
    saved_path = save_table(root, output, timestamped_output_path(
        base_path, file_path, "pathway_content_removal_results"),
        added_columns=names_used.values())

    summary = build_summary(results, total, len(output), len(approved))
    for note in renamed_columns(names_used):
        summary += f"\nNote: {note}"
    if errors:
        summary += ("\n\nAn unexpected error stopped processing early: "
                    f"{errors[0]}\nRows marked 'Not processed' were not attempted.")
    if saved_path:
        summary += f"\n\nResults saved to:\n{saved_path}"
    else:
        summary += "\n\nTHE RESULTS FILE COULD NOT BE SAVED. Check the log before re-running."

    show = messagebox.showwarning if (errors or not saved_path) else messagebox.showinfo
    show("Done", summary, parent=root)


if __name__ == "__main__":
    main()
