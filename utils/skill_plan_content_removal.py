"""
Remove one content item from a Degreed Skill Plan section.

Used by Bulk Remove Skill Plan Content (Scripts/delete_content_skillplans.py)
and Content Clean Up Actions. The logic is unchanged from the original
delete_content_skillplans.py (tried and tested).

    DELETE /skill-plans/{plan}/sections/{section}/relationships/resources
    body: {"data": [{"id": content_id, "type": content_type}]}

If Degreed returns 400 for a known type name, it is retried once with the
plural form (e.g. "Video" -> "videos").

Entry point: delete_content(fields, token_manager, base_url) where fields has
plan_id, section_id, content_id, content_type (trimmed text). Returns
{"result", "reason", "api_status", "api_detail"} with result one of
DELETED or FAILED.

The caller must do the URL safety check first.
"""

import logging

from utils.api_request import api_request
from utils.api_errors import api_details

logger = logging.getLogger(__name__)

# Used only when Degreed returns 400 for the original type name.
TYPE_FALLBACKS = {"Video": "videos", "Course": "courses", "Article": "articles",
                  "Book": "books", "Event": "events"}

DELETED = "Deleted"
FAILED = "Failed"
SKIPPED = "Skipped"
NOT_PROCESSED = "Not processed"


def new_result(result=NOT_PROCESSED, reason="", api_status="", api_detail=""):
    return {"result": result, "reason": reason, "api_status": api_status,
            "api_detail": api_detail}


def send_delete(url, token_manager, content_id, content_type):
    payload = {"data": [{"id": content_id, "type": content_type}]}
    return api_request(url=url, token_manager=token_manager, method="DELETE", data=payload)


def delete_content(fields, token_manager, base_url):
    """Remove one content item from a skill plan section. Returns a result dict."""
    url = (f"{base_url}/skill-plans/{fields['plan_id']}/sections/{fields['section_id']}"
           "/relationships/resources")

    response = send_delete(url, token_manager, fields["content_id"], fields["content_type"])
    status = response.get("Status")
    if status == 204:
        return new_result(DELETED, "Removed", status)

    first_detail = " | ".join(api_details(response))
    fallback_type = TYPE_FALLBACKS.get(fields["content_type"])
    if status == 400 and fallback_type:
        logger.info("Retrying content %s with type '%s'", fields["content_id"], fallback_type)
        retry = send_delete(url, token_manager, fields["content_id"], fallback_type)
        if retry.get("Status") == 204:
            return new_result(DELETED, f"Removed (using type '{fallback_type}')",
                              retry.get("Status"), first_detail)
        retry_detail = " | ".join(api_details(retry))
        return new_result(
            FAILED,
            f"DELETE failed with type '{fields['content_type']}' (status 400) and "
            f"'{fallback_type}' (status {retry.get('Status')})",
            retry.get("Status"),
            " || ".join(filter(None, [first_detail, retry_detail])),
        )

    return new_result(FAILED, f"DELETE failed (status {status})", status, first_detail)
