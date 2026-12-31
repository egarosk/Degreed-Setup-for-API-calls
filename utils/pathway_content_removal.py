"""
Remove one content item from a Degreed Pathway lesson.

Used by Bulk Remove Pathway Content (Scripts/delete_content_pathways.py) and
Content Clean Up Actions, so both remove content the same way. The logic is
unchanged from the original delete_content_pathways.py (tried and tested).

Two removal scenarios:
    1) The target is the lesson's only resource:
       Degreed will not delete the only resource directly, so a temporary
       placeholder is PATCHed in (replacing the target), then the placeholder
       is DELETEd, retrying with increasing delays.
    2) The lesson has other resources:
       The lesson's resource list is PATCHed with every resource except the
       target. PATCH replaces the whole list, so:
         - if any other resource lacks a content-id or type the row is REFUSED
           (that resource could not be sent back and would be lost);
         - after every PATCH the lesson is re-read and compared with what it
           should now contain. Anything missing is listed in 'needs_re_adding'.

Content type is not needed: the type sent back comes from the lesson itself.

Entry point: remove_content(fields, token_manager, base_url) where fields has
pathway_id, section_id, lesson_id, content_id (trimmed text). Returns
{"result", "reason", "api_detail", "needs_re_adding"} with result one of
DELETED, DELETED_PLACEHOLDER_LEFT, NEEDS_ATTENTION, FAILED, SKIPPED.

The caller must do the URL safety check first, and must process rows one at
a time (several rows can touch the same lesson).
"""

import logging
import time

from utils.api_request import api_request
from utils.api_errors import api_details, describe_response

logger = logging.getLogger(__name__)

PLACEHOLDER_CONTENT_ID = "nddwk0w"
PLACEHOLDER_TYPE = "Video"
PLACEHOLDER_RETRIES = 5
PLACEHOLDER_RETRY_BASE_DELAY = 5   # seconds, multiplied by attempt number
PATCH_OK_STATUSES = {200, 204}

# Re-reading the lesson straight after a PATCH may return slightly stale data,
# so an unexpected result is re-checked a few times before being reported.
VERIFY_ATTEMPTS = 3
VERIFY_DELAY_SECONDS = 3           # multiplied by attempt number

# Result values written to the 'result' column
DELETED = "Deleted"
DELETED_PLACEHOLDER_LEFT = "Deleted - placeholder left in lesson"
NEEDS_ATTENTION = "Needs attention"
FAILED = "Failed"
SKIPPED = "Skipped"
NOT_PROCESSED = "Not processed"


# ── Small helpers ────────────────────────────────────────────────────────────

def resources_url(base_url, pathway_id, section_id, lesson_id):
    return (
        f"{base_url}/pathways/{pathway_id}/sections/{section_id}"
        f"/lessons/{lesson_id}/relationships/resources"
    )


def same_id(api_value, input_value):
    """Compare an ID from the API with one from the file, as trimmed text."""
    return api_value is not None and str(api_value).strip() == input_value


def format_resources(resources):
    """[{'id': 'a1', 'type': 'Video'}] -> 'a1 (Video)'."""
    return "; ".join(f"{r['id']} ({r['type']})" for r in resources)


def new_result(result=NOT_PROCESSED, reason="", api_detail="", needs_re_adding=""):
    return {"result": result, "reason": reason, "api_detail": api_detail,
            "needs_re_adding": needs_re_adding}


# ── Reading the lesson ───────────────────────────────────────────────────────

def fetch_lesson_resources(fields, token_manager, base_url):
    """
    Read the pathway and return (resources_list, error_text).

    resources_list is None when the pathway, section or lesson could not be
    read. Parsing preserved from the original script:
        data -> attributes -> sections[section-id] -> lessons[lesson-id] -> resources
    """
    response = api_request(
        url=f"{base_url}/pathways/{fields['pathway_id']}",
        token_manager=token_manager,
        method="GET",
    )
    if response.get("Status") != 200 or not response.get("Data"):
        return None, f"Could not read pathway ({describe_response(response)})"

    sections = response["Data"].get("data", {}).get("attributes", {}).get("sections", [])
    section = next((s for s in sections if same_id(s.get("section-id"), fields["section_id"])), None)
    if section is None:
        return None, f"Section {fields['section_id']} not found in pathway {fields['pathway_id']}"

    lesson = next(
        (l for l in section.get("lessons", []) if same_id(l.get("lesson-id"), fields["lesson_id"])),
        None,
    )
    if lesson is None:
        return None, f"Lesson {fields['lesson_id']} not found in section {fields['section_id']}"

    return lesson.get("resources", []) or [], None


def plan_removal(resources, content_id):
    """
    Work out what the lesson should contain after removing content_id.

    Returns dict:
        target_count - how many times the target appears
        retained     - [{'type', 'id'}] for every other resource, in lesson order
        unusable     - other resources missing a content-id or type
        is_single    - target is the lesson's only resource
    """
    target_count, retained, unusable = 0, [], []
    for resource in resources:
        resource_id = resource.get("content-id")
        resource_type = resource.get("type")
        if same_id(resource_id, content_id):
            target_count += 1
        elif resource_id and resource_type:
            retained.append({"type": resource_type, "id": resource_id})
        else:
            unusable.append(resource)
    return {
        "target_count": target_count,
        "retained": retained,
        "unusable": unusable,
        "is_single": target_count == 1 and len(resources) == 1,
    }


def compare_lesson(resources, expected, content_id):
    """Return (missing_expected_resources, target_still_present)."""
    present = {str(r.get("content-id")).strip() for r in resources if r.get("content-id")}
    missing = [r for r in expected if str(r["id"]).strip() not in present]
    return missing, content_id in present


def verify_lesson(fields, expected, token_manager, base_url):
    """
    Re-read the lesson after a PATCH, re-checking if the result looks wrong.

    Returns (missing, target_still_present, error_text). On read failure
    missing/target are None.
    """
    missing = target_present = error = None
    for attempt in range(1, VERIFY_ATTEMPTS + 1):
        resources, error = fetch_lesson_resources(fields, token_manager, base_url)
        if resources is not None:
            missing, target_present = compare_lesson(resources, expected, fields["content_id"])
            if not missing and not target_present:
                return missing, target_present, None
        if attempt < VERIFY_ATTEMPTS:
            time.sleep(attempt * VERIFY_DELAY_SECONDS)
    return missing, target_present, error


# ── Removal ──────────────────────────────────────────────────────────────────

def remove_single(fields, token_manager, base_url):
    """Swap the only resource for the placeholder, then delete the placeholder."""
    url = resources_url(base_url, fields["pathway_id"], fields["section_id"], fields["lesson_id"])
    payload = {"data": [{"id": PLACEHOLDER_CONTENT_ID, "type": PLACEHOLDER_TYPE}]}

    patch = api_request(url=url, token_manager=token_manager, method="PATCH", data=payload)
    detail = " | ".join(api_details(patch))

    if patch.get("Status") not in PATCH_OK_STATUSES:
        # Nothing else was in the lesson, so nothing can need re-adding.
        # Check whether the target is actually gone despite the error.
        _, target_present, error = verify_lesson(fields, [], token_manager, base_url)
        if target_present is False:
            return new_result(
                NEEDS_ATTENTION,
                f"Placeholder PATCH returned status {patch.get('Status')}, but the content is "
                "no longer in the lesson. Check the lesson.",
                detail,
            )
        reason = f"Placeholder PATCH failed (status {patch.get('Status')}); lesson unchanged"
        if error:
            reason = (f"Placeholder PATCH failed (status {patch.get('Status')}); "
                      f"could not re-check lesson: {error}")
        return new_result(FAILED, reason, detail)

    for attempt in range(0, PLACEHOLDER_RETRIES + 1):
        if attempt:
            time.sleep(attempt * PLACEHOLDER_RETRY_BASE_DELAY)
            logger.info("Retrying placeholder deletion for lesson %s, attempt %s",
                        fields["lesson_id"], attempt)
        delete = api_request(url=url, token_manager=token_manager, method="DELETE", data=payload)
        if delete.get("Status") == 204:
            return new_result(DELETED, "Single item removed via placeholder swap", detail)

    return new_result(
        DELETED_PLACEHOLDER_LEFT,
        f"Content removed, but placeholder {PLACEHOLDER_CONTENT_ID} could not be deleted "
        f"after {PLACEHOLDER_RETRIES} retries",
        " | ".join(filter(None, [detail, describe_response(delete)])),
    )


def remove_from_multi(fields, plan, token_manager, base_url):
    """PATCH the lesson with every resource except the target, then verify."""
    url = resources_url(base_url, fields["pathway_id"], fields["section_id"], fields["lesson_id"])
    retained = plan["retained"]
    logger.info("PATCH payload for lesson %s: %s", fields["lesson_id"], retained)

    patch = api_request(url=url, token_manager=token_manager, method="PATCH",
                        data={"data": retained})
    status = patch.get("Status")
    patch_ok = status in PATCH_OK_STATUSES
    detail = " | ".join(api_details(patch))
    duplicate_note = (f" (target appeared {plan['target_count']} times; all removed)"
                      if plan["target_count"] > 1 else "")

    missing, target_present, error = verify_lesson(fields, retained, token_manager, base_url)

    if missing is None:
        return new_result(
            NEEDS_ATTENTION,
            f"PATCH returned status {status}, but the lesson could not be re-read to confirm: "
            f"{error}. Check that the lesson contains everything listed in needs_re_adding.",
            detail,
            "VERIFY - lesson should contain: " + format_resources(retained),
        )

    if missing:
        outcome = "PATCH succeeded" if patch_ok else f"PATCH failed (status {status})"
        return new_result(
            NEEDS_ATTENTION,
            f"{outcome} but {len(missing)} other resource(s) are no longer in the lesson "
            "and need adding back" + duplicate_note,
            detail,
            format_resources(missing),
        )

    if target_present:
        reason = (f"PATCH failed (status {status}); lesson unchanged" if not patch_ok
                  else "PATCH accepted but the content is still in the lesson")
        return new_result(FAILED, reason, detail)

    reason = "Removed via PATCH of lesson resources" + duplicate_note
    if not patch_ok:
        reason = (f"PATCH returned status {status}, but the lesson now matches the intended "
                  "result" + duplicate_note)
    return new_result(DELETED, reason, detail)


def remove_content(fields, token_manager, base_url):
    """
    Read the lesson, decide how to remove the target, and do it.
    The URL check must already have passed (or been approved by the user).

    Returns a result dict.
    """
    resources, error = fetch_lesson_resources(fields, token_manager, base_url)
    if resources is None:
        return new_result(SKIPPED, error)

    plan = plan_removal(resources, fields["content_id"])
    if plan["target_count"] == 0:
        return new_result(SKIPPED, f"Content {fields['content_id']} not found in lesson "
                                   f"{fields['lesson_id']}")

    if plan["unusable"]:
        return new_result(
            FAILED,
            f"Refused: {len(plan['unusable'])} other resource(s) in this lesson have no "
            "content-id or type, so they could not be sent back in the PATCH and would be "
            f"lost. Remove manually. Unreadable resource(s): {plan['unusable']}",
        )

    if plan["is_single"]:
        return remove_single(fields, token_manager, base_url)

    if not plan["retained"]:
        return new_result(
            FAILED,
            f"Refused: the lesson only contains this content ({plan['target_count']} copies); "
            "the PATCH would be empty",
        )

    return remove_from_multi(fields, plan, token_manager, base_url)
