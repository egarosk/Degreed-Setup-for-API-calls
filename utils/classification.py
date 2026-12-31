from utils.site_profiles import VIEWER_SHELL_MARKERS, is_http_status_dump
# classification.py
"""
Two classifiers:

  classify_rendered(page, profile, status, final_url)   [async]
      State-based detection for browser/chromium engines. Polls the LIVE DOM
      until the page reaches a terminal state (unavailable OR real content),
      exactly like the Percipio calibration logic. UNAVAILABLE wins over
      content-present.

  classify_httpx(profile, status, final_url, text, content_type)
      Text/phrase-based only. httpx has no live DOM to poll, so it uses the
      weaker phrase lists. Inconclusive JS-only / 403 pages -> CHECK_MANUAL.

Flags returned:
    OK, DEAD, REMOVED (== UNAVAILABLE for sites), NO_ACCESS,
    AUTH_WALL, CHECK_MANUAL, ERROR
"""
import logging
from playwright.async_api import TimeoutError as PWTimeout

logger = logging.getLogger(__name__)

RATE_LIMIT_STATUSES = {429, 503}


def is_auth_wall(final_url, profile):
    fl = (final_url or "").lower()
    return any(frag in fl for frag in profile.get("auth_wall_fragments", []))


# ── Rendered (browser/chromium) classifier ──────────────────────────────────

async def classify_rendered(page, profile, status, final_url, content_type="",):
    """
    Decide the terminal state of a rendered page using the site profile.

    Returns (flag, detail).
    """
    # Layer 0: rate limiting
    if status in RATE_LIMIT_STATUSES:
        return "CHECK_MANUAL", f"rate-limited HTTP {status}"

    # Layer 1: auth wall — but give SSO time to bounce back first.
    # A transient redirect THROUGH a login host is normal; only a URL that
    # is STILL on a login host after settling is a genuine auth wall.
    if is_auth_wall(page.url, profile):
        settle_ms = profile.get("render_timeout", 25000)
        try:
            # Wait until the URL no longer contains any auth fragment.
            await page.wait_for_function(
                """
                (fragments) => {
                    const u = (location.href || "").toLowerCase();
                    return !fragments.some(f => u.includes(f));
                }
                """,
                arg=[f.lower() for f in profile.get("auth_wall_fragments", [])],
                timeout=settle_ms,
            )
            # Redirect completed — refresh our view of the final URL.
            final_url = page.url
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=5000)
            except PWTimeout:
                pass
        except PWTimeout:
            # Still parked on the login host after settling → real auth wall.
            return "AUTH_WALL", f"redirected to login (did not resolve): {page.url}"
        except Exception:
            # Context churned during redirects — re-check once the dust settles.
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=5000)
            except PWTimeout:
                pass
            if is_auth_wall(page.url, profile):
                return "AUTH_WALL", f"redirected to login (unresolved): {page.url}"
            final_url = page.url

    # Layer 2: hard HTTP failure
    if status is not None and status in (404, 410):
        return "DEAD", f"HTTP {status}"

    content_type = (content_type or "").lower()

    direct_file_types = (
        "application/pdf",
        "video/",
        "audio/",
        "application/vnd.ms-powerpoint",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/octet-stream",
    )

    if (
        status is not None
        and status < 400
        and any(content_type.startswith(t) for t in direct_file_types)
    ):
        return "OK", f"direct file response: {content_type}"

    phrases = [
        p.lower()
        for p in profile.get("unavailable_phrases", [])
    ]

    no_access_phrases = [
        p.lower()
        for p in profile.get("no_access_phrases", [])
    ]

    content_phrases = [
        p.lower()
        for p in profile.get("content_phrases", [])
    ]

    cfg = {
        "phrases": phrases,
        "noAccessPhrases": no_access_phrases,
        "contentPhrases": content_phrases,
        "classPrefix": profile.get("unavailable_class_prefix") or "",
        "loaderPrefix": profile.get("loader_prefix") or "",
        "contentSelectors": profile.get("content_selectors", []),
        "noAccessSelectors": profile.get("no_access_selectors", []),
    }

    # Layer 3: wait for a definitive terminal state.
    # Either the "unavailable" block is present, OR a real (non-unavailable)
    # h1 is present. If a loader is still showing and neither is present, keep
    # waiting (up to render_timeout).
    settled = False

    try:
        await page.wait_for_function(
            """
            (cfg) => {
                const {
                    phrases,
                    noAccessPhrases,
                    contentPhrases,
                    classPrefix,
                    loaderPrefix,
                    contentSelectors,
                    noAccessSelectors
                } = cfg;

                const bodyText =
                    (document.body?.innerText || "").toLowerCase();

                const hasUnavailableClass =
                    Boolean(classPrefix) &&
                    document.querySelector(
                        `[class*="${classPrefix}"]`
                    ) !== null;

                const hasUnavailablePhrase =
                    phrases.some(
                        phrase => bodyText.includes(phrase)
                    );

                const hasNoAccessPhrase =
                    noAccessPhrases.some(
                        phrase => bodyText.includes(phrase)
                    );

                const hasNoAccessSelector =
                    noAccessSelectors.some(selector => {
                        try {
                            return document.querySelector(selector) !== null;
                        } catch {
                            return false;
                        }
                    });

                const hasContentSelector =
                    contentSelectors.some(selector => {
                        try {
                            return document.querySelector(selector) !== null;
                        } catch {
                            return false;
                        }
                    });

                const hasContentPhrase =
                    contentPhrases.some(
                        phrase => bodyText.includes(phrase)
                    );

                const hasUsableIframe = Array.from(
                    document.querySelectorAll("iframe")
                ).some(frame => {
                    const src = (frame.getAttribute("src") || "").trim();
                    return src &&
                           src !== "about:blank" &&
                           !src.startsWith("javascript:");
                });

                const hasUsableMedia = Boolean(
                    document.querySelector(
                        "video[src], video source[src], " +
                        "audio[src], audio source[src], " +
                        "embed[src], object[data]"
                    )
                );

                const stillLoading =
                    Boolean(loaderPrefix) &&
                    document.querySelector(
                        `[class*="${loaderPrefix}"]`
                    ) !== null;

                const unavailable =
                    hasUnavailableClass ||
                    hasUnavailablePhrase;

                const noAccess =
                    hasNoAccessPhrase ||
                    hasNoAccessSelector;

                const contentPresent =
                    hasContentSelector ||
                    hasContentPhrase ||
                    hasUsableIframe ||
                    hasUsableMedia;

                if (
                    stillLoading &&
                    !unavailable &&
                    !noAccess &&
                    !contentPresent
                ) {
                    return false;
                }

                return unavailable || noAccess || contentPresent;
            }
            """,
            arg=cfg,
            timeout=profile.get("render_timeout", 25000),
        )

        settled = True

    except PWTimeout:
        settled = False

    # Layer 4: UNAVAILABLE wins over content-present (course edge case).
    try:
        state = await page.evaluate(
            r"""
            (cfg) => {
                const bodyText =
                    (document.body?.innerText || "").toLowerCase();

                const matchesAnySelector = selectors =>
                    selectors.some(selector => {
                        try {
                            return document.querySelector(selector) !== null;
                        } catch {
                            return false;
                        }
                    });

                const matchedNoAccessPhrase =
                    cfg.noAccessPhrases.find(
                        phrase => bodyText.includes(phrase)
                    ) || "";
                const matchedNoAccessSelector =
                    cfg.noAccessSelectors.find(selector => {
                        try {
                            return document.querySelector(selector) !== null;
                        } catch {
                            return false;
                        }
                    }) || "";
                const noAccess =
                    Boolean(matchedNoAccessPhrase || matchedNoAccessSelector);
                let noAccessContext = "";
                if (matchedNoAccessPhrase) {
                    const i = bodyText.indexOf(matchedNoAccessPhrase);
                    noAccessContext = bodyText
                        .slice(Math.max(0, i - 80), i + matchedNoAccessPhrase.length + 80)
                        .replace(/\s+/g, " ");
                }

                const unavailable =
                    (
                        cfg.classPrefix &&
                        document.querySelector(
                            `[class*="${cfg.classPrefix}"]`
                        )
                    ) ||
                    cfg.phrases.some(
                        phrase => bodyText.includes(phrase)
                    );

                const content =
                    cfg.contentPhrases.some(
                        phrase => bodyText.includes(phrase)
                    ) ||
                    matchesAnySelector(cfg.contentSelectors) ||
                    Boolean(
                        document.querySelector(
                            "video[src], video source[src], " +
                            "audio[src], audio source[src], " +
                            "iframe[src], embed[src], object[data]"
                        )
                    );

                return {
                    noAccess: Boolean(noAccess),
                    noAccessMatch: matchedNoAccessPhrase || matchedNoAccessSelector,
                    noAccessContext: noAccessContext,
                    noAccessSelectorHit: Boolean(matchedNoAccessSelector),
                    unavailable: Boolean(unavailable),
                    content: Boolean(content),
                    textLength: bodyText.trim().length
                };
            }
            """,
            cfg,
        )
    except Exception:
        state = {
            "noAccess": False,
            "noAccessMatch": "",
            "noAccessContext": "",
            "noAccessSelectorHit": False,
            "unavailable": False,
            "content": False,
            "textLength": 0,
        }

    if state["noAccess"]:
        # Profile opt-in: a phrase-only match is overridden by visible content.
        # Structural no-access selectors are never overridden.
        if (
            profile.get("content_overrides_no_access_phrases")
            and not state.get("noAccessSelectorHit")
            and profile.get("content_selectors")
        ):
            try:
                await page.wait_for_selector(
                    ", ".join(profile["content_selectors"]),
                    state="visible",
                    timeout=profile.get("content_override_wait", 8000),
                )
                return (
                    "OK",
                    f"content present; ignored no-access phrase "
                    f"'{state.get('noAccessMatch', '')}'"
                )
            except PWTimeout:
                pass
            except Exception:
                pass
        return (
            "NO_ACCESS",
            f"access message: '{state.get('noAccessMatch', '')}' "
            f"| context: ...{state.get('noAccessContext', '')}..."
        )

    if state["unavailable"]:
        return "REMOVED", "explicit unavailable/removed state detected"

    if state["content"]:
        return "OK", "recognised rendered content loaded"
    
    # Layer 5: text-based fallbacks (access-denied / weak / ambiguous)
    try:
        body_text = (await page.inner_text("body")).lower()
    except Exception:
        body_text = ""

    # Dead-but-200: visible body is only a raw HTTP status dump.   # <-- ADD
    if is_http_status_dump(body_text):                             # <-- ADD
        return "REMOVED", "http dump"                              # <-- ADD

    for p in profile.get("no_access_phrases", []):
        if p.lower() in body_text:
            return "NO_ACCESS", f"access message: {p}"

    for p in profile.get("weak_removed_phrases", []):
        if p.lower() in body_text:
            return "CHECK_MANUAL", f"weak removal phrase '{p}' - verify manually"

    for p in profile.get("ambiguous_phrases", []):
        if p.lower() in body_text:
            return "CHECK_MANUAL", f"ambiguous message: {p}"

    # Layer 6: other 4xx/5xx with no clearer signal
    if status is not None and status >= 400:
        return "DEAD", f"HTTP {status}"
    
    # Layer 6.5: viewer/embed shell present => the file opened. We cannot
    # inspect cross-origin/plugin inner content, so a loaded host viewer is
    # the correct terminal "exists" signal.
    markers = profile.get("viewer_shell_markers", VIEWER_SHELL_MARKERS)
    if markers:
        try:
            html = (await page.content()).lower()
        except Exception:
            html = ""
        if any(m.lower() in html for m in markers):
            return "OK", "viewer shell loaded (embedded file)"

    # Layer 6.6 (SharePoint): classify from inlined server data, not rendered DOM.
        # Layer 6.6: profile-defined JS probe for sites whose terminal state lives
    # in page JS globals rather than the rendered DOM. Generic: any profile
    # that defines "probe_js" participates; classification stays site-agnostic.
    probe_js = profile.get("probe_js")
    if probe_js:
        try:
            sp = await page.evaluate(probe_js)
        except Exception:
            sp = {}

        # Real content present in server data
        if sp.get("rows", 0) > 0 or sp.get("itemCount", 0) > 0 or sp.get("listItemCount", 0) > 0:
            return "OK", f"probe: list data present (rows={sp.get('rows')}, itemCount={sp.get('listItemCount') or sp.get('itemCount')})"

        # List context bootstrapped but genuinely empty folder/view
        if sp.get("listTitle") and sp.get("listBaseTemplate") is not None:
            return "OK", f"probe: list '{sp['listTitle']}' loaded (empty view)"
        
    # Layer 7: loaded but never reached a definitive state -> don't guess
    if not settled:
        text_length = state.get("textLength", 0)

        if text_length < 80:
            return (
                "CHECK_MANUAL",
                "sparse page loaded successfully but no recognised "
                "content, viewer, access or removal indicator was found"
            )

        return (
            "CHECK_MANUAL",
            "page rendered but no recognised terminal-state selector "
            "or phrase was found"
        )

    # Fallback: the page changed between the checks above, so no definite
    # state was read. Never return None (callers unpack the result).
    return (
        "CHECK_MANUAL",
        "page changed while being checked; no definitive state found",
    )


# ── httpx (no-DOM) classifier ───────────────────────────────────────────────

def classify_httpx(profile, status, final_url, text, content_type):
    """
    Phrase-based classification for httpx responses. No live DOM.

    Returns (flag, detail).
    """
    fl = (final_url or "").lower()
    text = (text or "").lower()
    content_type = (content_type or "").lower()

    # Auth wall
    if is_auth_wall(fl, profile):
        return "AUTH_WALL", f"redirected to login: {final_url}"

    # Hard failure
    if status is not None and status in (404, 410):
        return "DEAD", f"HTTP {status}"

    # Dead-but-200: body is only a raw HTTP status dump (IIS/proxy glitch).  # <-- ADD
    if is_http_status_dump(text):                                            # <-- ADD
        return "REMOVED", "http dump"                                        # <-- ADD

    direct_file_types = (
        "application/pdf",
        "video/",
        "audio/",
        "application/vnd.ms-powerpoint",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.ms-excel",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "application/octet-stream",
    )

    if (
        status is not None
        and status < 400
        and any(content_type.startswith(t) for t in direct_file_types)
    ):
        return "OK", f"direct file response: {content_type}"

    # 403 / rate limit -> can't be sure without a real browser
    if status in RATE_LIMIT_STATUSES or status == 403:
        return "CHECK_MANUAL", f"httpx inconclusive - HTTP {status}, needs render"

    # Non-HTML file that returned fine -> content present
    if content_type and "text/html" not in content_type:
        if status is None or status < 400:
            return "OK", f"file content-type: {content_type}"
    
    # Short plain/HTML body carrying only a status line, e.g. "404 NOT FOUND"
    # in a <pre>, when the server (wrongly) returns 200.
    stripped = text.strip()
    if 0 < len(stripped) < 200:
        if any(m in stripped for m in ("404", "not found", "410", "gone")):
            return "DEAD", "short-body status marker (not found)"
        if "forbidden" in stripped or "access denied" in stripped:
            return "NO_ACCESS", "short-body status marker (forbidden)"
        
    # No usable text (likely JS-only page) -> needs a render
    if "text/html" in content_type and not text.strip():
        return "CHECK_MANUAL", "httpx inconclusive - empty/JS-only body, needs render"

    for p in profile.get("no_access_phrases", []):
        if p.lower() in text:
            return "NO_ACCESS", f"access message: {p}"

    for p in profile.get("unavailable_phrases", []):
        if p.lower() in text:
            return "REMOVED", f"removal message: {p}"

    for p in profile.get("weak_removed_phrases", []):
        if p.lower() in text:
            return "CHECK_MANUAL", f"weak removal phrase '{p}' - verify manually"

    if status is not None and status >= 400:
        return "DEAD", f"HTTP {status}"

    for p in profile.get("ambiguous_phrases", []):
        if p.lower() in text:
            return "CHECK_MANUAL", f"ambiguous message: {p}"

    return "OK", ""