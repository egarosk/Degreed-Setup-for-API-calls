"""
Bulk-add content items to Degreed Skill Plan sections.

For each row the tool finds the target section, then POSTs the content into it:

    POST /skill-plans/{plan}/sections/{section}/relationships/resources

Finding the target (behaviour preserved from the previous script):
    - Each skill plan is fetched once and cached (a failed fetch is cached too,
      so it is not retried for every row).
    - The section is matched by ID when a Section Id is supplied. If the ID is
      not found the row is skipped; the title is NOT used as a fallback.
    - Otherwise it is matched by title, ignoring case and extra spaces.
    - Two matches for the same title are ambiguous: the row is skipped and
      flagged rather than guessed.
    - Content already in the section is skipped (this also stops duplicate
      rows in the same file being added twice).

Missing sections:
    Nothing is created during the main pass. Rows that need a missing section
    are held back; everything else runs first. At the end the user is told how
    many are missing and can approve each creation one by one (new sections
    are created with section type "Content"). Declined rows are skipped;
    approved sections are created and the held-back rows are then added.

Content type:
    Skill Plans need the PLURAL type (articles, videos, ...), so that is sent
    first. If Degreed rejects it with HTTP 400, the type exactly as it appeared
    in the file is tried once. The type actually sent is recorded in the output.
    Types not in the list below are sent exactly as given.

Rows are processed sequentially (creating a section must finish before adding
to it). Output: every input row and column in the original order, plus result
columns (never overwriting existing columns), saved to <OneDrive>/outputs.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
from collections import OrderedDict
from dataclasses import dataclass, field
from tkinter import messagebox

from utils.add_resource import post_resource
from utils.api_errors import api_details, describe_response
from utils.api_request import api_request
from utils.background_job import run_job_and_wait
from utils.column_picker import choose_columns
from utils.common import safe_str
from utils.creation_review import review_one_by_one
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.table_io import (
    add_result_columns, is_blank_row, pick_and_load_table, renamed_columns,
    save_table, spreadsheet_row_numbers, timestamped_output_path,
)
from utils.title_match import normalise_title
from utils.tool_setup import init_tool
from scheduler import setup_scheduler

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Bulk Add Skill Plan Content"

ADDED = "Added"
ALREADY_PRESENT = "Already present"
NEEDS_ATTENTION = "Needs attention"
SKIPPED = "Skipped"
FAILED = "Failed"
NOT_PROCESSED = "Not processed"
RESULT_ORDER = (ADDED, ALREADY_PRESENT, NEEDS_ATTENTION, SKIPPED, FAILED, NOT_PROCESSED)

SECTION_TYPE = "Content"
CREATE_OK_CODES = (200, 201, 204)

FIELDS = [
    {"key": "plan_id", "label": "Skill Plan Id",
     "hints": ["Skill Plan Id", "skill_plan_id", "skill-plan-id"]},
    {"key": "content_id", "label": "Content Id (item to add)",
     "hints": ["content_id", "Content Id", "content-id"]},
    {"key": "content_type", "label": "Content Type",
     "hints": ["Content Item Type", "Content Type", "content_type"]},
    {"key": "section_id", "label": "Section Id", "optional": True,
     "hints": ["Section Id", "section_id", "section-id"]},
    {"key": "section_title", "label": "Section Title", "optional": True,
     "hints": ["Section Title", "section_title"]},
]
REQUIRED_KEYS = ["plan_id", "content_id", "content_type"]

# (singular, plural) types known from the previous script. Skill Plans need the
# plural, so it is tried first. Assessments were not in the previous script, so
# they are not listed: they are sent exactly as given.
SKILL_PLAN_TYPES = [
    ("article", "articles"),
    ("book", "books"),
    ("course", "courses"),
    ("event", "events"),
    ("video", "videos"),
    ("podcast", "podcasts"),
]


def skill_plan_type_candidates(raw_type):
    """
    Return (types_to_try_in_order, recognised) for a Content Type value.

    Known types: the plural first, then the value exactly as given (only tried
    if Degreed answers 400). Unknown types: just the value as given.
    """
    cleaned = safe_str(raw_type)
    key = cleaned.casefold()
    for singular, plural in SKILL_PLAN_TYPES:
        if key in (singular, plural):
            candidates = [plural]
            if cleaned.casefold() != plural:
                candidates.append(cleaned)
            return candidates, True
    return [cleaned], False


@dataclass
class RunContext:
    """Everything one run shares between the main pass and the creation pass."""
    token_manager: object
    base_url: str
    results: list
    row_numbers: list
    plan_cache: dict = field(default_factory=dict)
    pending_rows: dict = field(default_factory=dict)          # position -> fields
    section_requests: OrderedDict = field(default_factory=OrderedDict)
    created_sections: int = 0


def new_result(result=NOT_PROCESSED, reason="", status="", detail="",
               section_id="", type_sent=""):
    return {"result": result, "reason": reason, "api_status_code": status,
            "api_detail": detail, "section_id_used": section_id,
            "content_type_sent": type_sent}


def read_fields(row, column_map):
    """Read a row's values by field name; unmapped optional fields are ''."""
    return {key: (safe_str(row[column]) if column else "") for key, column in column_map.items()}


def validate_row(fields):
    """Return a reason if the row cannot be processed at all, else None."""
    labels = {item["key"]: item["label"] for item in FIELDS}
    missing = [labels[key] for key in REQUIRED_KEYS if not fields[key]]
    if missing:
        return f"Missing value(s): {', '.join(missing)}"
    if not (fields["section_id"] or fields["section_title"]):
        return "No Section Id or Section Title supplied"
    return None


# ── Degreed API: reading and creating ────────────────────────────────────────

def fetch_plan_sections(plan_id, token_manager, base_url):
    """
    GET a skill plan. Returns (sections or None, error_text).

    Parsing preserved from the previous script:
        data -> attributes -> sections[section-id, title] -> resources[id, content-id]
    """
    response = api_request(url=f"{base_url}/skill-plans/{plan_id}",
                           token_manager=token_manager, method="GET")
    if response.get("Status") != 200:
        return None, f"Fetch skill plan failed ({describe_response(response)})"

    data = (response.get("Data") or {}).get("data") or {}
    sections = []
    for raw in (data.get("attributes") or {}).get("sections") or []:
        resource_ids = set()
        for resource in raw.get("resources", []) or []:
            resource_id = safe_str(resource.get("id"))
            content_id = safe_str(resource.get("content-id"))
            if resource_id:
                resource_ids.add(resource_id)
            if content_id:
                resource_ids.add(content_id)
        sections.append({
            "section-id": safe_str(raw.get("section-id")),
            "title": safe_str(raw.get("title")),
            "resource_ids": resource_ids,
        })
    return sections, None


def create_section(plan_id, title, token_manager, base_url):
    """Create a section. Returns (section_id or None, status, error_text, detail)."""
    payload = {"data": {"type": "skill-plan-section",
                        "attributes": {"title": title, "section-type": SECTION_TYPE}}}
    response = api_request(url=f"{base_url}/skill-plans/{plan_id}/sections",
                           token_manager=token_manager, method="POST", data=payload)
    status = response.get("Status")
    detail = " | ".join(api_details(response))
    if status not in CREATE_OK_CODES:
        return None, status, f"Create section failed (status {status})", detail
    new_id = safe_str(((response.get("Data") or {}).get("data") or {}).get("id"))
    if not new_id:
        return None, status, "Create section succeeded but returned no section id", detail
    return new_id, status, "", detail


# ── Finding the target ───────────────────────────────────────────────────────

def locate_section(sections, fields):
    """
    Decide which section a row belongs in.

    Returns (kind, section, reason):
        "ready"           - exactly one section found
        "missing_section" - section title not found (needs creating)
        "skip"            - cannot safely continue; reason says why
    The row must already have passed validate_row().
    """
    if fields["section_id"]:
        matches = [s for s in sections if s["section-id"] == fields["section_id"]]
        if not matches:
            return "skip", None, (
                f"Section Id '{fields['section_id']}' not found in Skill Plan; title fallback "
                "was not used because an ID was supplied")
        return "ready", matches[0], ""

    wanted = normalise_title(fields["section_title"])
    matches = [s for s in sections if normalise_title(s["title"]) == wanted]
    if len(matches) == 1:
        return "ready", matches[0], ""
    if len(matches) > 1:
        return "skip", None, (
            f"Multiple sections match title '{fields['section_title']}'; cannot safely resolve")
    return "missing_section", None, ""


# ── Adding ───────────────────────────────────────────────────────────────────

def add_to_section(ctx, fields, section):
    """POST the content into the section. Returns a result dict."""
    where = {"section_id": section["section-id"]}
    if fields["content_id"] in section["resource_ids"]:
        return new_result(ALREADY_PRESENT, "Content is already in this section", **where)

    url = (f"{ctx.base_url}/skill-plans/{fields['plan_id']}/sections/"
           f"{section['section-id']}/relationships/resources")
    candidates, recognised = skill_plan_type_candidates(fields["content_type"])
    outcome = post_resource(url, ctx.token_manager, fields["content_id"], candidates)

    notes = []
    if not recognised:
        notes.append(f"Content type '{fields['content_type']}' not in the known list; sent as given")
    if len(outcome["attempts"]) > 1:
        first_type, first_status = outcome["attempts"][0]
        notes.append(f"'{first_type}' was rejected (status {first_status}), so "
                     f"'{outcome['type_sent']}' was tried")

    common = {"status": outcome["status"], "detail": outcome["detail"],
              "type_sent": outcome["type_sent"], **where}

    if not outcome["ok"]:
        reason = f"POST failed (status {outcome['status']})"
        return new_result(FAILED, "; ".join([reason] + notes), **common)

    section["resource_ids"].add(fields["content_id"])
    if outcome["detail"]:
        reason = ("Degreed returned a success status but reported a problem; "
                  "check that the content is in the section")
        return new_result(NEEDS_ATTENTION, "; ".join([reason] + notes), **common)
    return new_result(ADDED, "; ".join(notes), **common)


# ── Main pass ────────────────────────────────────────────────────────────────

def get_cached_sections(ctx, plan_id):
    """Fetch each plan once; failures are cached too so they are not retried per row."""
    if plan_id not in ctx.plan_cache:
        sections, error = fetch_plan_sections(plan_id, ctx.token_manager, ctx.base_url)
        ctx.plan_cache[plan_id] = {"sections": sections, "error": error}
    return ctx.plan_cache[plan_id]


def hold_for_section(ctx, position, fields):
    """Remember a row that needs a missing section created."""
    key = (fields["plan_id"], normalise_title(fields["section_title"]))
    request = ctx.section_requests.setdefault(key, {
        "kind": "section", "plan_id": fields["plan_id"],
        "section_title": fields["section_title"], "positions": [],
    })
    request["positions"].append(position)
    ctx.pending_rows[position] = fields


def process_row(ctx, position, fields):
    """Main-pass handling of one valid row."""
    cached = get_cached_sections(ctx, fields["plan_id"])
    if cached["sections"] is None:
        ctx.results[position] = new_result(FAILED, cached["error"])
        return

    kind, section, reason = locate_section(cached["sections"], fields)
    if kind == "skip":
        ctx.results[position] = new_result(SKIPPED, reason)
    elif kind == "missing_section":
        hold_for_section(ctx, position, fields)
        ctx.results[position] = new_result(
            NOT_PROCESSED, "Waiting for a decision on creating the missing section")
    else:
        ctx.results[position] = add_to_section(ctx, fields, section)


def scan_rows(dataframe, column_map, ctx, state):
    """Background job: the main pass over every row."""
    total = len(dataframe)
    for position, (_, row) in enumerate(dataframe.iterrows()):
        state["current"] = position + 1
        state["label"] = f"Row {position + 1} of {total}"

        if is_blank_row(row.values):
            ctx.results[position] = new_result(SKIPPED, "Blank row")
            continue
        fields = read_fields(row, column_map)
        problem = validate_row(fields)
        if problem:
            ctx.results[position] = new_result(SKIPPED, problem)
            continue
        try:
            process_row(ctx, position, fields)
        except Exception as exc:
            logger.exception("Row %s failed unexpectedly", ctx.row_numbers[position])
            ctx.results[position] = new_result(
                FAILED, f"Unexpected error: {exc}. Check whether the content was added.")


# ── Creation pass ────────────────────────────────────────────────────────────

def describe_request(request):
    return (f"Skill Plan: {request['plan_id']}\n"
            f"Section '{request['section_title']}' does not exist.\n"
            f"Rows waiting: {len(request['positions'])}")


def finish_rows(ctx, positions, result, reason, status="", detail=""):
    for position in positions:
        ctx.results[position] = new_result(result, reason, status, detail)


def create_requested_section(ctx, request):
    """Create an approved section and add it to the cached plan (or fail its rows)."""
    new_id, status, error, detail = create_section(
        request["plan_id"], request["section_title"], ctx.token_manager, ctx.base_url)
    if not new_id:
        finish_rows(ctx, request["positions"], FAILED, error, status, detail)
        return
    ctx.created_sections += 1
    ctx.plan_cache[request["plan_id"]]["sections"].append(
        {"section-id": new_id, "title": request["section_title"], "resource_ids": set()})


def add_held_rows(ctx, positions, state, first_step):
    """After creations: add every held-back row that has not already been settled."""
    step = first_step
    for position in positions:
        step += 1
        state["current"] = step
        state["label"] = f"Adding held-back row {ctx.row_numbers[position]}"
        if ctx.results[position]["result"] != NOT_PROCESSED:
            continue  # declined or creation failed
        fields = ctx.pending_rows[position]
        try:
            sections = ctx.plan_cache[fields["plan_id"]]["sections"]
            kind, section, reason = locate_section(sections, fields)
            if kind != "ready":
                ctx.results[position] = new_result(
                    SKIPPED, reason or "Section still not found after creation")
                continue
            outcome = add_to_section(ctx, fields, section)
            outcome["reason"] = "; ".join(
                filter(None, ["Added after creating the missing section"
                              if outcome["result"] == ADDED else "", outcome["reason"]]))
            ctx.results[position] = outcome
        except Exception as exc:
            logger.exception("Held-back row %s failed unexpectedly", ctx.row_numbers[position])
            ctx.results[position] = new_result(
                FAILED, f"Unexpected error: {exc}. Check whether the content was added.")


def run_creations(ctx, approved, state):
    """Background job: create approved sections, then add the held-back rows."""
    positions = sorted(ctx.pending_rows)
    for step, request in enumerate(approved, start=1):
        state["current"] = step
        state["label"] = f"Creating section {step} of {len(approved)}"
        try:
            create_requested_section(ctx, request)
        except Exception as exc:
            logger.exception("Section creation failed unexpectedly")
            finish_rows(ctx, request["positions"], FAILED, f"Unexpected error: {exc}")
    add_held_rows(ctx, positions, state, len(approved))


def review_held_rows(root, ctx):
    """
    Ask the user about every held-back section creation. Declined rows are
    settled here. Returns the approved requests.
    """
    requests = list(ctx.section_requests.values())
    if not requests:
        return []
    approved, declined = review_one_by_one(
        root, requests, describe_request,
        intro_title="Missing Sections",
        intro_message=(
            f"{len(requests)} missing section(s) were found, affecting "
            f"{len(ctx.pending_rows)} row(s). Those rows have NOT been added yet; "
            "everything else has been processed.\n\n"
            "Review them one by one and choose which to create?\n\n"
            "No = skip all of those rows."),
        item_title="Missing section {number} of {total}",
        question="Create it and add the rows?",
    )
    for request in declined:
        finish_rows(ctx, request["positions"], SKIPPED,
                    "Missing section was not created (user declined)")
    return approved


def build_summary(ctx, total_rows, output_rows, unique_plans):
    counts = {}
    for item in ctx.results:
        counts[item["result"]] = counts.get(item["result"], 0) + 1
    lines = ["Processing complete.", "",
             f"Rows in file:        {total_rows}",
             f"Rows in output:      {output_rows}",
             f"All input rows kept: {'YES' if total_rows == output_rows else 'NO'}",
             f"Unique skill plans:  {unique_plans}", ""]
    for label in RESULT_ORDER:
        if counts.get(label):
            lines.append(f"{label}: {counts[label]}")
    if ctx.created_sections:
        lines += ["", f"Created: {ctx.created_sections} section(s)"]
    if counts.get(NEEDS_ATTENTION):
        lines += ["", "IMPORTANT: 'Needs attention' rows got a success status but Degreed",
                  "reported a problem. See the api_detail column."]
    return "\n".join(lines)


# ── Main ─────────────────────────────────────────────────────────────────────

def pick_columns(root, dataframe):
    """Column picker that insists on a section column. None = cancelled."""
    while True:
        column_map = choose_columns(
            root, dataframe, FIELDS, title=TOOL_NAME,
            intro="Choose which column in your file holds each value. Choose at least one "
                  "of Section Id / Section Title.")
        if column_map is None:
            return None
        if column_map["section_id"] or column_map["section_title"]:
            return column_map
        messagebox.showerror("Section Column Needed",
                             "Choose a Section Id column, a Section Title column, or both.",
                             parent=root)


def main():
    root, environment, api_base = init_tool()
    if not environment:
        return
    base_path = get_onedrive_path()

    show_input_requirements(
        root,
        tool_name=TOOL_NAME,
        accepted_formats=[".xlsx", ".csv"],
        required_columns=[item["label"] for item in FIELDS if not item.get("optional")],
        optional_columns=["Section Id and/or Section Title (at least one)"],
        columns_chosen_in_tool=True,
        notes=[
            "Other columns are allowed and are kept unchanged.",
            "Rows with missing required values are kept but not processed.",
            "If a row has a Section Id, only the ID is used (no title fallback).",
            "Titles are matched ignoring case and extra spaces; duplicate titles are skipped.",
            "Missing sections are NOT created during the run. At the end you are asked, "
            "one by one, which to create.",
            "Content already in the section is skipped.",
            "The plural content type (e.g. articles) is sent first; the type as written in "
            "your file is only tried if Degreed rejects it.",
            "Rows are processed one at a time.",
        ],
        output_changes=[
            "A results file with every original row and column, in the same order.",
            "Added columns: input_row, result, reason, api_status_code, api_detail, "
            "section_id_used, content_type_sent.",
            "Existing columns with those names are kept; the new ones get _1, _2, ... added.",
        ],
    )

    file_path, dataframe = pick_and_load_table(
        root, os.path.join(base_path, "inputs"), "Select skill plan content file")
    if dataframe is None:
        return
    if dataframe.empty:
        messagebox.showerror("Empty File", "The file contains no data rows.", parent=root)
        return

    column_map = pick_columns(root, dataframe)
    if not column_map:
        return

    total = len(dataframe)
    unique_plans = len({safe_str(value) for value in dataframe[column_map["plan_id"]]
                        if safe_str(value)})
    if not messagebox.askyesno(
        "Confirm",
        f"Tool: {TOOL_NAME}\nEnvironment: {environment}\n"
        f"File: {os.path.basename(file_path)}\nRows: {total}\n\n"
        "This will ADD content to skill plan sections.\n"
        "Missing sections are only created if you approve them at the end.\nContinue?",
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
    ctx = RunContext(token_manager=token_manager, base_url=api_base,
                     results=[new_result() for _ in range(total)], row_numbers=row_numbers)
    errors = []
    try:
        first = run_job_and_wait(root, f"{TOOL_NAME} - main pass", total,
                                 lambda state: scan_rows(dataframe, column_map, ctx, state))
        if first["error"]:
            errors.append(first["error"])

        approved = review_held_rows(root, ctx)
        if approved:  # declined rows were already settled during the review
            steps = len(approved) + len(ctx.pending_rows)
            second = run_job_and_wait(root, f"{TOOL_NAME} - creating and adding", steps,
                                      lambda state: run_creations(ctx, approved, state))
            if second["error"]:
                errors.append(second["error"])
    finally:
        # Scheduler created by this run (setup_scheduler makes a new one per call).
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            logger.warning("Scheduler shutdown failed", exc_info=True)

    output, names_used = add_result_columns(dataframe, {
        "input_row": row_numbers,
        "result": [r["result"] for r in ctx.results],
        "reason": [r["reason"] for r in ctx.results],
        "api_status_code": [r["api_status_code"] for r in ctx.results],
        "api_detail": [r["api_detail"] for r in ctx.results],
        "section_id_used": [r["section_id_used"] for r in ctx.results],
        "content_type_sent": [r["content_type_sent"] for r in ctx.results],
    })
    saved_path = save_table(root, output, timestamped_output_path(
        base_path, file_path, "skill_plan_content_add_results"),
        added_columns=names_used.values())

    summary = build_summary(ctx, total, len(output), unique_plans)
    for note in renamed_columns(names_used):
        summary += f"\nNote: {note}"
    if errors:
        summary += ("\n\nAn unexpected error stopped processing early: "
                    f"{errors[0]}\nRows marked 'Not processed' were not attempted.")
    summary += (f"\n\nResults saved to:\n{saved_path}" if saved_path
                else "\n\nTHE RESULTS FILE COULD NOT BE SAVED. Check the log before re-running.")

    show = messagebox.showwarning if (errors or not saved_path) else messagebox.showinfo
    show("Done", summary, parent=root)


if __name__ == "__main__":
    main()
