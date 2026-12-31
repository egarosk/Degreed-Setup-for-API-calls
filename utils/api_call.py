"""
Send one Degreed API request and return a plain, predictable outcome.

Every write tool used to repeat the same block: try api_request, catch any
exception, check the status against a list, log, and keep only the status
code. call_api does that once and also keeps the API's own error text (via
utils.api_errors), so results files can say WHY something failed.

Outcome dict:
    ok      True when the HTTP status is in success_statuses
    status  HTTP status code, or None if no response was received
    detail  error/detail text from the response ("" if none). Can be set on
            a success too, e.g. a PATCH that returned an 'errors' list.
    data    parsed response body (None for 204 / empty / failed requests)

Nothing here decides what a failure MEANS for a tool; that stays in the tool.
"""

import logging

from utils.api_errors import api_details
from utils.api_request import api_request

logger = logging.getLogger(__name__)

SUCCESS_STATUSES = (200, 201, 204)


def call_api(url, token_manager, method="GET", data=None, success_statuses=SUCCESS_STATUSES):
    """Send one request. Never raises; failures come back with ok=False."""
    try:
        response = api_request(url=url, token_manager=token_manager, method=method, data=data)
    except Exception as error:
        logger.exception("%s %s raised an exception", method, url)
        return {"ok": False, "status": None, "detail": f"Request error: {error}", "data": None}

    status = response.get("Status")
    outcome = {
        "ok": status in success_statuses,
        "status": status,
        "detail": " | ".join(api_details(response)),
        "data": response.get("Data"),
    }
    if not outcome["ok"]:
        logger.error("%s %s failed (HTTP %s) %s", method, url, status, outcome["detail"])
    return outcome


def id_items(ids, item_type=None):
    """
    Build the 'data' list for a relationships POST/DELETE.

    item_type is included only when given, because the existing tools send
    different shapes and those are kept exactly:
        groups (manage tool)         {"id": ..., "type": "groups"}
        collaborators (remove tool)  {"id": ..., "type": "collaborators"}
        collaborators/groups (add)   {"id": ...}
    """
    if item_type:
        return [{"id": item_id, "type": item_type} for item_id in ids]
    return [{"id": item_id} for item_id in ids]
