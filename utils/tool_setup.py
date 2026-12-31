# utils/tool_setup.py
import logging
from tkinter import messagebox
from config import get_env_config
from utils.root_utils import get_root
from utils.pick_environment import pick_environment

logger = logging.getLogger(__name__)


def init_tool():
    """
    Standard tool startup: get root, pick environment, resolve API base.

    Returns:
        (root, environment, api_base) if successful,
        (root, None, None) if the user cancelled environment selection.
    """
    root = get_root()

    environment = pick_environment(root)
    if not environment:
        messagebox.showerror("Cancelled", "No environment selected. Exiting.", parent=root)
        return root, None, None

    logger.info(f"Environment selected: {environment}")

    api_base = get_env_config(environment)["API_BASE_URL"]
    logger.info(f"API base URL: {api_base}")

    return root, environment, api_base

def start_token_manager(parent, environment):
    """
    Start this run's token-refresh scheduler and token manager.

    setup_scheduler() creates a NEW BackgroundScheduler on every call, so each
    tool run owns its own scheduler and should stop it with stop_scheduler()
    when finished. Otherwise each run from Main_menu leaves another 55-minute
    refresh job running until the launcher closes.

    Returns:
        (scheduler, token_manager), or (None, None) after showing an error.
    """
    from scheduler import setup_scheduler  # project-root module

    try:
        return setup_scheduler(environment=environment)
    except Exception as error:
        logger.exception("Failed to initialise the token manager.")
        messagebox.showerror(
            "Startup Error",
            f"Failed to initialise the API token manager:\n\n{error}",
            parent=parent,
        )
        return None, None


def stop_scheduler(scheduler):
    """Stop a scheduler created by start_token_manager(). Safe to call with None."""
    if scheduler is None:
        return
    try:
        scheduler.shutdown(wait=False)
    except Exception:
        logger.warning("Scheduler shutdown failed", exc_info=True)
