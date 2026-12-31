"""
POST one resource into a Pathway lesson or Skill Plan section.

Both Degreed endpoints take the same request body:
    {"data": [{"type": <content type>, "id": <content id>}]}
but they expect different type spellings (the calling tool decides the order
to try). The types are tried in order; the next one is only tried when Degreed
answers HTTP 400, meaning it did not accept the previous spelling.
"""

import logging

from utils.api_errors import api_details
from utils.api_request import api_request

logger = logging.getLogger(__name__)

SUCCESS_CODES = (200, 201, 204)
REJECTED_STATUS = 400


def post_resource(url, token_manager, content_id, type_candidates):
    """
    POST content_id to url, trying each type in type_candidates in order.

    Returns a dict:
        ok        - True when Degreed answered 200/201/204
        status    - HTTP status of the last attempt (None = no response)
        detail    - API error/detail text from the last attempt ('' if none).
                    On a 2xx response this is only filled when Degreed
                    reported a problem inside a successful response.
        type_sent - the type used in the last attempt
        attempts  - list of (type, status) for every attempt made
    """
    attempts = []
    outcome = {"ok": False, "status": None, "detail": "", "type_sent": "", "attempts": attempts}

    for position, content_type in enumerate(type_candidates):
        payload = {"data": [{"type": content_type, "id": content_id}]}
        logger.info("POST %s content %s as type '%s'", url, content_id, content_type)
        response = api_request(url=url, token_manager=token_manager, method="POST", data=payload)

        status = response.get("Status")
        attempts.append((content_type, status))
        outcome.update(
            ok=status in SUCCESS_CODES,
            status=status,
            detail=" | ".join(api_details(response)),
            type_sent=content_type,
        )

        if outcome["ok"]:
            return outcome
        has_another_type = position < len(type_candidates) - 1
        if status == REJECTED_STATUS and has_another_type:
            logger.info("Type '%s' rejected (400); trying '%s'",
                        content_type, type_candidates[position + 1])
            continue
        return outcome
    return outcome
