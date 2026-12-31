"""
Shared workflow for the "Get All" export scripts.

Each Get All script (content, groups, pathways, skill plans, skills, users)
calls run_export() with its own settings. The workflow is:

    1. Select an environment.
    2. Select a save location.
    3. Set up the token manager.
    4. Fetch every page from the endpoint with get_pagination_request.
    5. Check the HTTP status. If the fetch did not fully succeed, nothing
       is written, so you never get a partial CSV that looks complete.
    6. Flatten to the id column plus every attributes.* column, with the
       'attributes.' prefix removed.
    7. Write the CSV as UTF-8 with BOM (utf-8-sig) so accents and special
       characters display correctly in Excel. Saving uses table_io.save_table:
       a locked file can be retried, and giving up writes a RECOVERY copy.
    8. Show a completion summary.

The token-refresh scheduler started by this run is stopped when the export
finishes (whether it succeeds, fails or is cancelled). The Tkinter root is
left running so the launcher stays usable.
"""

import os
import logging

import pandas as pd
from tkinter import filedialog, messagebox

from utils.pagination_request import get_pagination_request
from utils.path_utils import get_onedrive_path
from utils.root_utils import get_root
from utils.table_io import save_table
from utils.pick_environment import pick_environment
from scheduler import setup_scheduler

logger = logging.getLogger(__name__)

PAGE_LIMIT = 1000
ATTRIBUTES_PREFIX = "attributes."


class ExportFetchError(Exception):
    """Raised when the API fetch did not complete successfully."""


# ----------------------------------------------------------------------
# Save location picker
# ----------------------------------------------------------------------

def pick_save_location(base_path, parent, default_filename, label):
    """
    Prompt the user to choose where to save the output CSV.

    The dialog opens in the outputs folder under base_path. If that
    folder does not exist, it is created. If it cannot be created, the
    dialog opens in base_path instead.

    Args:
        base_path:        Root directory for the tool.
        parent:           Tkinter parent window.
        default_filename: Suggested file name, e.g. 'users_export.csv'.
        label:            Display name used in the dialog title, e.g. 'Users'.

    Returns:
        Absolute path selected by the user, or None if cancelled.
    """
    outputs_dir = os.path.join(base_path, "outputs")

    try:
        os.makedirs(outputs_dir, exist_ok=True)
        initial_dir = outputs_dir
    except OSError as error:
        logger.warning(
            "Could not create the outputs directory '%s': %s",
            outputs_dir,
            error,
        )
        initial_dir = base_path

    save_path = filedialog.asksaveasfilename(
        parent=parent,
        initialdir=initial_dir,
        initialfile=default_filename,
        title=f"Save {label} CSV",
        defaultextension=".csv",
        filetypes=(
            ("CSV files", "*.csv"),
            ("All files", "*"),
        ),
    )

    return save_path if save_path else None


# ----------------------------------------------------------------------
# URL building
# ----------------------------------------------------------------------

def build_request_url(base_url, query_params=None):
    """
    Append limit=1000 and any extra query parameters to base_url.

    Parameters are added as literal key=value pairs so bracketed Degreed
    filters such as filter[internal_only] are sent exactly as written.

    Args:
        base_url:     Collection endpoint, e.g. '.../api/v2/users'.
        query_params: Optional dict of extra query parameters.

    Returns:
        str: Full request URL.
    """
    params = {"limit": PAGE_LIMIT}
    if query_params:
        params.update(query_params)

    query = "&".join(f"{key}={value}" for key, value in params.items())
    separator = "&" if "?" in base_url else "?"

    return f"{base_url}{separator}{query}"


# ----------------------------------------------------------------------
# Fetch
# ----------------------------------------------------------------------

def fetch_all_records(url, token_manager, label):
    """
    Fetch every page from a Degreed collection endpoint.

    get_pagination_request returns whatever it collected before a
    failure, so the status is checked here. Anything other than 200
    means the dataset may be incomplete and an ExportFetchError is
    raised instead of returning partial data.

    Args:
        url:           Full request URL including query parameters.
        token_manager: TokenManager instance.
        label:         Display name used in log and error messages.

    Returns:
        list: Raw record dicts. May be empty if the endpoint has no data.

    Raises:
        ExportFetchError: If the request failed or returned unexpected data.
    """
    logger.info("Fetching %s from: %s", label, url)

    api_response = get_pagination_request(url, token_manager)

    if not api_response:
        raise ExportFetchError(f"The {label} API returned no response.")

    status = api_response.get("Status")
    records = api_response.get("Data") or []

    if status != 200:
        if status is None:
            reason = (
                "The request failed after all retries, or the API returned "
                "a response that could not be read."
            )
        elif status == 401:
            reason = (
                "HTTP 401 Unauthorized. The access token was rejected even "
                "after refreshing. Check your credentials for this environment."
            )
        else:
            reason = f"HTTP {status}."

        raise ExportFetchError(
            f"{reason}\n\n"
            f"{len(records)} record(s) were fetched before the failure. "
            "No file has been written, to avoid saving an incomplete export."
        )

    if not isinstance(records, list):
        raise ExportFetchError(
            f"Expected the {label} data to be a list, but received "
            f"{type(records).__name__}."
        )

    logger.info("Fetched %s %s record(s) in total.", len(records), label)
    return records


# ----------------------------------------------------------------------
# Flatten
# ----------------------------------------------------------------------

def flatten_records(records, id_column="id"):
    """
    Flatten raw API records to the id column plus all attributes.* columns.

    Behaviour:
        - Keeps the top-level 'id' field.
        - Keeps every field under 'attributes', so new API fields are
          picked up automatically.
        - Removes the 'attributes.' prefix from column names.
        - Renames 'id' to id_column if a different name is given.

    Args:
        records:   List of raw record dicts from fetch_all_records.
        id_column: Output name for the id column.

    Returns:
        pandas.DataFrame: One row per record, or an empty DataFrame if
        there are no records.

    Raises:
        ExportFetchError: If records exist but have no top-level 'id'.
    """
    if not records:
        return pd.DataFrame()

    df = pd.json_normalize(records)

    if df.empty:
        return pd.DataFrame()

    if "id" not in df.columns:
        raise ExportFetchError(
            "The API response did not contain the expected top-level 'id' field."
        )

    attribute_columns = [
        column for column in df.columns if column.startswith(ATTRIBUTES_PREFIX)
    ]

    df = df[["id"] + attribute_columns].copy()

    renamed_columns = {"id": id_column}
    for column in attribute_columns:
        renamed_columns[column] = column.removeprefix(ATTRIBUTES_PREFIX)

    return df.rename(columns=renamed_columns)


# ----------------------------------------------------------------------
# Write output
# ----------------------------------------------------------------------

def write_output_csv(df, save_path, parent, label):
    """
    Save the export with table_io.save_table.

    CSV is written as UTF-8 with BOM, as before. The file is written to a
    temporary file first and then moved into place. If it is locked (for
    example open in Excel) the user can close it and Retry; if they give up,
    a <name>_RECOVERY_<timestamp>.csv copy is written instead, so a long
    export never has to be fetched again just because the file was open.

    Args:
        df:        DataFrame to write.
        save_path: Absolute path selected by the user.
        parent:    Tkinter parent window.
        label:     Display name used in messages.

    Returns:
        The path actually written (may be a RECOVERY copy), or None if nothing
        could be saved (an error has been shown).
    """
    saved_path = save_table(parent, df, save_path)
    if saved_path is None:
        logger.error("The %s export could not be saved: %s", label, save_path)
        messagebox.showerror(
            "Save Failed",
            f"The {label} export could not be saved anywhere.\n\n"
            f"Path attempted:\n{save_path}",
            parent=parent,
        )
        return None
    logger.info("%s export written to: %s", label, saved_path)
    return saved_path


# ----------------------------------------------------------------------
# Main workflow
# ----------------------------------------------------------------------

def run_export(
    *,
    endpoint,
    label,
    default_filename,
    query_params=None,
    id_column="id",
):
    """
    Run the interactive Get All export workflow.

    Args:
        endpoint:         Path after the API base URL, e.g. 'users' or
                          'organization-skills'.
        label:            Display name, e.g. 'Users' or 'Skill Plans'.
        default_filename: Suggested output file name.
        query_params:     Optional dict of extra query parameters.
        id_column:        Output name for the id column.

    Returns:
        None. This is an interactive GUI workflow.
    """
    root = get_root()
    base_path = get_onedrive_path()

    # ------------------------------------------------------------------
    # Environment selection
    # ------------------------------------------------------------------
    environment = pick_environment(root)

    if not environment:
        messagebox.showerror(
            "Cancelled",
            "No environment was selected. The export has been cancelled.",
            parent=root,
        )
        return

    logger.info("Environment selected: %s", environment)

    # ------------------------------------------------------------------
    # Resolve API URL
    # ------------------------------------------------------------------
    try:
        from config import get_env_config

        environment_config = get_env_config(environment)
        api_base = environment_config["API_BASE_URL"]
    except Exception as error:
        logger.exception("Failed to load the environment configuration.")
        messagebox.showerror(
            "Configuration Error",
            f"Could not load the configuration for '{environment}'.\n\n{error}",
            parent=root,
        )
        return

    request_url = build_request_url(f"{api_base}/{endpoint}", query_params)

    logger.info("API base URL: %s", api_base)
    logger.info("%s endpoint: %s", label, request_url)

    # ------------------------------------------------------------------
    # Save location
    # ------------------------------------------------------------------
    save_path = pick_save_location(
        base_path=base_path,
        parent=root,
        default_filename=default_filename,
        label=label,
    )

    if not save_path:
        messagebox.showerror(
            "No Save Location",
            "You must choose a location for the output file.",
            parent=root,
        )
        return

    # ------------------------------------------------------------------
    # Token manager and scheduler
    # ------------------------------------------------------------------
    try:
        scheduler, token_manager = setup_scheduler(environment=environment)
    except Exception as error:
        logger.exception("Failed to initialise the API token manager.")
        messagebox.showerror(
            "Startup Error",
            "Failed to initialise the API token manager.\n\n"
            f"{error}\n\n"
            "Check your credentials and environment configuration, "
            "then try again.",
            parent=root,
        )
        return

    # ------------------------------------------------------------------
    # Fetch and flatten
    # ------------------------------------------------------------------
    try:
        try:
            records = fetch_all_records(request_url, token_manager, label)
            df = flatten_records(records, id_column=id_column)

        except ExportFetchError as error:
            logger.error("%s export failed: %s", label, error)
            messagebox.showerror(
                "API Error",
                f"The {label} export failed.\n\n{error}",
                parent=root,
            )
            return

        except Exception as error:
            logger.exception("An unexpected error occurred while fetching %s.", label)
            messagebox.showerror(
                "API Error",
                f"An unexpected error occurred while retrieving {label}.\n\n{error}",
                parent=root,
            )
            return
    finally:
        # This run started its own scheduler (setup_scheduler creates a new
        # one on every call), so stop it here. Otherwise every export run
        # from the launcher leaves a token-refresh job running.
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            logger.warning("Scheduler shutdown failed", exc_info=True)

    if df.empty:
        messagebox.showwarning(
            "No Data",
            f"No {label} records were returned from the API.\n\n"
            "The output file has not been created.",
            parent=root,
        )
        return

    # ------------------------------------------------------------------
    # Write output
    # ------------------------------------------------------------------
    saved_path = write_output_csv(df, save_path, parent=root, label=label)

    # ------------------------------------------------------------------
    # Completion summary
    # ------------------------------------------------------------------
    if saved_path:
        exported_columns = "\n".join(f"  - {column}" for column in df.columns)

        messagebox.showinfo(
            "Done",
            f"{label} export complete!\n\n"
            f"Total records fetched: {len(df)}\n\n"
            "Columns exported:\n"
            f"{exported_columns}\n\n"
            + ("The chosen file could not be written, so a RECOVERY copy was saved.\n\n"
               if "_RECOVERY_" in os.path.basename(saved_path) else "")
            + "Saved to:\n"
            f"{saved_path}",
            parent=root,
        )
