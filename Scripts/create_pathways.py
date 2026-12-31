import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
import re
from collections import OrderedDict

from tkinter import messagebox

from utils.api_call import call_api, id_items
from utils.background_job import run_job_and_wait
from utils.common import safe_str
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.resource_types import VALID_VISIBILITIES, normalise_pathway_resource_type
from utils.row_results import (
    BLOCKED, FAILED, PARTIAL, SUCCESS, RowResults, find_conflicts, first_value, finish_run,
    describe_blocked, group_rows, skip_blank_key_rows,
)
from utils.table_io import load_table_with_columns
from utils.tool_setup import init_tool, start_token_manager, stop_scheduler
from utils.user_lookup import UserLookup

"""
Create Degreed Pathways from a flat file (one resource per row).

Rows with the same pathway_title become ONE pathway. Within it, rows with
the same section_title become one section, and rows with the same
lesson_title (in that section) become one lesson. Order follows the file.

For each pathway:
    1. owner emails -> user IDs (sent as created_by relationships)
    2. POST /pathways
    3. collaborators: emails -> IDs, POST /pathways/{id}/relationships/collaborators
    4. groups:        POST /pathways/{id}/relationships/groups
    5. skills:        POST /pathways/{id}/relationships/tags

Validation blocks the whole pathway (nothing is created for it) when:
    - a row is missing pathway_visibility or has an invalid one
    - resource_id / resource_type are not both filled
    - resource or lesson data has nowhere to go (no lesson_title / section_title)
    - groups are given but visibility is not Public or Group
    - a skills entry is malformed
    - two rows give different non-blank values for a pathway-level field, a
      section description or a lesson description

Podcasts (podcast / podcasts) are sent as 'episodes'.

Output: the input file with every row and column kept, plus result columns.
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Create Pathways"
TITLE_COLUMN = "pathway_title"
REQUIRED_COLUMNS = [
    "pathway_title", "pathway_summary", "pathway_visibility",
    "section_title", "section_description", "lesson_title", "lesson_description",
    "resource_id", "resource_type", "resource_requirement", "resource_note",
    "owner_ids", "collaborators", "groups", "skills",
]
PATHWAY_LEVEL_COLUMNS = [
    "pathway_summary", "pathway_visibility", "owner_ids", "collaborators", "groups", "skills",
]
RESOURCE_DETAIL_COLUMNS = ["resource_requirement", "resource_note"]
GROUP_VALID_VISIBILITIES = {"public", "group"}
EXTRA_RESULT_COLUMNS = ("pathway_id", "pathway_url")


# ── Parsing ──────────────────────────────────────────────────────────────────

def parse_skill_pairs(raw_skills):
    """
    Parse "Skill Name,2 Other,3" into [("Skill Name", "2"), ("Other", "3")].

    Entries are split on a space that follows a digit, so skill names can
    contain spaces. Each entry is split on its LAST comma.

    Returns:
        (pairs, errors) - previously malformed entries were only logged and
        skipped; now they are reported so the pathway can be blocked.
    """
    pairs, errors = [], []
    if not raw_skills:
        return pairs, errors
    for entry in re.split(r'(?<=\d) (?=\S)', raw_skills.strip()):
        entry = entry.strip()
        if not entry:
            continue
        if "," not in entry:
            errors.append(f"skills entry '{entry}' has no comma (use name,proficiency)")
            continue
        last_comma = entry.rfind(",")
        skill_id, proficiency = entry[:last_comma].strip(), entry[last_comma + 1:].strip()
        if not skill_id or not proficiency:
            errors.append(f"skills entry '{entry}' has an empty name or proficiency")
            continue
        pairs.append((skill_id, proficiency))
    return pairs, errors


def row_value(dataframe, columns, position, name):
    return safe_str(dataframe.iloc[position][columns[name]])


# ── Validation and building ──────────────────────────────────────────────────

def validate_row(dataframe, columns, position, row_number):
    """Problems on one row (pathway title is known to be non-blank)."""
    get = lambda name: row_value(dataframe, columns, position, name)  # noqa: E731
    errors = []

    visibility = get("pathway_visibility")
    if not visibility:
        errors.append(f"Row {row_number}: pathway_visibility is blank")
    elif visibility.lower() not in VALID_VISIBILITIES:
        errors.append(f"Row {row_number}: invalid pathway_visibility '{visibility}' "
                      f"(must be one of: {', '.join(sorted(VALID_VISIBILITIES))})")

    resource_id, resource_type = get("resource_id"), get("resource_type")
    if resource_id and not resource_type:
        errors.append(f"Row {row_number}: resource_id present but resource_type is blank")
    if resource_type and not resource_id:
        errors.append(f"Row {row_number}: resource_type present but resource_id is blank")
    if not resource_id and any(get(c) for c in RESOURCE_DETAIL_COLUMNS):
        errors.append(f"Row {row_number}: resource_requirement/resource_note present but "
                      "resource_id is blank")

    resource_data = resource_id or resource_type or any(get(c) for c in RESOURCE_DETAIL_COLUMNS)
    lesson_data = get("lesson_title") or get("lesson_description")
    if not get("section_title") and (get("section_description") or lesson_data or resource_data):
        errors.append(f"Row {row_number}: has section/lesson/resource data but section_title "
                      "is blank, so it would be left out")
    elif not get("lesson_title") and (get("lesson_description") or resource_data):
        errors.append(f"Row {row_number}: has lesson/resource data but lesson_title is blank, "
                      "so it would be left out")

    _, skill_errors = parse_skill_pairs(get("skills"))
    errors += [f"Row {row_number}: {e}" for e in skill_errors]
    return errors


def build_pathway(title, positions, dataframe, columns, row_numbers):
    """
    Validate and build one pathway.

    Returns:
        (pathway or None, errors, unrecognised_types)
    """
    errors = []
    for position in positions:
        errors += validate_row(dataframe, columns, position, row_numbers[position])

    level_headers = [columns[c] for c in PATHWAY_LEVEL_COLUMNS]
    errors += find_conflicts(dataframe, positions, level_headers, row_numbers,
                             {columns["pathway_visibility"]: lambda v: v.lower()})

    value = lambda name: first_value(dataframe, positions, columns[name])  # noqa: E731
    visibility = value("pathway_visibility")
    group_ids = value("groups").split()
    if group_ids and visibility and visibility.lower() not in GROUP_VALID_VISIBILITIES:
        errors.append(f"groups are given but visibility is '{visibility}'; groups can only "
                      "be added when visibility is Public or Group")
    skill_pairs, _ = parse_skill_pairs(value("skills"))

    sections, unrecognised = OrderedDict(), []
    for position in positions:
        get = lambda name: row_value(dataframe, columns, position, name)  # noqa: E731
        section_title, lesson_title = get("section_title"), get("lesson_title")
        if not section_title:
            continue
        section = sections.setdefault(section_title, {"positions": [], "lessons": OrderedDict()})
        section["positions"].append(position)
        if not lesson_title:
            continue
        lesson = section["lessons"].setdefault(lesson_title, {"positions": [], "resources": []})
        lesson["positions"].append(position)
        resource_id = get("resource_id")
        if not resource_id:
            continue
        resource_type, recognised = normalise_pathway_resource_type(get("resource_type"))
        if not recognised:
            unrecognised.append(f"row {row_numbers[position]}: '{get('resource_type')}'")
        resource = {"id": resource_id, "type": resource_type}
        if get("resource_requirement"):
            resource["requirement"] = get("resource_requirement")
        if get("resource_note"):
            resource["note"] = get("resource_note")
        lesson["resources"].append(resource)

    section_payloads = []
    for section_title, section in sections.items():
        errors += [f"Section '{section_title}': {m}" for m in find_conflicts(
            dataframe, section["positions"], [columns["section_description"]], row_numbers)]
        lesson_payloads = []
        for lesson_title, lesson in section["lessons"].items():
            errors += [f"Lesson '{lesson_title}': {m}" for m in find_conflicts(
                dataframe, lesson["positions"], [columns["lesson_description"]], row_numbers)]
            lesson_payloads.append({
                "title": lesson_title,
                "description": first_value(dataframe, lesson["positions"],
                                           columns["lesson_description"]),
                "resources": lesson["resources"],
            })
        section_payloads.append({
            "title": section_title,
            "description": first_value(dataframe, section["positions"],
                                       columns["section_description"]),
            "lessons": lesson_payloads,
        })

    if errors:
        return None, errors, unrecognised
    pathway = {
        "title": title,
        "summary": value("pathway_summary"),
        "visibility": visibility,
        "sections": section_payloads,
        "owner_emails": value("owner_ids").split(),
        "collaborator_emails": value("collaborators").split(),
        "group_ids": group_ids,
        "skill_pairs": skill_pairs,
    }
    return pathway, [], unrecognised


def serialise_payload(pathway, owner_ids):
    """POST /pathways payload (same shape as before)."""
    payload = {
        "data": {
            "type": "pathway",
            "attributes": {
                "title": pathway["title"],
                "summary": pathway["summary"],
                "visibility": pathway["visibility"],
                "sections": pathway["sections"],
            },
        }
    }
    if owner_ids:
        payload["data"]["relationships"] = [
            {"created_by": {"data": {"type": "users", "id": owner_id}}} for owner_id in owner_ids
        ]
    return payload


# ── Creating ─────────────────────────────────────────────────────────────────

def create_pathway(pathway, positions, results, lookup, pathways_url, token_manager, state):
    """Create one pathway and its relationships, recording results as it goes."""
    title = pathway["title"]
    problems = []

    owner_ids, owner_problems = lookup.resolve_many(pathway["owner_emails"])
    problems += [f"Owner not added - {p}" for p in owner_problems]

    state["label"] = f"{title}\nCreating pathway..."
    outcome = call_api(pathways_url, token_manager, "POST",
                       serialise_payload(pathway, owner_ids), success_statuses=(200, 201))
    results.set(positions, api_status_code=outcome["status"], api_detail=outcome["detail"])
    if not outcome["ok"]:
        results.set(positions, result=FAILED, reason="Creating the pathway failed")
        return

    body = outcome["data"] if isinstance(outcome["data"], dict) else {}
    created = body.get("data") if isinstance(body.get("data"), dict) else {}
    pathway_id = safe_str(created.get("id"))
    attributes = created.get("attributes") if isinstance(created.get("attributes"), dict) else {}
    # Recorded straight away so a later crash still shows this pathway exists.
    results.set(positions, pathway_id=pathway_id, pathway_url=safe_str(attributes.get("degreed-url")),
                result=PARTIAL, reason="Created; adding collaborators/groups/skills not finished")

    follow_ups = pathway["collaborator_emails"] or pathway["group_ids"] or pathway["skill_pairs"]
    if not pathway_id:
        problems.append("The pathway was created but the response had no id"
                        + ("; collaborators, groups and skills were NOT added" if follow_ups else ""))
    else:
        relationships_url = f"{pathways_url}/{pathway_id}/relationships"

        if pathway["collaborator_emails"]:
            state["label"] = f"{title}\nAdding collaborators..."
            ids, lookup_problems = lookup.resolve_many(pathway["collaborator_emails"])
            problems += [f"Collaborator not added - {p}" for p in lookup_problems]
            if ids:
                added = call_api(f"{relationships_url}/collaborators", token_manager, "POST",
                                 {"data": id_items(ids)})
                if not added["ok"]:
                    problems.append(f"Adding collaborators failed (HTTP {added['status']}) "
                                    f"{added['detail']}".strip())

        if pathway["group_ids"]:
            state["label"] = f"{title}\nAdding groups..."
            added = call_api(f"{relationships_url}/groups", token_manager, "POST",
                             {"data": id_items(pathway["group_ids"])})
            if not added["ok"]:
                problems.append(f"Adding groups failed (HTTP {added['status']}) "
                                f"{added['detail']}".strip())

        if pathway["skill_pairs"]:
            state["label"] = f"{title}\nAdding skills..."
            items = [{"id": skill_id, "skill-proficiency": proficiency}
                     for skill_id, proficiency in pathway["skill_pairs"]]
            added = call_api(f"{relationships_url}/tags", token_manager, "POST", {"data": items})
            if not added["ok"]:
                problems.append(f"Adding skills failed (HTTP {added['status']}) "
                                f"{added['detail']}".strip())

    if problems:
        results.set(positions, result=PARTIAL, reason="; ".join(problems))
    else:
        results.set(positions, result=SUCCESS, reason="")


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
        required_columns=REQUIRED_COLUMNS,
        notes=[
            "All the columns above must exist. Only pathway_title and pathway_visibility "
            "must be filled on every row; the rest may be blank.",
            "Rows with the same pathway_title become ONE pathway (two pathways with the "
            "same title cannot be created in one run).",
            "Pathway values (summary, owner_ids, collaborators, groups, skills) can be on "
            "any of the pathway's rows. Different values on two rows block that pathway.",
            "owner_ids and collaborators: emails separated by spaces.",
            "groups: group IDs separated by spaces; only allowed for Public or Group visibility.",
            "skills: name,proficiency separated by spaces, e.g. 'Sales Management,2 Python,3'.",
            "A resource needs a lesson_title and section_title; otherwise the pathway is blocked.",
            "podcast/podcasts are sent as 'episodes'.",
            "Other columns are allowed and are kept.",
            "Rows with a blank pathway_title are kept but not used.",
            "This CREATES pathways in Degreed. Running the same file twice creates them twice.",
        ],
        output_changes=[
            "Your file with every row and column kept, in the same order.",
            "Added columns: input_row, result, reason, api_status_code, api_detail, "
            "pathway_id, pathway_url (existing names get _1, _2, ...).",
            "result is SUCCESS, PARTIAL (created but something was not added), FAILED, "
            "BLOCKED, SKIPPED or NOT_PROCESSED. Every row of a pathway gets its result.",
        ],
    )

    file_path, dataframe, columns, _ = load_table_with_columns(
        root, base_path, REQUIRED_COLUMNS, title="Select pathway creation file")
    if dataframe is None:
        return

    results = RowResults(dataframe, EXTRA_RESULT_COLUMNS)
    groups, blank_key_rows = group_rows(dataframe, columns[TITLE_COLUMN])
    skipped_with_data = skip_blank_key_rows(results, dataframe, blank_key_rows, TITLE_COLUMN)

    to_create, blocked, unrecognised = [], OrderedDict(), []
    for title, positions in groups.items():
        pathway, errors, bad_types = build_pathway(title, positions, dataframe, columns,
                                                   results.row_numbers)
        unrecognised += [f"'{title}' {t}" for t in bad_types]
        if errors:
            blocked[title] = errors
            results.set(positions, result=BLOCKED, reason="; ".join(errors))
        else:
            to_create.append((pathway, positions))

    if not to_create:
        messagebox.showerror(
            "Nothing to Create",
            "No pathway passed validation. Nothing was sent.\n\n" + describe_blocked(blocked, "pathway(s)"),
            parent=root,
        )
        return

    notes = []
    if blocked:
        notes.append(f"{len(blocked)} pathway(s) have problems and will NOT be created:\n"
                     + describe_blocked(blocked, "pathway(s)"))
    if unrecognised:
        notes.append("Unrecognised resource_type (sent as typed, Degreed may reject it): "
                     + "; ".join(unrecognised[:10]))
    if skipped_with_data:
        notes.append(f"{skipped_with_data} row(s) have data but a blank pathway_title and "
                     "will not be used.")

    if not messagebox.askyesno(
        "Confirm",
        f"Tool: {TOOL_NAME}\nEnvironment: {environment}\n"
        f"File: {os.path.basename(file_path)}\n\n"
        f"Rows in file: {len(dataframe)}\n"
        f"Pathways to create: {len(to_create)}\n\n"
        + "".join(f"{note}\n\n" for note in notes)
        + "This CREATES pathways in Degreed. Continue?",
        icon="warning", parent=root,
    ):
        return

    scheduler, token_manager = start_token_manager(root, environment)
    if token_manager is None:
        return

    lookup = UserLookup(api_base, token_manager)
    pathways_url = f"{api_base}/pathways"

    def job(state):
        for done, (pathway, positions) in enumerate(to_create, start=1):
            state["label"] = f"Pathway {done} of {len(to_create)}\n{pathway['title']}"
            create_pathway(pathway, positions, results, lookup, pathways_url, token_manager, state)
            state["current"] = done

    try:
        state = run_job_and_wait(root, TOOL_NAME, len(to_create), job)
    finally:
        stop_scheduler(scheduler)

    finish_run(
        root, dataframe=dataframe, results=results, input_path=file_path,
        base_path=base_path, suffix="create_pathways_results", title=TOOL_NAME,
        run_error=state["error"],
        extra_lines=(f"Pathways attempted: {len(to_create)}", f"Pathways blocked: {len(blocked)}"),
    )


if __name__ == "__main__":
    main()
