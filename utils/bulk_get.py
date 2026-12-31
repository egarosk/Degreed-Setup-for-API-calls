"""
Shared, row-preserving workflow for ID-based GET lookup tools.

Used by tools that read an input file of IDs, call one GET endpoint per
unique ID, and add the results back onto the original rows.

This module owns the lookup workflow only:
    - ID normalisation, blank-ID counting and deduplication for API calls
    - concurrent requests (ThreadPoolExecutor) inside a background job so the
      window stays responsive, with a live progress bar
    - mapping each ID's result back onto every row with that ID
    - the save step (dialog, default-path fallback) and completion summary

File reading, adding columns and writing files are done by utils.table_io,
and the background thread/progress window by utils.background_job.

What the workflow guarantees:
    - Every cell is read as text. Values such as N/A, NA or null are kept as
      written, blank CSV lines are kept, and headers are never renamed.
    - Rows are never removed, reordered or merged. Duplicate and blank-ID
      rows stay in the output. Blank IDs are not sent to the API.
    - Existing columns are never overwritten. A clashing new column is saved
      as <name>_1, <name>_2, ...
    - The user's own data is never changed when saving. For .xlsx, characters
      Excel cannot store are removed from the added columns only; if the
      user's columns contain any, the user is asked and can save as CSV.
    - A lookup that raises an exception is recorded with the tool's own
      failure values instead of being lost.
    - If the user cancels the save dialog the results are saved to the
      default outputs path, and the user is told where.

Each tool supplies only the endpoint-specific parts: the required columns,
a fetch function for one ID, the parser/index builder, and its output columns.
"""

import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd
from tkinter import messagebox

from utils.background_job import run_job_and_wait
from utils.table_io import (
    choose_save_path,
    match_columns,
    pick_and_load_table,
    save_table,
    timestamped_output_path,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_WORKERS = 5
RECOVERY_MARKER = "_RECOVERY_"  # table_io.save_table puts this in recovery file names


# ----------------------------------------------------------------------
# IDs
# ----------------------------------------------------------------------

def normalise_id(value):
    """Return an ID as a trimmed string. Blanks and NaN become ''."""
    if value is None or pd.isna(value):
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def unique_ids(series):
    """Return unique non-blank IDs in first-seen order. Does not touch the DataFrame."""
    return list(dict.fromkeys(item for item in series.map(normalise_id) if item))


def count_blank_ids(series):
    """Count rows whose ID is blank. These rows are kept but not looked up."""
    return int((series.map(normalise_id) == "").sum())


# ----------------------------------------------------------------------
# Input
# ----------------------------------------------------------------------

def load_input(parent, base_path, required_columns, *, title="Select input file"):
    """
    Ask for a .csv/.xlsx file, load it as text and find the required columns.

    Required columns match exactly, or after trimming surrounding spaces.
    The file's headers are not changed.

    Returns:
        (file_path, DataFrame, columns) where columns maps each required name
        to the actual header in the file, or (None, None, None) if cancelled
        or invalid (an error has already been shown).
    """
    file_path, df = pick_and_load_table(parent, os.path.join(base_path, "inputs"), title)
    if df is None:
        return None, None, None

    columns, problems = match_columns(df.columns, required_columns)
    if problems:
        messagebox.showerror(
            "Missing Columns",
            "The file does not have the required columns:\n\n" + "\n".join(problems),
            parent=parent,
        )
        return None, None, None

    if df.empty:
        messagebox.showerror("Empty File", "The selected file contains no rows.", parent=parent)
        return None, None, None

    return file_path, df, columns


# ----------------------------------------------------------------------
# Lookups
# ----------------------------------------------------------------------

def run_lookups(root, ids, fetch_one, *, title, failure_result,
                max_workers=DEFAULT_MAX_WORKERS):
    """
    Run fetch_one for every ID concurrently, behind a progress window.

    Blocks until finished while keeping Tkinter responsive (see
    utils.background_job). Does not quit/destroy root and does not touch the
    scheduler, so it works both standalone and from Main_menu.

    Args:
        ids:            Unique IDs to look up.
        fetch_one:      Function taking one ID and returning a dict of results.
        failure_result: Dict used for an ID whose fetch raised an exception or
                        did not return a dict. fetch_one can also return an
                        equal dict itself to report an API failure.
        max_workers:    Concurrent requests.

    Returns:
        (results, failed_ids) - results maps every ID to its dict.
        (None, None) if the run stopped unexpectedly (an error has been shown
        and nothing should be saved).
    """
    total = len(ids)

    def safe_fetch(item_id):
        try:
            value = fetch_one(item_id)
            if not isinstance(value, dict):
                raise TypeError("Lookup function did not return a dict.")
            return value, value == failure_result
        except Exception:
            logger.exception("Lookup failed for ID %s", item_id)
            return dict(failure_result), True

    def job(state):
        results, failed = {}, set()
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {executor.submit(safe_fetch, item_id): item_id for item_id in ids}
            for completed, future in enumerate(as_completed(futures), start=1):
                item_id = futures[future]
                value, is_failure = future.result()
                results[item_id] = value
                if is_failure:
                    failed.add(item_id)
                state["current"] = completed
                state["label"] = f"Processed {completed} of {total}\nID: {item_id}"
        return results, failed

    state = run_job_and_wait(root, title, total, job)
    if state["error"] is not None:
        messagebox.showerror(
            "Error",
            f"An unexpected error stopped the lookups:\n\n{state['error']}\n\n"
            "No output file has been written.",
            parent=root,
        )
        return None, None
    return state["result"]


def results_to_columns(id_series, results, output_columns):
    """
    Turn per-ID results into one list of values per output column.

    Every row with a given ID gets that ID's values. Rows with a blank ID
    get blank values. The lists line up with the rows of id_series.

    Returns:
        {column: [value per row]} ready for table_io.add_result_columns.
    """
    ids = [normalise_id(value) for value in id_series]
    return {
        column: [results.get(item_id, {}).get(column, "") if item_id else "" for item_id in ids]
        for column in output_columns
    }


# ----------------------------------------------------------------------
# Output
# ----------------------------------------------------------------------

def save_output(parent, output, input_path, base_path, *, suffix, added_columns):
    """
    Ask where to save, then write .xlsx, or .csv as utf-8-sig.

    The suggested name is <input name>_<suffix>_<timestamp> in <base>/outputs
    with the input's extension. If the dialog is cancelled, that default path
    is used. A locked file can be retried; giving up writes a recovery copy.

    added_columns: the columns the tool added (names_used.values() from
    table_io.add_result_columns). Only these may be cleaned for .xlsx.

    Returns:
        (saved_path, notes) - saved_path is None if nothing could be saved
        (an error has been shown). notes are lines for the completion summary.
    """
    extension = ".csv" if input_path.lower().endswith(".csv") else ".xlsx"
    default_path = timestamped_output_path(base_path, input_path, suffix, extension)
    path, used_default = choose_save_path(parent, default_path)

    saved_path = save_table(parent, output, path, added_columns=list(added_columns))
    if saved_path is None:
        messagebox.showerror(
            "Save Failed",
            "The results could not be saved anywhere. Check the log before re-running.\n\n"
            f"Path attempted:\n{path}",
            parent=parent,
        )
        return None, []

    notes = []
    if used_default:
        notes.append("No save location was chosen, so the default location was used.")
    if RECOVERY_MARKER in os.path.basename(saved_path):
        notes.append("The chosen file could not be written, so a RECOVERY copy was saved instead.")
    elif os.path.splitext(saved_path)[1].lower() != os.path.splitext(path)[1].lower():
        notes.append("Saved as CSV instead of .xlsx so your data is kept exactly "
                     "(it contains characters Excel cannot store).")
    return saved_path, notes


def show_completion_summary(parent, *, original_rows, output_rows, unique_total,
                            failed_total, save_path, extra_lines=(), notes=()):
    """Show results, including a check that no rows were lost."""
    retained = "YES" if original_rows == output_rows else "NO - CHECK OUTPUT"
    lines = [
        "Processing complete!",
        "",
        f"Unique IDs looked up: {unique_total}",
        f"Succeeded: {unique_total - failed_total}",
        f"Failed: {failed_total}",
        *extra_lines,
        "",
        f"Original rows: {original_rows}",
        f"Output rows: {output_rows}",
        f"All input rows retained: {retained}",
    ]
    if notes:
        lines += ["", *notes]
    lines += ["", f"Saved to:\n{save_path}"]
    show = messagebox.showinfo if original_rows == output_rows else messagebox.showwarning
    show("Done", "\n".join(lines), parent=parent)
