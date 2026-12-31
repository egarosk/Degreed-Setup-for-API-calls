import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging

import pandas as pd
from tkinter import messagebox

from utils.common import safe_str
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.root_utils import get_root
from utils.table_io import load_table_with_columns, save_and_report

"""
Build a new pathway file: content columns from File 1 plus the matching
pathway_id from a reference file (File 2), matched on pathway_title.

This deliberately builds a NEW file (not a copy of File 1):
    - Output columns: pathway_title, pathway_id, section_title, lesson_title,
      resource_id, resource_type. Other File 1 columns are not carried over.
    - File 1 rows that are blank in all five content columns are left out.
    - Values are trimmed.
Both are stated in the requirements popup and the summary counts them.

Matching is trimmed but case-sensitive. If the reference file has the same
title more than once, the first row with a pathway_id is used; titles whose
duplicates have DIFFERENT pathway_ids are listed in the summary.

Reference rows with a blank pathway_id are not used (previously they counted
as a match and gave a blank pathway_id).
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Build Patch File"

F1_CARRY_COLUMNS = ["pathway_title", "section_title", "lesson_title",
                    "resource_id", "resource_type"]
F2_REQUIRED_COLUMNS = ["pathway_title", "pathway_id"]
OUTPUT_COLUMNS = ["pathway_title", "pathway_id", "section_title", "lesson_title",
                  "resource_id", "resource_type"]
MAX_LISTED = 10


def build_pathway_id_index(reference_df, columns):
    """
    Returns:
        (pathway_id_by_title, conflicting_titles, blank_id_titles)
        pathway_id_by_title: trimmed title -> first non-blank pathway_id
        conflicting_titles:  titles with more than one different pathway_id
        blank_id_titles:     titles that only ever had a blank pathway_id
    """
    ids_by_title = {}
    for title_value, id_value in zip(reference_df[columns["pathway_title"]],
                                     reference_df[columns["pathway_id"]]):
        title = safe_str(title_value)
        if title:
            ids_by_title.setdefault(title, []).append(safe_str(id_value))

    pathway_id_by_title, conflicting, blank_only = {}, [], []
    for title, ids in ids_by_title.items():
        non_blank = list(dict.fromkeys(i for i in ids if i))
        if not non_blank:
            blank_only.append(title)
            continue
        pathway_id_by_title[title] = non_blank[0]
        if len(non_blank) > 1:
            conflicting.append(title)
    return pathway_id_by_title, conflicting, blank_only


def build_pathway_file(content_df, columns, pathway_id_by_title):
    """
    Returns:
        (built_df, dropped_rows, matched, unmatched_titles)
    """
    rows, dropped, matched, unmatched = [], 0, 0, []
    for position in range(len(content_df)):
        values = {name: safe_str(content_df.iloc[position][columns[name]])
                  for name in F1_CARRY_COLUMNS}
        if not any(values.values()):
            dropped += 1
            continue
        pathway_id = pathway_id_by_title.get(values["pathway_title"], "") \
            if values["pathway_title"] else ""
        if pathway_id:
            matched += 1
        elif values["pathway_title"] and values["pathway_title"] not in unmatched:
            unmatched.append(values["pathway_title"])
        rows.append({**values, "pathway_id": pathway_id})
    return pd.DataFrame(rows, columns=OUTPUT_COLUMNS), dropped, matched, unmatched


def listed(items):
    shown = "".join(f"\n  - {item}" for item in items[:MAX_LISTED])
    if len(items) > MAX_LISTED:
        shown += f"\n  ...and {len(items) - MAX_LISTED} more"
    return shown


def main():
    root = get_root()
    base_path = get_onedrive_path()

    show_input_requirements(
        root,
        tool_name=f"{TOOL_NAME} - File 1 (pathway content file)",
        accepted_formats=[".xlsx", ".csv"],
        required_columns=F1_CARRY_COLUMNS,
        notes=[
            "This builds a NEW file. Only the five columns above are carried over; "
            "other columns are not included.",
            "Rows that are blank in all five columns are left out.",
            "Values are trimmed.",
            "You will choose the reference file (File 2) next.",
        ],
        output_changes=["Columns: " + ", ".join(OUTPUT_COLUMNS)],
    )
    content_path, content_df, f1_columns, _ = load_table_with_columns(
        root, base_path, F1_CARRY_COLUMNS, title="Select the PATHWAY CONTENT file (File 1)")
    if content_df is None:
        return

    show_input_requirements(
        root,
        tool_name=f"{TOOL_NAME} - File 2 (pathway reference file)",
        accepted_formats=[".xlsx", ".csv"],
        required_columns=F2_REQUIRED_COLUMNS,
        notes=[
            "pathway_title is matched exactly (trimmed, case-sensitive).",
            "If a title appears more than once, the first non-blank pathway_id is used.",
            "Rows with a blank pathway_id are not used.",
        ],
    )
    reference_path, reference_df, f2_columns, _ = load_table_with_columns(
        root, base_path, F2_REQUIRED_COLUMNS, title="Select the PATHWAY REFERENCE file (File 2)")
    if reference_df is None:
        return

    if not messagebox.askyesno(
        "Confirm",
        f"Content file:\n{os.path.basename(content_path)} ({len(content_df)} rows)\n\n"
        f"Reference file:\n{os.path.basename(reference_path)}\n\n"
        "This builds a new file with the five content columns plus pathway_id. "
        "Other columns and fully blank rows are not included. Continue?",
        parent=root,
    ):
        return

    pathway_id_by_title, conflicting, blank_only = build_pathway_id_index(reference_df, f2_columns)
    built_df, dropped, matched, unmatched = build_pathway_file(
        content_df, f1_columns, pathway_id_by_title)

    lines = [
        f"Input rows: {len(content_df)}",
        f"Blank rows left out: {dropped}",
        f"Rows written: {len(built_df)}",
        f"Rows with a pathway_id: {matched}",
        f"Rows without a pathway_id: {len(built_df) - matched}",
    ]
    if unmatched:
        lines.append("\nUnmatched pathway_title(s):" + listed(unmatched))
    if conflicting:
        lines.append("\nTitles with DIFFERENT pathway_ids in the reference (first used):"
                     + listed(conflicting))
    if blank_only:
        lines.append("\nTitles in the reference with only a blank pathway_id:" + listed(blank_only))

    save_and_report(
        root, built_df, content_path, base_path, suffix="with_pathway_id",
        added_columns=["pathway_id"], title=TOOL_NAME, lines=lines,
    )


if __name__ == "__main__":
    main()
