import time
import logging
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from auth import TokenManager
from http.client import RemoteDisconnected

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# How many times pagination may start again from the first page after Degreed
# reports 'already-used-next-value'. Without a limit this could loop forever.
MAX_PAGINATION_RESTARTS = 3

def get_pagination_request(url, token_manager=None, max_retries=5, max_token_refreshes=2):
    """
    Fetch a fully paginated dataset from a Degreed list endpoint with resilience.

    Features:
        - Injects a Bearer token from TokenManager (created if 'None').
        - Retries transient server errors (500/502/503/504) with backoff.
        - Handles rate limiting (429) with 'Retry-After' (numeric) or exponential backoff.
        - On 401, refreshes the token up to 'max_token_refreshes' times and retries.
        - Reads 'links.next' to iterate over pages.
        - Handles 'already-used-next-value' by restarting from the original URL
          (at most MAX_PAGINATION_RESTARTS times, then returns Status 400).

    Args:
        url (str): The initial request URL, including any query parameters.
        token_manager (TokenManager | None): Authentication manager; a new instance is created if omitted.
        max_retries (int): Maximum per-page retry attempts for transient errors.
        max_token_refreshes (int): Maximum token refresh attempts upon 401 before aborting.

    Returns:
        dict: A normalised envelope:
            {
                "Status": int | None,
                "Data": list,            # Aggregated 'data' items across pages
                "Next": str | None,      # Last observed 'links.next' value (if any)
                "Debug": {
                    "Url": str,
                    "DataCount": int,
                    "NextLink": str | None,
                    "TokenRefreshAttempts": int
                }
            }
    """
    if token_manager is None:
        token_manager = TokenManager()

    headers = {'Authorization': f'Bearer {token_manager.get_access_token()}'}
    debug_info = {
        "Url": url,
        "DataCount": 0,
        "NextLink": None,
        "TokenRefreshAttempts": 0
    }
    original_url = url
    all_data = []
    token_refresh_attempts = 0
    pagination_restarts = 0

    # Setup requests session with retries for connection errors and some status codes
    retries = Retry(
        total=max_retries,
        backoff_factor=0.5,
        status_forcelist=[500, 502, 503, 504],
        allowed_methods=frozenset(['GET']),
        raise_on_status=False  # We'll handle status codes manually
    )
    adapter = HTTPAdapter(max_retries=retries)

    with requests.Session() as session:
        session.mount('https://', adapter)
        session.mount('http://', adapter)

        while url:
            tries = 0
            while tries < max_retries:
                try:
                    logger.info(f"Requesting URL: {url}")
                    response = session.get(url, headers=headers, timeout=10)
                    status = response.status_code
                    logger.info(f"Received status code: {status}")

                    if status == 429:
                        retry_after = response.headers.get('Retry-After')
                        if retry_after and retry_after.isdigit():
                            delay = int(retry_after)
                            logger.warning(f"Rate limited (429). Retrying after {delay}s per Retry-After header.")
                        else:
                            delay = min(2 ** tries, 60)
                            logger.warning(f"Rate limited (429) with no/invalid Retry-After. Backing off for {delay}s.")
                        time.sleep(delay)
                        tries += 1
                        continue

                    if status == 401:
                        if token_refresh_attempts >= max_token_refreshes:
                            logger.error("Max token refresh attempts exceeded. Aborting.")
                            return {
                                "Status": 401,
                                "Data": all_data,
                                "Next": debug_info["NextLink"],
                                "Debug": debug_info
                            }
                        logger.warning("401 Unauthorized. Refreshing access token and retrying.")
                        token_manager.refresh_access_token()
                        headers['Authorization'] = f'Bearer {token_manager.get_access_token()}'
                        token_refresh_attempts += 1
                        debug_info["TokenRefreshAttempts"] = token_refresh_attempts
                        continue

                    # A 400 may contain Degreed's already-used-next-value error.
                    # Its body is not guaranteed to be valid JSON.
                    if status == 400:
                        error_code = ""
                        try:
                            error_json = response.json()
                            errors = error_json.get("errors", []) if isinstance(error_json, dict) else []
                            if errors and isinstance(errors[0], dict):
                                error_code = errors[0].get("code", "")
                        except (ValueError, TypeError, AttributeError, IndexError) as exc:
                            logger.warning(
                                "Received HTTP 400 with an unreadable/non-JSON error body: %s",
                                exc,
                            )

                        if error_code == "already-used-next-value":
                            if pagination_restarts >= MAX_PAGINATION_RESTARTS:
                                logger.error(
                                    "Next token already used %s times. Giving up.",
                                    pagination_restarts + 1,
                                )
                                return {
                                    "Status": status,
                                    "Data": all_data,
                                    "Next": debug_info["NextLink"],
                                    "Debug": debug_info
                                }
                            pagination_restarts += 1
                            logger.warning(
                                "Next token already used. Restarting pagination from beginning."
                            )
                            url = original_url
                            all_data = []
                            debug_info["DataCount"] = 0
                            debug_info["NextLink"] = None
                            break  # Exit retry loop and restart pagination


                    if status != 200:
                        logger.error(f"Unexpected status code {status} received. Aborting.")
                        return {
                            "Status": status,
                            "Data": all_data,
                            "Next": debug_info["NextLink"],
                            "Debug": debug_info
                        }

                    try:
                        json_response = response.json()
                    except ValueError as e:
                        logger.error(f"Failed to parse JSON response: {e}")
                        # Return what we have so far
                        return {
                            "Status": None,
                            "Data": all_data,
                            "Next": debug_info["NextLink"],
                            "Debug": debug_info
                        }

                    data = json_response.get('data', [])
                    links = json_response.get('links', {})

                    if isinstance(data, list):
                        all_data.extend(data)
                        debug_info["DataCount"] += len(data)
                        logger.debug(f"Appended {len(data)} items to data.")
                    elif isinstance(data, dict):
                        all_data.append(data)
                        debug_info["DataCount"] += 1
                        logger.debug("Appended 1 item (dict) to data.")
                    else:
                        logger.warning(f"Unexpected 'data' type: {type(data)}. Skipping.")

                    next_link = links.get('next')
                    debug_info["NextLink"] = next_link
                    url = next_link

                    time.sleep(0.1)  # Gentle pause

                    break  # Success, exit retry loop

                except (requests.exceptions.RequestException, RemoteDisconnected) as e:
                    tries += 1
                    backoff = min(2 ** tries, 60)
                    logger.warning(f"Request error: {e}. Retrying ({tries}/{max_retries}) after {backoff}s.")
                    time.sleep(backoff)
            else:
                logger.error(f"Exceeded max retries ({max_retries}) for URL: {url}. Aborting pagination.")
                return {
                    "Status": None,
                    "Data": all_data,
                    "Next": debug_info["NextLink"],
                    "Debug": debug_info
                }

    return {
        "Status": 200,
        "Data": all_data,
        "Next": debug_info["NextLink"],
        "Debug": debug_info
    }
