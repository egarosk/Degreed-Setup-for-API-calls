# engine_httpx.py
"""httpx engine for the public (no-login) bucket."""
import asyncio
import httpx

from utils.classification import classify_httpx
from utils.routing import domain_key, concurrency_for, delay_for, profile_key
from utils.site_profiles import get_profile

# A dropped connection / timeout is retried once after a short wait before it
# is reported as ERROR. Invalid URLs are not retried.
TRANSIENT_RETRY_DELAY = 3


def _describe_error(error):
    """'ConnectTimeout: ...' - httpx timeouts often have an empty message."""
    text = str(error)
    return f"{type(error).__name__}: {text}" if text else type(error).__name__


UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


async def _check_one(client, url, sem, delay, on_result, pause_event, stop_event,
                     should_skip=None):
    if stop_event.is_set():          # <-- fast exit before queuing on the sem
        return
    if should_skip and should_skip(url):   # held back by the caller; no result reported
        return
    async with sem:
        while pause_event.is_set():
            if stop_event.is_set():
                return
            await asyncio.sleep(0.3)
        if stop_event.is_set():
            return
        if should_skip and should_skip(url):
            return

        result = {"url": url, "http_status": None, "final_url": None,
                  "redirected": False, "flag": "OK", "detail": "", "engine": "httpx"}
        profile = get_profile(profile_key(url))
        for attempt in (1, 2):
            try:
                # Stream response headers first. Only read HTML pages; never
                # fetch binary attachment bodies into memory or onto disk.
                async with client.stream("GET", url) as resp:
                    ct = resp.headers.get("content-type", "").lower()
                    disposition = resp.headers.get("content-disposition", "").lower()
                    result["http_status"] = resp.status_code
                    result["final_url"] = str(resp.url)
                    result["redirected"] = str(resp.url).rstrip("/") != url.rstrip("/")
                    if (200 <= resp.status_code < 400 and
                            "attachment" in disposition and "text/html" not in ct and
                            not any(fragment.lower() in str(resp.url).lower()
                                    for fragment in profile.get("auth_wall_fragments", []))):
                        flag, detail = "OK", "attachment response (body not downloaded)"
                    else:
                        text = (await resp.aread()).decode(resp.encoding or "utf-8", errors="replace") if "text/html" in ct else ""
                        flag, detail = classify_httpx(profile, resp.status_code, str(resp.url), text, ct)
                    result["flag"] = flag
                    result["detail"] = detail
                break
            except httpx.UnsupportedProtocol as e:     # not a usable URL - no retry
                result["flag"] = "ERROR"
                result["detail"] = _describe_error(e)
                break
            except httpx.TransportError as e:          # timeouts, dropped connections, DNS
                if attempt == 1 and not stop_event.is_set():
                    await asyncio.sleep(TRANSIENT_RETRY_DELAY)
                    continue
                result["flag"] = "ERROR"
                result["detail"] = _describe_error(e)
            except Exception as e:
                result["flag"] = "ERROR"
                result["detail"] = _describe_error(e)
                break
        await on_result(result)
        await asyncio.sleep(delay)


async def run_httpx_engine(urls, on_result, pause_event, stop_event, should_skip=None,
                           transport=None):
    """
    should_skip(url): optional; True means do not check this URL now (no result
    is reported for it). transport: optional httpx transport (used by tests).
    """
    from collections import defaultdict
    lanes = defaultdict(list)
    for u in urls:
        lanes[domain_key(u)].append(u)

    async with httpx.AsyncClient(
        headers={"User-Agent": UA}, follow_redirects=True, timeout=15,
        transport=transport,
    ) as client:
        tasks = []
        for dk, lane_urls in lanes.items():
            sem = asyncio.Semaphore(concurrency_for(dk, "httpx"))
            delay = delay_for(dk, "httpx")
            for u in lane_urls:
                tasks.append(asyncio.create_task(
                    _check_one(client, u, sem, delay, on_result,
                               pause_event, stop_event, should_skip)))

        async def _watch_stop():
            while not stop_event.is_set():
                if all(t.done() for t in tasks):
                    return
                await asyncio.sleep(0.2)
            for t in tasks:
                if not t.done():
                    t.cancel()

        watcher = asyncio.create_task(_watch_stop())
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            watcher.cancel()