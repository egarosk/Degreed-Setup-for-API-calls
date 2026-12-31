# lookup_content_urls.py
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import time
import json
import hashlib
import shutil
import logging
import threading
import queue as _queue
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import tkinter as tk
from tkinter import filedialog, messagebox
from collections import OrderedDict

from utils.api_request import api_request
from utils.path_utils import get_onedrive_path
from scheduler import setup_scheduler
from utils.tool_setup import init_tool
from utils.common import *
from utils.progress import create_progress_window
from utils.requirements_popup import show_input_requirements


"""
Bulk-resolve Degreed content IDs to their URLs.

Reads an Excel/CSV file with a 'content_id' column, calls
GET {api_base}/content/{id} for each ID concurrently, extracts the
'url' attribute from the response, and writes a summary CSV.

Supports checkpoint/resume (batched JSON writes) so a long run can be
stopped and continued, and pause/stop controls on the progress window.
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

REQUIRED_COLUMNS = ["content_id"]
TOOL_NAME = "Lookup Content URLs"

# Checkpoints are kept with the user's outputs, not in the shared code folder.
# Set in main() once the OneDrive path is known:
#     <OneDrive>/outputs/Checkpoints/Lookup Content URLs/
CHECKPOINT_DIR = None
CHECKPOINT_SUBFOLDER = os.path.join("outputs", "Checkpoints", "Lookup Content URLs")

# Where earlier versions kept checkpoints (Scripts/checkpoints). Only read, so a
# run started with an older version can still be resumed after updating.
LEGACY_CHECKPOINT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "checkpoints")

# How many content IDs to resolve at once. Degreed rate limits, so keep modest.
MAX_WORKERS = 6
CHECKPOINT_EVERY = 25   # batch writes so we don't thrash disk


# ── File picker & loading ────────────────────────────────────────────────

def pick_and_load_file(base_path, parent):
    while True:
        file_path = filedialog.askopenfilename(
            parent=parent,
            initialdir=os.path.join(base_path, "inputs"),
            title="Select content ID input file",
            filetypes=(
                ("Excel files", "*.xlsx"),
                ("CSV files", "*.csv"),
                ("All files", "*"),
            ),
        )
        if not file_path:
            messagebox.showerror("No File Selected", "You must select a file to continue.", parent=parent)
            return None, None
        if not os.path.exists(file_path):
            messagebox.showerror(
                "File Not Found",
                f"The selected file no longer exists:\n{file_path}\n\n"
                "Please select the file again.", parent=parent
            )
            continue
        try:
            df = pd.read_csv(file_path, dtype=str) if file_path.lower().endswith(".csv") else pd.read_excel(file_path, dtype=str)
            return file_path, df
        except PermissionError:
            retry = messagebox.askretrycancel(
                "File Locked",
                f"The file is locked — it may be open in Excel:\n\n{file_path}\n\n"
                "Close the file then click Retry, or Cancel to exit.", parent=parent
            )
            if not retry:
                return None, None
        except Exception as e:
            retry = messagebox.askretrycancel(
                "Error Reading File",
                f"Could not read the file:\n{e}\n\n"
                "Click Retry to choose a different file, or Cancel to exit.", parent=parent
            )
            if not retry:
                return None, None


def validate_and_clean(df, parent):
    df.columns = df.columns.str.strip()
    missing_cols = [col for col in REQUIRED_COLUMNS if col not in df.columns]
    if missing_cols:
        messagebox.showerror(
            "Missing Columns",
            "The file is missing required columns:\n\n" + "\n".join(missing_cols), parent=parent
        )
        return None

    df = df[
        df["content_id"].notna()
        & (df["content_id"].astype(str).str.strip() != "")
    ]
    df = df.reset_index(drop=True)

    if df.empty:
        messagebox.showerror("Empty File", "No valid rows found in the selected file.", parent=parent)
        return None
    return df


def build_id_list(dataframe):
    """De-duplicate content IDs while preserving first-seen order."""
    ids = OrderedDict()
    for _, row in dataframe.iterrows():
        cid = safe_str(row["content_id"])
        if not cid:
            continue
        ids[cid] = None
    return list(ids.keys())


# ── Single lookup ────────────────────────────────────────────────────────

def resolve_one(content_id, content_url_base, token_manager):
    """
    Resolve a single content ID to its URL via GET /content/{id}.

    Returns a result dict (never raises). 'status' is one of:
        OK          - url found
        NO_URL      - resolved but the url attribute was blank/missing
        NOT_FOUND   - HTTP 404
        FAILED      - other HTTP error or exception
    """
    result = {
        "content_id": content_id,
        "status": "OK",
        "content_type": "",
        "title": "",
        "url": "",
        "api_status_code": "",
        "detail": "",
    }
    url = f"{content_url_base}/{content_id}"
    try:
        response = api_request(url=url, token_manager=token_manager, method="GET")
    except Exception as e:
        result["status"] = "FAILED"
        result["detail"] = f"API request exception: {e}"
        return result

    status = response.get("Status")
    resp_data = response.get("Data")
    result["api_status_code"] = status

    if status == 404:
        result["status"] = "NOT_FOUND"
        result["detail"] = "HTTP 404 - content ID not found"
        return result

    if status not in (200, 201) or not resp_data:
        result["status"] = "FAILED"
        result["detail"] = f"HTTP {status}"
        return result

    attributes = resp_data.get("data", {}).get("attributes", {}) if resp_data else {}
    content_url = safe_str(attributes.get("url"))
    result["content_type"] = safe_str(attributes.get("content-type"))
    result["title"] = safe_str(attributes.get("title"))
    result["url"] = content_url

    if not content_url:
        result["status"] = "NO_URL"
        result["detail"] = "Resolved but no 'url' attribute present"

    return result


# ── Checkpoint / resume ──────────────────────────────────────────────────

def ensure_checkpoint_dir():
    os.makedirs(CHECKPOINT_DIR, exist_ok=True)


def checkpoint_path_for(input_file_path):
    """
    One checkpoint per input file. The name includes a short code made from
    the file's FULL path, so two files with the same name in different
    folders never share a checkpoint.
    """
    ensure_checkpoint_dir()
    base_name = os.path.basename(input_file_path).rsplit(".", 1)[0]
    digest = hashlib.sha1(os.path.abspath(input_file_path).lower().encode("utf-8")).hexdigest()[:10]
    return os.path.join(CHECKPOINT_DIR, f"{base_name}_{digest}_content_urls_checkpoint.json")


def move_legacy_checkpoint(input_file_path):
    """
    If an older version left a checkpoint for THIS file in Scripts/checkpoints
    and there is no new one yet, move it to the new location so the run can be
    resumed. The old file is only moved if its recorded input_file is this
    exact file; anything else is left where it is.
    """
    base_name = os.path.basename(input_file_path).rsplit(".", 1)[0]
    old_path = os.path.join(LEGACY_CHECKPOINT_DIR, f"{base_name}_content_urls_checkpoint.json")
    new_path = checkpoint_path_for(input_file_path)
    if not os.path.exists(old_path) or os.path.exists(new_path):
        return
    try:
        with open(old_path, "r", encoding="utf-8") as f:
            recorded = json.load(f).get("input_file", "")
    except Exception as e:
        logger.warning(f"Could not read old checkpoint {old_path}: {e}")
        return
    if os.path.abspath(str(recorded)).lower() != os.path.abspath(input_file_path).lower():
        logger.info(f"Old checkpoint {old_path} belongs to a different file - left as is.")
        return
    try:
        shutil.move(old_path, new_path)
        logger.info(f"Moved old checkpoint to {new_path}")
    except Exception as e:
        logger.warning(f"Could not move old checkpoint {old_path}: {e}")


def save_checkpoint(input_file_path, results):
    path = checkpoint_path_for(input_file_path)
    data = {
        "input_file": input_file_path,
        "updated_at": datetime.now().strftime("%Y%m%d_%H%M%S"),
        "ids_resolved": len(results),
        "results": results,
    }
    try:
        temp_path = f"{path}.tmp"
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, path)
    except Exception as e:
        logger.error(f"Failed to write checkpoint: {e}")


def load_checkpoint(input_file_path):
    path = checkpoint_path_for(input_file_path)
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        logger.info(f"Loaded checkpoint: {len(data['results'])} IDs already resolved.")
        return data["results"]
    except Exception as e:
        logger.error(f"Failed to load checkpoint: {e}")
        return []


def delete_checkpoint(input_file_path):
    path = checkpoint_path_for(input_file_path)
    try:
        if os.path.exists(path):
            os.remove(path)
            logger.info("Checkpoint deleted (run complete).")
    except Exception as e:
        logger.error(f"Failed to delete checkpoint: {e}")


def get_ids_to_resolve(all_ids, already_done_results):
    done = {r["content_id"] for r in already_done_results if r.get("status") != "FAILED"}
    return [cid for cid in all_ids if cid not in done]


def merge_results(previous_results, new_results):
    """
    Combine checkpoint results with this run's results, one entry per content ID.

    A FAILED ID from an earlier run is tried again on resume. Its new result
    replaces the old one (keeping the ID's original place in the list), so the
    ID is not listed or counted twice. Also tidies checkpoints written by
    earlier versions, which could already hold an ID more than once.
    """
    merged = OrderedDict()
    for result in list(previous_results) + list(new_results):
        merged[result["content_id"]] = result
    return list(merged.values())


def recount_from_results(results):
    counts = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return counts


# ── Pause / Stop controls ────────────────────────────────────────────────

def add_pause_stop_controls(progress_window):
    pause_event = threading.Event()
    stop_event = threading.Event()

    status_label = tk.Label(
        progress_window, text="Running...",
        font=("Segoe UI", 9, "bold"), fg="blue",
    )
    status_label.pack(pady=5)

    def toggle_pause():
        if pause_event.is_set():
            pause_event.clear()
            status_label.config(text="Running...", fg="blue")
            pause_btn.config(text="Pause")
        else:
            pause_event.set()
            status_label.config(text="PAUSED", fg="red")
            pause_btn.config(text="Resume")

    def request_stop():
        stop_event.set()
        status_label.config(text="Stopping (saving progress)...", fg="orange")

    button_frame = tk.Frame(progress_window)
    button_frame.pack(pady=10)

    pause_btn = tk.Button(button_frame, text="Pause", width=12, command=toggle_pause)
    pause_btn.pack(side=tk.LEFT, padx=5)

    stop_btn = tk.Button(button_frame, text="Stop & Save", width=12, command=request_stop)
    stop_btn.pack(side=tk.LEFT, padx=5)

    progress_window.protocol("WM_DELETE_WINDOW", request_stop)
    return pause_event, stop_event


# ── Concurrent driver ────────────────────────────────────────────────────

def _worker_loop(ids, content_url_base, token_manager, result_queue,
                 pause_event, stop_event):
    """
    Runs in a background thread. Owns the ThreadPoolExecutor and feeds each
    completed result into result_queue. Sends None sentinel when finished.
    """
    def task(cid):
        # Respect pause/stop at the START of each task (already-submitted
        # tasks in flight will still finish; new ones honour the flags).
        while pause_event.is_set():
            if stop_event.is_set():
                return None
            time.sleep(0.3)
        if stop_event.is_set():
            return None
        return resolve_one(cid, content_url_base, token_manager)

    try:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            # Submit lazily so a stop doesn't queue thousands of tasks.
            futures = {}
            id_iter = iter(ids)

            # Prime the pool.
            for _ in range(MAX_WORKERS):
                try:
                    cid = next(id_iter)
                except StopIteration:
                    break
                futures[executor.submit(task, cid)] = cid

            while futures:
                # Drain any that have finished, then top the pool back up.
                done_now = [f for f in futures if f.done()]
                if not done_now:
                    time.sleep(0.05)
                    continue

                for fut in done_now:
                    futures.pop(fut)
                    try:
                        res = fut.result()
                    except Exception as e:
                        res = {
                            "content_id": futures.get(fut, "unknown"), "status": "FAILED",
                            "content_type": "", "title": "", "url": "",
                            "api_status_code": "", "detail": f"worker error: {e}",
                        }
                    if res is not None:
                        result_queue.put(res)

                    # Refill unless stopping.
                    if not stop_event.is_set():
                        try:
                            cid = next(id_iter)
                            futures[executor.submit(task, cid)] = cid
                        except StopIteration:
                            pass
    finally:
        result_queue.put(None)   # sentinel: worker finished


def drive_lookups(ids, previous_results, file_path, content_url_base,
                  token_manager, progress_window, progress_label,
                  progress_bar, pause_event, stop_event):
    result_queue = _queue.Queue()

    worker = threading.Thread(
        target=_worker_loop,
        args=(ids, content_url_base, token_manager, result_queue,
              pause_event, stop_event),
        daemon=True,
    )
    worker.start()

    total = len(ids)
    progress_bar["maximum"] = total
    new_results = []
    done = 0

    while True:
        try:
            item = result_queue.get(timeout=0.2)
        except _queue.Empty:
            try:
                progress_window.update()
            except tk.TclError:
                pass
            continue

        if item is None:            # worker finished
            break

        new_results.append(item)
        done += 1
        try:
            progress_bar["value"] = done
            cid = item["content_id"]
            short = cid if len(cid) <= 40 else cid[:37] + "..."
            safe_update(progress_window, label=progress_label,
                        text=f"Resolved {done} of {total}\n[{item['status']}] {short}")
        except tk.TclError:
            pass

        if done % CHECKPOINT_EVERY == 0:
            save_checkpoint(file_path, merge_results(previous_results, new_results))

    save_checkpoint(file_path, merge_results(previous_results, new_results))  # final
    return new_results, stop_event.is_set()


# ── Summary helpers ──────────────────────────────────────────────────────

def write_summary_csv(results, input_file_path, base_path, run_timestamp, parent):
    output_dir = os.path.join(base_path, "outputs")
    os.makedirs(output_dir, exist_ok=True)
    base_name = os.path.basename(input_file_path).rsplit(".", 1)[0]
    suggested_name = f"{base_name}_content_urls_{run_timestamp}.csv"

    save_path = filedialog.asksaveasfilename(
        parent=parent,
        initialdir=output_dir,
        initialfile=suggested_name,
        title="Save summary CSV",
        defaultextension=".csv",
        filetypes=(("CSV files", "*.csv"), ("All files", "*")),
    )
    if not save_path:
        save_path = os.path.join(output_dir, suggested_name)
        logger.warning(f"No save location chosen — writing to default path: {save_path}")

    try:
        pd.DataFrame(results).to_csv(save_path, index=False, encoding="utf-8-sig")
        logger.info(f"Summary written to: {save_path}")
        return save_path
    except Exception as e:
        messagebox.showerror(
            "Save Failed",
            f"Could not write the summary file:\n{e}\n\nPath attempted:\n{save_path}", parent=parent
        )
        logger.error(f"Failed to write summary CSV: {e}")
        return None


def show_results_popup(counts_by_status, total_rows, total_ids, summary_path,
                       stopped, resolved_count, parent):
    result_message = f"""Processing {"STOPPED (saved)" if stopped else "Complete"}!

── Results by Status ──
OK (url found):              {counts_by_status.get("OK", 0)}
NO_URL (blank url attr):     {counts_by_status.get("NO_URL", 0)}
NOT_FOUND (404):             {counts_by_status.get("NOT_FOUND", 0)}
FAILED (error):              {counts_by_status.get("FAILED", 0)}

── Input ──
Total rows in file:          {total_rows}
Total unique content IDs:    {total_ids}
IDs resolved so far:         {resolved_count}

── Output ──
Summary saved to:
{summary_path}
"""
    if stopped:
        result_message += (
            "\n⚠ Run stopped early. Progress has been saved.\n"
            "Re-run this tool and choose 'Resume' to finish the remaining IDs.\n"
        )

    messagebox.showinfo("Done", result_message, parent=parent)


# ── Main ─────────────────────────────────────────────────────────────────

def main():
    run_timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    root, environment, api_base = init_tool()
    if not environment:
        return
    base_path = get_onedrive_path()

    global CHECKPOINT_DIR
    CHECKPOINT_DIR = os.path.join(base_path, CHECKPOINT_SUBFOLDER)

    content_url_base = f"{api_base}/content"
    logger.info(f"API base URL: {api_base}")

    show_input_requirements(
        root, tool_name=TOOL_NAME, accepted_formats=(".xlsx", ".csv"),
        required_columns=("content_id",),
        notes=(
            "The summary contains one row per unique non-blank content ID.",
            "Duplicate and blank-ID input rows are intentionally not represented separately.",
            "The selected environment must allow GET /content/{id}.",
            "Progress can be paused or stopped and resumed from a checkpoint.",
        ),
        output_changes=(
            "Creates a separate summary CSV with content ID, status, content type, title, URL, API status code and detail.",
        ),
    )

    file_path, df = pick_and_load_file(base_path, root)
    if file_path is None or df is None:
        return

    df = validate_and_clean(df, root)
    if df is None:
        return

    all_ids = build_id_list(df)
    total_all_ids = len(all_ids)

    move_legacy_checkpoint(file_path)
    previous_results = merge_results(load_checkpoint(file_path), [])
    if previous_results:
        resume = messagebox.askyesno(
            "Resume Previous Run?",
            f"A saved checkpoint was found for this file.\n\n"
            f"{len(previous_results)} of {total_all_ids} content ID(s) already resolved.\n\n"
            "Resume from where you left off?\n"
            "(Choosing No will start over and overwrite the checkpoint.)",
            parent=root,
        )
        if not resume:
            delete_checkpoint(file_path)
            previous_results = []

    ids = get_ids_to_resolve(all_ids, previous_results)
    remaining = len(ids)

    if remaining == 0:
        counts = recount_from_results(previous_results)
        summary_path = write_summary_csv(previous_results, file_path, base_path, run_timestamp, root)
        if summary_path:
            delete_checkpoint(file_path)
        show_results_popup(
            counts_by_status=counts, total_rows=len(df), total_ids=total_all_ids,
            summary_path=summary_path if summary_path else "Not saved — see logs",
            stopped=False, resolved_count=len(previous_results), parent=root,
        )
        return

    confirm_msg = f"File loaded — {len(df)} row(s) found.\n\n"
    if previous_results:
        confirm_msg += (
            f"Resuming: {len(previous_results)} already resolved, "
            f"{remaining} remaining.\n\n"
        )
    else:
        confirm_msg += f"This will resolve {remaining} unique content ID(s).\n\n"
    confirm_msg += (
        f"Calls run {MAX_WORKERS} at a time. You can Pause or Stop & Save "
        "at any point.\n\nContinue?"
    )
    if not messagebox.askyesno("Confirm Run", confirm_msg, parent=root):
        return

    progress_window, progress_label, progress_bar = create_progress_window(
        root, title="Resolving Content URLs"
    )
    pause_event, stop_event = add_pause_stop_controls(progress_window)

    # Token manager / scheduler.
    try:
        scheduler, token_manager = setup_scheduler(environment=environment)
    except Exception as e:
        messagebox.showerror(
            "Startup Error",
            f"Failed to initialise the API token manager:\n\n{e}\n\n"
            "Check your credentials/config and try again.",
            parent=root,
        )
        try:
            progress_window.destroy()
        except tk.TclError:
            pass
        return

    logger.info(
        f"Resolving {remaining} content ID(s). "
        f"(Total in file: {total_all_ids}, already done: {len(previous_results)})"
    )

    try:
        new_results, stopped = drive_lookups(
            ids=ids,
            previous_results=previous_results,
            file_path=file_path,
            content_url_base=content_url_base,
            token_manager=token_manager,
            progress_window=progress_window,
            progress_label=progress_label,
            progress_bar=progress_bar,
            pause_event=pause_event,
            stop_event=stop_event,
        )
    finally:
        # This run started its own scheduler (setup_scheduler creates a new
        # one on every call), so stop it here rather than leaving a
        # token-refresh job running in the launcher.
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            logger.warning("Scheduler shutdown failed", exc_info=True)


    try:
        progress_window.destroy()
    except tk.TclError:
        pass

    all_results = merge_results(previous_results, new_results)
    counts = recount_from_results(all_results)
    summary_path = write_summary_csv(all_results, file_path, base_path, run_timestamp, root)

    if not stopped and summary_path:
        delete_checkpoint(file_path)

    show_results_popup(
        counts_by_status=counts, total_rows=len(df), total_ids=total_all_ids,
        summary_path=summary_path if summary_path else "Not saved — see logs",
        stopped=stopped, resolved_count=len(all_results), parent=root,
    )


if __name__ == "__main__":
    main()