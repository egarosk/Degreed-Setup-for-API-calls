import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import json
import logging
import shutil
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import pandas as pd
import tkinter as tk
from tkinter import messagebox, simpledialog

import Scripts.check_urls as url_checker
from Scripts.get_collaborators import get_user_email, parse_collaborator_user_ids
from Scripts.get_content_locations import (
    build_pathway_content_index, build_skill_plan_content_index,
)
from Scripts.get_groups_for_content import parse_pathway_groups, parse_skill_plan_groups
from utils import login_sites
from utils.api_call import call_api
from utils.background_job import run_job_and_wait
from utils.common import safe_str
from utils.export_all import ExportFetchError, build_request_url, fetch_all_records
from utils.path_utils import get_onedrive_path
from utils.skip_providers import is_skipped_provider
from utils.table_io import save_table
from utils.tool_setup import init_tool, start_token_manager, stop_scheduler

"""
Content Clean Up: find broken content in Pathways OR Skill Plans, in chunks,
and produce the file used to email their collaborators.

One button, two options: Pathways or Skill Plans. Each has its own CYCLE.

A cycle is one pass through every pathway (or every skill plan):
    - Starting a cycle: the full list is fetched (all pages; a partial list
      stops the run) and you choose, once, which visibility / AllEricsson /
      content type values to URL-check. Both are saved for the whole cycle.
    - Each run does one CHUNK. You enter how many URL checks to do (e.g. 5000).
      Whole pathways / plans are taken in list order until the chunk has at
      least that many URL checks, so a pathway is never split.
    - Running again offers to continue the cycle (you enter the next chunk
      size) or start a new cycle. A new cycle deletes everything temporary
      from the old one. A chunk that was stopped or crashed is resumed first.

What counts towards the chunk size:
    unique URLs that will actually be URL-checked in this chunk (selected,
    provider not skipped, has a url) and that have NOT already been checked
    earlier in the cycle. URLs checked in an earlier chunk are reused for
    every row that has them, so the same URL is never checked twice in a
    cycle. Rows that only reuse earlier results do not count.

Stages for each chunk (all saved, so a stop or crash resumes):
    1. GET /pathways/{id} (+ /pathways/{id}/groups) or GET /skill-plans/{id}
       for the next parents, in batches, until the chunk is full
    2. GET /content/{id} once per unique content item in those parents
    3. URL check of the chunk's URLs (unattended checker from check_urls.py)
    4. Collaborators for broken items in the chunk
    5. Files:
         For Emailing/<Pathways|Skill_Plans>_For_Emailing.xlsx  OVERWRITTEN
             with this chunk's broken items only (so nobody is emailed twice)
         outputs/Content_Clean_Up_<type>_Master_<cycle start>.xlsx
             every row of every finished chunk in the cycle (added to)
    6. The chunk's parents are marked done only after both files saved.

ASSUMPTIONS (cannot be verified from the code, check on the first real run):
    - The Pathway / Skill Plan list records include attributes.visibility. If
      not, VISIBILITY_OPTIONS is offered instead.
    - KNOWN_CONTENT_TYPES lists Degreed's content-type values. Types not in
      the list are always checked and are named in the chunk summary, so the
      list can be updated.
    - Skill Plan section resources may carry a "type" (see fetch_content).
    - Collections are read with ?limit=1000 (groups, collaborators).
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "-Pathway/Skill Plan Content Clean Up-"

ALL_ERICSSON_GROUP_ID = "qQ1Nl"
MAX_WORKERS = 5
PREFETCH_BATCH = 50            # parents fetched per batch while filling a chunk

EMAIL_FLAGS = {"DEAD", "ERROR", "AUTH_WALL", "NO_ACCESS", "REMOVED"}
NOT_FOUND = "NOT_FOUND"

# What Content Clean Up Actions will do for each issue (shown in the emailing
# file's planned_change column). Keep in line with DELETE_ISSUES and
# VISIBILITY_ISSUES in content_clean_up_actions.py.
REMOVAL_ISSUES = {"DEAD", "ERROR", "REMOVED", NOT_FOUND}
VISIBILITY_ISSUES = {"AUTH_WALL", "NO_ACCESS"}
REMOVAL_TEXT = "Removal of content"
VISIBILITY_TEXT = {"Pathway": "Visibility of pathway limited",
                   "Skill Plan": "Visibility of skill plan limited"}
FAILED = "FAILED"
OK = "OK"

RUNS_FOLDER = "Content Clean Up"
EMAIL_FOLDER = "For Emailing"
EMAIL_FILES = {"Pathway": "Pathways_For_Emailing.xlsx",
               "Skill Plan": "Skill_Plans_For_Emailing.xlsx"}
EMAIL_TABLE_NAME = "Table1"

PARENT_TYPES = OrderedDict([
    ("Pathway", {"plural": "Pathways", "endpoint": "pathways", "file_label": "Pathways"}),
    ("Skill Plan", {"plural": "Skill Plans", "endpoint": "skill-plans",
                    "file_label": "Skill_Plans"}),
])

# Offered in the scope dialog when the list records have no visibility.
VISIBILITY_OPTIONS = ["Public", "Group", "Author", "ProfileVisible"]
# Degreed content-type values offered in the scope dialog (NOT verified).
KNOWN_CONTENT_TYPES = ["Article", "Assessment", "Book", "Course", "Event", "Podcast", "Video", "Post", "Task"]

# Attributes read (in this order) for the pathway / skill plan's own Degreed
# link. NOT verified: if neither is in the API response the column is blank.
PARENT_URL_FIELDS = ("degreed-url", "url")

# Skill Plan resource types looked up somewhere other than /content/{id}.
ITEM_ENDPOINTS = {"pathways": "pathways", "skill-plans": "skill-plans"}
NOT_LOOKED_UP_TYPES = {"skills", "users", "groups", "providers", "opportunities"}
TYPE_ALIASES = {"pathway": "pathways", "skill-plan": "skill-plans", "skill": "skills",
                "user": "users", "group": "groups", "provider": "providers",
                "opportunity": "opportunities"}

SKIP_PARENT_FAILED = "Skipped - parent lookup failed"
SKIP_NO_CONTENT = "Skipped - no content"
SKIP_NOT_FOUND = "Skipped - content not found"
SKIP_LOOKUP_FAILED = "Skipped - content lookup failed"
SKIP_API_CHECKED = "Skipped - checked via API"
SKIP_TYPE = "Skipped - item type not checked"
SKIP_NOT_SELECTED = "Skipped - not selected"
SKIP_PROVIDER = "Skipped - provider"
SKIP_NO_URL = "Skipped - no url"
NOT_CHECKED = "Not Checked"

FILTER_COLUMNS = ("visibility", "AllEricsson", "content_type")
BLANK_OPTION = "(blank)"

RESULT_COLUMNS = [
    "parent_type", "parent_id", "parent_title", "parent_degreed_url", "visibility",
    "AllEricsson", "group_ids",
    "parent_lookup_status", "section_id", "section_title", "lesson_id", "lesson_title",
    "section_resource_id", "content_id", "resource_type",
    "content_type", "content_title", "provider", "url", "content_lookup_status",
    "content_lookup_detail", "selected_for_check", "url_check_status", "url_check_detail",
    "chunk",
]
EMAIL_COLUMNS = [
    "parent_id", "parent_title", "parent_degreed_url", "visibility", "AllEricsson",
    "section_id", "section_title",
    "lesson_id", "lesson_title", "content_id", "content_title", "content_type", "resource_type",
    "provider", "url", "issue", "issue_detail", "planned_change",
    "collaborator", "collaborator_lookup_status",
]


class StageError(Exception):
    """A stage could not finish. The run folder is kept so it can resume."""


def _stamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S")


# ── Run folder and stage stores ──────────────────────────────────────────────

class JsonlStore:
    """
    Results of one API stage, one JSON line per item (fsync'd, thread-safe).

    A later line for the same key replaces an earlier one. Items whose record
    has "final": True are done; anything else (e.g. a failed request) is tried
    again when the stage is resumed. A half-written last line (crash mid-write)
    is ignored.
    """

    def __init__(self, path):
        self.path = path
        self.records = OrderedDict()
        self._lock = threading.Lock()
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as handle:
                lines = handle.read().splitlines()
            for number, line in enumerate(lines, start=1):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                    self.records[entry["key"]] = entry["record"]
                except Exception:
                    level = logging.WARNING if number == len(lines) else logging.ERROR
                    logger.log(level, "Ignored unreadable line %s in %s", number, path)

    def is_final(self, key):
        return bool(self.records.get(key, {}).get("final"))

    def get(self, key, default=None):
        return self.records.get(key, default)

    def append(self, key, record):
        with self._lock:
            self.records[key] = record
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps({"key": key, "record": record}) + "\n")
                handle.flush()
                os.fsync(handle.fileno())


def write_json(path, data):
    """Write JSON atomically (temp file, fsync, replace)."""
    temp_path = f"{path}.tmp"
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp_path, path)


def read_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


# ── Cycle state ──────────────────────────────────────────────────────────────
#
# <base>/outputs/Content Clean Up/<environment>_<Pathways|Skill Plans>/
#     cycle.json            ids, done ids, selection, current chunk
#     parents.jsonl         structure (+ skill plan groups)
#     pathway_groups.jsonl  pathway groups
#     content.jsonl         content lookups
#     collaborators.jsonl   collaborator lookups
#     url_checkpoint.jsonl  every URL result in the cycle (reused by later chunks)
#     master_rows.jsonl     result rows of finished chunks, one record per parent
#     run.lock

def cycle_dir_for(base_path, environment, parent_type):
    folder = f"{environment}_{PARENT_TYPES[parent_type]['plural']}"
    return os.path.join(base_path, "outputs", RUNS_FOLDER, folder)


def cycle_path(cycle_dir):
    return os.path.join(cycle_dir, "cycle.json")


def save_cycle(cycle_dir, cycle):
    write_json(cycle_path(cycle_dir), cycle)


def load_cycle(cycle_dir):
    """The saved cycle, None if there is none. Raises StageError if unreadable."""
    try:
        return read_json(cycle_path(cycle_dir))
    except Exception as error:
        raise StageError(f"The saved cycle could not be read ({error}). Start a new cycle.")


def master_path_for(base_path, parent_type, cycle):
    label = PARENT_TYPES[parent_type]["file_label"]
    return os.path.join(base_path, "outputs",
                        f"Content_Clean_Up_{label}_Master_{cycle['created']}.xlsx")


def remaining_ids(cycle):
    done = set(cycle["done"])
    return [parent_id for parent_id in cycle["ids"] if parent_id not in done]


def choose_parent_type(root):
    """Pathways or Skill Plans. Returns a PARENT_TYPES key, or None."""
    window = tk.Toplevel(root)
    window.title(TOOL_NAME)
    window.grab_set()
    selected = {"value": None}
    tk.Label(window, text="What would you like to check?",
             font=("Segoe UI", 10, "bold")).pack(pady=(15, 10), padx=20)

    def pick(value):
        selected["value"] = value
        window.destroy()

    for parent_type, info in PARENT_TYPES.items():
        tk.Button(window, text=info["plural"], width=24,
                  command=lambda p=parent_type: pick(p)).pack(pady=3, padx=20)
    tk.Button(window, text="Cancel", width=12, command=window.destroy).pack(pady=(10, 15))
    root.wait_window(window)
    return selected["value"]


def ask_chunk_size(root, cycle, parent_type):
    left = len(remaining_ids(cycle))
    return simpledialog.askinteger(
        "Chunk Size",
        f"{left} of {len(cycle['ids'])} {PARENT_TYPES[parent_type]['plural'].lower()} are "
        "left in this cycle.\n\n"
        "How many URL checks should this run do? (e.g. 5000)\n\n"
        "Whole pathways/plans are added until the chunk reaches this number, so it "
        "may go a little over. URLs already checked earlier in the cycle are reused "
        "and do not count.",
        parent=root, minvalue=1,
    )


def open_or_start_cycle(root, ctx):
    """
    Returns (cycle, is_new) or (None, False) if cancelled.
    'New cycle' deletes the old cycle folder (temporary files only; master
    results files in outputs are kept).
    """
    cycle = load_cycle(ctx["cycle_dir"])
    plural = PARENT_TYPES[ctx["parent_type"]]["plural"]
    if cycle:
        left = len(remaining_ids(cycle))
        if cycle.get("chunk"):
            status = (f"Chunk {cycle['chunk']['number']} was not finished "
                      "(it will be resumed first).")
        elif left:
            status = f"{len(cycle['done'])} of {len(cycle['ids'])} done, {left} left."
        else:
            status = "This cycle is COMPLETE."
        answer = messagebox.askyesnocancel(
            f"{TOOL_NAME} - {plural}",
            f"A {plural} cycle for '{ctx['environment']}' started {cycle['created']}.\n"
            f"{status}\n\n"
            + ("Yes = continue this cycle\n" if left or cycle.get("chunk") else "")
            + "No = start a NEW cycle (all temporary files of this cycle are deleted; "
              "earlier master results files are kept)\n"
              "Cancel = stop",
            parent=root,
        )
        if answer is None:
            return None, False
        if answer and (left or cycle.get("chunk")):
            return cycle, False
        if answer:   # Yes on a complete cycle: nothing to continue
            return None, False
        shutil.rmtree(ctx["cycle_dir"], ignore_errors=True)
        logger.info("Old cycle deleted: %s", ctx["cycle_dir"])
    return start_cycle(root, ctx), True


def start_cycle(root, ctx):
    """Fetch the full list, ask the scope once, save the new cycle."""
    info = PARENT_TYPES[ctx["parent_type"]]
    try:
        records = fetch_all_records(build_request_url(f"{ctx['api_base']}/{info['endpoint']}"),
                                    ctx["token_manager"], info["plural"])
    except ExportFetchError as error:
        raise StageError(f"Could not get the full list of {info['plural']}.\n\n{error}")
    ids = list(dict.fromkeys(safe_str(r.get("id")) for r in records if safe_str(r.get("id"))))
    visibilities = sorted({safe_str(((r.get("attributes") or {}).get("visibility")))
                           for r in records} - {""})
    if not visibilities:
        logger.warning("List records have no visibility; offering VISIBILITY_OPTIONS")
        visibilities = list(VISIBILITY_OPTIONS)
    excluded = choose_check_scope(root, info["plural"], {
        "visibility": visibilities + [BLANK_OPTION],
        "AllEricsson": ["TRUE", "FALSE", "UNKNOWN"],
        "content_type": KNOWN_CONTENT_TYPES + [BLANK_OPTION],
    })
    if excluded is None:
        return None
    os.makedirs(ctx["cycle_dir"], exist_ok=True)
    cycle = {"environment": ctx["environment"], "parent_type": ctx["parent_type"],
             "created": _stamp(), "ids": ids, "done": [], "excluded": excluded,
             "chunk": None, "chunks_finished": 0}
    save_cycle(ctx["cycle_dir"], cycle)
    logger.info("New %s cycle: %s items", info["plural"], len(ids))
    return cycle


# ── Scope (asked once per cycle) ─────────────────────────────────────────────

def is_selected(row, excluded):
    """A row is checked unless one of its filter values was deselected."""
    return all(option_value(row[column]) not in set(excluded.get(column, []))
               for column in FILTER_COLUMNS)


def choose_check_scope(root, plural, options):
    """
    Let the user deselect values they do NOT want URL-checked. Everything is
    selected to start with. Values not in a list (e.g. a content type Degreed
    adds later) are always checked. Returns {column: [excluded values]} or None.
    """
    window = tk.Toplevel(root)
    window.title(f"{TOOL_NAME} - {plural}: what should be URL-checked?")
    window.grab_set()
    tk.Label(window, justify="left", text=(
        "Asked once for the whole cycle. Deselect what should NOT be URL-checked\n"
        "(Ctrl/Shift-click). A row is checked only if all three of its values are selected.\n"
        "Deleted content has no content type, so it is under (blank); keep (blank)\n"
        "selected if deleted content should go into the emailing file.\n"
        "Content types not listed here are always checked.")
    ).pack(padx=10, pady=8, anchor="w")
    frame = tk.Frame(window)
    frame.pack(padx=10, pady=5)
    listboxes = {}
    for index, column in enumerate(FILTER_COLUMNS):
        column_frame = tk.Frame(frame)
        column_frame.grid(row=0, column=index, padx=6, sticky="n")
        tk.Label(column_frame, text=column, font=("Segoe UI", 9, "bold")).pack()
        values = options[column]
        listbox = tk.Listbox(column_frame, selectmode="extended", exportselection=False,
                             height=min(max(len(values), 3), 15), width=24)
        for value in values:
            listbox.insert("end", value)
        listbox.select_set(0, "end")
        listbox.pack()
        listboxes[column] = (listbox, values)

    result: dict = {"value": None}
    
    def confirm():
        chosen = {column: set(listbox.curselection())
                  for column, (listbox, values) in listboxes.items()}
        empty = [column for column, picked in chosen.items() if not picked]
        if empty:
            messagebox.showerror("Nothing Selected",
                                 "Select at least one value in: " + ", ".join(empty),
                                 parent=window)
            return
        result["value"] = {column: [value for i, value in enumerate(values)
                                    if i not in chosen[column]]
                           for column, (listbox, values) in listboxes.items()}
        window.destroy()

    buttons = tk.Frame(window)
    buttons.pack(pady=10)
    tk.Button(buttons, text="Continue", width=12, command=confirm).pack(side="left", padx=5)
    tk.Button(buttons, text="Cancel", width=12, command=window.destroy).pack(side="left", padx=5)
    root.wait_window(window)
    return result["value"]


# ── Concurrent API stage ─────────────────────────────────────────────────────

def run_api_stage(root, title, keys, fetch_one, store):
    """
    Run fetch_one(key) -> record for every key not already final in store,
    MAX_WORKERS at a time, behind a progress window. Each record is saved as
    soon as it arrives. Raises StageError if the stage itself broke.
    """
    todo = [key for key in keys if not store.is_final(key)]
    logger.info("%s: %s to fetch (%s already done)", title, len(todo), len(keys) - len(todo))
    if not todo:
        return

    def safe_fetch(key):
        try:
            return fetch_one(key)
        except Exception as error:
            logger.exception("%s failed for %s", title, key)
            return {"final": False, "status": FAILED, "detail": f"Error: {error}"}

    def job(state):
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            futures = {executor.submit(safe_fetch, key): key for key in todo}
            for done, future in enumerate(as_completed(futures), start=1):
                store.append(futures[future], future.result())
                state["current"] = done
                state["label"] = f"{title}\n{done} of {len(todo)}"

    state = run_job_and_wait(root, title, len(todo), job)
    if state["error"] is not None:
        raise StageError(f"{title} stopped: {state['error']}")


def describe_failure(outcome):
    detail = f" {outcome['detail']}" if outcome.get("detail") else ""
    return f"HTTP {outcome.get('status')}{detail}".strip()


# ── Fetchers (endpoint-specific parsing stays with the existing parsers) ─────

def parent_url(attributes):
    """The pathway / skill plan's own Degreed link (first PARENT_URL_FIELDS found)."""
    for field in PARENT_URL_FIELDS:
        value = safe_str((attributes or {}).get(field))
        if value:
            return value
    return ""


def normalise_type(raw):
    value = safe_str(raw).lower()
    return TYPE_ALIASES.get(value, value)


def fetch_pathway(api_base, token_manager, pathway_id):
    """Pathway title, visibility and content items (section/lesson/content id)."""
    outcome = call_api(f"{api_base}/pathways/{pathway_id}", token_manager, "GET",
                       success_statuses=(200, 201))
    if not outcome["ok"]:
        return {"final": outcome["status"] == 404,
                "status": NOT_FOUND if outcome["status"] == 404 else FAILED,
                "detail": describe_failure(outcome)}
    data = (outcome["data"] or {}).get("data") or {}
    attributes = data.get("attributes") or {}
    items = []
    for content_id, locations in build_pathway_content_index(data).items():
        for location in locations:
            items.append({"content_id": content_id, "resource_type": "",
                          "section_id": location.get("section_id", ""),
                          "section_title": location.get("section_title", ""),
                          "lesson_id": location.get("lesson_id", ""),
                          "lesson_title": location.get("lesson_title", ""),
                          "section_resource_id": ""})
    return {"final": True, "status": OK, "title": safe_str(attributes.get("title")),
            "degreed_url": parent_url(attributes),
            "visibility": safe_str(attributes.get("visibility")), "items": items}


def fetch_pathway_groups(api_base, token_manager, pathway_id):
    outcome = call_api(f"{api_base}/pathways/{pathway_id}/groups?limit=1000", token_manager,
                       "GET", success_statuses=(200, 201))
    if not outcome["ok"] or not isinstance(outcome["data"], dict):
        return {"final": False, "status": FAILED, "detail": describe_failure(outcome)}
    return {"final": True, "status": OK, "group_ids": parse_pathway_groups(outcome["data"])}


def skill_plan_resource_types(data):
    """resource id -> type, where the API gives one (not verified that it does)."""
    types = {}
    for section in ((data or {}).get("attributes") or {}).get("sections", []) or []:
        for resource in section.get("resources", []) or []:
            resource_id = safe_str(resource.get("id"))
            if resource_id and resource.get("type"):
                types.setdefault(resource_id, normalise_type(resource.get("type")))
    return types


def fetch_skill_plan(api_base, token_manager, plan_id):
    """Skill plan name, visibility, content items and groups (one request)."""
    outcome = call_api(f"{api_base}/skill-plans/{plan_id}", token_manager, "GET",
                       success_statuses=(200, 201))
    if not outcome["ok"] or not isinstance(outcome["data"], dict):
        return {"final": outcome["status"] == 404,
                "status": NOT_FOUND if outcome["status"] == 404 else FAILED,
                "detail": describe_failure(outcome)}
    data = outcome["data"].get("data") or {}
    attributes = data.get("attributes") or {}
    types = skill_plan_resource_types(data)
    items = []
    for content_id, locations in build_skill_plan_content_index(data).items():
        for location in locations:
            items.append({"content_id": content_id, "resource_type": types.get(content_id, ""),
                          "section_id": location.get("section_id", ""),
                          "section_title": location.get("section_title", ""),
                          "lesson_id": "", "lesson_title": "",
                          "section_resource_id": location.get("section_resource_id", "")})
    return {"final": True, "status": OK, "title": safe_str(attributes.get("name")),
            "degreed_url": parent_url(attributes),
            "visibility": safe_str(attributes.get("visibility")), "items": items,
            "group_ids": parse_skill_plan_groups(outcome["data"]), "groups_ok": True}


def fetch_content(api_base, token_manager, key):
    """key = 'type|id'. Returns url/provider/content-type/title or a status."""
    resource_type, content_id = key.split("|", 1)
    endpoint = ITEM_ENDPOINTS.get(resource_type, "content")
    outcome = call_api(f"{api_base}/{endpoint}/{content_id}", token_manager, "GET",
                       success_statuses=(200, 201))
    if outcome["status"] == 404:
        return {"final": True, "status": NOT_FOUND, "detail": describe_failure(outcome)}
    if not outcome["ok"] or not isinstance(outcome["data"], dict):
        return {"final": False, "status": FAILED, "detail": describe_failure(outcome)}
    attributes = ((outcome["data"].get("data") or {}).get("attributes")) or {}
    if endpoint != "content":
        label = "Pathway" if endpoint == "pathways" else "Skill Plan"
        return {"final": True, "status": OK, "via_api": True, "url": "", "provider": "",
                "content_type": label,
                "title": safe_str(attributes.get("title") or attributes.get("name"))}
    return {"final": True, "status": OK, "via_api": False,
            "url": safe_str(attributes.get("url")),
            "provider": safe_str(attributes.get("provider")),
            "content_type": safe_str(attributes.get("content-type")),
            "title": safe_str(attributes.get("title"))}


def fetch_collaborators(api_base, token_manager, key, email_cache, cache_lock):
    """key = 'endpoint|id'. Returns collaborator emails or a failure."""
    endpoint, parent_id = key.split("|", 1)
    outcome = call_api(f"{api_base}/{endpoint}/{parent_id}/collaborators?limit=1000",
                       token_manager, "GET", success_statuses=(200, 201))
    if not outcome["ok"] or not isinstance(outcome["data"], dict):
        return {"final": False, "status": FAILED, "detail": describe_failure(outcome)}
    user_ids = parse_collaborator_user_ids(outcome["data"])
    if user_ids is None:
        return {"final": False, "status": FAILED, "detail": "Unexpected collaborators data"}
    emails = [get_user_email(user_id, f"{api_base}/users", token_manager, email_cache, cache_lock)
              for user_id in user_ids]
    return {"final": True, "status": OK, "emails": list(dict.fromkeys(e for e in emails if e))}


# ── Building the results table ───────────────────────────────────────────────

def all_ericsson_value(group_record):
    if not group_record or group_record.get("status") != OK:
        return "UNKNOWN"
    return "TRUE" if ALL_ERICSSON_GROUP_ID in group_record.get("group_ids", []) else "FALSE"


def content_key(item):
    """Lookup key for one content item: 'type|id' (type only where it matters)."""
    resource_type = item.get("resource_type", "")
    lookup_type = resource_type if resource_type in ITEM_ENDPOINTS else ""
    return f"{lookup_type}|{item['content_id']}"


def build_rows(parent_type, parent_ids, details, groups_for):
    """One row per content item per parent; a parent with no items keeps one row."""
    rows = []
    for parent_id in parent_ids:
        detail: dict = details.get(parent_id) or {"status": FAILED, "detail": "not fetched"}
        groups = groups_for(parent_id, detail)
        base = {
            "parent_type": parent_type, "parent_id": parent_id,
            "parent_title": detail.get("title", ""),
            "parent_degreed_url": detail.get("degreed_url", ""),
            "visibility": detail.get("visibility", ""),
            "AllEricsson": all_ericsson_value(groups),
            "group_ids": ", ".join((groups or {}).get("group_ids", [])),
            "parent_lookup_status": detail.get("status") if detail.get("status") == OK
            else f"{detail.get('status')}: {detail.get('detail', '')}".strip(": "),
        }
        items = (detail.get("items") or []) if detail.get("status") == OK else []
        if not items:
            rows.append({**base, "content_id": "", "resource_type": "", "section_id": "",
                         "section_title": "", "lesson_id": "", "lesson_title": "",
                         "section_resource_id": "", "_key": ""})
            continue
        for item in items:
            # Records saved by an older version of this tool have no IDs.
            item = {"section_id": "", "lesson_id": "", "section_resource_id": "", **item}
            rows.append({**base, **item, "_key": content_key(item)})
    return rows


def apply_content(rows, content_store):
    for row in rows:
        if row["parent_lookup_status"] != OK or not row["content_id"]:
            row.update(content_type="", content_title="", provider="", url="",
                       content_lookup_status="", content_lookup_detail="", _via_api=False)
            continue
        if row["resource_type"] in NOT_LOOKED_UP_TYPES:
            row.update(content_type=row["resource_type"], content_title="", provider="", url="",
                       content_lookup_status="NOT_LOOKED_UP", content_lookup_detail="",
                       _via_api=False)
            continue
        record = content_store.get(row["_key"]) or {"status": FAILED, "detail": "not fetched"}
        row.update(content_type=record.get("content_type", ""),
                   content_title=record.get("title", ""), provider=record.get("provider", ""),
                   url=record.get("url", ""), content_lookup_status=record.get("status"),
                   content_lookup_detail=record.get("detail", "") if record.get("status") != OK
                   else "", _via_api=bool(record.get("via_api")))


def option_value(value):
    return safe_str(value) or BLANK_OPTION


def skip_reason(row, selection):
    """The url_check_status for rows that will not be URL-checked, else ''."""
    if row["parent_lookup_status"] != OK:
        return SKIP_PARENT_FAILED
    if not row["content_id"]:
        return SKIP_NO_CONTENT
    if row["content_lookup_status"] == NOT_FOUND:
        return SKIP_NOT_FOUND
    if row["content_lookup_status"] == "NOT_LOOKED_UP":
        return SKIP_TYPE
    if row["content_lookup_status"] != OK:
        return SKIP_LOOKUP_FAILED
    if row["_via_api"]:
        return SKIP_API_CHECKED
    if not row["selected_for_check"]:
        return SKIP_NOT_SELECTED
    if is_skipped_provider(row["provider"]):
        return SKIP_PROVIDER
    if not row["url"]:
        return SKIP_NO_URL
    return ""


# ── Preparing parents and rows ───────────────────────────────────────────────

def prepare_parents(root, ctx, parent_ids):
    """Fetch structure, groups and content for parent_ids (anything cached is reused)."""
    api_base, token = ctx["api_base"], ctx["token_manager"]
    stores = ctx["stores"]
    if ctx["parent_type"] == "Pathway":
        run_api_stage(root, "Getting pathway content", parent_ids,
                      lambda pid: fetch_pathway(api_base, token, pid), stores["parents"])
        found = [p for p in parent_ids if stores["parents"].get(p, {}).get("status") == OK]
        run_api_stage(root, "Getting pathway groups", found,
                      lambda pid: fetch_pathway_groups(api_base, token, pid), stores["groups"])
    else:
        run_api_stage(root, "Getting skill plan content and groups", parent_ids,
                      lambda pid: fetch_skill_plan(api_base, token, pid), stores["parents"])
    rows = raw_rows(ctx, parent_ids)
    keys = list(dict.fromkeys(row["_key"] for row in rows
                              if row["_key"] and row["parent_lookup_status"] == OK
                              and row["resource_type"] not in NOT_LOOKED_UP_TYPES))
    run_api_stage(root, "Looking up content", keys,
                  lambda key: fetch_content(api_base, token, key), stores["content"])


def raw_rows(ctx, parent_ids):
    stores = ctx["stores"]
    if ctx["parent_type"] == "Pathway":
        return build_rows("Pathway", parent_ids, stores["parents"].records,
                          lambda pid, d: stores["groups"].get(pid))
    return build_rows("Skill Plan", parent_ids, stores["parents"].records,
                      lambda pid, d: d if d.get("status") == OK else None)


def rows_for(ctx, parent_ids, excluded):
    """Full result rows (before the URL check) for parent_ids."""
    rows = raw_rows(ctx, parent_ids)
    apply_content(rows, ctx["stores"]["content"])
    for row in rows:
        row["selected_for_check"] = bool(row["content_id"]) and is_selected(row, excluded)
        row["url_check_status"] = skip_reason(row, excluded) or NOT_CHECKED
        row["url_check_detail"] = ""
    return rows


def checked_urls(root, cycle_dir):
    """URLs already checked in this cycle (from the cycle's URL checkpoint)."""
    checkpoint = url_checker.CheckpointLog(os.path.join(cycle_dir, "url_checkpoint.jsonl"),
                                           os.path.join(cycle_dir, "url_list"), None)
    return set(checkpoint.load(root)) if checkpoint.exists() else set()


def build_chunk(root, ctx, cycle, limit):
    """
    Take whole parents in list order until the chunk has at least `limit` new
    URLs to check (or the cycle runs out). Returns the chunk's parent ids and
    its new-URL count. Parents fetched past the chunk stay cached for later.
    """
    already = checked_urls(root, ctx["cycle_dir"])
    remaining = remaining_ids(cycle)
    chunk, new_urls = [], set()
    position = 0
    while position < len(remaining) and len(new_urls) < limit:
        batch = remaining[position:position + PREFETCH_BATCH]
        position += PREFETCH_BATCH
        prepare_parents(root, ctx, batch)
        for parent_id in batch:
            chunk.append(parent_id)
            for row in rows_for(ctx, [parent_id], cycle["excluded"]):
                if row["url_check_status"] == NOT_CHECKED and row["url"] not in already:
                    new_urls.add(row["url"])
            if len(new_urls) >= limit:
                break
    return chunk, len(new_urls)


# ── Master results (every finished chunk in the cycle) ───────────────────────

def save_master(root, ctx, cycle, chunk_rows_by_parent):
    """
    Record this chunk's rows (one record per parent, so a resumed chunk
    replaces rather than duplicates), then rewrite the master file from all
    finished rows. Returns (expected_path, saved_path).
    """
    store = ctx["stores"]["master"]
    for parent_id, rows in chunk_rows_by_parent.items():
        store.append(parent_id, {"rows": rows})
    order = {parent_id: index for index, parent_id in enumerate(cycle["ids"])}
    all_rows = []
    for parent_id in sorted(store.records, key=lambda p: order.get(p, len(order))):
        all_rows.extend(store.records[parent_id]["rows"])
    master = pd.DataFrame(all_rows, columns=RESULT_COLUMNS)
    expected = master_path_for(ctx["base_path"], ctx["parent_type"], cycle)
    saved = save_table(root, master, expected, added_columns=list(master.columns))
    return expected, saved, len(master)


# ── URL check (reuses the unattended checker in check_urls.py) ───────────────

def run_url_check(root, run_dir, urls):
    """
    Check each URL once. Returns (results, complete, run) where results maps
    url -> result dict. Progress is kept in the run folder's checkpoint.
    """
    cu = url_checker
    checkpoint = cu.CheckpointLog(os.path.join(run_dir, "url_checkpoint.jsonl"),
                                  os.path.join(run_dir, "url_list"), None)
    if checkpoint.exists():
        results = checkpoint.load(root)
    else:
        checkpoint.start_new()
        results = OrderedDict()
    todo = [url for url in urls if url not in results]
    retry_waiting = [url for url in urls if url in results and cu.needs_retry(results[url])]
    if not todo and not retry_waiting:
        return results, True, None

    sites = login_sites.configured_sites()
    site_names = login_sites.sites_for_urls(todo + retry_waiting, sites)
    buckets = cu.split_by_engine(todo)
    site_by_name = {site["name"]: site for site in sites}
    needs_real_chrome = bool(buckets.get("browser")) or any(
        cu.login_bucket_for(site_by_name[n]["login_url"]) == "browser"
        for n in site_names)
    if needs_real_chrome and not cu.ensure_chrome_debugging():
        raise StageError(
            "Chrome could not be started with remote debugging. Close ALL Chrome windows "
            "and run Content Clean Up again (it will resume).")
    if site_names:
        cu.ask_to_log_in(root, [site_by_name[n] for n in site_names],
                         "Before the URL check starts, please make sure you are logged in.")
    elif buckets.get("browser"):
        messagebox.showinfo(
            "Log In If Needed",
            "Chrome is ready.\n\nMake sure you are logged into your company sites "
            "(SharePoint / internal Ericsson), including MFA, then click OK to start.\n\n"
            "After this it runs unattended.", parent=root)

    df = pd.DataFrame({"url": list(urls), cu.CHECK_STATUS_COL: NOT_CHECKED,
                       cu.CHECK_DETAIL_COL: ""})
    window, label, bar = cu.create_progress_window(root, title=f"{TOOL_NAME} - Checking URLs")
    pause = cu.PauseControl()
    stop_event = cu.add_pause_stop_controls(window, pause)
    run = cu.Run(root, df, "url", checkpoint, results, os.path.join(run_dir, "url_progress.csv"),
                 None, sites, window, label, bar, pause, stop_event)
    try:
        with cu.keep_awake():
            cu.run_all_passes(run, todo, list(urls))
    except Exception as error:
        logger.exception("URL check stopped with an unexpected error")
        run.notes.append(f"Unexpected error: {error}")
        stop_event.set()
    finally:
        try:
            window.destroy()
        except tk.TclError:
            pass
        run.saver.wait()
    unchecked = [url for url in urls if url not in run.results]
    complete = not run.stopped() and not unchecked
    return run.results, complete, run


# ── Emailing files ───────────────────────────────────────────────────────────

def email_issue(row):
    if row["content_lookup_status"] == NOT_FOUND:
        return NOT_FOUND, "Content no longer exists in Degreed (HTTP 404)"
    return row["url_check_status"], row["url_check_detail"]


def planned_change(issue, parent_type):
    """The change Content Clean Up Actions will make for this issue."""
    if issue in REMOVAL_ISSUES:
        return REMOVAL_TEXT
    if issue in VISIBILITY_ISSUES:
        return VISIBILITY_TEXT[parent_type]
    return ""


def needs_email(row):
    if not row["selected_for_check"]:
        return False
    return row["content_lookup_status"] == NOT_FOUND or row["url_check_status"] in EMAIL_FLAGS


def build_email_rows(rows, collaborator_store):
    """One row per broken item per collaborator; no collaborators -> one blank row."""
    output = {"Pathway": [], "Skill Plan": []}
    for row in rows:
        if not needs_email(row):
            continue
        issue, detail = email_issue(row)
        endpoint = "pathways" if row["parent_type"] == "Pathway" else "skill-plans"
        record = collaborator_store.get(f"{endpoint}|{row['parent_id']}") or {
            "status": FAILED, "detail": "not fetched"}
        base = {column: row.get(column, "") for column in EMAIL_COLUMNS}
        base.update(issue=issue, issue_detail=detail,
                    planned_change=planned_change(issue, row["parent_type"]))
        if record.get("status") != OK:
            output[row["parent_type"]].append({
                **base, "collaborator": "",
                "collaborator_lookup_status": f"FETCH_FAILED: {record.get('detail', '')}"})
            continue
        emails = record.get("emails") or []
        if not emails:
            output[row["parent_type"]].append({**base, "collaborator": "",
                                               "collaborator_lookup_status": "NO_COLLABORATORS"})
        for email in emails:
            output[row["parent_type"]].append({**base, "collaborator": email,
                                               "collaborator_lookup_status": OK})
    frames = {}
    for parent_type, items in output.items():
        if parent_type == "Pathway":
            columns = [c for c in EMAIL_COLUMNS if c != "resource_type"]
        else:
            columns = [c for c in EMAIL_COLUMNS if c not in ("lesson_id", "lesson_title")]
        frames[parent_type] = pd.DataFrame(items, columns=EMAIL_COLUMNS)[columns]
    return frames


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    root, environment, api_base = init_tool()
    if not environment:
        return
    base_path = get_onedrive_path()

    parent_type = choose_parent_type(root)
    if not parent_type:
        return
    plural = PARENT_TYPES[parent_type]["plural"]

    if not messagebox.askyesno(
        f"{TOOL_NAME} - {plural}",
        f"{TOOL_NAME} checks {plural} in chunks:\n\n"
        "1. A new cycle gets the full list and asks once what to URL-check\n"
        "2. Each run you choose how many URL checks to do; whole "
        f"{plural.lower()} are added until that number is reached\n"
        "3. Content is looked up, URLs are checked unattended (log in once at the start)\n"
        f"4. {EMAIL_FILES[parent_type]} is OVERWRITTEN with this chunk's broken items\n"
        "5. The cycle's master results file in outputs is added to\n\n"
        "URLs checked earlier in the cycle are reused, never checked twice.\n"
        "Providers in utils/skip_providers.py are never URL-checked.\n"
        "Progress is saved as it goes; if anything stops, run it again to resume.\n\n"
        f"Environment: {environment}\n\nRead-only: nothing is changed in Degreed. Continue?",
        parent=root,
    ):
        return

    cycle_dir = cycle_dir_for(base_path, environment, parent_type)
    os.makedirs(cycle_dir, exist_ok=True)
    lock = url_checker.RunLock(os.path.join(cycle_dir, "run.lock"))
    if not lock.acquire(root):
        return

    label = PARENT_TYPES[parent_type]["file_label"]
    log_handler, log_path = url_checker.start_run_log(
        os.path.join(base_path, "outputs", f"Content_Clean_Up_{label}_{_stamp()}.xlsx"))
    scheduler = None
    try:
        scheduler, token_manager = start_token_manager(root, environment)
        if token_manager is None:
            return
        ctx = {"root": root, "base_path": base_path, "api_base": api_base,
               "token_manager": token_manager, "environment": environment,
               "parent_type": parent_type, "cycle_dir": cycle_dir, "log_path": log_path}
        _run(root, ctx)
    except StageError as error:
        logger.error("%s", error)
        messagebox.showerror(
            "Run Stopped",
            f"{error}\n\nEverything finished so far is saved in:\n{cycle_dir}\n\n"
            f"Run {TOOL_NAME} again and choose to continue the cycle.", parent=root)
    finally:
        stop_scheduler(scheduler)
        lock.release()
        url_checker.stop_run_log(log_handler)


def open_stores(cycle_dir):
    path = lambda name: os.path.join(cycle_dir, name)  # noqa: E731
    return {"parents": JsonlStore(path("parents.jsonl")),
            "groups": JsonlStore(path("pathway_groups.jsonl")),
            "content": JsonlStore(path("content.jsonl")),
            "collaborators": JsonlStore(path("collaborators.jsonl")),
            "master": JsonlStore(path("master_rows.jsonl"))}


def _run(root, ctx):
    cycle, _ = open_or_start_cycle(root, ctx)
    if cycle is None:
        return
    cycle_dir, parent_type = ctx["cycle_dir"], ctx["parent_type"]
    ctx["stores"] = open_stores(cycle_dir)

    # ── 1. Chunk: resume the unfinished one, or build the next ──
    if cycle.get("chunk"):
        chunk = cycle["chunk"]
        logger.info("Resuming chunk %s (%s parents)", chunk["number"], len(chunk["ids"]))
        prepare_parents(root, ctx, chunk["ids"])
    else:
        if not remaining_ids(cycle):
            messagebox.showinfo(TOOL_NAME, "This cycle is complete. Nothing left to check.",
                                parent=root)
            return
        limit = ask_chunk_size(root, cycle, parent_type)
        if not limit:
            return
        ids, new_url_count = build_chunk(root, ctx, cycle, limit)
        chunk = {"number": cycle["chunks_finished"] + 1, "ids": ids, "limit": limit,
                 "new_urls": new_url_count, "started": _stamp()}
        cycle["chunk"] = chunk
        save_cycle(cycle_dir, cycle)
        logger.info("Chunk %s: %s parents, %s new URLs (limit %s)", chunk["number"],
                    len(ids), new_url_count, limit)

    # ── 2. Rows and URL check (earlier results reused) ──
    rows = rows_for(ctx, chunk["ids"], cycle["excluded"])
    for row in rows:
        row["chunk"] = chunk["number"]
    urls = list(dict.fromkeys(row["url"] for row in rows if row["url_check_status"] == NOT_CHECKED))
    already = checked_urls(root, cycle_dir)
    reused = sum(1 for url in urls if url in already)
    url_results, complete, url_run = run_url_check(root, cycle_dir, urls)
    for row in rows:
        result = url_results.get(row["url"]) if row["url_check_status"] == NOT_CHECKED else None
        if result:
            row["url_check_status"] = result["flag"]
            row["url_check_detail"] = result.get("detail", "")
    if not complete:
        stopped = url_run.stats.get("stop_reason") if url_run else None
        raise StageError(f"The URL check for chunk {chunk['number']} did not finish"
                         + (f" ({stopped})" if stopped else "") + ". No files were written.")

    # ── 3. Collaborators for broken items, emailing file (this chunk only) ──
    endpoint = PARENT_TYPES[parent_type]["endpoint"]
    parent_keys = list(dict.fromkeys(f"{endpoint}|{r['parent_id']}"
                                     for r in rows if needs_email(r)))
    email_cache, cache_lock = {}, threading.Lock()
    run_api_stage(root, "Getting collaborators", parent_keys,
                  lambda key: fetch_collaborators(ctx["api_base"], ctx["token_manager"], key,
                                                  email_cache, cache_lock),
                  ctx["stores"]["collaborators"])
    frame = build_email_rows(rows, ctx["stores"]["collaborators"])[parent_type]
    email_dir = os.path.join(ctx["base_path"], EMAIL_FOLDER)
    os.makedirs(email_dir, exist_ok=True)
    email_expected = os.path.join(email_dir, EMAIL_FILES[parent_type])
    email_saved = save_table(root, frame, email_expected, added_columns=list(frame.columns),
                             table_name=EMAIL_TABLE_NAME)

    # ── 4. Master results (added to) ──
    master_rows = pd.DataFrame(rows)[RESULT_COLUMNS]
    master_rows["selected_for_check"] = master_rows["selected_for_check"].map(
        lambda v: "TRUE" if v else "FALSE")
    by_parent = OrderedDict()
    for record in master_rows.to_dict("records"):
        by_parent.setdefault(record["parent_id"], []).append(record)
    master_expected, master_saved, master_count = save_master(root, ctx, cycle, by_parent)

    # ── 5. Mark done only if both files were written where expected ──
    finished = email_saved == email_expected and master_saved == master_expected
    if finished:
        cycle["done"] = list(dict.fromkeys(cycle["done"] + chunk["ids"]))
        cycle["chunk"] = None
        cycle["chunks_finished"] = chunk["number"]
        save_cycle(cycle_dir, cycle)
    show_summary(root, ctx, cycle, chunk, rows, frame, len(urls), reused, email_saved,
                 master_saved, master_count, finished, url_run)


def show_summary(root, ctx, cycle, chunk, rows, frame, url_count, reused, email_saved,
                 master_saved, master_count, finished, url_run):
    parent_type = ctx["parent_type"]
    plural = PARENT_TYPES[parent_type]["plural"]
    statuses = {}
    for row in rows:
        statuses[row["url_check_status"]] = statuses.get(row["url_check_status"], 0) + 1
    unlisted = sorted({row["content_type"] for row in rows
                       if row["content_type"] and row["content_type"] not in KNOWN_CONTENT_TYPES
                       and row["content_lookup_status"] == OK and not row["_via_api"]})
    left = len(remaining_ids(cycle))
    lines = [
        f"Chunk {chunk['number']} complete." if finished
        else f"Chunk {chunk['number']} finished with problems.",
        "",
        f"{plural} in this chunk: {len(chunk['ids'])}",
        f"Rows (content in a {parent_type.lower()}): {len(rows)}",
        f"URLs in this chunk: {url_count} ({reused} reused from earlier in the cycle)",
        f"Parents that could not be read: "
        f"{len({r['parent_id'] for r in rows if r['parent_lookup_status'] != OK})}",
        f"Content not found (deleted): "
        f"{sum(1 for r in rows if r['content_lookup_status'] == NOT_FOUND)}",
        "",
        "── URL check status (rows) ──",
        *(f"{status}: {number}" for status, number in sorted(statuses.items())),
        "",
        f"{EMAIL_FILES[parent_type]} rows: {len(frame)} (this chunk only)",
        f"Master results rows (whole cycle so far): {master_count}",
        "",
        f"Cycle progress: {len(cycle['done'])} of {len(cycle['ids'])} {plural.lower()} done, "
        f"{left} left.",
    ]
    if unlisted:
        lines += ["", "Content types not in KNOWN_CONTENT_TYPES (always checked): "
                  + ", ".join(unlisted)]
    if url_run and (url_run.notes or url_run.engine_errors):
        lines += ["", "── URL check problems ──", *url_run.notes,
                  *(f"Engine problem: {e}" for e in url_run.engine_errors)]
    lines += ["", "── Files ──",
              f"Emailing file: {email_saved or 'NOT SAVED'}",
              f"Master results: {master_saved or 'NOT SAVED'}"]
    if not finished:
        lines.append("\nThe chunk was NOT marked done because a file could not be saved "
                     "where expected. Run again and continue the cycle to redo this chunk's "
                     "files (nothing is checked again).")
    if ctx.get("log_path"):
        lines.append(f"\nLog: {ctx['log_path']}")
    show = messagebox.showinfo if finished else messagebox.showwarning
    show("Done", "\n".join(lines), parent=root)


if __name__ == "__main__":
    main()
