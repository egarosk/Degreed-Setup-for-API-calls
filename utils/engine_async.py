# engine_async.py
"""Async Playwright engine: per-domain lanes + a global CPU cap, profile-driven state detection."""
import asyncio
import logging
from collections import defaultdict

from playwright.async_api import async_playwright, TimeoutError as PWTimeout

from utils.routing import domain_key, concurrency_for, delay_for, profile_key
from utils.site_profiles import get_profile
from utils.classification import classify_rendered

logger = logging.getLogger(__name__)

# Max concurrent browser pages across ALL lanes at once. This is your CPU
# ceiling - it protects the machine regardless of how many domains are active.
GLOBAL_CONCURRENCY = 5


async def _check_one(context, url):
    """Navigate to one URL and classify it via live-DOM state detection."""
    result = {
        "url": url, "http_status": None, "final_url": None,
        "redirected": False, "flag": "OK", "detail": "", "engine": "chromium",
    }
    if not isinstance(url, str) or not url.strip().lower().startswith(("http://", "https://")):
        result["flag"] = "ERROR"
        result["detail"] = "Not a valid URL"
        return result

    url = url.strip()
    profile = get_profile(profile_key(url))
    page = await context.new_page()

    # Download events indicate an available attachment, not a failed navigation.
    # Cancel immediately: the checker must never retain downloaded resources.
    download_seen = asyncio.Event()
    download_tasks = []

    async def cancel_download(download):
        try:
            await download.cancel()
        except Exception as error:
            logger.debug("Could not cancel download for %s: %s", url, error)

    def handle_download(download):
        download_seen.set()
        logger.info("Download initiated for %s: %s", url, download.suggested_filename)
        download_tasks.append(asyncio.create_task(cancel_download(download)))

    page.on("download", handle_download)
    try:
        resp = await page.goto(
            url, wait_until="domcontentloaded",
            timeout=profile.get("nav_timeout", 25000),
        )
        status = resp.status if resp else None
        final_url = page.url

        result["http_status"] = status
        result["final_url"] = final_url
        result["redirected"] = (final_url or "").rstrip("/") != url.rstrip("/")

        content_type = ""

        if resp:
            try:
                headers = await resp.all_headers()
                content_type = headers.get("content-type", "").lower()
            except Exception:
                content_type = ""

        flag, detail = await classify_rendered(
            page=page,
            profile=profile,
            status=status,
            final_url=final_url,
            content_type=content_type,
        )

        # Successfully triggered a document download.
        if download_seen.is_set() and flag in ("CHECK_MANUAL", "ERROR"):
            flag = "OK"
            detail = "download detected"

        result["flag"] = flag
        result["detail"] = detail

    except PWTimeout:
        if download_seen.is_set():
            result["flag"] = "OK"
            result["detail"] = "download initiated (cancelled; file not retained)"
        else:
            result["flag"] = "ERROR"
            result["detail"] = f"navigation timeout after {profile.get('nav_timeout', 25000)}ms"
    except Exception as e:
        # Playwright raises "Download is starting" for direct attachments.
        # Only classify it as available if a real download event was observed.
        if "download is starting" in str(e).lower():
            try:
                await asyncio.wait_for(download_seen.wait(), timeout=2)
            except asyncio.TimeoutError:
                pass
            if download_seen.is_set():
                result["flag"] = "OK"
                result["detail"] = "download initiated (cancelled; file not retained)"
            else:
                result["flag"] = "CHECK_MANUAL"
                result["detail"] = "navigation reported download, but no download event confirmed"
        else:
            result["flag"] = "ERROR"
            result["detail"] = str(e)
    finally:
        if download_tasks:
            await asyncio.gather(*download_tasks, return_exceptions=True)
        try:
            await page.close()
        except Exception:
            pass
    return result


class LaneRunner:
    """
    Runs all URLs for ONE domain lane, respecting its per-domain concurrency
    cap AND a shared global cap. Reports each result via `on_result`.
    """
    def __init__(self, context, dkey, engine, urls, on_result,
                 pause_event, stop_event, auth_wall_event, global_sem, should_skip=None):
        self.context = context
        self.dkey = dkey
        self.engine = engine
        self.urls = urls
        self.on_result = on_result
        self.pause_event = pause_event
        self.stop_event = stop_event
        self.auth_wall_event = auth_wall_event
        self.global_sem = global_sem                     # shared CPU ceiling
        self.should_skip = should_skip                   # caller can hold URLs back
        self.sem = asyncio.Semaphore(concurrency_for(dkey, engine))
        self.delay = delay_for(dkey, engine)

    async def _worker(self, url):
        if self.stop_event.is_set():          # <-- fast exit before queuing
            return
        if self.should_skip and self.should_skip(url):
            return
        async with self.global_sem:
            async with self.sem:
                # Only Pause holds the lanes. An AUTH_WALL no longer stops every
                # lane; the caller decides what a run of login walls means.
                while self.pause_event.is_set():
                    if self.stop_event.is_set():
                        return
                    await asyncio.sleep(0.3)
                if self.stop_event.is_set():
                    return
                if self.should_skip and self.should_skip(url):
                    return

                result = await _check_one(self.context, url)
                result["engine"] = self.engine
                result["domain"] = self.dkey

                if result["flag"] == "AUTH_WALL":
                    logger.warning(f"AUTH_WALL hit on {self.dkey}: {url}")
                    self.auth_wall_event.set()

                await self.on_result(result)
                await asyncio.sleep(self.delay)

    async def run(self):
        tasks = [asyncio.create_task(self._worker(u)) for u in self.urls]

        # Watch for stop and cancel everything still pending.
        async def _watch_stop():
            while not self.stop_event.is_set():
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


async def run_chromium_engine(urls, on_result, pause_event, stop_event,
                              auth_wall_event, cdp_endpoint=None,
                              user_data_dir=None, headless=False,
                              global_concurrency=GLOBAL_CONCURRENCY, should_skip=None):
    """
    Run the chromium/browser engine over `urls`, grouped into per-domain lanes
    that execute concurrently, capped globally by `global_concurrency`.

    If cdp_endpoint is given -> connect to verified real Chrome (browser bucket).
    Else -> launch installed Chrome with its own persistent profile (chromium bucket).
    """
    # Every result is labelled with the engine that actually checked it
    # ('browser' or 'chromium'), so a URL forced into real Chrome by a retry
    # is not mislabelled with its normal route.
    # should_skip(url): optional; True means do not check this URL now.
    # Raises RuntimeError if real Chrome cannot be reached over CDP.
    engine_name = "browser" if cdp_endpoint else "chromium"
    lanes = defaultdict(list)
    for u in urls:
        lanes[domain_key(u)].append(u)

    # One shared semaphore = the hard ceiling on total concurrent pages.
    global_sem = asyncio.Semaphore(global_concurrency)

    async with async_playwright() as p:
        if cdp_endpoint:
            try:
                browser = await p.chromium.connect_over_cdp(
                    cdp_endpoint,
                    timeout=30000
                )
            except Exception as e:
                logger.error(
                    f"Failed to connect to Chrome CDP: {e}"
                )
                raise RuntimeError(f"Could not connect to Chrome: {e}") from e
            context = browser.contexts[0] if browser.contexts else await browser.new_context()
            close_browser = False
        else:
            if user_data_dir is None:
                raise ValueError(
                    "user_data_dir is required when cdp_endpoint is not provided"
                )
            context = await p.chromium.launch_persistent_context(
                user_data_dir=user_data_dir,
                headless=headless,
                channel="chrome",
            )
            browser = None
            close_browser = True

        runners = [
            LaneRunner(
                context=context, dkey=dk, engine=engine_name, urls=lane_urls,
                on_result=on_result, pause_event=pause_event,
                stop_event=stop_event, auth_wall_event=auth_wall_event,
                global_sem=global_sem, should_skip=should_skip,
            )
            for dk, lane_urls in lanes.items()
        ]
        try:
            await asyncio.gather(*(r.run() for r in runners))
        finally:
            if close_browser:
                try:
                    await context.close()
                except Exception:
                    pass