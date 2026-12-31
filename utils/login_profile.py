# login_once.py  --  run this by itself, first, from a terminal
import os
from playwright.sync_api import sync_playwright

AUTH_PROFILE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "auth_profile")
os.makedirs(AUTH_PROFILE_DIR, exist_ok=True)

with sync_playwright() as p:
    context = p.chromium.launch_persistent_context(
        user_data_dir=AUTH_PROFILE_DIR,
        headless=False,
    )
    page = context.new_page()
    page.goto("https://www.office.com")   # or your LMS / SharePoint root

    # This blocks reliably because it's a console input, NOT a tkinter dialog.
    print("\n" + "=" * 60)
    print("Log in fully in the browser window (including MFA).")
    print("Make sure you can see real content, NOT a login page.")
    print("THEN come back here and press Enter.")
    print("=" * 60)
    input("Press Enter when you are logged in and can see content... ")

    context.close()
    print("Login saved to auth_profile/. You can now run the checker.")