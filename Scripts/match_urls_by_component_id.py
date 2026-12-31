import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
import re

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
Match File 1 URLs to File 2 URLs (previously extract_component_id_from_url.py).

Driven from File 1. For each File 1 row:
    - URL contains 'componentID': read the componentID value and find File 2
      rows whose URL has the same componentID value (case-insensitive).
      If the File 1 URL also has a revisionDate, compare it with the matched
      File 2 URL's revisionDate (case-insensitive):
          same, or File 1 has none  -> full
          different / File 2 none   -> partial
    - URL has no 'componentID': find File 2 rows with exactly the same URL
      (trimmed, case-sensitive).
    - If several File 2 rows match, the first one whose id equals File 1's
      content_id is used; otherwise the first. match_count shows how many
      File 2 rows matched, so these can be checked.

The 'componentID' and 'revisionDate' markers themselves must be written with
that exact case to be recognised (as before). Values are read up to the next
'&', '%26' or '#'.

Output: File 1 with every row and column kept, plus match columns (a name
already in File 1 gets _1, _2, ...).
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Match URLs by componentID token"

COMPONENT_MARKER = "componentID"
REVISION_MARKER = "revisionDate"

F1_URL_COL = "url"
F1_CONTENT_ID_COL = "content_id"
F2_URL_COL = "url"
F2_ID_COL = "id"

FULL = "full"
PARTIAL = "partial"
NO_MATCH = "no_match"
BLANK_URL = "blank_url"

OUTPUT_COLUMNS = [
    "match_type", "matched_url", "matched_id", "matched_token",
    "f1_revision", "f2_revision", "match_count",
]


# ── Token helpers (unchanged logic) ──────────────────────────────────────────

def extract_token_after(url, marker):
    """
    Extract the complete value belonging to `marker`.

    Supported marker/value separators:
        componentID=value
        componentID%3Dvalue
        componentID%3dvalue

    The value ends at '&', an encoded '&' ('%26'), '#', or the end of the URL.
    Literal '%' characters inside the value are preserved.
    """
    if not url or not marker:
        return ""
    marker_pos = url.find(marker)
    if marker_pos == -1:
        return ""
    search_from = marker_pos + len(marker)
    separator_match = re.match(r"(?:%3[Dd]|=)", url[search_from:])
    if not separator_match:
        return ""
    token_start = search_from + separator_match.end()
    token_end_match = re.search(r"(?:%26|&|#)", url[token_start:], flags=re.IGNORECASE)
    token_end = token_start + token_end_match.start() if token_end_match else len(url)
    return url[token_start:token_end].strip()


def norm_token(token):
    """Case-insensitive comparison key."""
    return token.strip().upper()


# ── File 2 indexes ───────────────────────────────────────────────────────────

def build_file2_indexes(file2_df, columns):
    """
    Returns:
        (by_component, by_whole_url)
        by_component: normalised componentID -> [(row position, url, revision)]
        by_whole_url: trimmed url -> [row position]
    File 2 rows with a blank URL are not indexed.
    """
    by_component, by_whole_url = {}, {}
    for position, value in enumerate(file2_df[columns[F2_URL_COL]]):
        url = safe_str(value)
        if not url:
            continue
        by_whole_url.setdefault(url, []).append(position)
        if COMPONENT_MARKER in url:
            token = norm_token(extract_token_after(url, COMPONENT_MARKER))
            if token:
                revision = extract_token_after(url, REVISION_MARKER)
                by_component.setdefault(token, []).append((position, url, revision))
    return by_component, by_whole_url


def choose_candidate(candidates, f1_content_id, f2_id_of):
    """First candidate whose File 2 id equals File 1's content_id, else the first."""
    wanted = norm_token(f1_content_id)
    if len(candidates) > 1 and wanted:
        for candidate in candidates:
            if norm_token(f2_id_of(candidate)) == wanted:
                return candidate
    return candidates[0]


# ── Matching ─────────────────────────────────────────────────────────────────

def match_urls(file1_df, f1_columns, file2_df, f2_columns):
    """
    Work out the match columns for every File 1 row.

    Returns:
        ({column: [value per File 1 row]}, counts)
    """
    by_component, by_whole_url = build_file2_indexes(file2_df, f2_columns)
    f2_ids = [safe_str(v) for v in file2_df[f2_columns[F2_ID_COL]]]
    values = {column: [] for column in OUTPUT_COLUMNS}
    counts = {FULL: 0, PARTIAL: 0, NO_MATCH: 0, BLANK_URL: 0,
              "component_rows": 0, "whole_url_rows": 0, "multiple": 0}

    for url_value, content_value in zip(file1_df[f1_columns[F1_URL_COL]],
                                        file1_df[f1_columns[F1_CONTENT_ID_COL]]):
        row = {column: "" for column in OUTPUT_COLUMNS}
        f1_url = safe_str(url_value)
        f1_content_id = safe_str(content_value)

        if not f1_url:
            row["match_type"] = BLANK_URL

        elif COMPONENT_MARKER in f1_url:
            counts["component_rows"] += 1
            token = norm_token(extract_token_after(f1_url, COMPONENT_MARKER))
            row["matched_token"] = token
            candidates = by_component.get(token, []) if token else []
            if not candidates:
                row["match_type"] = NO_MATCH
            else:
                position, f2_url, f2_rev = choose_candidate(
                    candidates, f1_content_id, lambda c: f2_ids[c[0]])
                f1_rev = norm_token(extract_token_after(f1_url, REVISION_MARKER))
                row.update(matched_url=f2_url, matched_id=f2_ids[position],
                           f1_revision=f1_rev, f2_revision=f2_rev,
                           match_count=len(candidates))
                # Both sides compared case-insensitively (previously only File 1
                # was uppercased, so a lowercase File 2 value always looked different).
                if not f1_rev or (f2_rev and f1_rev == norm_token(f2_rev)):
                    row["match_type"] = FULL
                else:
                    row["match_type"] = PARTIAL

        else:
            counts["whole_url_rows"] += 1
            candidates = by_whole_url.get(f1_url, [])
            if not candidates:
                row["match_type"] = NO_MATCH
            else:
                position = choose_candidate(candidates, f1_content_id, lambda c: f2_ids[c])
                row.update(match_type=FULL, matched_url=f1_url, matched_id=f2_ids[position],
                           match_count=len(candidates))

        counts[row["match_type"]] += 1
        if row["match_count"] and row["match_count"] > 1:
            counts["multiple"] += 1
        for column in OUTPUT_COLUMNS:
            values[column].append(row[column])
    return values, counts


# ── Main ─────────────────────────────────────────────────────────────────────

def main(root=None):
    if root is None:
        root = get_root()
    base_path = get_onedrive_path()

    show_input_requirements(
        root,
        tool_name=f"{TOOL_NAME} - File 1 (URLs to match)",
        accepted_formats=[".xlsx", ".csv"],
        required_columns=[F1_URL_COL, F1_CONTENT_ID_COL],
        notes=[
            "Every File 1 row and column is kept, in the same order.",
            "Rows with a blank url are kept and marked blank_url.",
            "You will choose File 2 next.",
        ],
        output_changes=[
            "Added columns: " + ", ".join(OUTPUT_COLUMNS)
            + " (a name already in File 1 gets _1, _2, ...).",
            "match_type is full, partial, no_match or blank_url.",
        ],
    )
    file1_path, file1_df, f1_columns, _ = load_table_with_columns(
        root, base_path, [F1_URL_COL, F1_CONTENT_ID_COL],
        title="Select FILE 1 (has URLs to match against)")
    if file1_df is None:
        return

    show_input_requirements(
        root,
        tool_name=f"{TOOL_NAME} - File 2 (content file)",
        accepted_formats=[".xlsx", ".csv"],
        required_columns=[F2_URL_COL, F2_ID_COL],
        notes=[
            "URLs containing componentID are matched on the componentID value "
            "(case-insensitive). Other URLs must match exactly.",
            "File 2 rows with a blank url are ignored.",
            "If several File 2 rows match, the one whose id equals File 1's content_id "
            "is used, otherwise the first; match_count shows how many matched.",
        ],
    )
    file2_path, file2_df, f2_columns, _ = load_table_with_columns(
        root, base_path, [F2_URL_COL, F2_ID_COL],
        title="Select FILE 2 (content file with componentID URLs)")
    if file2_df is None:
        return

    renamed = renamed_columns(plan_result_column_names(file1_df.columns, OUTPUT_COLUMNS))
    rename_note = ("\n\nAlready in File 1 (kept as-is):\n" + "\n".join(renamed)) if renamed else ""
    if not messagebox.askyesno(
        "Confirm",
        f"File 1:\n{os.path.basename(file1_path)} ({len(file1_df)} rows)\n\n"
        f"File 2:\n{os.path.basename(file2_path)} ({len(file2_df)} rows)\n\n"
        "Each File 1 URL will be matched to File 2 by componentID, or by the whole "
        f"URL when it has no componentID.{rename_note}\n\nContinue?",
        parent=root,
    ):
        return

    values, counts = match_urls(file1_df, f1_columns, file2_df, f2_columns)
    output, names_used = add_result_columns(file1_df, values)
    save_and_report(
        root, output, file1_path, base_path, suffix="url_matches",
        added_columns=names_used.values(), title=TOOL_NAME,
        original_rows=len(file1_df),
        lines=[
            f"File 1 rows with componentID: {counts['component_rows']}",
            f"File 1 rows matched on whole URL: {counts['whole_url_rows']}",
            "",
            f"Full matches: {counts[FULL]}",
            f"Partial matches: {counts[PARTIAL]}",
            f"No match: {counts[NO_MATCH]}",
            f"Blank URL: {counts[BLANK_URL]}",
            f"Rows where several File 2 rows matched: {counts['multiple']}",
            *(f"Note: {note}" for note in renamed),
        ],
    )


if __name__ == "__main__":
    main()
