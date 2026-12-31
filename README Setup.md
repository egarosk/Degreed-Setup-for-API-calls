# Project Setup & Core Framework

## Overview

This project provides a reusable framework for interacting with the Degreed API. It handles authentication, token management, HTTP requests (with retry logic and rate-limit handling), and background token refresh so any script built on top of it can focus purely on business logic rather than API communication.

A Tkinter-based launcher (Main_menu.py) automatically discovers and presents all tools in the Scripts folder, so no command-line knowledge is needed to run them.

For what each tool does and how to use it, see **TOOLKIT_USER_GUIDE.md**.

---

## Project Structure

    project/
    │
    ├── Main_menu.py              Entry point — launches the tool selector UI
    ├── auth.py                   Token management (OAuth2 client credentials)
    ├── config.py                 Environment config and .env loading
    ├── scheduler.py              Background token refresh scheduler
    ├── requirements.txt          Python dependencies
    ├── setup.bat                 One-time environment setup script
    ├── Run_Toolkit.bat           Launches the toolkit (use this daily)
    ├── .env                      API credentials — kept securely in this folder
    │
    ├── utils/                    Shared modules used by the tools (each one is described in UTILS_README.md)
    │
    └── Scripts/                  Place tools here — auto-discovered by the launcher
        └── one .py file per tool (all listed in TOOLKIT_USER_GUIDE.md)

---

## For End Users — Getting Started

You need to do the one-time setup below, then after that just double-click Run_Toolkit.bat every time.

### Step 1 — Install Python

Open Company Portal on your machine and install Python from there.

### Step 2 — Run setup (once only)

Double-click setup.bat in the project folder. This will create a virtual environment on your own machine and install all required dependencies automatically. You only ever need to do this once.

### Step 3 — Run the toolkit

Double-click Run_Toolkit.bat to open the tool selector. Click any tool to launch it. The window stays open so you can run multiple tools in one session.

---

## For Developers — Setup & VSCode Configuration

### Environment setup

The same setup.bat and Run_Toolkit.bat scripts work for developers too. The venv is stored in your user profile (C:\Users\YourName\) so it never conflicts with other users on the shared drive.

### Selecting the correct Python interpreter in VSCode

VSCode has its own interpreter setting separate from your terminal. After running setup.bat you need to point VSCode at your venv once:

1. Press Ctrl + Shift + P
2. Type Python: Select Interpreter and select it
3. Click Find and then navigate to This PC — Users — Your User — Degreed_Setup_For_API_venv — Scripts — and select python
4. VSCode will remember this for the project going forward and red underlines on installed packages should disappear

### Activating venv

If the virtual environment is not activated, ensure python interpreter is selected and then copy and paste the following in command prompt (cmd):
    %USERPROFILE%\Degreed_Setup_For_API_venv\Scripts\activate
If you want to deactivate the virtual environment, in cmd type:
    deactivate

### Keeping dependencies up to date

If you install a new package, regenerate requirements.txt so others pick it up by running the following in your terminal with the venv activated:

    pip freeze > requirements.txt

Or for a leaner file containing only what your code directly imports:

    pip install pipreqs
    pipreqs . --force

Commit the updated requirements.txt. Other users can run setup.bat again to install new packages.

---

## How the Launcher Works — Main_menu.py

The launcher automatically discovers any tool placed in the Scripts folder without needing to be manually registered. To appear in the menu, a script must define a TOOL_NAME string at the top level, which becomes the button label, and a main() function, which is called when the button is clicked. Any script that does not define TOOL_NAME is silently ignored so helper modules won't clutter the menu. The launcher reloads each module on every run, so code changes made after the launcher opened are always picked up without restarting.

---

## Core Utilities

These are the core modules every tool relies on. Every module in `utils` is described in **UTILS_README.md**.

### Authentication — auth.py

The TokenManager class handles obtaining and storing an OAuth2 access token using client credentials read from the .env file. It fetches a token as soon as it is created, supports manual refresh via refresh_access_token(), and uses a singleton pattern so there is only ever one instance per environment with no conflicting token states. The token request gives up after 30 seconds instead of waiting indefinitely.

### Configuration — config.py

Reads credentials from the .env file and provides base URLs for both environments. The .env file needs these keys (values are never shown here):

    BETATEST_CLIENT_ID     BETATEST_CLIENT_SECRET     BETATEST_TOKEN_URL
    PROD_CLIENT_ID         PROD_CLIENT_SECRET         PROD_TOKEN_URL

Base URLs:

    betatest    https://api.betatest.degreed.com/api/v2
    prod        https://api.degreed.com/api/v2

### Sending Requests — api_request.py

The api_request() function is the single entry point for all API calls and handles failures automatically:

    200 / 201 / 204              Returns status and parsed JSON
    429 Rate limited             Waits for Retry-After header, then retries
    500 / 502 / 503 / 504        Retries with exponential backoff
    401 Unauthorised             Refreshes token and retries
    Other failure                Returns status and None for data
    Network error                GET / DELETE: retries with exponential backoff
                                 POST / PATCH: retried only if the connection could not
                                 be made; if sent but no response came back, not resent

All responses return a consistent dictionary:

    {'Status': 200, 'Data': { ... }}    success
    {'Status': 404, 'Data': None, 'Error': ...}    API-level failure
    {'Status': None, 'Data': None, 'Error': ...}   exhausted all retries

'Error' holds the API's own error message (JSON or text) when there is one, so tools can record why a request failed. Automatic retries of 500/502/503/504 only apply to GET and DELETE.

POST and PATCH are never sent twice once they may have reached Degreed: a timeout after sending could mean the change was already made, and resending could create a duplicate (for example a second pathway). In that case Status is None and Error says the change may or may not have been made.

### Paginated Requests — pagination_request.py

The get_pagination_request() function fetches a complete dataset from any Degreed list endpoint by automatically following pagination links until all pages have been retrieved. Use this instead of api_request() whenever the endpoint returns a links.next value.

It handles the same failure conditions as api_request() and adds pagination-specific resilience:

    200 with links.next          Fetches next page automatically until exhausted
    429 Rate limited             Waits for Retry-After header, then retries
    500 / 502 / 503 / 504        Retries with exponential backoff
    401 Unauthorised             Refreshes token and retries (up to max_token_refreshes)
    400 already-used-next-value  Detected stale pagination token — restarts from the
                                 original URL and re-fetches all pages cleanly
                                 (at most 3 times, then returns Status 400)
    Other failure                Returns status and any data collected so far
    Network error                Retries with exponential backoff

All responses return a consistent dictionary:

    {'Status': 200, 'Data': [...], 'Next': None,  'Debug': {...}}    all pages fetched
    {'Status': 401, 'Data': [...], 'Next': '...', 'Debug': {...}}    token refresh exhausted
    {'Status': None, 'Data': [...], 'Next': '...', 'Debug': {...}}   retries exhausted

The Data value is always a flat list containing every item aggregated across all pages. The Debug key contains the original URL, total item count, last observed next link, and the number of token refresh attempts made during the run.

### Background Token Refresh — scheduler.py

setup_scheduler() starts a background thread that automatically refreshes the access token every 55 minutes. This keeps long-running scripts authenticated without any manual intervention. It returns both the scheduler and the TokenManager instance, which must be passed into all api_request() calls. Each call creates a new scheduler, so a tool must stop it when it finishes (tools use start_token_manager() and stop_scheduler() from utils/tool_setup.py for this).

### Path Utilities — path_utils.py

get_onedrive_path() returns the synced toolkit folder (Ericsson\Degreed Maintenance - Operations - Operations\Operations Engine (WOIP)\Degreed automations\Degreed Setup for API calls in your user folder). Tools open file pickers in its inputs folder and save results and checkpoints under its outputs folder. get_shared_path() returns the Shared content folder next to it. Both raise a FileNotFoundError if the folder does not exist on the current machine, for example if the SharePoint library hasn't been synced.

---

## Writing a New Tool

### 1. Create the file

Add a new .py file to the Scripts folder.

### 2. Add the path setup

At the very top of the file so the script can find the shared modules:

    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

### 3. Define TOOL_NAME and main()

    TOOL_NAME = "My New Tool"

    def main():
        # your logic here
        pass

### 4. Import and use the framework

    from utils.api_call import call_api
    from utils.tool_setup import init_tool, start_token_manager, stop_scheduler

    def main():
        root, environment, api_base = init_tool()      # user picks betatest / prod
        if not environment:
            return

        scheduler, token_manager = start_token_manager(root, environment)
        if token_manager is None:
            return

        try:
            outcome = call_api(f"{api_base}/some-endpoint", token_manager, "GET")
            if outcome["ok"]:
                data = outcome["data"]
            else:
                print(f"Request failed: {outcome['status']} {outcome['detail']}")
        finally:
            stop_scheduler(scheduler)

### Key rules

- Use init_tool() so the user chooses the environment. Don't hard-code betatest, prod or the API URL.
- Start authentication with start_token_manager() and always call stop_scheduler() in a finally block when the tool finishes.
- Pass the token_manager into every call_api() / api_request() call, and check outcome["ok"] (or response["Status"]) before using the data.
- For input and output files use utils/table_io.py so every row and column is kept and nothing is overwritten. Write tools can use utils/row_results.py for per-row results.
- Run long work with utils/background_job.py so the window stays responsive.
- Test in betatest; only use prod when ready to make live changes.
- Add the tool to **TOOLKIT_USER_GUIDE.md** (see **Adding a new tool** there), and update **UTILS_README.md** if you add or change a module in `utils`.