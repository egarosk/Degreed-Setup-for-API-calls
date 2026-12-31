import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging

from tkinter import messagebox

from utils.common import safe_str
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.root_utils import get_root
from utils.table_io import (
    add_result_columns, load_table_with_columns, plan_result_column_names, renamed_columns,
    save_and_report,
)

"""
Resolve resource_id values in a pathway creation file using a content file.

For each File 1 row:
    - resource_id == "open sesame content":
        find a File 2 row with provider == "OpenSesame" and title equal to
        File 1 lesson_title (trimmed, case-sensitive).
    - any other non-blank resource_id:
        find File 2 rows whose external-id CONTAINS the resource_id.

When exactly one Degreed id is found, File 1's resource_id is OVERWRITTEN
with it (so the file can go straight into Create Pathways). Otherwise
resource_id is left exactly as it was:
    NOT_FOUND   nothing matched
    AMBIGUOUS   more than one different Degreed id matched (previously the
                first was used silently; a wrong id is worse than none)

Every row and column is kept. Added columns record what happened:
    original_resource_id   the value before this tool ran
    resolve_status         RESOLVED_OPENSESAME, RESOLVED_EXTERNAL_ID,
                           NOT_FOUND, AMBIGUOUS, BLANK
    resolve_note           which ids matched, for AMBIGUOUS rows
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Resolve Resource IDs"

OPEN_SESAME_MARKER = "open sesame content"
OPEN_SESAME_PROVIDER = "OpenSesame"

F1_LESSON_TITLE_COL = "lesson_title"
F1_RESOURCE_ID_COL = "resource_id"
F2_ID_COL = "id"
F2_EXTERNAL_ID_COL = "external-id"
F2_TITLE_COL = "title"
F2_PROVIDER_COL = "provider"

F1_REQUIRED_COLUMNS = [F1_LESSON_TITLE_COL, F1_RESOURCE_ID_COL]
F2_REQUIRED_COLUMNS = [F2_ID_COL, F2_EXTERNAL_ID_COL, F2_TITLE_COL, F2_PROVIDER_COL]

RESOLVED_OPENSESAME = "RESOLVED_OPENSESAME"
RESOLVED_EXTERNAL_ID = "RESOLVED_EXTERNAL_ID"
NOT_FOUND = "NOT_FOUND"
AMBIGUOUS = "AMBIGUOUS"
BLANK = "BLANK"
STATUS_ORDER = (RESOLVED_OPENSESAME, RESOLVED_EXTERNAL_ID, NOT_FOUND, AMBIGUOUS, BLANK)
ADDED_COLUMNS = ["original_resource_id", "resolve_status", "resolve_note"]
MAX_IDS_IN_NOTE = 5


def build_lookup_indexes(content_df, columns):
    """
    Returns:
        (opensesame_ids_by_title, external_pairs)
        opensesame_ids_by_title: trimmed title -> [distinct ids] (OpenSesame rows)
        external_pairs: [(trimmed external-id, id)] in File 2 order
    Rows with a blank id are ignored.
    """
    opensesame, external_pairs = {}, []
    for position in range(len(content_df)):
        row = content_df.iloc[position]
        row_id = safe_str(row[columns[F2_ID_COL]])
        if not row_id:
            continue
        external_id = safe_str(row[columns[F2_EXTERNAL_ID_COL]])
        title = safe_str(row[columns[F2_TITLE_COL]])
        provider = safe_str(row[columns[F2_PROVIDER_COL]])
        if external_id:
            external_pairs.append((external_id, row_id))
        if provider == OPEN_SESAME_PROVIDER and title:
            ids = opensesame.setdefault(title, [])
            if row_id not in ids:
                ids.append(row_id)
    return opensesame, external_pairs


def find_by_contains(resource_id, external_pairs):
    """Distinct File 2 ids whose external-id contains resource_id, in File 2 order."""
    ids = []
    for external_id, row_id in external_pairs:
        if resource_id in external_id and row_id not in ids:
            ids.append(row_id)
    return ids


def resolve_row(resource_id, lesson_title, opensesame, external_pairs):
    """(new_id or None, status, note) for one row."""
    if not resource_id:
        return None, BLANK, ""
    if resource_id == OPEN_SESAME_MARKER:
        ids, resolved_status = opensesame.get(lesson_title, []), RESOLVED_OPENSESAME
    else:
        ids, resolved_status = find_by_contains(resource_id, external_pairs), RESOLVED_EXTERNAL_ID
    if not ids:
        return None, NOT_FOUND, ""
    if len(ids) > 1:
        shown = ", ".join(ids[:MAX_IDS_IN_NOTE])
        more = f" (+{len(ids) - MAX_IDS_IN_NOTE} more)" if len(ids) > MAX_IDS_IN_NOTE else ""
        return None, AMBIGUOUS, f"{len(ids)} Degreed ids matched: {shown}{more}"
    return ids[0], resolved_status, ""


def resolve_resource_ids(pathway_df, columns, opensesame, external_pairs):
    """
    Returns:
        (updated_df, new_columns, counts) - updated_df is a copy of File 1 with
        resolved resource_ids overwritten; nothing else in it is changed.
    """
    updated = pathway_df.copy()
    id_header = columns[F1_RESOURCE_ID_COL]
    id_position = list(updated.columns).index(id_header)
    new_columns = {name: [] for name in ADDED_COLUMNS}
    counts = {status: 0 for status in STATUS_ORDER}

    for position in range(len(updated)):
        original = updated.iat[position, id_position]
        lesson_title = safe_str(updated.iloc[position][columns[F1_LESSON_TITLE_COL]])
        new_id, status, note = resolve_row(safe_str(original), lesson_title,
                                           opensesame, external_pairs)
        if new_id is not None:
            updated.iat[position, id_position] = new_id
        counts[status] += 1
        new_columns["original_resource_id"].append(original)
        new_columns["resolve_status"].append(status)
        new_columns["resolve_note"].append(note)
    return updated, new_columns, counts


def main():
    root = get_root()
    base_path = get_onedrive_path()

    show_input_requirements(
        root,
        tool_name=f"{TOOL_NAME} - File 1 (pathway creation file)",
        accepted_formats=[".xlsx", ".csv"],
        required_columns=F1_REQUIRED_COLUMNS,
        notes=[
            f"resource_id '{OPEN_SESAME_MARKER}' is looked up by lesson_title among "
            "OpenSesame content. Any other resource_id is looked up inside external-id.",
            "When exactly one Degreed id is found, resource_id is OVERWRITTEN with it.",
            "If nothing or more than one id matches, resource_id is left unchanged.",
            "Every row and column is kept. You will choose the content file next.",
        ],
        output_changes=[
            "resource_id updated where resolved.",
            "Added columns: " + ", ".join(ADDED_COLUMNS) + " (a name already in the file "
            "gets _1, _2, ...).",
        ],
    )
    pathway_path, pathway_df, f1_columns, _ = load_table_with_columns(
        root, base_path, F1_REQUIRED_COLUMNS, title="Select the PATHWAY CREATION file (File 1)")
    if pathway_df is None:
        return

    show_input_requirements(
        root,
        tool_name=f"{TOOL_NAME} - File 2 (content file)",
        accepted_formats=[".xlsx", ".csv"],
        required_columns=F2_REQUIRED_COLUMNS,
        notes=["Rows with a blank id are ignored.",
               "Comparisons are trimmed and case-sensitive."],
    )
    content_path, content_df, f2_columns, _ = load_table_with_columns(
        root, base_path, F2_REQUIRED_COLUMNS, title="Select the CONTENT file (File 2)")
    if content_df is None:
        return

    renamed = renamed_columns(plan_result_column_names(pathway_df.columns, ADDED_COLUMNS))
    rename_note = ("\n\nAlready in File 1 (kept as-is):\n" + "\n".join(renamed)) if renamed else ""
    if not messagebox.askyesno(
        "Confirm",
        f"Pathway file:\n{os.path.basename(pathway_path)} ({len(pathway_df)} rows)\n\n"
        f"Content file:\n{os.path.basename(content_path)}\n\n"
        "resource_id will be overwritten where exactly one Degreed id is found."
        f"{rename_note}\n\nContinue?",
        parent=root,
    ):
        return

    opensesame, external_pairs = build_lookup_indexes(content_df, f2_columns)
    updated, new_columns, counts = resolve_resource_ids(
        pathway_df, f1_columns, opensesame, external_pairs)
    output, names_used = add_result_columns(updated, new_columns)

    save_and_report(
        root, output, pathway_path, base_path, suffix="resolved",
        added_columns=[*names_used.values(), f1_columns[F1_RESOURCE_ID_COL]],
        title=TOOL_NAME, original_rows=len(pathway_df),
        lines=[
            f"Resolved (OpenSesame title): {counts[RESOLVED_OPENSESAME]}",
            f"Resolved (external-id): {counts[RESOLVED_EXTERNAL_ID]}",
            f"Not found (left unchanged): {counts[NOT_FOUND]}",
            f"Ambiguous (left unchanged): {counts[AMBIGUOUS]}",
            f"Blank resource_id: {counts[BLANK]}",
            *(f"Note: {note}" for note in renamed),
        ],
    )


if __name__ == "__main__":
    main()
