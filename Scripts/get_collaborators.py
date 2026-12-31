import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
import threading

from tkinter import messagebox, simpledialog

from utils.api_request import api_request
from utils.bulk_get import (
    load_input,
    unique_ids,
    count_blank_ids,
    run_lookups,
    results_to_columns,
    save_output,
    show_completion_summary,
)
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.table_io import add_result_columns, plan_result_column_names, renamed_columns
from utils.tool_setup import init_tool, start_token_manager, stop_scheduler

"""
Read-only utility that adds collaborator emails to each Pathway or Skill Plan.

For each unique parent ID:
    GET /pathways/{id}/collaborators?limit=1000
        or
    GET /skill-plans/{id}/collaborators?limit=1000

Then each collaborator user ID is resolved with:
    GET /users/{id}
using organisation email, falling back to personal email. Each user is looked
up once per run (shared cache), however many items they collaborate on.

Collaborator collections are treated as a single response rather than
paginated. This assumes fewer than 1,000 collaborators per item.

All input rows and columns are kept. A "collaborators" column is added.
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Get Collaborator Emails"
MAX_WORKERS = 5
COLLABORATORS_COLUMN = "collaborators"
OUTPUT_COLUMNS = (COLLABORATORS_COLUMN,)
FAILURE_RESULT = {COLLABORATORS_COLUMN: "FETCH_FAILED"}

CONTENT_TYPES = {
    "Pathway": {
        "endpoint": "pathways",
        "id_column": "Pathway Id",
        "singular": "pathway",
    },
    "Skill Plan": {
        "endpoint": "skill-plans",
        "id_column": "Skill Plan Id",
        "singular": "skill plan",
    },
}


def choose_content_type(parent):
    """Ask whether the input contains Pathways or Skill Plans."""
    while True:
        choice = simpledialog.askstring(
            "Choose Content Type",
            "Enter the content type to process:\n\n1 = Pathway\n2 = Skill Plan",
            parent=parent,
        )
        if choice is None:
            return None
        choice = choice.strip().lower()
        if choice in {"1", "pathway", "pathways"}:
            return "Pathway"
        if choice in {"2", "skill plan", "skill plans", "skill-plan", "skill-plans"}:
            return "Skill Plan"
        messagebox.showerror("Invalid Choice", "Enter 1 for Pathway or 2 for Skill Plan.", parent=parent)


# ----------------------------------------------------------------------
# Users
# ----------------------------------------------------------------------

def get_user_email(user_id, users_url, token_manager, email_cache, cache_lock):
    """
    Resolve a user ID to organisation email, falling back to personal email.

    A user that cannot be resolved is kept in the output as its ID with a
    note, so no collaborator silently disappears.
    """
    with cache_lock:
        if user_id in email_cache:
            return email_cache[user_id]

    try:
        response = api_request(url=f"{users_url}/{user_id}", token_manager=token_manager, method="GET")
        status = response.get("Status")
        payload = response.get("Data")

        if status in (200, 201) and isinstance(payload, dict):
            data = payload.get("data", {}) or {}
            attributes = data.get("attributes", {}) if isinstance(data, dict) else {}
            attributes = attributes if isinstance(attributes, dict) else {}
            email = attributes.get("organization-email") or attributes.get("personal-email")
            if email:
                email = str(email).strip()
            else:
                logger.warning("User %s has no email; keeping user ID", user_id)
                email = f"{user_id} (no email)"
        else:
            logger.warning("Could not fetch user %s (HTTP %s)", user_id, status)
            email = f"{user_id} (lookup failed)"

    except Exception as error:
        logger.error("Exception fetching user %s: %s", user_id, error)
        email = f"{user_id} (lookup error)"

    with cache_lock:
        email_cache[user_id] = email
    return email


# ----------------------------------------------------------------------
# Collaborators
# ----------------------------------------------------------------------

def parse_collaborator_user_ids(payload):
    """
    Return unique collaborator user IDs in API order.

    Handles data as a list or a single dict, and falls back to
    attributes.id when the top-level id is missing.
    """
    collaborators = payload.get("data", []) or []
    if isinstance(collaborators, dict):
        collaborators = [collaborators]
    if not isinstance(collaborators, list):
        return None

    user_ids = []
    for collaborator in collaborators:
        if not isinstance(collaborator, dict):
            continue
        user_id = collaborator.get("id")
        if not user_id:
            attributes = collaborator.get("attributes", {}) or {}
            if isinstance(attributes, dict):
                user_id = attributes.get("id")
        if user_id and str(user_id).strip():
            user_ids.append(str(user_id).strip())

    return list(dict.fromkeys(user_ids))


def main():
    root, environment, api_base = init_tool()
    if not environment:
        return

    content_type = choose_content_type(root)
    if not content_type:
        return
    config = CONTENT_TYPES[content_type]
    id_column = config["id_column"]

    show_input_requirements(
        root,
        tool_name=TOOL_NAME,
        accepted_formats=(".xlsx", ".csv"),
        required_columns=(id_column,),
        notes=(
            "Other columns are allowed and will be preserved.",
            f"Duplicate {config['singular']} IDs are allowed and their rows are preserved.",
            f"Rows with a blank {id_column} are preserved but not sent to the API.",
            "The selected environment must have API access to the collaborators and users endpoints.",
            "Each item is assumed to have fewer than 1,000 collaborators.",
            f'If the file already has a "{COLLABORATORS_COLUMN}" column it is kept; '
            f'the new one is added as "{COLLABORATORS_COLUMN}_1".',
        ),
        output_changes=(
            f'Adds "{COLLABORATORS_COLUMN}" (comma-separated emails).',
            "Users without an email are shown as their user ID with a note, not removed.",
            'Failed collaborator lookups are marked "FETCH_FAILED"; no rows are removed.',
        ),
    )

    base_path = get_onedrive_path()
    file_path, df, columns = load_input(root, base_path, (id_column,),
                                        title=f"Select {content_type} input file")
    if df is None:
        return
    id_header = columns[id_column]

    ids = unique_ids(df[id_header])
    if not ids:
        messagebox.showerror(
            "Nothing to Do",
            f"No valid IDs were found in '{id_header}'.\n\nNo rows have been changed.",
            parent=root,
        )
        return

    renamed = renamed_columns(plan_result_column_names(df.columns, OUTPUT_COLUMNS))
    rename_note = ("\nAlready in your file (kept as-is):\n"
                   + "\n".join(f"- {note}" for note in renamed) + "\n") if renamed else ""

    if not messagebox.askyesno(
        "Confirm",
        f"Content type: {content_type}\n"
        f"Input rows: {len(df)}\n"
        f"Unique IDs to fetch: {len(ids)}\n"
        f"Rows with blank IDs (kept): {count_blank_ids(df[id_header])}\n"
        f"{rename_note}\n"
        "This will add collaborator emails to the existing data.\n"
        "Every original row and column will be kept. Continue?",
        parent=root,
    ):
        return

    scheduler, token_manager = start_token_manager(root, environment)
    if token_manager is None:
        return

    parent_url = f"{api_base}/{config['endpoint']}"
    users_url = f"{api_base}/users"
    email_cache = {}
    cache_lock = threading.Lock()

    def fetch_one(parent_id):
        response = api_request(
            url=f"{parent_url}/{parent_id}/collaborators?limit=1000",
            token_manager=token_manager,
            method="GET",
        )
        status = response.get("Status")
        payload = response.get("Data")
        if status not in (200, 201) or not isinstance(payload, dict):
            logger.warning("Collaborator lookup failed for %s (HTTP %s)", parent_id, status)
            return dict(FAILURE_RESULT)

        user_ids = parse_collaborator_user_ids(payload)
        if user_ids is None:
            logger.warning("Unexpected collaborators data for %s", parent_id)
            return dict(FAILURE_RESULT)

        emails = [
            get_user_email(user_id, users_url, token_manager, email_cache, cache_lock)
            for user_id in user_ids
        ]
        unique_emails = list(dict.fromkeys(email for email in emails if email))
        return {COLLABORATORS_COLUMN: ", ".join(unique_emails)}

    try:
        results, failed_ids = run_lookups(
            root, ids, fetch_one,
            title=f"Get {content_type} Collaborator Emails",
            failure_result=FAILURE_RESULT,
            max_workers=MAX_WORKERS,
        )
    finally:
        stop_scheduler(scheduler)
    if results is None:
        return

    output, added = add_result_columns(df, results_to_columns(df[id_header], results, OUTPUT_COLUMNS))
    save_path, notes = save_output(root, output, file_path, base_path, suffix="with_collaborators",
                                   added_columns=added.values())
    if save_path:
        show_completion_summary(
            root,
            original_rows=len(df),
            output_rows=len(output),
            unique_total=len(ids),
            failed_total=len(failed_ids),
            save_path=save_path,
            extra_lines=(f"Unique users resolved: {len(email_cache)}",),
            notes=(*renamed, *notes),
        )


if __name__ == "__main__":
    main()
