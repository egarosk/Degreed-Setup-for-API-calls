"""
DIAGNOSTIC test: WHY does httpx fail where the browser succeeds?

For each URL it tells you:
  - the full redirect chain httpx followed
  - whether it landed on a login/SSO page
  - whether httpOnly auth cookies were even exported
  - whether matching the real Chrome User-Agent changes anything
"""
import asyncio
import httpx
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright

TEST_URLS = [
    "https://www.coursera.org/programs/ericsson-lg-learning-program-jh3ok?productId=vAvssG_zEfGr1gr__BC3tw&productType=course&showMiniModal=true&isExternal=true&authProvider=ericsson&attemptSSOLogin=true",
    "https://play.ericsson.net/media/id/1_q3bsq05o",
    "https://ericsson.sharepoint.com/sites/ericsson_academy/cpi/pages/start.aspx",
    "https://performancemanager12.successfactors.eu/sf/learning?destUrl=...&company=Ericsson",
    "https://links.lmera.ericsson.se/1431018",
    "https://ericsson.plateau.com/learning/user/deeplink_redirect.jsp?linkId=ITEM_DETAILS&componentID=LZU1430962&componentTypeID=WBL&revisionDate=1542183388000&nativelogin=y",
    "http://calstore.internal.ericsson.com/elex?id=11852",
    "https://play.ericsson.net/media/id/0_kkm96nxu",
    "https://dew1-share.percipio.com/cd/mO8uMAKP_8jO",
]

import os
import socket
import subprocess
import time

CDP_PORT = 9222
CDP_ENDPOINT = f"http://localhost:{CDP_PORT}"
CHROME_PROFILE_DIR = r"C:\chrome-debug-profile"

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]

# Anything a login/SSO landing page tends to contain in its URL
LOGIN_MARKERS = [
    "login", "signin", "sign-in", "auth", "/adfs/", "sso",
    "oauth2", "saml", "logon", "authenticate", "idp",
    "login.microsoftonline.com",
]


def find_chrome():
    for path in CHROME_PATHS:
        if os.path.exists(path):
            return path
    return None


def is_debug_port_open():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("localhost", CDP_PORT)) == 0


def ensure_chrome_debugging():
    if is_debug_port_open():
        print("Chrome debugging port already open.")
        return True
    chrome = find_chrome()
    if not chrome:
        print("ERROR: Could not find chrome.exe.")
        return False
    print("Launching Chrome with remote debugging...")
    subprocess.Popen([
        chrome,
        f"--remote-debugging-port={CDP_PORT}",
        f"--user-data-dir={CHROME_PROFILE_DIR}",
    ])
    for _ in range(20):
        if is_debug_port_open():
            print("Chrome is ready.")
            return True
        time.sleep(0.5)
    print("ERROR: Chrome did not open the debug port in time.")
    return False


def get_cookies_via_browser():
    """Connect to real Chrome, export cookies AND the real User-Agent."""
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(CDP_ENDPOINT)
        if not browser.contexts:
            raise RuntimeError("No browser context found — open a tab and log in first.")
        context = browser.contexts[0]
        page = context.pages[0] if context.pages else context.new_page()

        input(">>> Log in (incl. MFA) in Chrome, then press Enter...")

        raw_cookies = context.cookies()

        # ── NEW: grab the REAL User-Agent from the browser ──
        real_user_agent = page.evaluate("() => navigator.userAgent")
        print(f"\nReal Chrome User-Agent:\n  {real_user_agent}\n")

        playwright_results = {}
        for url in TEST_URLS:
            try:
                resp = page.goto(url, wait_until="domcontentloaded", timeout=20000)
                status = resp.status if resp else None
                body = page.inner_text("body")[:300]
                playwright_results[url] = (status, page.url, body)
            except Exception as e:
                playwright_results[url] = ("ERROR", str(e), "")

        return raw_cookies, playwright_results, real_user_agent


# ── NEW: inspect what cookies we actually got ──
def inspect_cookies(raw_cookies):
    """Print cookies grouped by domain, flagging httpOnly/secure ones."""
    print("=" * 80)
    print(f"COOKIE INSPECTION — {len(raw_cookies)} cookies exported")
    print("=" * 80)
    by_domain = {}
    for c in raw_cookies:
        by_domain.setdefault(c.get("domain", "?"), []).append(c)

    for domain in sorted(by_domain):
        cookies = by_domain[domain]
        print(f"\n  {domain}  ({len(cookies)} cookies)")
        for c in cookies:
            flags = []
            if c.get("httpOnly"):
                flags.append("httpOnly")
            if c.get("secure"):
                flags.append("secure")
            same_site = c.get("sameSite", "")
            if same_site:
                flags.append(f"sameSite={same_site}")
            flag_str = f"  [{', '.join(flags)}]" if flags else ""
            # names only, values redacted
            print(f"      {c['name']}{flag_str}")


def cookies_for_httpx(raw_cookies):
    jar = httpx.Cookies()
    for c in raw_cookies:
        jar.set(
            name=c["name"],
            value=c["value"],
            domain=c.get("domain", ""),
            path=c.get("path", "/"),
        )
    return jar


# ── CHANGED: now traces redirects + takes a UA argument ──
async def check_with_httpx(urls, jar, user_agent):
    results = {}
    headers = {"User-Agent": user_agent}

    async with httpx.AsyncClient(
        cookies=jar,
        headers=headers,
        follow_redirects=True,
        timeout=15,
    ) as client:
        for url in urls:
            try:
                resp = await client.get(url)
                # Build the full redirect chain
                chain = [str(r.url) for r in resp.history] + [str(resp.url)]
                snippet = resp.text[:300].replace("\n", " ")
                results[url] = {
                    "status": resp.status_code,
                    "final": str(resp.url),
                    "chain": chain,
                    "snippet": snippet,
                }
            except Exception as e:
                results[url] = {
                    "status": "ERROR",
                    "final": str(e),
                    "chain": [],
                    "snippet": "",
                }
    return results


def looks_like_login(url):
    u = (url or "").lower()
    return any(m in u for m in LOGIN_MARKERS)


def main():
    if not ensure_chrome_debugging():
        print("Could not start Chrome. Close ALL Chrome windows and try again.")
        return

    print("Step 1: exporting cookies from your logged-in Chrome...")
    raw_cookies, pw_results, real_ua = get_cookies_via_browser()
    print(f"Exported {len(raw_cookies)} cookies.\n")

    # NEW: show what cookies we have
    inspect_cookies(raw_cookies)

    # NEW: run httpx TWICE — once with a generic UA, once with the real UA —
    # so you can see if the User-Agent is the deciding factor.
    jar = cookies_for_httpx(raw_cookies)
    generic_ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0 Safari/537.36")

    print("\nStep 2a: httpx with GENERIC User-Agent...")
    results_generic = asyncio.run(check_with_httpx(TEST_URLS, jar, generic_ua))

    print("Step 2b: httpx with REAL Chrome User-Agent...")
    results_real = asyncio.run(check_with_httpx(TEST_URLS, jar, real_ua))

    print("\n" + "=" * 80)
    print("DIAGNOSIS PER URL")
    print("=" * 80)

    for url in TEST_URLS:
        pw_status, pw_final, _ = pw_results[url]
        gen = results_generic[url]
        real = results_real[url]

        domain = urlparse(url).netloc
        print(f"\n── {domain} ──")
        print(f"URL: {url[:90]}")
        print(f"  Playwright     : status={pw_status}  final={pw_final[:80]}")
        print(f"  httpx(generic) : status={gen['status']}  final={gen['final'][:80]}")
        print(f"  httpx(real UA) : status={real['status']}  final={real['final'][:80]}")

        # Show the redirect chain for the real-UA attempt — this is the key clue
        if len(real["chain"]) > 1:
            print("  redirect chain (real UA):")
            for hop in real["chain"]:
                marker = " <-- LOGIN" if looks_like_login(hop) else ""
                print(f"      -> {hop[:90]}{marker}")

        # ── Verdict ──
        gen_login = looks_like_login(gen["final"])
        real_login = looks_like_login(real["final"])

        if gen_login and real_login:
            print("  VERDICT: ❌ Redirected to login with BOTH UAs.")
            print("           Cookies alone insufficient — NOT a UA problem.")
            print("           => TLS fingerprint / bound token / httpOnly missing. Use BROWSER.")
        elif gen_login and not real_login:
            print("  VERDICT: ✅ Works ONLY with real UA! It was a User-Agent check.")
            print("           => COOKIE strategy OK if you send the real UA.")
        elif not real_login and real["status"] == pw_status:
            print("  VERDICT: ✅ Cookies work — status matches Playwright.")
            print("           => COOKIE strategy viable for this provider.")
        elif not real_login and real["status"] != pw_status:
            print("  VERDICT: ⚠ No login redirect, but status differs from browser.")
            print("           Could be JS-rendered content. Check the snippet below.")
            print(f"           httpx snippet: {real['snippet'][:150]}")
        else:
            print("  VERDICT: ⚠ Unclear — inspect the chain above manually.")


if __name__ == "__main__":
    main()