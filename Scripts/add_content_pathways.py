"""
Bulk-add content items to EXISTING Degreed Pathway lessons.

For each row the tool finds the target lesson, then POSTs the content into it:

    POST /pathways/{id}/sections/{section-id}/lessons/{lesson-id}/relationships/resources

Finding the target (behaviour preserved from the previous script):
    - Each pathway is fetched once and cached.
    - Section and lesson are matched by ID when an ID is supplied. If the ID is
      not found the row is skipped; the title is NOT used as a fallback.
    - Otherwise they are matched by title, ignoring case and extra spaces.
    - Two matches for the same title are ambiguous: the row is skipped and
      flagged rather than guessed.
    - Content already in the lesson is skipped (this also stops duplicate rows
      in the same file being added twice).

Missing sections and lessons:
    Nothing is created during the main pass. Rows that need a missing section
    or lesson are held back; everything else runs first. At the end the user is
    told how many are missing and can approve each creation one by one. Rows
    whose creation is declined are skipped; approved ones are created and the
    held-back rows are then added.

Content type:
    Pathways are sent the PLURAL type (articles, courses, ...), as the previous
    script did. Podcasts are sent as the Pathway type "episodes". If Degreed
    rejects a type with HTTP 400 (for example if it ever moves to singular
    names), the singular form is tried once. The type actually sent is recorded
    in the output.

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

TOOL_NAME = "Bulk Add Pathway Content"

# Result values written to the 'result' column
ADDED = "Added"
ALREADY_PRESENT = "Already present"
NEEDS_ATTENTION = "Needs attention"
SKIPPED = "Skipped"
FAILED = "Failed"
NOT_PROCESSED = "Not processed"
RESULT_ORDER = (ADDED, ALREADY_PRESENT, NEEDS_ATTENTION, SKIPPED, FAILED, NOT_PROCESSED)

CREATE_OK_CODES = (200, 201, 204)

# ── Input fields ─────────────────────────────────────────────────────────────

FIELDS = [
    {"key": "pathway_id", "label": "Pathway Id",
     "hints": ["Pathway Id", "pathway_id", "pathway-id"]},
    {"key": "content_id", "label": "Content Id (item to add)",
     "hints": ["content_id", "Content Id", "resource_id", "content-id"]},
    {"key": "content_type", "label": "Content Type",
     "hints": ["Content Type", "Content Item Type", "resource_type", "content_type"]},
    {"key": "section_id", "label": "Section Id", "optional": True,
     "hints": ["Section Id", "section_id", "section-id"]},
    {"key": "section_title", "label": "Section Title", "optional": True,
     "hints": ["Section Title", "section_title"]},
    {"key": "lesson_id", "label": "Lesson Id", "optional": True,
     "hints": ["Lesson Id", "lesson_id", "lesson-id"]},
    {"key": "lesson_title", "label": "Lesson Title", "optional": True,
     "hints": ["Lesson Title", "lesson_title"]},
    {"key": "pathway_title", "label": "Pathway Title (for messages only)", "optional": True,
     "hints": ["Pathway Title", "pathway_title"]},
]
REQUIRED_KEYS = ["pathway_id", "content_id", "content_type"]

# ── Content types ────────────────────────────────────────────────────────────
# (singular, plural). Pathways send the plural first, as the previous script
# did. The singular is only tried if Degreed rejects the plural with HTTP 400.

BASE_TYPES = [
    ("article", "articles"),
    ("assessment", "assessments"),
    ("book", "books"),
    ("course", "courses"),
    ("event", "events"),
    ("video", "videos"),
]
# Degreed calls podcasts "episodes" in Pathways (plural first, then singular).
PATHWAY_PODCAST_TYPES = ("episodes", "episode")
PODCAST_INPUTS = {"podcast", "podcasts", "episode", "episodes"}


def pathway_type_candidates(raw_type):
    """
    Return (types_to_try_in_order, recognised) for a Content Type value.

    Singular or plural input is accepted in any case. An unrecognised type is
    returned as given (and recognised is False) so Degreed can decide.
    """
    cleaned = safe_str(raw_type)
    key = cleaned.casefold()
    if key in PODCAST_INPUTS:
        return list(PATHWAY_PODCAST_TYPES), True
    for singular, plural in BASE_TYPES:
        if key in (singular, plural):
            return [plural, singular], True
    return [cleaned], False


# ── Run state ────────────────────────────────────────────────────────────────

@dataclass
class RunContext:
    """Everything one run shares between the main pass and the creation pass."""
    token_manager: object
    pathways_url: str
    results: list
    row_numbers: list
    pathway_cache: dict = field(default_factory=dict)
    pending_rows: dict = field(default_factory=dict)          # position -> fields
    section_requests: OrderedDict = field(default_factory=OrderedDict)
    lesson_requests: OrderedDict = field(default_factory=OrderedDict)
    created_sections: int = 0
    created_lessons: int = 0


def new_result(result=NOT_PROCESSED, reason="", status="", detail="",
               section_id="", lesson_id="", type_sent=""):
    return {"result": result, "reason": reason, "api_status_code": status,
            "api_detail": detail, "section_id_used": section_id,
            "lesson_id_used": lesson_id, "content_type_sent": type_sent}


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
    if not (fields["lesson_id"] or fields["lesson_title"]):
        return "No Lesson Id or Lesson Title supplied"
    return None


# ── Degreed API: reading and creating ────────────────────────────────────────

def get_pathway(pathway_id, pathways_url, token_manager):
    """
    GET a pathway. Returns (pathway "data" object or None, status, error_text).
    """
    logger.info("Fetching pathway %s", pathway_id)
    response = api_request(url=f"{pathways_url}/{pathway_id}", token_manager=token_manager,
                           method="GET")
    status = response.get("Status")
    body = response.get("Data")
    if status in (200, 201) and body:
        data = body.get("data")
        if data is not None:
            return data, status, ""
        return None, status, "Pathway response contained no data"
    return None, status, f"GET pathway failed ({describe_response(response)})"


def build_pathway_index(pathway_data):
    """
    Build a lookup from a GET /pathways/{id} "data" object.

    Parsing preserved from the previous script:
        attributes -> sections[section-id, title] -> lessons[lesson-id, title]
        -> resources[id, content-id]

    Returns {"sections": [ {"section_id", "title", "lessons": [
                 {"lesson_id", "title", "resource_ids": set()} ]} ]}
    Titles are not assumed unique, so these are lists, not dicts.
    """
    attributes = pathway_data.get("attributes", {}) or {}
    sections = []
    for section in attributes.get("sections", []) or []:
        lessons = []
        for lesson in section.get("lessons", []) or []:
            existing_ids = set()
            for resource in lesson.get("resources", []) or []:
                resource_id = safe_str(resource.get("id"))
                content_id = safe_str(resource.get("content-id"))
                if resource_id:
                    existing_ids.add(resource_id)
                if content_id:
                    existing_ids.add(content_id)
            lessons.append({
                "lesson_id": safe_str(lesson.get("lesson-id")),
                "title": safe_str(lesson.get("title")),
                "resource_ids": existing_ids,
            })
        sections.append({
            "section_id": safe_str(section.get("section-id")),
            "title": safe_str(section.get("title")),
            "lessons": lessons,
        })
    return {"sections": sections}


def create_pathway_section(pathway_id, title, pathways_url, token_manager):
    """Create a section. Returns (section_id or None, status, error_text, detail)."""
    payload = {"data": {"type": "pathway-section", "attributes": {"title": title}}}
    response = api_request(url=f"{pathways_url}/{pathway_id}/sections",
                           token_manager=token_manager, method="POST", data=payload)
    status = response.get("Status")
    detail = " | ".join(api_details(response))
    if status not in CREATE_OK_CODES:
        return None, status, f"Create section failed (status {status})", detail
    data = (response.get("Data") or {}).get("data") or {}
    section_id = safe_str(data.get("id")) or safe_str((data.get("attributes") or {}).get("section-id"))
    if not section_id:
        return None, status, "Section was created but Degreed returned no section id", detail
    return section_id, status, "", detail


def create_pathway_lesson(pathway_id, section_id, title, pathways_url, token_manager):
    """Create a lesson. Returns (lesson_id or None, status, error_text, detail)."""
    payload = {"data": {"type": "pathway-section-lessons", "attributes": {"title": title}}}
    response = api_request(url=f"{pathways_url}/{pathway_id}/sections/{section_id}/lessons",
                           token_manager=token_manager, method="POST", data=payload)
    status = response.get("Status")
    detail = " | ".join(api_details(response))
    if status not in CREATE_OK_CODES:
        return None, status, f"Create lesson failed (status {status})", detail
    data = (response.get("Data") or {}).get("data") or {}
    lesson_id = safe_str(data.get("id")) or safe_str((data.get("attributes") or {}).get("lesson-id"))
    if not lesson_id:
        return None, status, "Lesson was created but Degreed returned no lesson id", detail
    return lesson_id, status, "", detail


# ── Finding the target ───────────────────────────────────────────────────────

def locate_target(index, fields):
    """
    Decide where a row's content belongs.

    Returns (kind, section, lesson, reason):
        "ready"           - section and lesson found
        "missing_section" - section title not found (needs creating)
        "missing_lesson"  - section found, lesson title not found (needs creating)
        "skip"            - cannot safely continue; reason says why
    The row must already have passed validate_row().
    """
    sections = index["sections"]

    if fields["section_id"]:
        section_matches = [s for s in sections if s["section_id"] == fields["section_id"]]
        if not section_matches:
            return "skip", None, None, (
                f"Section Id '{fields['section_id']}' not found; title fallback was not "
                "used because an ID was supplied")
    else:
        wanted = normalise_title(fields["section_title"])
        section_matches = [s for s in sections if normalise_title(s["title"]) == wanted]
        if not section_matches:
            if fields["lesson_id"]:
                return "skip", None, None, (
                    f"Section title '{fields['section_title']}' not found, and a Lesson Id was "
                    "supplied, which cannot already exist in a new section")
            return "missing_section", None, None, ""
    if len(section_matches) > 1:
        return "skip", None, None, "Ambiguous section match; cannot safely resolve"
    section = section_matches[0]

    if fields["lesson_id"]:
        lesson_matches = [l for l in section["lessons"] if l["lesson_id"] == fields["lesson_id"]]
        if not lesson_matches:
            return "skip", section, None, (
                f"Lesson Id '{fields['lesson_id']}' not found in selected section; title "
                "fallback was not used because an ID was supplied")
    else:
        wanted = normalise_title(fields["lesson_title"])
        lesson_matches = [l for l in section["lessons"] if normalise_title(l["title"]) == wanted]
        if not lesson_matches:
            return "missing_lesson", section, None, ""
    if len(lesson_matches) > 1:
        return "skip", section, None, "Ambiguous lesson match; cannot safely resolve"
    return "ready", section, lesson_matches[0], ""


# ── Adding ───────────────────────────────────────────────────────────────────

def add_to_lesson(ctx, fields, section, lesson):
    """POST the content into the lesson. Returns a result dict."""
    where = {"section_id": section["section_id"], "lesson_id": lesson["lesson_id"]}

    if fields["content_id"] in lesson["resource_ids"]:
        return new_result(ALREADY_PRESENT, "Content is already in this lesson", **where)

    url = (f"{ctx.pathways_url}/{fields['pathway_id']}/sections/{section['section_id']}"
           f"/lessons/{lesson['lesson_id']}/relationships/resources")
    candidates, recognised = pathway_type_candidates(fields["content_type"])
    outcome = post_resource(url, ctx.token_manager, fields["content_id"], candidates)

    notes = []
    if not recognised:
        notes.append(f"Content type '{fields['content_type']}' not recognised; sent as given")
    if len(outcome["attempts"]) > 1:
        first_type, first_status = outcome["attempts"][0]
        notes.append(f"'{first_type}' was rejected (status {first_status}), so "
                     f"'{outcome['type_sent']}' was tried")

    common = {"status": outcome["status"], "detail": outcome["detail"],
              "type_sent": outcome["type_sent"], **where}

    if not outcome["ok"]:
        reason = f"POST failed (status {outcome['status']})"
        return new_result(FAILED, "; ".join([reason] + notes), **common)

    lesson["resource_ids"].add(fields["content_id"])
    if outcome["detail"]:
        reason = ("Degreed returned a success status but reported a problem; "
                  "check that the content is in the lesson")
        return new_result(NEEDS_ATTENTION, "; ".join([reason] + notes), **common)
    return new_result(ADDED, "; ".join(notes), **common)


# ── Main pass ────────────────────────────────────────────────────────────────

def get_cached_index(ctx, pathway_id):
    """Fetch each pathway once; failures are cached too so they are not retried per row."""
    if pathway_id not in ctx.pathway_cache:
        data, status, error = get_pathway(pathway_id, ctx.pathways_url, ctx.token_manager)
        ctx.pathway_cache[pathway_id] = {
            "index": build_pathway_index(data) if data is not None else None,
            "status": status,
            "error": error,
        }
    return ctx.pathway_cache[pathway_id]


def hold_for_section(ctx, position, fields):
    """Remember a row that needs a missing section (and its lesson) created."""
    key = (fields["pathway_id"], normalise_title(fields["section_title"]))
    request = ctx.section_requests.setdefault(key, {
        "kind": "section", "pathway_id": fields["pathway_id"],
        "pathway_title": fields["pathway_title"], "section_title": fields["section_title"],
        "lessons": OrderedDict(), "positions": [],
    })
    request["positions"].append(position)
    lesson = request["lessons"].setdefault(
        normalise_title(fields["lesson_title"]), {"title": fields["lesson_title"], "positions": []})
    lesson["positions"].append(position)
    ctx.pending_rows[position] = fields


def hold_for_lesson(ctx, position, fields, section):
    """Remember a row that needs a missing lesson created in an existing section."""
    key = (fields["pathway_id"], section["section_id"], normalise_title(fields["lesson_title"]))
    request = ctx.lesson_requests.setdefault(key, {
        "kind": "lesson", "pathway_id": fields["pathway_id"],
        "pathway_title": fields["pathway_title"], "section_id": section["section_id"],
        "section_title": section["title"], "lesson_title": fields["lesson_title"],
        "positions": [],
    })
    request["positions"].append(position)
    ctx.pending_rows[position] = fields


def process_row(ctx, position, fields):
    """Main-pass handling of one valid row."""
    cached = get_cached_index(ctx, fields["pathway_id"])
    if cached["index"] is None:
        ctx.results[position] = new_result(FAILED, cached["error"], cached["status"] or "")
        return

    kind, section, lesson, reason = locate_target(cached["index"], fields)
    if kind == "skip":
        ctx.results[position] = new_result(
            SKIPPED, reason, section_id=section["section_id"] if section else "")
    elif kind == "missing_section":
        hold_for_section(ctx, position, fields)
        ctx.results[position] = new_result(
            NOT_PROCESSED, "Waiting for a decision on creating the missing section")
    elif kind == "missing_lesson":
        hold_for_lesson(ctx, position, fields, section)
        ctx.results[position] = new_result(
            NOT_PROCESSED, "Waiting for a decision on creating the missing lesson",
            section_id=section["section_id"])
    else:
        ctx.results[position] = add_to_lesson(ctx, fields, section, lesson)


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

def held_requests(ctx):
    """Every held-back creation request, sections first."""
    return list(ctx.section_requests.values()) + list(ctx.lesson_requests.values())


def describe_request(request):
    pathway = request["pathway_title"] or request["pathway_id"]
    if request["kind"] == "section":
        lessons = ", ".join(f"'{item['title']}'" for item in request["lessons"].values())
        return (f"Pathway: {pathway}\n"
                f"Section '{request['section_title']}' does not exist.\n"
                f"Approving also creates the lesson(s) these rows need in it: {lessons}\n"
                f"Rows waiting: {len(request['positions'])}")
    return (f"Pathway: {pathway}\n"
            f"Section: '{request['section_title'] or request['section_id']}' (exists)\n"
            f"Lesson '{request['lesson_title']}' does not exist in it.\n"
            f"Rows waiting: {len(request['positions'])}")


def finish_rows(ctx, positions, result, reason, status="", detail=""):
    for position in positions:
        ctx.results[position] = new_result(result, reason, status, detail)


def find_section(index, section_id):
    return next(s for s in index["sections"] if s["section_id"] == section_id)


def create_section_with_lessons(ctx, request):
    """Create an approved section and the lessons its rows need."""
    pathway_id = request["pathway_id"]
    new_id, status, error, detail = create_pathway_section(
        pathway_id, request["section_title"], ctx.pathways_url, ctx.token_manager)
    if not new_id:
        finish_rows(ctx, request["positions"], FAILED, error, status, detail)
        return
    ctx.created_sections += 1
    section = {"section_id": new_id, "title": request["section_title"], "lessons": []}
    ctx.pathway_cache[pathway_id]["index"]["sections"].append(section)

    for lesson_request in request["lessons"].values():
        create_lesson_in(ctx, pathway_id, section, lesson_request["title"],
                         lesson_request["positions"])


def create_lesson_in(ctx, pathway_id, section, title, positions):
    """Create one lesson in a section and record it in the index (or fail its rows)."""
    new_id, status, error, detail = create_pathway_lesson(
        pathway_id, section["section_id"], title, ctx.pathways_url, ctx.token_manager)
    if not new_id:
        finish_rows(ctx, positions, FAILED, error, status, detail)
        return
    ctx.created_lessons += 1
    section["lessons"].append({"lesson_id": new_id, "title": title, "resource_ids": set()})


def add_held_rows(ctx, positions, state, first_step):
    """After creations: add every held-back row that has not already been settled."""
    step = first_step
    for position in positions:
        step += 1
        state["current"] = step
        fields = ctx.pending_rows[position]
        state["label"] = f"Adding held-back row {ctx.row_numbers[position]}"
        if ctx.results[position]["result"] != NOT_PROCESSED:
            continue  # declined or creation failed
        try:
            index = ctx.pathway_cache[fields["pathway_id"]]["index"]
            kind, section, lesson, reason = locate_target(index, fields)
            if kind != "ready":
                ctx.results[position] = new_result(
                    SKIPPED, reason or "Section or lesson still not found after creation")
                continue
            outcome = add_to_lesson(ctx, fields, section, lesson)
            outcome["reason"] = "; ".join(
                filter(None, ["Added after creating the missing section/lesson"
                              if outcome["result"] == ADDED else "", outcome["reason"]]))
            ctx.results[position] = outcome
        except Exception as exc:
            logger.exception("Held-back row %s failed unexpectedly", ctx.row_numbers[position])
            ctx.results[position] = new_result(
                FAILED, f"Unexpected error: {exc}. Check whether the content was added.")


def run_creations(ctx, approved, state):
    """Background job: create approved sections/lessons, then add the held-back rows."""
    positions = sorted(ctx.pending_rows)
    for step, request in enumerate(approved, start=1):
        state["current"] = step
        state["label"] = f"Creating {request['kind']} {step} of {len(approved)}"
        try:
            if request["kind"] == "section":
                create_section_with_lessons(ctx, request)
            else:
                section = find_section(ctx.pathway_cache[request["pathway_id"]]["index"],
                                       request["section_id"])
                create_lesson_in(ctx, request["pathway_id"], section,
                                 request["lesson_title"], request["positions"])
        except Exception as exc:
            logger.exception("Creation failed unexpectedly")
            finish_rows(ctx, request["positions"], FAILED, f"Unexpected error: {exc}")
    add_held_rows(ctx, positions, state, len(approved))


def review_held_rows(root, ctx):
    """
    Ask the user about every held-back creation. Declined rows are settled here.
    Returns the approved requests.
    """
    requests = held_requests(ctx)
    if not requests:
        return []
    sections = len(ctx.section_requests)
    lessons = len(ctx.lesson_requests)
    approved, declined = review_one_by_one(
        root, requests, describe_request,
        intro_title="Missing Sections / Lessons",
        intro_message=(
            f"{sections} missing section(s) and {lessons} missing lesson(s) were found, "
            f"affecting {len(ctx.pending_rows)} row(s). Those rows have NOT been added yet; "
            "everything else has been processed.\n\n"
            "Review them one by one and choose which to create?\n\n"
            "No = skip all of those rows."),
        item_title="Missing item {number} of {total}",
        question="Create it and add the rows?",
    )
    for request in declined:
        what = "section" if request["kind"] == "section" else "lesson"
        finish_rows(ctx, request["positions"], SKIPPED,
                    f"Missing {what} was not created (user declined)")
    return approved


def build_summary(ctx, total_rows, output_rows, unique_pathways):
    counts = {}
    for item in ctx.results:
        counts[item["result"]] = counts.get(item["result"], 0) + 1
    lines = ["Processing complete.", "",
             f"Rows in file:        {total_rows}",
             f"Rows in output:      {output_rows}",
             f"All input rows kept: {'YES' if total_rows == output_rows else 'NO'}",
             f"Unique pathways:     {unique_pathways}", ""]
    for label in RESULT_ORDER:
        if counts.get(label):
            lines.append(f"{label}: {counts[label]}")
    if ctx.created_sections or ctx.created_lessons:
        lines += ["", f"Created: {ctx.created_sections} section(s), {ctx.created_lessons} lesson(s)"]
    if counts.get(NEEDS_ATTENTION):
        lines += ["", "IMPORTANT: 'Needs attention' rows got a success status but Degreed",
                  "reported a problem. See the api_detail column."]
    return "\n".join(lines)


# ── Main ─────────────────────────────────────────────────────────────────────

def pick_columns(root, dataframe):
    """Column picker that insists on a section and a lesson column. None = cancelled."""
    while True:
        column_map = choose_columns(
            root, dataframe, FIELDS, title=TOOL_NAME,
            intro="Choose which column in your file holds each value. Choose at least one "
                  "of Section Id / Section Title and one of Lesson Id / Lesson Title.")
        if column_map is None:
            return None
        if not (column_map["section_id"] or column_map["section_title"]):
            messagebox.showerror("Section Column Needed",
                                 "Choose a Section Id column, a Section Title column, or both.",
                                 parent=root)
        elif not (column_map["lesson_id"] or column_map["lesson_title"]):
            messagebox.showerror("Lesson Column Needed",
                                 "Choose a Lesson Id column, a Lesson Title column, or both.",
                                 parent=root)
        else:
            return column_map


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
        optional_columns=[
            "Section Id and/or Section Title (at least one)",
            "Lesson Id and/or Lesson Title (at least one)",
            "Pathway Title (only used in messages)",
        ],
        columns_chosen_in_tool=True,
        notes=[
            "Other columns are allowed and are kept unchanged.",
            "Rows with missing required values are kept but not processed.",
            "If a row has a Section Id / Lesson Id, only the ID is used (no title fallback).",
            "Titles are matched ignoring case and extra spaces; duplicate titles are skipped.",
            "Missing sections/lessons are NOT created during the run. At the end you are "
            "asked, one by one, which to create.",
            "Content already in the lesson is skipped.",
            "The plural content type (e.g. articles) is sent first; the singular is only "
            "tried if Degreed rejects it. Podcasts are sent as 'episodes'.",
            "Rows are processed one at a time.",
        ],
        output_changes=[
            "A results file with every original row and column, in the same order.",
            "Added columns: input_row, result, reason, api_status_code, api_detail, "
            "section_id_used, lesson_id_used, content_type_sent.",
            "Existing columns with those names are kept; the new ones get _1, _2, ... added.",
        ],
    )

    file_path, dataframe = pick_and_load_table(
        root, os.path.join(base_path, "inputs"), "Select pathway content file")
    if dataframe is None:
        return
    if dataframe.empty:
        messagebox.showerror("Empty File", "The file contains no data rows.", parent=root)
        return

    column_map = pick_columns(root, dataframe)
    if not column_map:
        return

    total = len(dataframe)
    unique_pathways = len({safe_str(value) for value in dataframe[column_map["pathway_id"]]
                           if safe_str(value)})
    if not messagebox.askyesno(
        "Confirm",
        f"Tool: {TOOL_NAME}\nEnvironment: {environment}\n"
        f"File: {os.path.basename(file_path)}\nRows: {total}\n\n"
        "This will ADD content to pathway lessons.\n"
        "Missing sections/lessons are only created if you approve them at the end.\nContinue?",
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
    ctx = RunContext(token_manager=token_manager, pathways_url=f"{api_base}/pathways",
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
        "lesson_id_used": [r["lesson_id_used"] for r in ctx.results],
        "content_type_sent": [r["content_type_sent"] for r in ctx.results],
    })
    saved_path = save_table(root, output, timestamped_output_path(
        base_path, file_path, "pathway_content_add_results"),
        added_columns=names_used.values())

    summary = build_summary(ctx, total, len(output), unique_pathways)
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
