import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
import tkinter as tk
from tkinter import messagebox, ttk

from utils.common import safe_str
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.root_utils import get_root
from utils.row_results import group_rows
from utils.table_io import (
    add_result_columns, load_table_with_columns, plan_result_column_names, renamed_columns,
    save_and_report,
)

"""
Match two files on a chosen column from each.

Workflow:
    - User selects File 1 and File 2 (both with header rows).
    - User picks the match column from each file.
    - User picks which File 1 columns to keep and which File 2 columns to add.
    - Output contains ALL File 1 rows, in order (blank and duplicate rows
      included), with the selected File 1 columns, the selected File 2
      columns from the matching File 2 row, and:
          match_status    matched / no match / blank key
          file2_matches   how many File 2 rows had that key (first one used)

Matching is trimmed but case-sensitive. If File 2 has duplicate keys the
first File 2 row is used and file2_matches shows the count.

File 1 columns you do not select are deliberately left out of the output.
Any output name that is already taken gets _1, _2, ... (nothing is
overwritten).
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Match Files On Columns"

MATCH_STATUS_COL = "match_status"
MATCH_COUNT_COL = "file2_matches"
STATUS_MATCHED = "matched"
STATUS_NO_MATCH = "no match"
STATUS_BLANK_KEY = "blank key"


# ── Column selection dialogs ─────────────────────────────────────────────────

def choose_match_column(columns, file_label, parent):
    """
    Present a dropdown for the user to choose the single match column.

    Returns:
        str: the chosen column name, or None if cancelled.
    """
    dialog = tk.Toplevel(parent)
    dialog.title(f"Match column — {file_label}")
    dialog.transient(parent)
    dialog.grab_set()

    tk.Label(
        dialog,
        text=f"Select the column to MATCH ON in the {file_label}:",
        padx=12, pady=8,
    ).pack()

    choice = tk.StringVar(value=columns[0] if columns else "")
    combo = ttk.Combobox(
        dialog, textvariable=choice, values=list(columns),
        state="readonly", width=40,
    )
    combo.pack(padx=12, pady=8)

    result = {"value": None}

    def on_ok():
        result["value"] = choice.get()
        dialog.destroy()

    def on_cancel():
        result["value"] = None
        dialog.destroy()

    btns = tk.Frame(dialog)
    btns.pack(pady=8)
    tk.Button(btns, text="OK", width=10, command=on_ok).pack(side="left", padx=6)
    tk.Button(btns, text="Cancel", width=10, command=on_cancel).pack(side="left", padx=6)

    dialog.wait_window()
    return result["value"]


def choose_columns_multi(columns, file_label, parent, preselect_all=True):
    """
    Present a multi-select listbox for choosing which columns to include.

    Returns:
        list[str]: chosen column names (possibly empty), or None if cancelled.
    """
    dialog = tk.Toplevel(parent)
    dialog.title(f"Include columns — {file_label}")
    dialog.transient(parent)
    dialog.grab_set()

    tk.Label(
        dialog,
        text=f"Select the columns to INCLUDE from the {file_label}\n"
             "(Ctrl/Shift-click for multiple):",
        padx=12, pady=8,
    ).pack()

    frame = tk.Frame(dialog)
    frame.pack(padx=12, pady=4, fill="both", expand=True)

    scrollbar = tk.Scrollbar(frame, orient="vertical")
    listbox = tk.Listbox(
        frame, selectmode="extended", width=45, height=12,
        yscrollcommand=scrollbar.set,
    )
    scrollbar.config(command=listbox.yview)
    scrollbar.pack(side="right", fill="y")
    listbox.pack(side="left", fill="both", expand=True)

    col_list = list(columns)
    for col in col_list:
        listbox.insert("end", col)

    if preselect_all:
        listbox.select_set(0, "end")

    result = {"value": None}

    def on_ok():
        result["value"] = [col_list[i] for i in listbox.curselection()]
        dialog.destroy()

    def on_cancel():
        result["value"] = None
        dialog.destroy()

    btns = tk.Frame(dialog)
    btns.pack(pady=8)
    tk.Button(btns, text="OK", width=10, command=on_ok).pack(side="left", padx=6)
    tk.Button(btns, text="Cancel", width=10, command=on_cancel).pack(side="left", padx=6)

    dialog.wait_window()
    return result["value"]


# ── Matching ─────────────────────────────────────────────────────────────────

def build_output(file1_df, file2_df, f1_match_col, f2_match_col,
                 f1_include_cols, f2_include_cols):
    """
    Build the output: every File 1 row with the selected File 1 columns, then
    the selected File 2 columns and the status columns appended with
    table_io.add_result_columns (so a taken name gets _1, _2, ...).

    Returns:
        (output_df, names_used, counts)
    """
    f2_groups, _ = group_rows(file2_df, f2_match_col)

    new_columns = {col: [] for col in f2_include_cols}
    new_columns[MATCH_STATUS_COL] = []
    new_columns[MATCH_COUNT_COL] = []
    counts = {STATUS_MATCHED: 0, STATUS_NO_MATCH: 0, STATUS_BLANK_KEY: 0, "multiple": 0}

    for value in file1_df[f1_match_col]:
        key = safe_str(value)
        positions = f2_groups.get(key, []) if key else []
        if positions:
            f2_row = file2_df.iloc[positions[0]]
            for col in f2_include_cols:
                new_columns[col].append(f2_row[col])
            status = STATUS_MATCHED
            if len(positions) > 1:
                counts["multiple"] += 1
        else:
            for col in f2_include_cols:
                new_columns[col].append("")
            status = STATUS_NO_MATCH if key else STATUS_BLANK_KEY
        counts[status] += 1
        new_columns[MATCH_STATUS_COL].append(status)
        new_columns[MATCH_COUNT_COL].append(len(positions) if key else "")

    base = file1_df[list(f1_include_cols)]
    output, names_used = add_result_columns(base, new_columns)
    return output, names_used, counts


# ── Main ─────────────────────────────────────────────────────────────────────

def main(root=None):
    if root is None:
        root = get_root()
    base_path = get_onedrive_path()

    show_input_requirements(
        root,
        tool_name=f"{TOOL_NAME} - File 1",
        accepted_formats=[".xlsx", ".csv"],
        notes=[
            "Any columns. You choose the match column and which columns to keep "
            "after loading both files.",
            "Every File 1 row is kept, in the same order (blank and duplicate rows too).",
            "File 1 columns you do NOT select are left out of the output.",
            "You will choose File 2 next.",
        ],
        output_changes=[
            "Selected File 1 columns, then the selected File 2 columns, then "
            f"{MATCH_STATUS_COL} and {MATCH_COUNT_COL}.",
            "A name that is already taken gets _1, _2, ...",
        ],
    )
    file1_path, file1_df, _, _ = load_table_with_columns(
        root, base_path, [], title="Select the FIRST file (File 1)")
    if file1_df is None:
        return

    show_input_requirements(
        root,
        tool_name=f"{TOOL_NAME} - File 2",
        accepted_formats=[".xlsx", ".csv"],
        notes=[
            "Any columns. Matching is trimmed but case-sensitive.",
            "If several File 2 rows have the same key, the first is used and "
            f"{MATCH_COUNT_COL} shows how many there were.",
            "File 2 rows with a blank key are ignored.",
        ],
    )
    file2_path, file2_df, _, _ = load_table_with_columns(
        root, base_path, [], title="Select the SECOND file (File 2)")
    if file2_df is None:
        return

    f1_match_col = choose_match_column(list(file1_df.columns), "File 1", root)
    if not f1_match_col:
        return
    f2_match_col = choose_match_column(list(file2_df.columns), "File 2", root)
    if not f2_match_col:
        return

    f1_include_cols = choose_columns_multi(list(file1_df.columns), "File 1", root,
                                           preselect_all=True)
    if f1_include_cols is None:
        return
    if f1_match_col not in f1_include_cols:  # always keep the File 1 match column
        f1_include_cols = [f1_match_col] + f1_include_cols

    f2_include_cols = choose_columns_multi(list(file2_df.columns), "File 2", root,
                                           preselect_all=False)
    if f2_include_cols is None:
        return

    left_out = [str(c) for c in file1_df.columns if c not in f1_include_cols]
    planned = plan_result_column_names(
        f1_include_cols, [*f2_include_cols, MATCH_STATUS_COL, MATCH_COUNT_COL])
    renamed = renamed_columns(planned)
    notes = ""
    if left_out:
        notes += "\n\nFile 1 columns NOT included:\n" + ", ".join(left_out)
    if renamed:
        notes += "\n\nRenamed to avoid overwriting:\n" + "\n".join(renamed)

    if not messagebox.askyesno(
        "Confirm",
        f"File 1:\n{os.path.basename(file1_path)}\n  match on: {f1_match_col}\n\n"
        f"File 2:\n{os.path.basename(file2_path)}\n  match on: {f2_match_col}\n\n"
        f"Output will contain all {len(file1_df)} File 1 rows.{notes}\n\nContinue?",
        parent=root,
    ):
        return

    output, names_used, counts = build_output(
        file1_df, file2_df, f1_match_col, f2_match_col, f1_include_cols, f2_include_cols)
    save_and_report(
        root, output, file1_path, base_path, suffix="matched",
        added_columns=names_used.values(), title=TOOL_NAME,
        original_rows=len(file1_df),
        lines=[
            f"Matched: {counts[STATUS_MATCHED]}",
            f"No match: {counts[STATUS_NO_MATCH]}",
            f"Blank key: {counts[STATUS_BLANK_KEY]}",
            f"Rows where several File 2 rows matched (first used): {counts['multiple']}",
            *(f"Note: {note}" for note in renamed),
        ],
    )


if __name__ == "__main__":
    main()
