"""
Turn Degreed API responses into readable error text.

Works with the dict returned by utils.api_request.api_request:
    {'Status': ..., 'Data': ..., 'Error': ...}

'Error' holds the body of a failed response (JSON or text). 'Data' can also
contain an 'errors' list on a 2xx response (for example a PATCH that partly
worked), so both are checked.

Only fields actually present are reported; nothing is invented. JSON:API style
bodies are read from errors[].detail (falling back to title/message), plus any
top-level 'detail'/'message'/'error'.
"""

MAX_DETAIL_LENGTH = 1000


def _details_from_body(body):
    if body in (None, "", [], {}):
        return []
    if isinstance(body, str):
        return [body.strip()[:MAX_DETAIL_LENGTH]]
    if isinstance(body, list):
        details = []
        for item in body:
            details.extend(_details_from_body(item))
        return details
    if not isinstance(body, dict):
        return [str(body)[:MAX_DETAIL_LENGTH]]

    details = []
    errors = body.get("errors")
    if isinstance(errors, list):
        for error in errors:
            if isinstance(error, dict):
                text = error.get("detail") or error.get("title") or error.get("message")
                if text:
                    details.append(str(text))
            elif error:
                details.append(str(error))
    elif isinstance(errors, (str, dict)) and errors:
        details.extend(_details_from_body(errors))

    for key in ("detail", "message", "error"):
        value = body.get(key)
        if value and str(value) not in details:
            details.append(str(value))
    return details


def api_details(response):
    """
    Return a list of error/detail messages found in the response.

    For failures this reads 'Error'; for successes it reads any 'errors' /
    'detail' inside 'Data' (a successful response with no such fields gives []).
    """
    details = _details_from_body(response.get("Error"))
    data = response.get("Data")
    if isinstance(data, dict) and (data.get("errors") or data.get("detail")):
        details.extend(d for d in _details_from_body(data) if d not in details)
    return details


def describe_response(response):
    """'Status 400 | detail one | detail two' (or 'No response' if Status is None)."""
    status = response.get("Status")
    parts = [f"Status {status}" if status is not None else "No response from API"]
    parts.extend(api_details(response))
    return " | ".join(parts)
