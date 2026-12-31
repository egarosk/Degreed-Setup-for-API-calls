"""
Per-row results for row-preserving WRITE tools (create / patch / add / remove).

Write tools often send one request per group of rows (for example one POST
per pathway built from many rows). This module keeps a result for EVERY input
row, so the output file is the user's original file plus result columns:
nothing is dropped, blank and duplicate rows included.

Result values:
    SUCCESS        the change was made
    PARTIAL        the main change was made but something requested was not
                   (reason says what)
    FAILED         the API request(s) failed or nothing could be resolved
    BLOCKED        not sent because the row (or another row of the same
                   item) failed validation
    SKIPPED        not part of the run (blank row, blank key column, ...)
    NOT_PROCESSED  the default; still set if the run stopped early, so you
                   can see exactly which rows were never attempted

Also here:
    group_rows       rows grouped by a key column, blank-key rows separated
    find_conflicts   different non-blank values for one item across rows
    first_value      the first non-blank value for one item across rows
    finish_run       add result columns, save, and show the summary
"""

import logging
from collections import Counter, OrderedDict

from tkinter import messagebox

from utils.common import safe_str
from utils.table_io import (
    add_result_columns,
    is_blank_row,
    renamed_columns,
    save_with_dialog,
    spreadsheet_row_numbers,
)

logger = logging.getLogger(__name__)

SUCCESS = "SUCCESS"
PARTIAL = "PARTIAL"
FAILED = "FAILED"
BLOCKED = "BLOCKED"
SKIPPED = "SKIPPED"
NOT_PROCESSED = "NOT_PROCESSED"

RESULT_ORDER = (SUCCESS, PARTIAL, FAILED, BLOCKED, SKIPPED, NOT_PROCESSED)
BASE_COLUMNS = ("result", "reason", "api_status_code", "api_detail")
MAX_ROWS_LISTED = 8


class RowResults:
    """One result dict per input row, in input order."""

    def __init__(self, dataframe, extra_columns=()):
        self.row_numbers = spreadsheet_row_numbers(dataframe)
        self.columns = [*BASE_COLUMNS, *extra_columns]
        self.rows = []
        for _ in range(len(dataframe)):
            row = {column: "" for column in self.columns}
            row["result"] = NOT_PROCESSED
            row["reason"] = "Not attempted (the run stopped before this row)"
            self.rows.append(row)

    def set(self, positions, **values):
        """Set values on every listed row position. Unknown column names raise."""
        unknown = [name for name in values if name not in self.columns]
        if unknown:
            raise KeyError(f"Unknown result column(s): {unknown}")
        for position in positions:
            self.rows[position].update(values)

    def counts(self):
        return Counter(row["result"] for row in self.rows)

    def as_columns(self):
        """{column: [value per row]} including input_row, for add_result_columns."""
        columns = {"input_row": list(self.row_numbers)}
        for column in self.columns:
            columns[column] = [row[column] for row in self.rows]
        return columns


# ── Grouping and validation helpers ──────────────────────────────────────────

def group_rows(dataframe, key_column):
    """
    Group row positions by the value in key_column (trimmed).

    Returns:
        (groups, blank_key_rows)
        groups:         OrderedDict key -> [row positions], first-seen order
        blank_key_rows: positions whose key is blank (nothing is dropped)
    """
    groups, blank_key_rows = OrderedDict(), []
    for position, value in enumerate(dataframe[key_column]):
        key = safe_str(value)
        if key:
            groups.setdefault(key, []).append(position)
        else:
            blank_key_rows.append(position)
    return groups, blank_key_rows


def describe_rows(positions, row_numbers):
    """'rows 2, 3, 7' (shortened when long)."""
    numbers = [str(row_numbers[position]) for position in positions]
    if len(numbers) > MAX_ROWS_LISTED:
        numbers = numbers[:MAX_ROWS_LISTED] + [f"... ({len(positions)} rows)"]
    return ("row " if len(positions) == 1 else "rows ") + ", ".join(numbers)


def skip_blank_key_rows(results, dataframe, positions, key_label):
    """Mark rows with a blank key as SKIPPED. Returns how many had other data."""
    with_data = 0
    for position in positions:
        if is_blank_row(dataframe.iloc[position].values):
            results.set([position], result=SKIPPED, reason="Blank row")
        else:
            with_data += 1
            results.set([position], result=SKIPPED,
                        reason=f"{key_label} is blank, so this row's data was not used")
    return with_data


def describe_blocked(blocked, noun="item(s)", limit=15):
    """Readable list of blocked items and their first few errors."""
    lines = []
    for title, errors in list(blocked.items())[:limit]:
        lines.append(f"'{title}':")
        lines += [f"  - {error}" for error in errors[:5]]
        if len(errors) > 5:
            lines.append(f"  - ...and {len(errors) - 5} more")
    if len(blocked) > limit:
        lines.append(f"...and {len(blocked) - limit} more {noun}")
    return "\n".join(lines)


def first_value(dataframe, positions, column, normalise=safe_str):
    """First non-blank (normalised) value of column across the rows, or ""."""
    for position in positions:
        value = normalise(dataframe.iloc[position][column])
        if value not in ("", None):
            return value
    return ""


def find_conflicts(dataframe, positions, columns, row_numbers, normalise=None):
    """
    Report columns that have more than one different non-blank value.

    normalise: optional {column: function} to compare parsed values (for
    example TRUE and true are the same boolean). Values are trimmed.

    Returns:
        list of messages, e.g. "'summary' differs: 'A' (row 2), 'B' (row 5)"
    """
    normalise = normalise or {}
    messages = []
    for column in columns:
        if column not in dataframe.columns:
            continue
        parse = normalise.get(column, safe_str)
        seen = OrderedDict()
        for position in positions:
            raw = safe_str(dataframe.iloc[position][column])
            if not raw:
                continue
            seen.setdefault(parse(raw), (raw, row_numbers[position]))
        if len(seen) > 1:
            listed = ", ".join(f"'{raw}' (row {row})" for raw, row in list(seen.values())[:4])
            messages.append(f"'{column}' has different values: {listed}")
    return messages


# ── Finishing ────────────────────────────────────────────────────────────────

def finish_run(parent, *, dataframe, results, input_path, base_path, suffix, title,
               run_error=None, extra_lines=()):
    """
    Add the result columns to the user's data, save it, and show a summary.

    The output keeps every input row and column; result columns are appended
    (a taken name gets _1, _2, ...). Returns the saved path, or None.
    """
    output, names_used = add_result_columns(dataframe, results.as_columns())
    saved_path, notes = save_with_dialog(
        parent, output, input_path, base_path,
        suffix=suffix, added_columns=names_used.values(),
    )

    counts = results.counts()
    retained = len(output) == len(dataframe)
    lines = [title, ""]
    lines += [f"{name}: {counts[name]}" for name in RESULT_ORDER if counts.get(name)]
    lines += list(extra_lines)
    lines += [
        "",
        f"Original rows: {len(dataframe)}",
        f"Output rows: {len(output)}",
        f"All input rows retained: {'YES' if retained else 'NO - CHECK OUTPUT'}",
    ]
    extra_notes = renamed_columns(names_used) + notes
    if extra_notes:
        lines += ["", *extra_notes]
    if run_error is not None:
        lines += [
            "",
            f"AN UNEXPECTED ERROR STOPPED THE RUN: {run_error}",
            "Rows marked NOT_PROCESSED were not attempted. Rows marked SUCCESS or "
            "PARTIAL were already changed in Degreed - check them before re-running.",
        ]
    if saved_path:
        lines += ["", f"Results saved to:\n{saved_path}"]
    else:
        lines += ["", "THE RESULTS FILE COULD NOT BE SAVED. Check the log before re-running."]

    problem = run_error is not None or not saved_path or not retained \
        or counts.get(FAILED) or counts.get(PARTIAL) or counts.get(NOT_PROCESSED)
    show = messagebox.showwarning if problem else messagebox.showinfo
    show("Done", "\n".join(lines), parent=parent)
    return saved_path
