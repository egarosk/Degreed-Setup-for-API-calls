"""
Resolve Degreed user IDs from email addresses.

Previously copied into four scripts with small differences (only one cached
results, only one encoded the '@'). This is the single version.

    GET /users/{email}?identifier=email   ->   data.id

Outcomes are kept separate so a results file can tell them apart:
    OK         user found, id returned
    NOT_FOUND  the API answered 404 (no user with that email)
    FAILED     anything else: other HTTP status, no response, or a success
               response without an id

OK and NOT_FOUND are cached for the run. FAILED is not cached, so a later row
with the same email tries again. Safe to use from several threads.

Assumption that cannot be verified from the code: Degreed answers 404 for an
unknown email. Any other status is reported as FAILED with the status code,
so nothing is hidden if it actually uses a different code.
"""

import logging
import threading
from urllib.parse import quote

from utils.api_call import call_api

logger = logging.getLogger(__name__)

OK = "OK"
NOT_FOUND = "NOT_FOUND"
FAILED = "FAILED"


def is_email(value):
    """True if the string looks like an email address (same rule as before)."""
    return "@" in value and "." in value.split("@")[-1]


class UserLookup:
    """Cached email -> user ID lookup for one tool run."""

    def __init__(self, api_base, token_manager):
        self.users_url = f"{api_base}/users"
        self.token_manager = token_manager
        self._cache = {}
        self._lock = threading.Lock()

    def resolve(self, email):
        """
        Returns:
            (user_id or None, outcome, reason)
        The email is sent as typed (trimmed). The cache ignores case.
        """
        email = email.strip()
        key = email.lower()
        with self._lock:
            if key in self._cache:
                return self._cache[key]

        url = f"{self.users_url}/{quote(email, safe='')}?identifier=email"
        outcome = call_api(url, self.token_manager, "GET", success_statuses=(200, 201))

        if outcome["ok"]:
            body = outcome["data"] if isinstance(outcome["data"], dict) else {}
            user = body.get("data") if isinstance(body.get("data"), dict) else {}
            user_id = str(user.get("id") or "").strip()
            if user_id:
                result = (user_id, OK, "")
            else:
                result = (None, FAILED, f"{email}: lookup succeeded but no user id was returned")
        elif outcome["status"] == 404:
            result = (None, NOT_FOUND, f"{email}: no Degreed user with this email")
        else:
            detail = f" ({outcome['detail']})" if outcome["detail"] else ""
            result = (None, FAILED,
                      f"{email}: user lookup failed (HTTP {outcome['status']}){detail}")

        if result[1] != FAILED:
            with self._lock:
                self._cache[key] = result
        logger.info("User lookup %s -> %s", email, result[1])
        return result

    def resolve_many(self, emails):
        """
        Resolve several emails.

        Returns:
            (user_ids, problems) - user_ids in input order without duplicates;
            problems is one reason string per email that was not resolved.
        """
        user_ids, problems = [], []
        for email in emails:
            user_id, _, reason = self.resolve(email)
            if user_id:
                if user_id not in user_ids:
                    user_ids.append(user_id)
            else:
                problems.append(reason)
        return user_ids, problems
