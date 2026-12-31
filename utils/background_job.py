"""
Run a long job in a background thread behind a progress window.

The job runs in a worker thread so the Tkinter window stays responsive.
Tkinter widgets are only touched from the Tk thread (via a polling loop).
The caller waits using root.wait_variable(), which keeps the event loop
running without calling root.quit()/mainloop(). This matters because
Main_menu runs tools in-process on the launcher's own root (get_root()
returns tk._default_root), so quitting or destroying root would close the
launcher.

Architecture:
    Tk thread  -> progress window + poll every POLL_MS
    worker     -> job(state); job updates state["current"] / state["label"]
"""

import logging
import threading
import tkinter as tk

from utils.progress import create_progress_window

logger = logging.getLogger(__name__)

POLL_MS = 200


def run_job_and_wait(root, title, total, job):
    """
    Run job(state) in a worker thread and block (responsively) until it ends.

    Args:
        root: Tk root window.
        title: progress window title.
        total: progress bar maximum (number of steps).
        job: callable taking the shared state dict. It should update
             state["current"] (steps done) and state["label"] as it goes.

    Returns:
        state dict with:
            "result" - job's return value (None if it raised)
            "error"  - exception raised by the job, or None
    """
    progress_window, progress_label, progress_bar = create_progress_window(root, title=title)
    progress_bar["maximum"] = max(total, 1)

    state = {"current": 0, "label": "Starting...", "result": None, "error": None}
    finished = tk.BooleanVar(master=root, value=False)
    worker_done = threading.Event()

    def worker():
        try:
            state["result"] = job(state)
        except Exception as exc:
            logger.exception("Unexpected error in background job")
            state["error"] = exc
        finally:
            worker_done.set()

    def poll():
        try:
            progress_bar["value"] = state["current"]
            progress_label.config(text=state["label"])
        except tk.TclError:
            pass  # progress window closed by the user; the job keeps running

        if worker_done.is_set():
            try:
                progress_window.destroy()
            except tk.TclError:
                pass
            finished.set(True)
        else:
            root.after(POLL_MS, poll)

    threading.Thread(target=worker, daemon=True).start()
    root.after(POLL_MS, poll)
    root.wait_variable(finished)
    return state
