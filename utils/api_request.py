import logging
import time
import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import NewConnectionError
from urllib3.util.retry import Retry
from auth import TokenManager
from http.client import RemoteDisconnected

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

MAX_ERROR_TEXT_LENGTH = 2000

# Methods that can safely be sent again after a timeout or dropped connection:
# sending them twice has the same effect as sending them once.
# POST and PATCH are NOT in this list. If one times out after it was sent,
# Degreed may already have made the change, and sending it again could create a
# duplicate (for example a second pathway). Those are only retried when the
# connection itself failed, so the request never reached Degreed.
SAFE_TO_RESEND = frozenset({"GET", "DELETE", "HEAD", "OPTIONS"})

UNCERTAIN_OUTCOME_MESSAGE = (
    "No response from Degreed after the request was sent ({error}). The change may or "
    "may not have been made. Check in Degreed before running this again."
)


def _request_never_sent(error):
    """
    True when the error happened while connecting, so nothing reached the server.

    Covers connection timeouts and failures to open a connection (for example
    no network or the name could not be resolved). Read timeouts and
    connections dropped after sending return False, because the server may
    already have acted on the request.
    """
    if isinstance(error, requests.exceptions.ConnectTimeout):
        return True
    if isinstance(error, requests.exceptions.ConnectionError) and error.args:
        reason = getattr(error.args[0], "reason", None)
        return isinstance(reason, NewConnectionError)
    return False


def _read_error_body(response):
    """
    Return the body of a failed response without ever raising.

    Returns parsed JSON (dict/list) when the body is valid JSON, otherwise the
    raw text (trimmed), or None when the body is empty. This lets tools record
    the API's own error 'detail'. Callers that only read 'Status' and 'Data'
    are unaffected.
    """
    try:
        if not response.content or not response.content.strip():
            return None
        try:
            return response.json()
        except ValueError:
            return response.text[:MAX_ERROR_TEXT_LENGTH]
    except Exception as exc:  # error parsing must never break the caller
        return f"Could not read error body: {exc}"


def api_request(url, token_manager=None, method="GET", data=None, max_retries=5, max_token_refreshes=2, timeout=10):
    """
    Send an HTTP request with bearer token, retry policy, and rate-limit handling.

    Features:
        - Injects a bearer token from TokenManager (created if 'None').
        - Retries transient server errors (500/502/503/504) with exponential backoff.
        - Handles rate limiting (429) by honouring numeric 'Retry-After' or backing off.
        - On 401, refreshes the token up to 'max_token_refreshes' times and retries.
        - Any HTTP method can be sent. Automatic retries of 500/502/503/504 only
          apply to GET and DELETE.
        - Network errors: GET/DELETE are retried. POST/PATCH (and other
          methods not in SAFE_TO_RESEND) are only retried if the connection
          could not be made. If one was sent but no response came back, it
          is NOT sent again; 'Status' is None and 'Error' says the change may
          or may not have been made.

    Args:
        url (str): API endpoint.
        token_manager (TokenManager | None): Token manager; one is created if omitted.
        method (str): HTTP verb ('GET', 'POST', 'PATCH', 'DELETE', ...).
        data (dict | None): JSON payload for methods that support a body.
        max_retries (int): Maximum retry attempts for transient errors.
        max_token_refreshes (int): Maximum token refresh attempts on 401.
        timeout (int): Request timeout in seconds.

    Returns:
        dict: {'Status': int | None, 'Data': dict | None}
              plus 'Error' (dict | list | str | None) when the request failed.
    """
    if token_manager is None:
        token_manager = TokenManager()

    headers = {'Authorization': f'Bearer {token_manager.get_access_token()}'}
    token_refresh_attempts = 0

    retries = Retry(
        total=max_retries,
        backoff_factor=0.5,
        status_forcelist=[500, 502, 503, 504],  # 429 handled manually below
        allowed_methods=frozenset(['GET', 'DELETE']),
        raise_on_status=False
    )
    adapter = HTTPAdapter(max_retries=retries)

    with requests.Session() as session:
        session.mount('https://', adapter)
        session.mount('http://', adapter)

        tries = 0
        while tries < max_retries:
            try:
                logger.info(f"Sending request to URL: {url}")
                response = session.request(method, url, headers=headers, json=data, timeout=timeout)
                status = response.status_code
                logger.info(f"Received status code: {status}")

                if status == 429:
                    retry_after = response.headers.get('Retry-After')
                    if retry_after and retry_after.isdigit():
                        delay = int(retry_after)
                        logger.warning(f"Rate limited (429). Retrying after {delay}s (Retry-After header).")
                    else:
                        delay = min(2 ** tries, 60)
                        logger.warning(f"Rate limited (429). Backing off for {delay}s.")
                    time.sleep(delay)
                    tries += 1
                    continue

                if status == 401:
                    if token_refresh_attempts >= max_token_refreshes:
                        logger.error("Max token refresh attempts exceeded. Aborting.")
                        return {'Status': 401, 'Data': None, 'Error': _read_error_body(response)}
                    logger.warning("401 Unauthorized. Refreshing token and retrying.")
                    try:
                        token_manager.refresh_access_token()
                    except Exception as exc:
                        # Degreed rejected the request (401), so nothing was changed.
                        # Say so, rather than reporting an uncertain outcome.
                        logger.error(f"Token refresh failed: {exc}")
                        return {'Status': 401, 'Data': None,
                                'Error': f"Access token could not be refreshed ({type(exc).__name__}). "
                                         "The request was rejected and nothing was changed."}
                    headers['Authorization'] = f'Bearer {token_manager.get_access_token()}'
                    token_refresh_attempts += 1
                    continue

                if status not in [200, 201, 204]:
                    logger.error(f"Request failed with status: {status}")
                    print(f"Response content: {response.text}")
                    return {'Status': status, 'Data': None, 'Error': _read_error_body(response)}

                if status == 204:
                    return {'Status': status, 'Data': None}
                
                # ── Handle 200/201 with an empty body (e.g. some PATCH/DELETE) ─
                if not response.content or not response.content.strip():
                    return {'Status': status, 'Data': None}
                
                try:
                    return {'Status': status, 'Data': response.json()}
                except ValueError as e:
                    logger.error(f"Failed to parse JSON response: {e}")
                    return {'Status': status, 'Data': None}

            except (requests.exceptions.RequestException, RemoteDisconnected) as e:
                if method.upper() not in SAFE_TO_RESEND and not _request_never_sent(e):
                    logger.error(f"{method} {url}: no response after sending ({e}). "
                                 "Not resending, to avoid making the change twice.")
                    return {'Status': None, 'Data': None,
                            'Error': UNCERTAIN_OUTCOME_MESSAGE.format(error=type(e).__name__)}
                tries += 1
                backoff = min(2 ** tries, 60)
                logger.warning(f"Request error: {e}. Retrying ({tries}/{max_retries}) after {backoff}s.")
                time.sleep(backoff)

        logger.error(f"Exceeded max retries ({max_retries}) for URL: {url}. Aborting.")
        return {'Status': None, 'Data': None, 'Error': f"No usable response after {max_retries} attempts"}
