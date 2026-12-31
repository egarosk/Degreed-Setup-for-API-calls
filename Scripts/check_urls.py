import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import asyncio
import ctypes
import hashlib
import json
import logging
import queue as _queue
import shutil
import subprocess
import threading
import time
import uuid
from collections import OrderedDict, defaultdict, deque
from contextlib import contextmanager
from datetime import datetime
from urllib.parse import quote

import pandas as pd
import requests
import tkinter as tk
from tkinter import filedialog, messagebox

from utils import login_sites
from utils.common import safe_str, safe_update
from utils.engine_async import run_chromium_engine
from utils.engine_httpx import run_httpx_engine
from utils.path_utils import get_onedrive_path
from utils.progress import create_progress_window
from utils.requirements_popup import show_input_requirements
from utils.root_utils import get_root
from utils.routing import classify, domain_key
from utils.table_io import (
    clean_text, excel_sheet_names, match_columns, read_table, save_table,
)

"""
Interactive bulk URL checker, built to run unattended (e.g. overnight).

Routes each URL to an engine (httpx / bundled Chromium / real Chrome via
CDP), classifies it, and writes the result onto a working copy of the input:

    <input name>_annotated.<ext>   (next to the input; the input is never changed)

with two columns, check_status and check_detail. Every input row and column
is kept. Blank-url rows are marked 'Skipped - blank url'; rows left out by the
filter are marked 'Skipped'.

The only interruptions after you press Start:
    - the login step at the start (login tabs open, sign in, click OK)
    - a CONFIRMED logout (see utils/login_sites.py), asked once, after
      everything else has been checked
    - the final summary

Everything else is handled without asking:
    - Results are appended to a checkpoint log (JSON lines, fsync'd) as they
      arrive. Re-running offers to resume from it, even if the annotated
      file was never written. It is only deleted after a complete run has
      been saved to the annotated file.
    - Computer slept: detected from a gap in the UI loop. The engines pause
      until the internet is reachable again, and the next login wall from a
      site counts as a possible logout.
    - 50 errors in a row across 3+ sites: the internet is tested. If it is
      down, the engines pause and it is re-tested every 30 seconds. After 30
      minutes the run saves and stops so you can resume later.
    - ERROR and inconclusive results are re-checked once in real Chrome at
      the end (see needs_retry). If the re-check itself errors, the first
      result is kept and the error is added to check_detail.
    - While running, Windows is asked not to sleep (it cannot stop sleep when
      the lid is closed or if company policy forces it).
    - A second run on the same file/sheet is blocked by a lock file.
    - Every run writes a log file next to the annotated file.

Does not call the Degreed API, so no environment is chosen.
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Check Content URLs"
URL_COLUMN = "url"

CHECK_STATUS_COL = "check_status"
CHECK_DETAIL_COL = "check_detail"
BLANK_URL_STATUS = "Skipped - blank url"

# Values that mean "not a real result yet" -> eligible to be checked.
UNCHECKED_MARKERS = {"", "not checked", "nan", "none", "skipped", " ", "retry",
                     BLANK_URL_STATUS.lower()}
RECHECK_STATUSES = {"check_manual_recheck", "retry"}  # lowercase to match normalisation

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
# Checkpoints (and the run lock next to them) are kept with the user's outputs,
# not in the shared code folder. Set in main() once the OneDrive path is known:
#     <OneDrive>/outputs/Checkpoints/Check Content URLs/
CHECKPOINT_DIR = None
CHECKPOINT_SUBFOLDER = os.path.join("outputs", "Checkpoints", "Check Content URLs")

# Where earlier versions kept checkpoints. Only read, so a run started with an
# older version can still be resumed after updating.
LEGACY_CHECKPOINT_DIR = os.path.join(SCRIPT_DIR, "checkpoints")
CHROMIUM_PROFILE_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "Degreed_Toolkit", "chromium_profile")

CDP_HTTP = "http://localhost:9222"
CDP_ENDPOINT = "http://localhost:9222"

ANNOTATE_EVERY = 2000          # periodic annotated-file save (in a background thread)
PERIODIC_SAVE_ATTEMPTS = 3     # OneDrive can lock the file briefly while syncing
PERIODIC_SAVE_RETRY_SECONDS = 5

SLEEP_GAP_SECONDS = 60         # UI loop gap that means the computer was asleep
WAKE_WINDOW_SECONDS = 600      # after waking, 1 login wall = possible logout

LOGOUT_STREAK = 5              # login walls in a row from one site = possible logout
MAX_RELOGIN_ROUNDS = 2         # re-login + re-check rounds per pass

NETWORK_ERROR_STREAK = 50      # ERRORs in a row ...
NETWORK_MIN_DOMAINS = 3        # ... across at least this many sites -> test the internet
NETWORK_RECHECK_SECONDS = 30
NETWORK_MAX_WAIT_SECONDS = 30 * 60
NETWORK_CHECK_URLS = [
    "https://www.msftconnecttest.com/connecttest.txt",
    "https://www.google.com/generate_204",
]

ETA_WINDOW = 300               # recent results used for the ETA

MERGE_NEW = "new"              # first pass: the new result replaces any old one
MERGE_RECHECK = "recheck"      # re-checks: an ERROR does not replace a real result
MERGE_RETRY = "retry"          # end-of-run retry pass: as recheck, and marked retried

_clock = time.time             # wall clock (advances during sleep); tests replace it


# ── Results ──────────────────────────────────────────────────────────────────

def merge_result(previous, new, mode):
    """
    The result to keep for one URL.

    MERGE_NEW: new wins. MERGE_RECHECK / MERGE_RETRY: if the re-check itself
    errors (e.g. a timeout) it does not replace a more specific earlier result
    such as DEAD or NO_ACCESS; the error is added to the detail instead.
    MERGE_RETRY also marks the result so it is not retried again on resume.
    """
    if mode != MERGE_NEW and previous and new["flag"] == "ERROR" and previous["flag"] != "ERROR":
        kept = dict(previous)
        kept["detail"] = (f"{previous.get('detail', '')} | re-check failed: "
                          f"{new.get('detail', '')}").strip(" |")
    else:
        kept = dict(new)
    if mode == MERGE_RETRY:
        kept["retried"] = True
    return kept


def needs_retry(result):
    """
    Whether the end-of-run pass should re-check this result in real Chrome.

        ERROR                    always (timeouts, dropped connections, ...)
        CHECK_MANUAL             unless real Chrome already gave it (same
                                 browser, same session, same answer), except
                                 rate limits, which are temporary
        AUTH_WALL / NO_ACCESS    only if httpx or the bundled Chromium gave it
                                 (real Chrome has your normal login)
        DEAD / REMOVED / OK      never (a 404 is a definite answer)
    """
    if result.get("retried"):
        return False
    flag = result.get("flag")
    from_real_chrome = result.get("engine") == "browser"
    if flag == "ERROR":
        return True
    if flag == "CHECK_MANUAL":
        return not from_real_chrome or str(result.get("detail", "")).startswith("rate-limited")
    if flag in ("AUTH_WALL", "NO_ACCESS"):
        return not from_real_chrome
    return False


def apply_results_to_df(df, results, url_col):
    """Write url -> (flag, detail) onto every row with that url (vectorised)."""
    lookup = {r["url"]: (r["flag"], r.get("detail", "")) for r in results}
    if not lookup:
        return df
    urls = df[url_col].map(safe_str)
    found = urls.map(lambda url: lookup.get(url))
    has_result = found.notna()
    if has_result.any():
        df.loc[has_result, CHECK_STATUS_COL] = found[has_result].map(lambda pair: pair[0])
        df.loc[has_result, CHECK_DETAIL_COL] = found[has_result].map(lambda pair: pair[1])
    return df


def count_flags(results):
    counts, flagged = {}, []
    for result in results:
        counts[result["flag"]] = counts.get(result["flag"], 0) + 1
        if result["flag"] != "OK":
            flagged.append(result)
    return counts, flagged


def split_by_engine(urls):
    buckets = defaultdict(list)
    for url in urls:
        buckets[classify(url)].append(url)
    return buckets


def login_bucket_for(url):
    """Which browser a login/test page belongs in: 'chromium' or 'browser'."""
    return "chromium" if classify(url) == "chromium" else "browser"


# ── Checkpoint (append-only JSON lines) ──────────────────────────────────────

def checkpoint_path_for(input_file_path, sheet):
    """One checkpoint per input file AND sheet (full path, not just the name)."""
    key = f"{os.path.abspath(input_file_path).lower()}|{sheet or ''}"
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()[:10]
    base_name = os.path.splitext(os.path.basename(input_file_path))[0]
    return os.path.join(CHECKPOINT_DIR, f"{base_name}_{digest}_checkpoint.jsonl")


def move_legacy_checkpoint(checkpoint_path):
    """
    If an older version left this checkpoint in Scripts/checkpoints and there
    is none in the new folder yet, move it across so the run can be resumed.
    The file name already includes a code made from the input file's full path
    and sheet, so a matching name means the same file and sheet. Covers the
    current .jsonl checkpoint and the older single .json format.
    """
    name = os.path.basename(checkpoint_path)
    targets = [(os.path.join(LEGACY_CHECKPOINT_DIR, name), checkpoint_path),
               (os.path.join(LEGACY_CHECKPOINT_DIR, name[:-len(".jsonl")] + ".json"),
                checkpoint_path[:-len(".jsonl")] + ".json")]
    if os.path.exists(checkpoint_path) or os.path.exists(targets[1][1]):
        return
    for old_path, new_path in targets:
        if not os.path.exists(old_path):
            continue
        try:
            os.makedirs(os.path.dirname(new_path), exist_ok=True)
            shutil.move(old_path, new_path)
            logger.info("Moved old checkpoint %s to %s", old_path, new_path)
        except Exception:
            logger.warning("Could not move old checkpoint %s", old_path, exc_info=True)


def _stamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S")


class CheckpointLog:
    """
    Every result is appended as one JSON line and fsync'd, so a crash or power
    cut loses at most the line being written. A later line for the same URL
    replaces an earlier one. The first line records which file and sheet the
    checkpoint belongs to.

    Checkpoints from the previous version (one .json file, rewritten each
    time) are read once and converted.
    """

    def __init__(self, path, input_file, sheet):
        self.path = path
        self.legacy_path = path[:-len(".jsonl")] + ".json"
        self.input_file = os.path.abspath(input_file)
        self.sheet = sheet
        self.write_failures = 0

    def exists(self):
        return os.path.exists(self.path) or os.path.exists(self.legacy_path)

    def _header(self):
        return {"type": "header", "input_file": self.input_file, "sheet": self.sheet,
                "created": _stamp()}

    def _belongs_here(self, data):
        return (os.path.abspath(str(data.get("input_file", ""))).lower()
                == self.input_file.lower() and data.get("sheet") == self.sheet)

    def _set_aside(self, path, label):
        target = f"{path}.{label}_{_stamp()}"
        try:
            os.replace(path, target)
            return target
        except OSError:
            logger.exception("Could not set aside %s", path)
            return path

    def start_new(self):
        """Begin a fresh checkpoint. Old ones are renamed, never deleted."""
        for path in (self.path, self.legacy_path):
            if os.path.exists(path):
                logger.info("Previous checkpoint set aside: %s", self._set_aside(path, "old"))
        self._write_lines([self._header()], mode="w")

    def load(self, parent):
        """
        Results from a previous run of THIS input file and sheet, as an
        OrderedDict url -> result. Problems are reported, never silent.
        """
        if not os.path.exists(self.path) and os.path.exists(self.legacy_path):
            return self._load_legacy(parent)
        results = OrderedDict()
        if not os.path.exists(self.path):
            self._write_lines([self._header()], mode="w")
            return results
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                lines = handle.read().splitlines()
            header = json.loads(lines[0])
            if header.get("type") != "header":
                raise ValueError("first line is not a checkpoint header")
        except Exception as error:
            return self._unreadable(parent, error)
        if not self._belongs_here(header):
            logger.warning("Checkpoint %s belongs to a different file/sheet - not used", self.path)
            self.start_new()
            return results

        bad_lines = 0
        for number, line in enumerate(lines[1:], start=2):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                if "url" not in entry or "flag" not in entry:
                    raise ValueError("missing url/flag")
                results[entry["url"]] = entry
            except Exception:
                bad_lines += 1
                if number == len(lines):
                    logger.warning("Ignored a half-written last line in the checkpoint "
                                   "(the run was interrupted while writing it).")
                else:
                    logger.error("Ignored unreadable checkpoint line %s", number)
        if bad_lines > 1 or (bad_lines == 1 and not self._last_line_bad(lines)):
            messagebox.showwarning(
                "Checkpoint Partly Unreadable",
                f"{bad_lines} line(s) of the checkpoint could not be read and were "
                "ignored. Those URLs will be checked again. Everything else was restored.",
                parent=parent,
            )
        logger.info("Loaded checkpoint: %s URL result(s).", len(results))
        return results

    @staticmethod
    def _last_line_bad(lines):
        try:
            json.loads(lines[-1])
            return False
        except Exception:
            return True

    def _unreadable(self, parent, error):
        bad_path = self._set_aside(self.path, "corrupt")
        logger.error("Could not read checkpoint %s: %s", self.path, error)
        messagebox.showwarning(
            "Checkpoint Unreadable",
            "The checkpoint from the previous run could not be read, so it was set "
            f"aside:\n{bad_path}\n\nResults already saved in the annotated file are "
            "kept. URLs that only reached the checkpoint will be checked again.",
            parent=parent,
        )
        self._write_lines([self._header()], mode="w")
        return OrderedDict()

    def _load_legacy(self, parent):
        try:
            with open(self.legacy_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            entries = data["results"]
            if not isinstance(entries, list) or not all(
                    isinstance(r, dict) and "url" in r and "flag" in r for r in entries):
                raise ValueError("unexpected checkpoint contents")
        except Exception as error:
            bad_path = self._set_aside(self.legacy_path, "corrupt")
            logger.error("Could not read old checkpoint %s: %s", self.legacy_path, error)
            messagebox.showwarning(
                "Checkpoint Unreadable",
                f"The checkpoint from the previous run could not be read, so it was set "
                f"aside:\n{bad_path}\n\nURLs that only reached the checkpoint will be "
                "checked again.", parent=parent)
            self._write_lines([self._header()], mode="w")
            return OrderedDict()
        if not self._belongs_here(data):
            logger.warning("Old checkpoint belongs to a different file/sheet - not used")
            self.start_new()
            return OrderedDict()
        results = OrderedDict((entry["url"], entry) for entry in entries)
        self._write_lines([self._header(), *results.values()], mode="w")
        self._set_aside(self.legacy_path, "converted")
        logger.info("Converted old checkpoint (%s results) to %s", len(results), self.path)
        return results

    def append(self, results):
        if results:
            self._write_lines(results, mode="a")

    def _write_lines(self, entries, mode):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, mode, encoding="utf-8") as handle:
                for entry in entries:
                    handle.write(json.dumps(entry) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except Exception:
            self.write_failures += 1
            logger.exception("Checkpoint write failed (%s)", self.path)

    def delete(self):
        try:
            if os.path.exists(self.path):
                os.remove(self.path)
                logger.info("Checkpoint deleted (run complete and saved).")
        except Exception as error:
            logger.error(f"Failed to delete checkpoint: {error}")


# ── Run lock ─────────────────────────────────────────────────────────────────

def _process_alive(pid):
    """True if a process with this id is running (Windows and POSIX)."""
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return kernel32.GetLastError() == 5            # access denied = exists
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259                       # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class RunLock:
    """Stops two runs on the same file/sheet writing one checkpoint at once."""

    def __init__(self, path):
        self.path = path
        self.held = False

    def acquire(self, parent):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w") as handle:
                    json.dump({"pid": os.getpid(), "started": _stamp()}, handle)
                self.held = True
                return True
            except FileExistsError:
                pass
            try:
                with open(self.path, "r", encoding="utf-8") as handle:
                    info = json.load(handle)
            except Exception:
                info = {}
            pid = info.get("pid")
            if isinstance(pid, int) and not _process_alive(pid):
                logger.info("Removing stale run lock from process %s", pid)
            elif not messagebox.askyesno(
                    "Already Running?",
                    "Another check of this file and sheet appears to be running "
                    f"(started {info.get('started', 'unknown')}, process {pid}).\n\n"
                    "Two runs at once would mix up the results.\n\n"
                    "Only choose Yes if you are sure that run has finished or crashed. "
                    "Continue anyway?",
                    icon="warning", default="no", parent=parent):
                return False
            try:
                os.remove(self.path)
            except OSError:
                logger.exception("Could not remove lock %s", self.path)
                return False

    def release(self):
        if self.held:
            try:
                os.remove(self.path)
            except OSError:
                logger.warning("Could not remove run lock %s", self.path)
            self.held = False


# ── Keep awake / run log ─────────────────────────────────────────────────────

@contextmanager
def keep_awake():
    """
    Ask Windows not to sleep while the run is going (does nothing elsewhere).
    It cannot stop sleep when the lid is closed or if company policy forces it.
    """
    active = False
    if sys.platform == "win32":
        try:
            # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
            active = True
            logger.info("Asked Windows not to sleep during the run.")
        except Exception:
            logger.warning("Could not ask Windows to stay awake", exc_info=True)
    try:
        yield
    finally:
        if active:
            try:
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
            except Exception:
                pass


def start_run_log(annotated_path):
    """Write this run's log (all modules) to a file next to the annotated file."""
    path = f"{os.path.splitext(annotated_path)[0]}_log_{_stamp()}.txt"
    try:
        handler = logging.FileHandler(path, encoding="utf-8")
    except Exception:
        logger.warning("Could not create run log %s", path, exc_info=True)
        return None, None
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(handler)
    return handler, path


def stop_run_log(handler):
    if handler:
        logging.getLogger().removeHandler(handler)
        handler.close()


# ── Pause / network / logout / ETA ───────────────────────────────────────────

class PauseControl:
    """The engines pause while the user has paused OR the network is down."""

    def __init__(self):
        self.event = threading.Event()
        self.user = False
        self.network = False

    def set_user(self, value):
        self.user = value
        self._sync()

    def set_network(self, value):
        self.network = value
        self._sync()

    def _sync(self):
        if self.user or self.network:
            self.event.set()
        else:
            self.event.clear()


def internet_available(timeout=5):
    """True if any of NETWORK_CHECK_URLS answers at all (any HTTP status)."""
    for url in NETWORK_CHECK_URLS:
        try:
            requests.get(url, timeout=timeout)
            return True
        except requests.RequestException:
            continue
    return False


class NetworkWatch:
    """
    Notices a lost connection and waits for it without asking anyone.

    Triggered by NETWORK_ERROR_STREAK errors in a row across
    NETWORK_MIN_DOMAINS sites, or by the computer waking up. The engines are
    paused while the internet is tested (in a background thread). If it is
    down, it is re-tested every NETWORK_RECHECK_SECONDS; after
    NETWORK_MAX_WAIT_SECONDS the run is stopped (progress is saved).
    """

    def __init__(self, pause, stop_event, stats):
        self.pause = pause
        self.stop_event = stop_event
        self.stats = stats
        self.state = "ok"                 # ok | checking | waiting | gave_up
        self.error_streak = 0
        self.streak_domains = set()
        self.down_since = None
        self.next_check = 0
        self._thread = None
        self._result = None

    def observe(self, result):
        if result["flag"] == "ERROR":
            self.error_streak += 1
            self.streak_domains.add(domain_key(result["url"]))
            if (self.state == "ok" and self.error_streak >= NETWORK_ERROR_STREAK
                    and len(self.streak_domains) >= NETWORK_MIN_DOMAINS):
                self.begin_check(f"{self.error_streak} errors in a row across "
                                 f"{len(self.streak_domains)} sites")
        else:
            self.error_streak = 0
            self.streak_domains.clear()

    def begin_check(self, reason):
        if self.state in ("checking", "gave_up"):
            return
        logger.warning("Testing the internet connection (%s). Checking is paused meanwhile.",
                       reason)
        self.pause.set_network(True)
        self._start_probe()

    def _start_probe(self):
        self.state = "checking"
        self._result = None

        def probe():
            self._result = internet_available()

        self._thread = threading.Thread(target=probe, daemon=True)
        self._thread.start()

    def tick(self, now):
        if self.state == "checking" and self._thread and not self._thread.is_alive():
            if self._result:
                if self.down_since is not None:
                    minutes = (now - self.down_since) / 60
                    logger.warning("Internet is back after %.1f minute(s). Resuming.", minutes)
                    self.stats["network_wait_minutes"] += minutes
                else:
                    logger.info("Internet is reachable - carrying on. Errors are re-checked "
                                "at the end.")
                self.state = "ok"
                self.down_since = None
                self.error_streak = 0
                self.streak_domains.clear()
                self.pause.set_network(False)
            else:
                if self.down_since is None:
                    self.down_since = now
                    self.stats["network_outages"] += 1
                    logger.error("Internet appears to be down. Waiting (re-testing every %ss, "
                                 "up to %s minutes).", NETWORK_RECHECK_SECONDS,
                                 NETWORK_MAX_WAIT_SECONDS // 60)
                self.state = "waiting"
                self.next_check = now + NETWORK_RECHECK_SECONDS
        elif self.state == "waiting":
            if now - self.down_since >= NETWORK_MAX_WAIT_SECONDS:
                logger.error("Internet still down after %s minutes - saving and stopping.",
                             NETWORK_MAX_WAIT_SECONDS // 60)
                self.stats["network_wait_minutes"] += (now - self.down_since) / 60
                self.state = "gave_up"
                self.stats["stop_reason"] = (f"the internet was down for "
                                             f"{NETWORK_MAX_WAIT_SECONDS // 60} minutes")
                self.stop_event.set()
            elif now >= self.next_check:
                self._start_probe()

    def status_text(self, now):
        if self.state == "checking":
            return "Testing internet connection..."
        if self.state == "waiting":
            return (f"Internet down - waiting ({(now - self.down_since) / 60:.0f} of "
                    f"{NETWORK_MAX_WAIT_SECONDS // 60} min)")
        return ""


class LogoutWatch:
    """
    Spots a probable logout from a set-up login site without interrupting.

    LOGOUT_STREAK login walls in a row from one site (1 if the computer woke
    up in the last WAKE_WINDOW_SECONDS) puts that site on hold: its remaining
    URLs are skipped by the engines and dealt with after everything else.
    A site whose test page loads fine is trusted for the rest of the run.
    """

    def __init__(self, sites):
        self.sites = sites
        self.streak = defaultdict(int)
        self.held = set()
        self.trusted = set()
        self.wake_until = 0
        self._site_cache = {}

    def site_for(self, url):
        if url not in self._site_cache:
            self._site_cache[url] = login_sites.site_for_url(url, self.sites)
        return self._site_cache[url]

    def is_held_url(self, url):
        """Called from the engine threads."""
        return bool(self.held) and self.site_for(url) in self.held

    def note_wake(self, now):
        self.wake_until = now + WAKE_WINDOW_SECONDS

    def observe(self, result, now):
        name = self.site_for(result["url"])
        if not name or name in self.trusted:
            return
        if result["flag"] != "AUTH_WALL":
            self.streak[name] = 0
            return
        self.streak[name] += 1
        threshold = 1 if now < self.wake_until else LOGOUT_STREAK
        if self.streak[name] >= threshold and name not in self.held:
            self.held.add(name)
            logger.warning("Possible logout from %s (%s login wall(s) in a row). Its "
                           "remaining URLs are held until everything else is done.",
                           name, self.streak[name])

    def release(self):
        held = sorted(self.held)
        self.held.clear()
        self.streak.clear()
        return held


class EtaTracker:
    def __init__(self, total):
        self.total = total
        self.points = deque(maxlen=ETA_WINDOW)

    def reset(self):
        self.points.clear()

    def add(self, now, done):
        self.points.append((now, done))

    def text(self, done):
        if len(self.points) < 5:
            return "ETA: estimating..."
        (t0, d0), (t1, d1) = self.points[0], self.points[-1]
        if t1 <= t0 or d1 <= d0:
            return "ETA: estimating..."
        seconds = (self.total - done) / ((d1 - d0) / (t1 - t0))
        if seconds < 60:
            return "ETA: under a minute"
        hours, minutes = divmod(int(seconds // 60), 60)
        return f"ETA: ~{hours}h {minutes:02d}m" if hours else f"ETA: ~{minutes}m"


# ── Engines ──────────────────────────────────────────────────────────────────

def run_engines_in_thread(buckets, result_queue, pause_event, stop_event,
                          auth_wall_event, cdp_endpoint, should_skip=None, errors=None):
    """
    Runs in a background thread; owns its own asyncio loop. Each bucket is
    run separately, so one engine failing (e.g. Chrome not reachable) does not
    stop the others. Failures are added to `errors`.
    """
    errors = errors if errors is not None else []

    async def on_result(result):
        result_queue.put(result)

    async def run_bucket(name):
        if name == "httpx":
            await run_httpx_engine(buckets["httpx"], on_result, pause_event, stop_event,
                                   should_skip=should_skip)
        elif name == "chromium":
            logger.info(f"Starting {len(buckets['chromium'])} chromium URLs")
            await run_chromium_engine(
                buckets["chromium"], on_result, pause_event, stop_event,
                auth_wall_event, cdp_endpoint=None,
                user_data_dir=CHROMIUM_PROFILE_DIR, headless=False, should_skip=should_skip)
        elif name == "browser":
            logger.info(f"Starting {len(buckets['browser'])} browser URLs")
            # Chrome may have died during the long httpx pass - re-verify.
            if not ensure_chrome_debugging():
                raise RuntimeError("Chrome debug port not available")
            await run_chromium_engine(
                buckets["browser"], on_result, pause_event, stop_event,
                auth_wall_event, cdp_endpoint=cdp_endpoint, should_skip=should_skip)

    async def main_async():
        for name in ("httpx", "chromium", "browser"):
            if not buckets.get(name) or stop_event.is_set():
                continue
            try:
                await run_bucket(name)
            except Exception as error:
                logger.exception("%s engine stopped with an error", name)
                errors.append(f"{name} engine: {error}")

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(main_async())
    except Exception as error:
        logger.exception("URL check engines stopped with an error")
        errors.append(str(error))
    finally:
        loop.close()
        result_queue.put(None)   # sentinel: engines finished


def ensure_chrome_debugging():
    """Ensure Chrome is running with remote debugging on port 9222."""
    try:
        resp = requests.get(f"{CDP_HTTP}/json/version", timeout=2)
        if resp.status_code == 200:
            logger.info("Chrome already running with remote debugging. Reusing it.")
            return True
    except requests.RequestException:
        pass

    candidate_paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    chrome_path = next((p for p in candidate_paths if os.path.exists(p)), None)
    if not chrome_path:
        logger.error("chrome.exe not found in standard locations.")
        return False

    debug_profile = r"C:\chrome-debug-profile"
    logger.info("Launching Chrome with remote debugging...")
    try:
        subprocess.Popen([
            chrome_path,
            "--remote-debugging-port=9222",
            f"--user-data-dir={debug_profile}",
        ])
    except Exception as e:
        logger.error(f"Failed to launch Chrome: {e}")
        return False

    for attempt in range(10):
        time.sleep(1)
        try:
            resp = requests.get(f"{CDP_HTTP}/json/version", timeout=2)
            if resp.status_code == 200:
                logger.info("Chrome debug port responding.")
                return True
        except requests.RequestException:
            continue

    logger.error("Chrome launched but debug port never responded.")
    return False


# ── Login pages ──────────────────────────────────────────────────────────────

def open_tab_in_chrome(url):
    """Open url as a new tab in the real Chrome on the debug port."""
    target = f"{CDP_HTTP}/json/new?{quote(url, safe=':/?&=%@+,;~')}"
    try:
        response = requests.put(target, timeout=5)        # Chrome 111+ needs PUT
        if response.status_code == 405:
            response = requests.get(target, timeout=5)
        return response.status_code == 200
    except requests.RequestException:
        logger.exception("Could not open %s in Chrome", url)
        return False


class ChromiumLoginWindow:
    """
    The bundled Chromium profile with the login pages open, so cookies are
    saved into the profile the chromium engine uses. Only opened while that
    engine is not running (the profile can only be open once).
    """

    def __init__(self, urls):
        self.urls = urls
        self.ready = threading.Event()
        self.close_requested = threading.Event()
        self.error = None
        self._thread = None

    def open(self, root):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        while not self.ready.wait(0.1):
            try:
                root.update()
            except tk.TclError:
                pass
        return self.error is None

    def _run(self):
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as playwright:
                context = playwright.chromium.launch_persistent_context(
                    user_data_dir=CHROMIUM_PROFILE_DIR, headless=False, channel="chrome")
                for index, url in enumerate(self.urls):
                    page = context.pages[0] if index == 0 and context.pages else context.new_page()
                    try:
                        page.goto(url, timeout=30000)
                    except Exception:
                        logger.warning("Login page did not finish loading: %s", url)
                self.ready.set()
                self.close_requested.wait()
                context.close()
        except Exception as error:
            self.error = error
            logger.exception("Could not open the bundled Chromium login window")
        finally:
            self.ready.set()

    def close(self):
        self.close_requested.set()
        if self._thread:
            self._thread.join(timeout=30)


def open_login_pages(root, sites):
    """
    Open each site's login page in the browser that checks it.

    Returns:
        (close_function, problems) - call close_function after the user has
        clicked OK (closes the bundled Chromium window if one was opened).
    """
    problems = []
    real, bundled = [], []
    for site in sites:
        (bundled if login_bucket_for(site["login_url"]) == "chromium" else real).append(site)
    if real:
        if not ensure_chrome_debugging():
            problems.append("Chrome could not be started, so these login pages were not "
                            "opened: " + ", ".join(s["name"] for s in real))
        else:
            for site in real:
                if not open_tab_in_chrome(site["login_url"]):
                    problems.append(f"Could not open the {site['name']} login page.")
    window = None
    if bundled:
        window = ChromiumLoginWindow([site["login_url"] for site in bundled])
        if not window.open(root):
            problems.append(f"The Chromium login window could not be opened ({window.error}).")
            window = None
    return (window.close if window else (lambda: None)), problems


def ask_to_log_in(root, sites, reason):
    """Open the login tabs, ask once, wait for OK, then close the Chromium window."""
    close, problems = open_login_pages(root, sites)
    names = "\n".join(f"  - {site['name']}" for site in sites)
    problem_text = ("\n\nProblems:\n" + "\n".join(problems)) if problems else ""
    messagebox.showwarning(
        "Please Log In",
        f"{reason}\n\nLogin pages have been opened for:\n{names}\n\n"
        "Sign in on each tab (including MFA) until you can see the real page, "
        f"then click OK to carry on.{problem_text}",
        parent=root,
    )
    close()


def choose_sheet(sheet_names, parent, title="Select sheet"):
    """
    Let the user pick one sheet from a list. Returns the chosen name,
    or None if cancelled. Auto-returns the only sheet if there's just one.
    """
    if len(sheet_names) == 1:
        return sheet_names[0]

    win = tk.Toplevel(parent)
    win.title(title)
    win.grab_set()

    tk.Label(win, text="Select the sheet to use:", justify="left").pack(
        padx=10, pady=8, anchor="w")

    var = tk.StringVar(value=sheet_names[0])
    listbox = tk.Listbox(win, height=min(len(sheet_names), 12), exportselection=False)
    for name in sheet_names:
        listbox.insert(tk.END, name)
    listbox.selection_set(0)
    listbox.pack(padx=10, pady=5, fill="x")

    result = {"sheet": None}

    def confirm():
        sel = listbox.curselection()
        if sel:
            result["sheet"] = sheet_names[sel[0]]
        win.destroy()

    def cancel():
        result["sheet"] = None
        win.destroy()

    btns = tk.Frame(win)
    btns.pack(pady=10)
    tk.Button(btns, text="Select", width=12, command=confirm).pack(side=tk.LEFT, padx=5)
    tk.Button(btns, text="Cancel", width=12, command=cancel).pack(side=tk.LEFT, padx=5)

    parent.wait_window(win)
    return result["sheet"]


def annotated_path_for(input_file_path):
    """A safe working copy next to the input; never overwrite the source."""
    base, ext = os.path.splitext(input_file_path)
    ext = ext if ext.lower() in (".xlsx", ".csv") else ".xlsx"
    return f"{base}_annotated{ext}"


def pick_input_file(base_path, parent):
    """Ask for the ORIGINAL input file. Returns the path or None."""
    file_path = filedialog.askopenfilename(
        parent=parent,
        initialdir=os.path.join(base_path, "inputs"),
        title="Select URL check input file",
        filetypes=(("Excel or CSV", "*.xlsx *.csv"), ("Excel files", "*.xlsx"),
                   ("CSV files", "*.csv")),
    )
    if not file_path:
        return None
    if os.path.splitext(file_path)[1].lower() not in (".xlsx", ".csv"):
        messagebox.showerror("Unsupported File", "Please choose a .xlsx or .csv file.",
                             parent=parent)
        return None
    return file_path


def read_with_retry(path, sheet, parent):
    """Read as text (every row kept). Locked/unreadable files offer Retry/Cancel."""
    while True:
        try:
            return read_table(path, sheet)
        except FileNotFoundError:
            messagebox.showerror("File Not Found", f"The file no longer exists:\n{path}",
                                 parent=parent)
            return None
        except PermissionError:
            message = (f"The file appears to be open or locked:\n\n{path}\n\n"
                       "Close it (for example in Excel) and select Retry, or Cancel to stop.")
        except Exception as error:
            logger.exception("Could not read %s", path)
            message = f"Could not read the file:\n\n{path}\n\n{error}"
        if not messagebox.askretrycancel("Could Not Read File", message, parent=parent):
            return None


def choose_sheet_for(path, parent, title):
    """(ok, sheet) - sheet is None for CSV. ok is False if cancelled/unreadable."""
    while True:
        try:
            names = excel_sheet_names(path)
            break
        except Exception as error:
            logger.exception("Could not read sheet names from %s", path)
            if not messagebox.askretrycancel(
                    "Could Not Read File",
                    f"Could not read the sheets in:\n\n{path}\n\n{error}\n\n"
                    "If it is open in Excel, close it and select Retry.", parent=parent):
                return False, None
    if names is None:
        return True, None
    sheet = choose_sheet(names, parent, title=title)
    return sheet is not None, sheet


def load_input_or_resume(file_path, sheet, annotated_path, checkpoint, parent):
    """
    You always pick the ORIGINAL file. If an annotated working copy or a
    checkpoint exists for it, offer to resume.

    Returns:
        (dataframe, resuming) or (None, False) if cancelled.
    """
    has_annotated = os.path.exists(annotated_path)
    if has_annotated or checkpoint.exists():
        found = []
        if has_annotated:
            found.append(f"annotated file:\n{annotated_path}")
        if checkpoint.exists():
            found.append("checkpoint (progress saved during the run)")
        resume = messagebox.askyesnocancel(
            "Resume Previous Check?",
            "A previous run of this file was found:\n- " + "\n- ".join(found) + "\n\n"
            "Yes = resume from where you left off.\n"
            "No = start over from the original file (the old annotated file is backed "
            "up and the old checkpoint is set aside, not deleted).\n"
            "Cancel = stop.",
            parent=parent,
        )
        if resume is None:
            return None, False
        if resume:
            source, source_sheet = file_path, sheet
            if has_annotated:
                annotated_sheet = _safe_sheet_name(sheet) if sheet is not None else None
                if annotated_sheet is None:
                    source = annotated_path
                else:
                    try:
                        if annotated_sheet in (excel_sheet_names(annotated_path) or []):
                            source, source_sheet = annotated_path, annotated_sheet
                    except Exception:
                        logger.exception("Could not read sheets of %s", annotated_path)
            if source == file_path:
                logger.info("Resuming from the original file plus the checkpoint.")
            df = read_with_retry(source, source_sheet, parent)
            return (df, True) if df is not None else (None, False)
    df = read_with_retry(file_path, sheet, parent)
    return (df, False) if df is not None else (None, False)


# ── Pause / Stop / filter UI ─────────────────────────────────────────────────

def add_pause_stop_controls(progress_window, pause):
    stop_event = threading.Event()

    status_label = tk.Label(
        progress_window, text="Running...",
        font=("Segoe UI", 9, "bold"), fg="blue",
    )
    status_label.pack(pady=5)

    def toggle_pause():
        if pause.user:
            pause.set_user(False)
            status_label.config(text="Running...", fg="blue")
            pause_btn.config(text="Pause")
        else:
            pause.set_user(True)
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
    return stop_event


def choose_filter_columns(df, parent):
    """
    Tick columns to filter on and enter a value each must match.
    Returns a boolean mask selecting which rows to CHECK, or None if cancelled.
    Nothing ticked = check all rows.
    """
    win = tk.Toplevel(parent)
    win.title("Filter rows to check")
    win.grab_set()

    tk.Label(
        win,
        text="Tick columns to filter on, then enter the value(s) each must match.\n"
             "Separate multiple values with commas (matches ANY of them).\n"
             "Leave everything unticked to check ALL rows.",
        justify="left",
    ).pack(padx=10, pady=8, anchor="w")

    # ── Scrollable area ───────────────────────────────────────────
    container = tk.Frame(win)
    container.pack(padx=10, pady=5, fill="both", expand=True)

    canvas = tk.Canvas(container, borderwidth=0, highlightthickness=0)
    vscroll = tk.Scrollbar(container, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=vscroll.set)

    vscroll.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)

    rows_frame = tk.Frame(canvas)
    window_id = canvas.create_window((0, 0), window=rows_frame, anchor="nw")

    # Keep the scrollregion in sync with the inner frame's size.
    def _on_frame_config(event):
        canvas.configure(scrollregion=canvas.bbox("all"))
    rows_frame.bind("<Configure>", _on_frame_config)

    # Make the inner frame width track the canvas width.
    def _on_canvas_config(event):
        canvas.itemconfig(window_id, width=event.width)
    canvas.bind("<Configure>", _on_canvas_config)

    # Mouse-wheel scrolling (Windows / most setups).
    def _on_mousewheel(event):
        canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
    canvas.bind_all("<MouseWheel>", _on_mousewheel)

    # Cap the window height so very long column lists don't run off-screen.
    win.update_idletasks()
    screen_h = win.winfo_screenheight()
    canvas.configure(height=min(rows_frame.winfo_reqheight(), int(screen_h * 0.6)))

    controls = {}
    for col in df.columns:
        row = tk.Frame(rows_frame)
        row.pack(fill="x", pady=2)
        var = tk.BooleanVar(value=False)
        tk.Checkbutton(row, variable=var, width=3).pack(side=tk.LEFT)
        tk.Label(row, text=col, width=25, anchor="w").pack(side=tk.LEFT)
        entry = tk.Entry(row, width=25)
        entry.pack(side=tk.LEFT, padx=5)
        controls[col] = (var, entry)

    result = {"mask": None, "ok": False}

    def apply_filter():
        active = {c: e.get() for c, (v, e) in controls.items() if v.get()}
        if not active:
            result["mask"] = pd.Series(True, index=df.index)
        else:
            mask = pd.Series(True, index=df.index)
            for col, raw in active.items():
                col_str = df[col].astype(str).str.strip().str.lower()
                raw = raw.strip()

                if raw == "":
                    col_mask = col_str.isin(["", "nan", "none"])
                else:
                    values = [x.strip().lower() for x in raw.split(",") if x.strip()]
                    col_mask = pd.Series(False, index=df.index)
                    for val in values:
                        col_mask |= col_str.str.contains(val, na=False, regex=False)

                mask &= col_mask
            result["mask"] = mask
        result["ok"] = True
        _cleanup()
        win.destroy()

    def cancel():
        result["ok"] = False
        _cleanup()
        win.destroy()

    def _cleanup():
        # Unbind the global mousewheel handler so it doesn't leak to other windows.
        canvas.unbind_all("<MouseWheel>")

    btns = tk.Frame(win)
    btns.pack(pady=10)
    tk.Button(btns, text="Apply", width=12, command=apply_filter).pack(side=tk.LEFT, padx=5)
    tk.Button(btns, text="Cancel", width=12, command=cancel).pack(side=tk.LEFT, padx=5)

    parent.wait_window(win)
    return result["mask"] if result["ok"] else None


# ── Annotating the working copy ──────────────────────────────────────────────

def init_annotation_columns(df, mask, url_col):
    """
    Ensure the two columns exist WITHOUT clobbering existing results.
    Rows without a real result yet are marked:
        blank url          -> 'Skipped - blank url'
        filtered out       -> 'Skipped'
        to be checked      -> 'Not Checked'
    """
    if CHECK_STATUS_COL not in df.columns:
        df[CHECK_STATUS_COL] = ""
    if CHECK_DETAIL_COL not in df.columns:
        df[CHECK_DETAIL_COL] = ""

    status_norm = df[CHECK_STATUS_COL].astype(str).str.strip().str.lower()
    unchecked = status_norm.isin(UNCHECKED_MARKERS)
    blank_url = df[url_col].map(safe_str) == ""

    df.loc[unchecked & blank_url, CHECK_STATUS_COL] = BLANK_URL_STATUS
    df.loc[unchecked & ~blank_url & ~mask, CHECK_STATUS_COL] = "Skipped"
    df.loc[unchecked & ~blank_url & mask, CHECK_STATUS_COL] = "Not Checked"
    return df


def build_url_list_filtered(df, mask, url_col):
    """Unique URLs from rows that are filtered-in and not yet checked."""
    status_norm = df[CHECK_STATUS_COL].astype(str).str.strip().str.lower()
    todo = mask & (status_norm.isin(UNCHECKED_MARKERS) | status_norm.isin(RECHECK_STATUSES))
    urls = OrderedDict()
    for url in df.loc[todo, url_col]:
        url = safe_str(url)
        if url:
            urls[url] = None
    return list(urls.keys())


def _safe_sheet_name(name):
    """Make a string safe to use as an Excel sheet title."""
    if not name:
        return "Sheet1"
    for ch in '[]:*?/\\':
        name = name.replace(ch, "_")
    return name[:31]


def write_annotated(df, annotated_path, sheet=None):
    """
    Write the working copy atomically (temp file, then replace). Raises on
    failure. For .xlsx only this sheet is replaced; other sheets already in
    the working copy are kept. Characters Excel cannot store are removed from
    the two check columns only.
    """
    folder = os.path.dirname(annotated_path) or "."
    temp_path = os.path.join(
        folder, f"~tmp_{uuid.uuid4().hex[:8]}_{os.path.basename(annotated_path)}")
    try:
        if annotated_path.lower().endswith(".csv"):
            df.to_csv(temp_path, index=False, encoding="utf-8-sig")
        else:
            out = df.copy()
            for column in (CHECK_STATUS_COL, CHECK_DETAIL_COL):
                out[column] = out[column].map(clean_text)
            sheet_name = _safe_sheet_name(sheet)
            if os.path.exists(annotated_path):
                shutil.copy2(annotated_path, temp_path)
                with pd.ExcelWriter(temp_path, engine="openpyxl", mode="a",
                                    if_sheet_exists="replace") as writer:
                    out.to_excel(writer, sheet_name=sheet_name, index=False)
            else:
                with pd.ExcelWriter(temp_path, engine="openpyxl") as writer:
                    out.to_excel(writer, sheet_name=sheet_name, index=False)
        os.replace(temp_path, annotated_path)
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                logger.warning("Could not remove temporary file %s", temp_path)


class PeriodicSaver:
    """
    Saves a snapshot of the annotated file in a background thread, so a large
    Excel write does not freeze the window. If a save is still running the
    next one is skipped (the checkpoint already holds every result). A locked
    file (e.g. OneDrive syncing) is retried a few times.
    """

    def __init__(self, annotated_path, sheet):
        self.annotated_path = annotated_path
        self.sheet = sheet
        self._thread = None
        self.failures = 0

    def save_async(self, snapshot):
        if self._thread and self._thread.is_alive():
            logger.info("Periodic save still running - skipping this one.")
            return
        self._thread = threading.Thread(target=self._save, args=(snapshot,), daemon=True)
        self._thread.start()

    def _save(self, snapshot):
        started = time.time()
        for attempt in range(1, PERIODIC_SAVE_ATTEMPTS + 1):
            try:
                write_annotated(snapshot, self.annotated_path, self.sheet)
                logger.info("Periodic save took %.1fs", time.time() - started)
                return
            except Exception as error:
                logger.warning("Periodic save attempt %s failed: %s", attempt, error)
                time.sleep(PERIODIC_SAVE_RETRY_SECONDS)
        self.failures += 1
        logger.error("Periodic save failed (the checkpoint still has every result).")

    def wait(self):
        if self._thread:
            self._thread.join()


def save_annotated_final(df, annotated_path, sheet, parent):
    """
    Final save. A locked file (open in Excel) can be retried. If the user gives
    up, a recovery CSV is written so no results are lost.

    Returns:
        (saved_path or None, saved_to_working_copy)
    """
    while True:
        try:
            write_annotated(df, annotated_path, sheet)
            logger.info("Annotated file saved: %s", annotated_path)
            return annotated_path, True
        except PermissionError:
            message = (f"Could not save because the file is open or locked:\n\n"
                       f"{annotated_path}\n\nClose it and select Retry, or Cancel to save "
                       "a recovery copy instead.")
        except Exception as error:
            logger.exception("Saving %s failed", annotated_path)
            message = (f"Could not save the annotated file:\n\n{error}\n\nSelect Retry, "
                       "or Cancel to save a recovery copy instead.")
        if not messagebox.askretrycancel("Save Failed", message, parent=parent):
            break

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    recovery = f"{os.path.splitext(annotated_path)[0]}_RECOVERY_{stamp}.csv"
    saved = save_table(parent, df, recovery, added_columns=[CHECK_STATUS_COL, CHECK_DETAIL_COL])
    return saved, False


def back_up_annotated(annotated_path, parent):
    """Copy an existing working copy before starting over. Returns False if cancelled."""
    if not os.path.exists(annotated_path):
        return True
    base, ext = os.path.splitext(annotated_path)
    backup = f"{base}_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}{ext}"
    while True:
        try:
            shutil.copy2(annotated_path, backup)
            logger.info("Backed up previous annotated file to %s", backup)
            return True
        except Exception as error:
            if not messagebox.askretrycancel(
                    "Backup Failed",
                    f"Could not back up the existing annotated file:\n\n{error}\n\n"
                    "Close it if it is open and select Retry, or Cancel to stop.",
                    parent=parent):
                return False


# ── Passes ───────────────────────────────────────────────────────────────────

class Run:
    """Everything one check run shares between its passes."""

    def __init__(self, root, df, url_col, checkpoint, results, annotated_path, sheet,
                 sites, progress_window, progress_label, progress_bar, pause, stop_event):
        self.root = root
        self.df = df
        self.url_col = url_col
        self.checkpoint = checkpoint
        self.results = results                      # OrderedDict url -> result
        self.annotated_path = annotated_path
        self.sites = sites
        self.progress_window = progress_window
        self.progress_label = progress_label
        self.progress_bar = progress_bar
        self.pause = pause
        self.stop_event = stop_event
        self.stats = {"sleeps": 0, "network_outages": 0, "network_wait_minutes": 0.0,
                      "login_prompts": 0, "rechecked": 0, "retried": 0, "stop_reason": None}
        self.notes = []
        self.engine_errors = []
        self.network = NetworkWatch(pause, stop_event, self.stats)
        self.logout = LogoutWatch(sites)
        self.saver = PeriodicSaver(annotated_path, sheet)
        self.since_save = 0

    def stopped(self):
        return self.stop_event.is_set()

    def show(self, text):
        try:
            safe_update(self.progress_window, label=self.progress_label, text=text)
        except tk.TclError:
            pass


def run_pass(run, urls, mode, force_bucket=None, title="Checking"):
    """
    Check urls once, applying each result as it arrives.

    Returns the set of URLs that got a result in this pass.
    """
    buckets = {force_bucket: list(urls)} if force_bucket else split_by_engine(urls)
    logger.info("%s: %s", title, ", ".join(f"{k}={len(v)}" for k, v in buckets.items()))
    result_queue = _queue.Queue()
    errors = []
    threading.Thread(
        target=run_engines_in_thread,
        args=(buckets, result_queue, run.pause.event, run.stop_event, threading.Event(),
              CDP_ENDPOINT, run.logout.is_held_url, errors),
        daemon=True,
    ).start()

    total = len(urls)
    eta = EtaTracker(total)
    run.progress_bar["maximum"] = max(total, 1)
    run.progress_bar["value"] = 0
    checked, done = set(), 0
    last_tick = _clock()
    last = None

    while True:
        now = _clock()
        if now - last_tick > SLEEP_GAP_SECONDS:
            minutes = (now - last_tick) / 60
            run.stats["sleeps"] += 1
            logger.warning("The computer appears to have been asleep for %.0f minute(s).",
                           minutes)
            run.logout.note_wake(now)
            run.network.begin_check("the computer woke up")
            eta.reset()
        last_tick = now

        batch, finished = [], False
        while True:
            try:
                item = result_queue.get_nowait()
            except _queue.Empty:
                break
            if item is None:
                finished = True
                break
            batch.append(item)

        if batch:
            kept = []
            for item in batch:
                merged = merge_result(run.results.get(item["url"]), item, mode)
                run.results[item["url"]] = merged
                kept.append(merged)
                checked.add(item["url"])
                run.network.observe(item)
                run.logout.observe(item, now)
            run.checkpoint.append(kept)
            done += len(batch)
            last = batch[-1]
            eta.add(now, done)
            run.since_save += len(batch)
            if run.since_save >= ANNOTATE_EVERY:
                run.since_save = 0
                apply_results_to_df(run.df, run.results.values(), run.url_col)
                run.saver.save_async(run.df.copy())

        run.network.tick(now)
        try:
            run.progress_bar["value"] = done
        except tk.TclError:
            pass
        lines = [f"{title}: {done} of {total}   {eta.text(done)}"]
        if last is not None:
            short = last["url"][:57] + "..." if len(last["url"]) > 60 else last["url"]
            lines.append(f"[{last['flag']}] {short}")
        network_text = run.network.status_text(now)
        if network_text:
            lines.append(network_text)
        if run.logout.held:
            lines.append("Held until the end (possible logout): " + ", ".join(sorted(run.logout.held)))
        run.show("\n".join(lines))

        if finished:
            break
        time.sleep(0.05)

    run.engine_errors.extend(errors)
    return checked


def probe_url(run, url):
    """Load one page outside the normal results. Returns its flag."""
    bucket = login_bucket_for(url)
    result_queue = _queue.Queue()
    errors = []
    threading.Thread(
        target=run_engines_in_thread,
        args=({bucket: [url]}, result_queue, threading.Event(), run.stop_event,
              threading.Event(), CDP_ENDPOINT, None, errors),
        daemon=True,
    ).start()
    flag = "ERROR"
    while True:
        try:
            item = result_queue.get(timeout=0.1)
        except _queue.Empty:
            try:
                run.progress_window.update()
            except tk.TclError:
                pass
            continue
        if item is None:
            break
        flag = item["flag"]
        logger.info("Login test page %s -> %s %s", url, flag, item.get("detail", ""))
    return flag


def confirm_logouts(run, names):
    """Names of the held sites that really are logged out (test page check)."""
    logged_out = []
    for name in names:
        site = login_sites.get_site(name, run.sites) or {}
        test_url = (site.get("test_url") or "").strip()
        if not test_url:
            logger.warning("%s has no test_url - treating its login walls as a logout.", name)
            logged_out.append(name)
            continue
        run.show(f"Checking whether you are still logged in to {name}...")
        flag = probe_url(run, test_url)
        if flag in ("AUTH_WALL", "ERROR"):
            logged_out.append(name)
        else:
            logger.info("%s test page loaded (%s) - not logged out. Its login walls are real "
                        "and it will not be held again this run.", name, flag)
            run.logout.trusted.add(name)
    return logged_out


def check_with_relogin(run, urls, mode, force_bucket=None, title="Checking"):
    """
    Run a pass. If sites were held for a possible logout, confirm it, ask the
    user to log in once (only if really logged out), then check the held URLs
    and re-check that site's login-wall results. Returns True if stopped.
    """
    todo = list(urls)
    for round_number in range(MAX_RELOGIN_ROUNDS + 1):
        checked = run_pass(run, todo, mode, force_bucket, title)
        held_sites = run.logout.release()
        if run.stopped() or not held_sites:
            return run.stopped()
        held_urls = [u for u in todo if u not in checked and run.logout.site_for(u) in held_sites]
        if round_number == MAX_RELOGIN_ROUNDS:
            run.notes.append(f"{len(held_urls)} URL(s) for {', '.join(held_sites)} were not "
                             "checked: still logged out after "
                             f"{MAX_RELOGIN_ROUNDS} login attempt(s).")
            return False
        logged_out = confirm_logouts(run, held_sites)
        recheck = []
        if logged_out:
            sites = [login_sites.get_site(name, run.sites) for name in logged_out]
            run.stats["login_prompts"] += 1
            ask_to_log_in(run.root, sites,
                          "You seem to have been logged out of the site(s) below. "
                          "Everything else has been checked.")
            recheck = [u for u in urls if u not in held_urls
                       and run.results.get(u, {}).get("flag") == "AUTH_WALL"
                       and run.logout.site_for(u) in logged_out]
            run.stats["rechecked"] += len(recheck)
        if not held_urls and not recheck:
            return False
        todo = held_urls + recheck
        mode = MERGE_RETRY if mode == MERGE_RETRY else MERGE_RECHECK
        title = "Re-checking after login"
    return run.stopped()


def run_all_passes(run, urls, scope):
    """Main pass, then the automatic retry pass. Returns True if stopped."""
    if check_with_relogin(run, urls, MERGE_NEW):
        return True
    retry_urls = [url for url in scope if url in run.results and needs_retry(run.results[url])]
    if not retry_urls:
        return False
    if not ensure_chrome_debugging():
        run.notes.append(f"Retry pass skipped: Chrome could not be started. "
                         f"{len(retry_urls)} URL(s) keep their first result.")
        return False
    logger.info("Re-checking %s URL(s) in real Chrome.", len(retry_urls))
    run.stats["retried"] = len(retry_urls)
    return check_with_relogin(run, retry_urls, MERGE_RETRY, force_bucket="browser",
                              title="Re-checking errors/inconclusive in Chrome")


# ── Summary ──────────────────────────────────────────────────────────────────

def show_results_popup(run, *, total_rows, blank_url_rows, total_urls, unchecked,
                       save_path, saved_to_working_copy, checkpoint_kept, log_path, parent):
    counts_by_flag, flagged = count_flags(run.results.values())
    known = ["OK", "DEAD", "REMOVED", "NO_ACCESS", "CHECK_MANUAL", "AUTH_WALL", "ERROR"]
    labels = {"OK": "OK (reachable)", "DEAD": "DEAD (404/410)",
              "REMOVED": "REMOVED (deleted message)", "NO_ACCESS": "NO_ACCESS (you lack rights)",
              "CHECK_MANUAL": "CHECK_MANUAL (ambiguous)", "AUTH_WALL": "AUTH_WALL (login/session)",
              "ERROR": "ERROR (failed)"}
    stopped = run.stopped()
    if stopped and run.stats["stop_reason"]:
        headline = f"STOPPED - {run.stats['stop_reason']} (progress saved)"
    elif stopped:
        headline = "STOPPED (progress saved)"
    elif unchecked:
        headline = "INCOMPLETE - some URLs were not checked"
    else:
        headline = "Complete"

    lines = [f"Processing {headline}", "",
             "── Results by flag (this run, including resumed results) ──"]
    lines += [f"{labels[flag]}: {counts_by_flag.get(flag, 0)}" for flag in known]
    lines += [f"{flag}: {count}" for flag, count in counts_by_flag.items() if flag not in known]
    lines += [
        "", "── Input ──",
        f"Rows in file: {total_rows} (all kept)",
        f"Rows with a blank url (marked '{BLANK_URL_STATUS}'): {blank_url_rows}",
        f"Unique URLs to check this run: {total_urls}",
        f"URLs not checked (still 'Not Checked'): {unchecked}",
        "", "── What happened ──",
        f"Re-checked at the end in Chrome: {run.stats['retried']}",
        f"Re-checked after logging in again: {run.stats['rechecked']}",
        f"Login prompts during the run: {run.stats['login_prompts']}",
        f"Times the computer slept: {run.stats['sleeps']}",
        f"Internet outages: {run.stats['network_outages']} "
        f"({run.stats['network_wait_minutes']:.0f} min waiting)",
    ]
    problems = list(run.notes)
    problems += [f"Engine problem: {error}" for error in run.engine_errors]
    if run.checkpoint.write_failures:
        problems.append(f"{run.checkpoint.write_failures} checkpoint write(s) failed - see the log.")
    if run.saver.failures:
        problems.append(f"{run.saver.failures} periodic save(s) failed (the checkpoint was "
                        "kept up to date).")
    if problems:
        lines += ["", "── Problems ──", *problems]

    lines += ["", "── Output ──"]
    if save_path and saved_to_working_copy:
        lines.append(f"Saved to:\n{save_path}")
    elif save_path:
        lines.append(f"The annotated file could NOT be updated. A recovery copy was saved:\n"
                     f"{save_path}")
    else:
        lines.append("THE RESULTS FILE COULD NOT BE SAVED.")
    if checkpoint_kept:
        lines.append("The checkpoint has been kept - nothing is lost. Re-run this tool and "
                     "choose 'Resume' to finish.")
    if log_path:
        lines.append(f"Log:\n{log_path}")

    if flagged:
        lines += ["", "── Flagged URLs (first 20) ──"]
        for item in flagged[:20]:
            url = item["url"]
            short = url if len(url) <= 50 else url[:47] + "..."
            lines.append(f"  [{item['flag']}] {short} - {item.get('detail', '')}")
        if len(flagged) > 20:
            lines.append(f"  ...and {len(flagged) - 20} more (see the annotated file).")
    fine = save_path and saved_to_working_copy and not checkpoint_kept and not problems
    show = messagebox.showinfo if fine else messagebox.showwarning
    show("Done", "\n".join(lines), parent=parent)


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    root = get_root()
    base_path = get_onedrive_path()

    global CHECKPOINT_DIR
    CHECKPOINT_DIR = os.path.join(base_path, CHECKPOINT_SUBFOLDER)

    show_input_requirements(
        root,
        tool_name=TOOL_NAME,
        accepted_formats=[".xlsx", ".csv"],
        required_columns=[URL_COLUMN],
        notes=[
            "Other columns are allowed. Every row and column is kept.",
            "For .xlsx you choose the sheet after selecting the file.",
            f"Rows with a blank url are kept and marked '{BLANK_URL_STATUS}'.",
            "Duplicate URLs are checked once and the result is written to every row.",
            "You can filter which rows to check; other rows are marked 'Skipped'.",
            "Built to run unattended: after the login step at the start you are only "
            "asked again if you are logged out of a site, once, at the end.",
            "Sleep, lost internet and errors are handled automatically; progress is "
            "saved continuously and you can resume any time.",
            "Read-only: nothing is changed in Degreed or in your input file.",
        ],
        output_changes=[
            "A working copy next to your file: <name>_annotated.xlsx/.csv",
            f"Columns {CHECK_STATUS_COL} and {CHECK_DETAIL_COL} are added (or updated if "
            "they are already there from a previous run of this tool).",
            "A log file next to it: <name>_annotated_log_<time>.txt",
        ],
    )

    file_path = pick_input_file(base_path, root)
    if file_path is None:
        return
    ok, sheet = choose_sheet_for(file_path, root, "Select sheet")
    if not ok:
        return

    checkpoint_path = checkpoint_path_for(file_path, sheet)
    move_legacy_checkpoint(checkpoint_path)
    lock = RunLock(checkpoint_path + ".lock")
    if not lock.acquire(root):
        return
    try:
        _run_check(root, file_path, sheet, checkpoint_path)
    finally:
        lock.release()


def _run_check(root, file_path, sheet, checkpoint_path):
    annotated_path = annotated_path_for(file_path)
    checkpoint = CheckpointLog(checkpoint_path, file_path, sheet)

    df, resuming = load_input_or_resume(file_path, sheet, annotated_path, checkpoint, root)
    if df is None:
        return

    found, problems = match_columns(df.columns, [URL_COLUMN])
    if problems:
        messagebox.showerror("Missing Columns",
                             "The file is missing required columns:\n\n" + "\n".join(problems),
                             parent=root)
        return
    url_col = found[URL_COLUMN]
    if df.empty:
        messagebox.showerror("Empty File", "The selected file contains no rows.", parent=root)
        return

    mask = choose_filter_columns(df, root)
    if mask is None:
        return

    df = init_annotation_columns(df, mask, url_col)
    results = checkpoint.load(root) if resuming else OrderedDict()
    apply_results_to_df(df, results.values(), url_col)   # never re-check finished URLs

    urls = build_url_list_filtered(df, mask, url_col)
    scope = list(OrderedDict.fromkeys(u for u in df.loc[mask, url_col].map(safe_str) if u))
    blank_url_rows = int((df[url_col].map(safe_str) == "").sum())
    retry_waiting = [u for u in scope if u in results and needs_retry(results[u])]

    if not urls and not retry_waiting:
        saved_path, to_working = save_annotated_final(df, annotated_path, sheet, root)
        if saved_path and to_working:
            checkpoint.delete()
        messagebox.showinfo(
            "Nothing To Do",
            "All filtered rows are already checked.\n\n"
            f"{'Saved to' if to_working else 'Recovery copy'}:\n{saved_path or 'NOT SAVED'}",
            parent=root,
        )
        return

    sites = login_sites.configured_sites()
    site_names = login_sites.sites_for_urls(urls + retry_waiting, sites)
    buckets = split_by_engine(urls)

    confirm_msg = f"File loaded - {len(df)} row(s), all kept.\n\n"
    if resuming and results:
        confirm_msg += f"Resuming: {len(results)} URL result(s) restored.\n"
    confirm_msg += f"This will check {len(urls)} unique URL(s).\n"
    if retry_waiting:
        confirm_msg += f"{len(retry_waiting)} earlier result(s) will be re-checked at the end.\n"
    if site_names:
        confirm_msg += ("\nLogin pages will open next for: " + ", ".join(site_names)
                        + ". Sign in once and it will then run unattended.\n")
    confirm_msg += "\nYou can Pause or Stop & Save at any time.\n\nThis is read-only. Continue?"
    if not messagebox.askyesno("Confirm Check", confirm_msg, parent=root):
        return

    if not resuming:
        if not back_up_annotated(annotated_path, root):
            return
        checkpoint.start_new()

    # ── Login step (the only planned interruption) ──
    site_by_name = {site["name"]: site for site in sites}
    needs_real_chrome = bool(buckets.get("browser")) or any(
        login_bucket_for(site_by_name[n]["login_url"]) == "browser"
        for n in site_names)
    if needs_real_chrome and not ensure_chrome_debugging():
        messagebox.showerror(
            "Chrome Launch Failed",
            "Could not start Chrome with remote debugging.\n\n"
            "IMPORTANT: Close ALL Chrome windows first, then try again.\n"
            "(If normal Chrome is already open, the debug flag is ignored.)\n\n"
            "Or start it manually:\n"
            'chrome.exe --remote-debugging-port=9222 '
            '--user-data-dir=C:\\chrome-debug-profile',
            parent=root,
        )
        return
    if site_names:
        ask_to_log_in(root, [site_by_name[n] for n in site_names],
                      "Before the check starts, please make sure you are logged in.")
    elif buckets.get("browser"):
        messagebox.showinfo(
            "Log In If Needed",
            "Chrome is ready.\n\n"
            "In the Chrome window, make sure you are logged into your "
            "company sites (SharePoint / internal Ericsson), including MFA.\n\n"
            "When you can see real content (not a login page), click OK "
            "to start checking.\n\n"
            "(Login pages for each site can be set up in utils/login_sites.py.)",
            parent=root,
        )

    log_handler, log_path = start_run_log(annotated_path)
    progress_window, progress_label, progress_bar = create_progress_window(
        root, title="Checking URLs")
    pause = PauseControl()
    stop_event = add_pause_stop_controls(progress_window, pause)
    run = Run(root, df, url_col, checkpoint, results, annotated_path, sheet, sites,
              progress_window, progress_label, progress_bar, pause, stop_event)
    try:
        logger.info("Checking %s URL(s); %s result(s) restored.", len(urls), len(results))
        with keep_awake():
            run_all_passes(run, urls, scope)
    except Exception as error:
        logger.exception("The check stopped with an unexpected error")
        run.notes.append(f"Unexpected error: {error}")
        run.stop_event.set()
        run.stats["stop_reason"] = "an unexpected error (see the log)"
    finally:
        try:
            progress_window.destroy()
        except tk.TclError:
            pass

        run.saver.wait()
        apply_results_to_df(df, run.results.values(), url_col)
        saved_path, to_working = save_annotated_final(df, annotated_path, sheet, root)
        unchecked = sum(1 for url in urls if url not in run.results)
        complete = to_working and saved_path and not run.stopped() and unchecked == 0
        if complete:
            checkpoint.delete()
        show_results_popup(
            run, total_rows=len(df), blank_url_rows=blank_url_rows, total_urls=len(urls),
            unchecked=unchecked, save_path=saved_path, saved_to_working_copy=to_working,
            checkpoint_kept=not complete, log_path=log_path, parent=root,
        )
        stop_run_log(log_handler)


if __name__ == "__main__":
    main()
