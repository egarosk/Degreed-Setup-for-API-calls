"""
Open a clean Playwright Chromium browser for manual testing.
No saved profile, no cookies, no SSO auto-login.
Browser stays open until you press Enter here.
"""
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    context = browser.new_context()   # fresh, empty profile - no cookies/SSO
    page = context.new_page()
    page.goto("https://www.google.com")  # or any starting page

    input(">>> Test freely in the browser. Press Enter here to close...")

    browser.close()