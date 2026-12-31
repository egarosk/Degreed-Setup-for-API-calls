import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
from collections import OrderedDict

from tkinter import messagebox

from utils.api_call import call_api
from utils.background_job import run_job_and_wait
from utils.common import safe_str
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.row_results import (
    FAILED, SUCCESS, RowResults, find_conflicts, first_value, finish_run, group_rows,
    skip_blank_key_rows,
)
from utils.table_io import load_table_with_columns
from utils.tool_setup import init_tool, start_token_manager, stop_scheduler

"""
Patch existing Degreed Pathways (PATCH /pathways/{id}).

Each ROW holds at most ONE resource in a lesson in a section. Rows with the
same pathway_id become ONE PATCH; the sections -> lessons -> resources
structure is rebuilt from section_seq / lesson_seq.

Pathway-level values (title, summary, flags, image-url, created_by_user_id)
can be on any row of that pathway. Section and lesson titles/descriptions can
be on any row of that section/lesson. If two rows give DIFFERENT non-blank
values for the same thing, the run stops and lists them (previously the first
value was used silently).

Sending 'sections' REPLACES the pathway's whole sections array.

Output: the input file with every row and column kept, plus result columns.
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Patch Pathways"
PATHWAY_COLUMN = "pathway_id"

STRING_ATTRIBUTES = ["title", "summary", "image-url"]
BOOLEAN_ATTRIBUTES = [
    "is-endorsed",
    "share-author-permission",
    "header-image-disabled",
    "duration-display-disabled",
]
CREATED_BY_COLUMN = "created_by_user_id"
SECTION_COLUMNS = ["section_seq", "section_title", "section_description"]
LESSON_COLUMNS = ["lesson_seq", "lesson_title", "lesson_description"]
RESOURCE_COLUMNS = [
    "resource_id", "resource_type", "resource_requirement", "resource_seq", "resource_note",
]
OPTIONAL_COLUMNS = (STRING_ATTRIBUTES + BOOLEAN_ATTRIBUTES + [CREATED_BY_COLUMN]
                    + SECTION_COLUMNS + LESSON_COLUMNS + RESOURCE_COLUMNS)
STRUCTURE_COLUMNS = SECTION_COLUMNS + LESSON_COLUMNS + RESOURCE_COLUMNS

SECTIONS_COMBINED_LIMIT = 250
MAX_ERRORS_SHOWN = 30
EXTRA_RESULT_COLUMNS = (
    "attributes_sent", "sections_sent", "lessons_sent", "resources_sent", "created_by_sent",
)


# ── Parsing helpers ──────────────────────────────────────────────────────────

def parse_bool(value):
    """(bool, ok). Accepts TRUE/FALSE, 1/0, yes/no, y/n, t/f and 1.0/0.0."""
    text = safe_str(value).lower()
    if text.endswith(".0"):
        text = text[:-2]
    if text in ("true", "1", "yes", "y", "t"):
        return True, True
    if text in ("false", "0", "no", "n", "f"):
        return False, True
    return None, False


def parse_int(value):
    """
    (int, ok). Accepts '3' and '3.0'. Rejects '3.5' and text.

    Previously '3.5' silently became 3.
    """
    text = safe_str(value)
    if not text:
        return None, False
    try:
        number = float(text)
    except ValueError:
        return None, False
    if not number.is_integer():
        return None, False
    return int(number), True


def bool_key(value):
    """Normalise a boolean cell for conflict checks (TRUE == true == 1)."""
    parsed, ok = parse_bool(value)
    return parsed if ok else safe_str(value)


def int_key(value):
    parsed, ok = parse_int(value)
    return parsed if ok else safe_str(value)


# ── Building payloads ────────────────────────────────────────────────────────

def cell(dataframe, columns, position, name):
    """Trimmed value of an optional column, or '' if the column is not in the file."""
    if name not in columns:
        return ""
    return safe_str(dataframe.iloc[position][columns[name]])


def build_pathway(pathway_id, positions, dataframe, columns, row_numbers):
    """
    Build one pathway's PATCH payload.

    Returns:
        (payload or None, errors) - errors are readable strings with row numbers.
    """
    errors = []
    header = {name: columns[name] for name in OPTIONAL_COLUMNS if name in columns}

    # ── Pathway-level values: may be on any row, but must not conflict ──
    level_columns = [header[c] for c in STRING_ATTRIBUTES + BOOLEAN_ATTRIBUTES
                     + [CREATED_BY_COLUMN] if c in header]
    normalisers = {header[c]: bool_key for c in BOOLEAN_ATTRIBUTES if c in header}
    errors += [f"Pathway '{pathway_id}': {m}"
               for m in find_conflicts(dataframe, positions, level_columns, row_numbers,
                                       normalisers)]

    attributes = {}
    for name in STRING_ATTRIBUTES:
        if name in header:
            value = first_value(dataframe, positions, header[name])
            if value:
                attributes[name] = value
    for name in BOOLEAN_ATTRIBUTES:
        if name not in header:
            continue
        for position in positions:
            raw = cell(dataframe, columns, position, name)
            if not raw:
                continue
            parsed, ok = parse_bool(raw)
            if not ok:
                errors.append(f"Row {row_numbers[position]}: pathway '{pathway_id}' has an "
                              f"invalid boolean in '{name}': '{raw}' (use TRUE/FALSE)")
            elif name not in attributes:
                attributes[name] = parsed
    created_by = (first_value(dataframe, positions, header[CREATED_BY_COLUMN])
                  if CREATED_BY_COLUMN in header else "")

    # ── Sections / lessons / resources ──
    sections = OrderedDict()   # section_seq -> {"positions", "lessons"}
    for position in positions:
        row_number = row_numbers[position]
        if not any(cell(dataframe, columns, position, c) for c in STRUCTURE_COLUMNS):
            continue  # attribute-only row

        section_raw = cell(dataframe, columns, position, "section_seq")
        if not section_raw:
            errors.append(f"Row {row_number}: pathway '{pathway_id}' has section/lesson/"
                          "resource data but no 'section_seq'.")
            continue
        section_seq, ok = parse_int(section_raw)
        if not ok:
            errors.append(f"Row {row_number}: pathway '{pathway_id}' has an invalid "
                          f"'section_seq': '{section_raw}' (whole number needed).")
            continue
        section = sections.setdefault(section_seq, {"positions": [], "lessons": OrderedDict()})
        section["positions"].append(position)

        resource_id = cell(dataframe, columns, position, "resource_id")
        lesson_raw = cell(dataframe, columns, position, "lesson_seq")
        lesson_data = (lesson_raw or cell(dataframe, columns, position, "lesson_title")
                       or cell(dataframe, columns, position, "lesson_description"))
        resource_data = any(cell(dataframe, columns, position, c) for c in RESOURCE_COLUMNS)
        if not lesson_data and not resource_data:
            continue  # section-only row

        if not lesson_raw:
            errors.append(f"Row {row_number}: pathway '{pathway_id}' has lesson/resource "
                          "data but no 'lesson_seq'.")
            continue
        lesson_seq, ok = parse_int(lesson_raw)
        if not ok:
            errors.append(f"Row {row_number}: pathway '{pathway_id}' has an invalid "
                          f"'lesson_seq': '{lesson_raw}' (whole number needed).")
            continue
        lesson = section["lessons"].setdefault(lesson_seq, {"positions": [], "resources": []})
        lesson["positions"].append(position)

        if resource_data and not resource_id:
            errors.append(f"Row {row_number}: pathway '{pathway_id}' has resource details "
                          "but no 'resource_id'.")
            continue
        if not resource_id:
            continue

        resource = {"id": resource_id}
        for name, key in (("resource_type", "type"), ("resource_requirement", "requirement"),
                          ("resource_note", "note")):
            value = cell(dataframe, columns, position, name)
            if value:
                resource[key] = value
        seq_raw = cell(dataframe, columns, position, "resource_seq")
        if seq_raw:
            seq, ok = parse_int(seq_raw)
            if not ok:
                errors.append(f"Row {row_number}: pathway '{pathway_id}' has an invalid "
                              f"'resource_seq': '{seq_raw}'.")
            else:
                resource["sequence"] = seq
        lesson["resources"].append(resource)

    # ── Section/lesson text: may be on any of their rows, must not conflict ──
    sections_list = []
    for section_seq in sorted(sections):
        section = sections[section_seq]
        sec_columns = [header[c] for c in ("section_title", "section_description") if c in header]
        errors += [f"Pathway '{pathway_id}' section {section_seq}: {m}"
                   for m in find_conflicts(dataframe, section["positions"], sec_columns,
                                           row_numbers)]
        lessons_list = []
        for lesson_seq in sorted(section["lessons"]):
            lesson = section["lessons"][lesson_seq]
            les_columns = [header[c] for c in ("lesson_title", "lesson_description")
                           if c in header]
            errors += [f"Pathway '{pathway_id}' section {section_seq} lesson {lesson_seq}: {m}"
                       for m in find_conflicts(dataframe, lesson["positions"], les_columns,
                                               row_numbers)]
            lesson_obj = {"sequence": lesson_seq}
            for name, key in (("lesson_title", "title"), ("lesson_description", "description")):
                if name in header:
                    value = first_value(dataframe, lesson["positions"], header[name])
                    if value:
                        lesson_obj[key] = value
            if lesson["resources"]:
                lesson_obj["resources"] = sorted(
                    lesson["resources"], key=lambda r: r.get("sequence", float("inf")))
            lessons_list.append(lesson_obj)

        section_obj = {"sequence": section_seq}
        for name, key in (("section_title", "title"), ("section_description", "description")):
            if name in header:
                value = first_value(dataframe, section["positions"], header[name])
                if value:
                    section_obj[key] = value
        if lessons_list:
            section_obj["lessons"] = lessons_list
        sections_list.append(section_obj)

    if sections_list:
        attributes["sections"] = sections_list

    payload = {"data": {"type": "pathway", "id": pathway_id, "attributes": attributes}}
    if created_by:
        payload["data"]["relationships"] = [
            {"created_by": {"data": {"type": "users", "id": created_by}}}
        ]
    if not attributes and not created_by:
        errors.append(f"Pathway '{pathway_id}' has no attributes or structure to update.")

    return (None if errors else payload), errors


def structure_counts(payload):
    sections = payload["data"]["attributes"].get("sections", [])
    lessons = [lesson for section in sections for lesson in section.get("lessons", [])]
    resources = sum(len(lesson.get("resources", [])) for lesson in lessons)
    return len(sections), len(lessons), resources


def check_section_limit(pathway_id, payload):
    """The PATCH endpoint rejects sections+lessons+resources over 250."""
    if not payload["data"]["attributes"].get("sections"):
        return None
    sections, lessons, resources = structure_counts(payload)
    combined = sections + lessons + resources
    if combined > SECTIONS_COMBINED_LIMIT:
        return (f"Pathway '{pathway_id}': sections+lessons+resources = {combined} "
                f"(max {SECTIONS_COMBINED_LIMIT}). [{sections} sections, {lessons} lessons, "
                f"{resources} resources]")
    return None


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
        required_columns=[PATHWAY_COLUMN],
        optional_columns=OPTIONAL_COLUMNS,
        notes=[
            "Rows with the same pathway_id become one PATCH.",
            "Pathway values (title, summary, ...) can be on any of that pathway's rows. "
            "Different values on two rows stop the run.",
            "section_seq / lesson_seq / resource_seq must be whole numbers.",
            "Sending sections REPLACES the pathway's whole sections array: list every "
            "section, lesson and resource you want to keep.",
            f"Max {SECTIONS_COMBINED_LIMIT} sections+lessons+resources per pathway.",
            "If any row has a problem, nothing is sent and the problems are listed.",
            "Other columns are allowed and are kept (they are listed before you confirm).",
            "Rows with a blank pathway_id are kept but not sent.",
        ],
        output_changes=[
            "Your file with every row and column kept, in the same order.",
            "Added columns: input_row, result, reason, api_status_code, api_detail, "
            "attributes_sent, sections_sent, lessons_sent, resources_sent, created_by_sent "
            "(existing names get _1, _2, ...).",
        ],
    )

    file_path, dataframe, columns, missing_optional = load_table_with_columns(
        root, base_path, [PATHWAY_COLUMN], OPTIONAL_COLUMNS,
        title="Select pathway patch file",
    )
    if dataframe is None:
        return

    results = RowResults(dataframe, EXTRA_RESULT_COLUMNS)
    groups, blank_key_rows = group_rows(dataframe, columns[PATHWAY_COLUMN])
    skipped_with_data = skip_blank_key_rows(results, dataframe, blank_key_rows, PATHWAY_COLUMN)

    payloads, errors = OrderedDict(), []
    for pathway_id, positions in groups.items():
        payload, pathway_errors = build_pathway(pathway_id, positions, dataframe, columns,
                                                results.row_numbers)
        errors += pathway_errors
        if payload:
            limit_error = check_section_limit(pathway_id, payload)
            if limit_error:
                errors.append(limit_error)
            else:
                payloads[pathway_id] = (positions, payload)

    if errors:
        shown = errors[:MAX_ERRORS_SHOWN]
        more = f"\n\n...and {len(errors) - len(shown)} more." if len(errors) > len(shown) else ""
        messagebox.showerror(
            "Invalid Rows",
            "Nothing was sent. Fix these problems and run again:\n\n"
            + "\n".join(shown) + more,
            parent=root,
        )
        return
    if not payloads:
        messagebox.showerror("Nothing to Do", "No rows have a pathway_id. Nothing was sent.",
                             parent=root)
        return

    used_headers = set(columns.values())
    other_columns = [str(c) for c in dataframe.columns if c not in used_headers]
    with_sections = sum(1 for _, p in payloads.values() if p["data"]["attributes"].get("sections"))
    notes = []
    if with_sections:
        notes.append(f"WARNING: {with_sections} pathway(s) include sections. This REPLACES "
                     "their entire sections array.")
    if other_columns:
        notes.append("These columns are not used by this tool (check for typos): "
                     + ", ".join(other_columns))
    if skipped_with_data:
        notes.append(f"{skipped_with_data} row(s) have data but a blank pathway_id and "
                     "will not be used.")

    if not messagebox.askyesno(
        "Confirm",
        f"Tool: {TOOL_NAME}\nEnvironment: {environment}\n"
        f"File: {os.path.basename(file_path)}\n\n"
        f"Rows in file: {len(dataframe)}\n"
        f"Pathways to patch: {len(payloads)}\n\n"
        + "".join(f"{note}\n\n" for note in notes)
        + "This cannot be undone. Continue?",
        icon="warning", parent=root,
    ):
        return

    scheduler, token_manager = start_token_manager(root, environment)
    if token_manager is None:
        return

    pathways_url = f"{api_base}/pathways"
    items = list(payloads.items())

    def job(state):
        for done, (pathway_id, (positions, payload)) in enumerate(items, start=1):
            state["label"] = f"Pathway {done} of {len(items)}\n{pathway_id}"
            sections, lessons, resources = structure_counts(payload)
            results.set(
                positions,
                attributes_sent=" ".join(sorted(k for k in payload["data"]["attributes"]
                                                if k != "sections")),
                sections_sent=sections, lessons_sent=lessons, resources_sent=resources,
                created_by_sent="yes" if "relationships" in payload["data"] else "",
            )
            outcome = call_api(f"{pathways_url}/{pathway_id}", token_manager, "PATCH", payload)
            results.set(positions, api_status_code=outcome["status"], api_detail=outcome["detail"],
                        result=SUCCESS if outcome["ok"] else FAILED,
                        reason="" if outcome["ok"] else "PATCH failed")
            state["current"] = done

    try:
        state = run_job_and_wait(root, TOOL_NAME, len(items), job)
    finally:
        stop_scheduler(scheduler)

    finish_run(
        root, dataframe=dataframe, results=results, input_path=file_path,
        base_path=base_path, suffix="patch_results", title=TOOL_NAME,
        run_error=state["error"], extra_lines=(f"Pathways: {len(payloads)}",),
    )


if __name__ == "__main__":
    main()
