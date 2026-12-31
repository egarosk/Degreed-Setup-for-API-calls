"""
Shared CSV/XLSX input and output handling for row-preserving tools.

Behaviour guaranteed by this module:
    - Every cell is read as text (dtype=str), so IDs keep leading zeros and
      never become 123.0. Blank cells become "" (never the string "nan").
    - Blank rows inside the data are kept, so output row N still lines up with
      spreadsheet row N + 1 (row 1 being the header).
    - Original column names are left exactly as supplied. Required columns
      are matched ignoring surrounding spaces, but headers are never renamed.
    - Result columns are added without overwriting any existing column. If a
      name is taken, the new column gets _1, _2, ... until the name is free.
    - .xlsx cannot store some invisible control characters. In columns the
      tool added these are removed (and logged). If the user's own columns
      contain them, the user is asked first: save as CSV with the data kept
      exactly (default), or save .xlsx with the characters removed.
      CSV output is always written exactly as-is.
    - Saves are written to a temporary file and then moved into place, so a
      locked or failed save never leaves a half-written file. If the target is
      locked the user can retry; if they cancel, a recovery copy is written
      under a new name so results are never silently lost.
"""

import logging
import os
import re
from datetime import datetime
from tkinter import filedialog, messagebox

import pandas as pd

logger = logging.getLogger(__name__)

ACCEPTED_FORMATS = [".xlsx", ".csv"]
HEADER_ROW_NUMBER = 1  # spreadsheet row that holds the column headers
EXCEL_ILLEGAL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


# ── Loading ──────────────────────────────────────────────────────────────────

def read_table(file_path, sheet=None):
    """
    Read a CSV or XLSX file with every value as text and blank rows kept.

    sheet: Excel sheet name to read. None reads the first sheet (as before).
    Ignored for CSV.

    CSV files are tried as UTF-8 (with or without BOM) first and then as
    Windows-1252, which is what Excel's plain "CSV (Comma delimited)" uses.
    """
    if file_path.lower().endswith(".csv"):
        try:
            return pd.read_csv(
                file_path, dtype=str, keep_default_na=False,
                skip_blank_lines=False, encoding="utf-8-sig",
            )
        except UnicodeDecodeError:
            logger.warning("File is not UTF-8; reading as Windows-1252: %s", file_path)
            return pd.read_csv(
                file_path, dtype=str, keep_default_na=False,
                skip_blank_lines=False, encoding="cp1252",
            )
    return pd.read_excel(file_path, sheet_name=0 if sheet is None else sheet,
                         dtype=str, keep_default_na=False)


def excel_sheet_names(file_path):
    """Sheet names of an .xlsx file, or None for CSV. Raises if unreadable."""
    if file_path.lower().endswith(".csv"):
        return None
    with pd.ExcelFile(file_path) as workbook:
        return list(workbook.sheet_names)


def pick_and_load_table(parent, initial_dir, title="Select CSV or Excel file"):
    """
    Ask for a .xlsx/.csv file and load it.

    Locked files (for example open in Excel) and read errors offer Retry/Cancel.
    Returns (file_path, DataFrame) or (None, None) if the user cancels.
    """
    file_path = filedialog.askopenfilename(
        parent=parent,
        initialdir=initial_dir if os.path.isdir(initial_dir) else None,
        title=title,
        filetypes=(
            ("Excel or CSV", "*.xlsx *.csv"),
            ("Excel files", "*.xlsx"),
            ("CSV files", "*.csv"),
        ),
    )
    if not file_path:
        return None, None

    if os.path.splitext(file_path)[1].lower() not in ACCEPTED_FORMATS:
        messagebox.showerror(
            "Unsupported File",
            "Please choose a .xlsx or .csv file.",
            parent=parent,
        )
        return None, None

    while True:
        try:
            return file_path, read_table(file_path)
        except PermissionError:
            message = (
                f"The file appears to be open or locked:\n\n{file_path}\n\n"
                "Close it (for example in Excel) and select Retry, or Cancel to stop."
            )
            title_text = "File Locked"
        except FileNotFoundError:
            messagebox.showerror(
                "File Not Found", f"The selected file no longer exists:\n{file_path}",
                parent=parent,
            )
            return None, None
        except Exception as exc:
            logger.exception("Could not read %s", file_path)
            message = f"Could not read the file:\n\n{exc}\n\nSelect Retry to try again or Cancel to stop."
            title_text = "Error Reading File"

        if not messagebox.askretrycancel(title_text, message, parent=parent):
            return None, None


def spreadsheet_row_numbers(dataframe):
    """Spreadsheet row number for each DataFrame row (header is row 1)."""
    return [position + HEADER_ROW_NUMBER + 1 for position in range(len(dataframe))]


def is_blank_row(row_values):
    """True when every cell in the row is empty or whitespace."""
    return all(str(value).strip() == "" for value in row_values)


def match_columns(existing_columns, wanted_names):
    """
    Find the actual header for each wanted column name.

    An exact match is used first. Otherwise a header that matches after
    trimming surrounding spaces is accepted (e.g. 'Pathway Id ' for
    'Pathway Id'). Headers themselves are never changed.

    Returns:
        (found, problems)
        found:    {wanted_name: actual_header} for every name that matched
        problems: list of readable messages for missing or ambiguous names
    """
    existing = [str(column) for column in existing_columns]
    found, problems = {}, []
    for wanted in wanted_names:
        if wanted in existing:
            found[wanted] = wanted
            continue
        near = [column for column in existing if column.strip() == wanted.strip()]
        if len(near) == 1:
            found[wanted] = near[0]
        elif not near:
            problems.append(f"Missing: {wanted}")
        else:
            problems.append(f"More than one column matches '{wanted}': "
                            + ", ".join(repr(column) for column in near))
    return found, problems


def load_table_with_columns(parent, base_path, required_columns, optional_columns=(),
                            *, title="Select input file", start_dir=None):
    """
    Ask for a .csv/.xlsx file, load it as text and find its columns.

    Required columns must exist. Optional columns may be missing; the caller
    gets a list of the missing ones so it can tell the user (a typo in an
    optional header must never be silently ignored). Columns are matched
    exactly, or after trimming surrounding spaces. Headers are never changed.

    start_dir: folder the file picker opens in. None (the default) opens
    <base_path>/inputs, as before. If start_dir does not exist the picker
    opens in <base_path>/inputs instead.

    Returns:
        (file_path, dataframe, columns, missing_optional)
        columns maps each found name (required and optional) to the actual
        header. (None, None, None, None) if cancelled or invalid; an error has
        already been shown.
    """
    inputs_dir = os.path.join(base_path, "inputs")
    if start_dir and not os.path.isdir(start_dir):
        logger.info("Start folder %s does not exist; opening %s", start_dir, inputs_dir)
        start_dir = None
    file_path, dataframe = pick_and_load_table(parent, start_dir or inputs_dir, title)
    if dataframe is None:
        return None, None, None, None

    columns, problems = match_columns(dataframe.columns, required_columns)
    optional_found, optional_problems = match_columns(dataframe.columns, optional_columns)
    columns.update(optional_found)
    missing_optional = [name for name in optional_columns if name not in optional_found]
    ambiguous_optional = [problem for problem in optional_problems
                          if not problem.startswith("Missing: ")]
    problems += ambiguous_optional

    if problems:
        messagebox.showerror(
            "Column Problems",
            "The file's columns do not match what this tool needs:\n\n" + "\n".join(problems),
            parent=parent,
        )
        return None, None, None, None

    if dataframe.empty:
        messagebox.showerror("Empty File", "The selected file contains no rows.", parent=parent)
        return None, None, None, None

    return file_path, dataframe, columns, missing_optional


# ── Adding result columns ────────────────────────────────────────────────────

def unique_column_name(existing_columns, wanted_name):
    """
    Return wanted_name, or wanted_name_1, wanted_name_2, ... if it is taken.

    The existing column is never renamed or changed.
    """
    existing = {str(column) for column in existing_columns}
    if wanted_name not in existing:
        return wanted_name
    counter = 1
    while f"{wanted_name}_{counter}" in existing:
        counter += 1
    return f"{wanted_name}_{counter}"


def plan_result_column_names(existing_columns, wanted_names):
    """
    Work out the names new columns will be saved under, before processing.

    Use this to tell the user about renamed columns up front. It gives the
    same names add_result_columns will use for the same DataFrame.

    Returns:
        {wanted_name: actual_name}
    """
    taken = [str(column) for column in existing_columns]
    names_used = {}
    for wanted_name in wanted_names:
        actual_name = unique_column_name(taken, wanted_name)
        names_used[wanted_name] = actual_name
        taken.append(actual_name)
    return names_used


def add_result_columns(dataframe, new_columns):
    """
    Return a copy of dataframe with new columns appended. Never overwrites.

    Args:
        dataframe: original data (left untouched).
        new_columns: ordered dict of {wanted_name: list_of_values}; each list
            must have one value per row.

    Returns:
        (output_dataframe, {wanted_name: actual_name_used})
    """
    output = dataframe.copy()
    names_used = plan_result_column_names(output.columns, list(new_columns))
    for wanted_name, values in new_columns.items():
        if len(values) != len(output):
            raise ValueError(
                f"Column '{wanted_name}' has {len(values)} values for {len(output)} rows"
            )
        output[names_used[wanted_name]] = list(values)
    return output, names_used


def renamed_columns(names_used):
    """Human-readable list of result columns that had to be renamed."""
    return [f"'{wanted}' was saved as '{actual}'" for wanted, actual in names_used.items()
            if wanted != actual]


# ── Saving ───────────────────────────────────────────────────────────────────

def clean_text(value):
    """Remove control characters that Excel cannot store. Non-strings pass through."""
    return EXCEL_ILLEGAL_CHARACTERS.sub("", value) if isinstance(value, str) else value


def _cells_excel_cannot_store(dataframe, columns):
    """{column: number of cells} for text cells containing Excel-illegal characters."""
    found = {}
    for column in columns:
        count = sum(
            1 for value in dataframe[column]
            if isinstance(value, str) and EXCEL_ILLEGAL_CHARACTERS.search(value)
        )
        if count:
            found[column] = count
    return found


def _clean_columns(dataframe, columns):
    """Copy of dataframe with Excel-illegal characters removed from the given columns."""
    cleaned = dataframe.copy()
    for column in columns:
        cleaned[column] = cleaned[column].map(clean_text)
    return cleaned


def _free_path(path):
    """path, or path with _1, _2, ... before the extension if it already exists."""
    stem, extension = os.path.splitext(path)
    candidate, counter = path, 1
    while os.path.exists(candidate):
        candidate = f"{stem}_{counter}{extension}"
        counter += 1
    return candidate


def _prepare_for_excel(parent, dataframe, path, added_columns):
    """
    Decide what to write when saving to .xlsx.

    - Columns the tool added: Excel-illegal characters removed and logged.
    - The user's own columns: never changed without asking. If any contain
      such characters the user chooses:
          Yes / Cancel / close -> save as CSV instead, data kept exactly
          No                   -> save .xlsx with those characters removed

    Returns:
        (dataframe_to_write, path_to_write)
    """
    if os.path.splitext(path)[1].lower() == ".csv":
        return dataframe, path

    added = [column for column in (added_columns or []) if column in dataframe.columns]
    user_columns = [column for column in dataframe.columns if column not in added]

    tool_cells = _cells_excel_cannot_store(dataframe, added)
    if tool_cells:
        logger.warning("Removing Excel-illegal characters from added columns: %s", tool_cells)

    user_cells = _cells_excel_cannot_store(dataframe, user_columns)
    if not user_cells:
        return _clean_columns(dataframe, added), path

    listing = "\n".join(f"  - {column}: {count} cell(s)" for column, count in user_cells.items())
    keep_exact = messagebox.askyesnocancel(
        "Characters Excel Cannot Store",
        "Some cells in your own columns contain invisible control characters "
        "that Excel cannot store:\n\n"
        f"{listing}\n\n"
        "Yes = save as CSV instead, keeping your data exactly as it is (recommended)\n"
        "No = save as .xlsx with those characters removed\n\n"
        "Cancel or closing this message also saves as CSV.",
        parent=parent,
    )
    if keep_exact is False:
        logger.warning("User chose to remove Excel-illegal characters from: %s", user_cells)
        return _clean_columns(dataframe, added + list(user_cells)), path

    csv_path = _free_path(os.path.splitext(path)[0] + ".csv")
    logger.info("Saving as CSV to keep data exact: %s", csv_path)
    return dataframe, csv_path


def _write_excel_table(dataframe, path, table_name):
    """
    Write dataframe to .xlsx as a formatted Excel table called table_name.

    Headers are written as text. An empty dataframe still gets a table (one
    empty data row), because an Excel table needs at least one data row.
    """
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo

    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        dataframe.to_excel(writer, index=False, sheet_name="Sheet1")
        sheet = writer.sheets["Sheet1"]
        columns = max(len(dataframe.columns), 1)
        last_row = max(len(dataframe), 1) + 1
        table = Table(displayName=table_name,
                      ref=f"A1:{get_column_letter(columns)}{last_row}")
        table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
        sheet.add_table(table)


def _write_atomically(dataframe, path, table_name=None):
    """Write to a temporary file in the same folder, then move it into place."""
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    extension = os.path.splitext(path)[1].lower()
    temp_path = os.path.join(folder, f"~tmp_{os.getpid()}_{os.path.basename(path)}")
    try:
        if extension == ".csv":
            dataframe.to_csv(temp_path, index=False, encoding="utf-8-sig")
        elif table_name:
            _write_excel_table(dataframe, temp_path, table_name)
        else:
            dataframe.to_excel(temp_path, index=False)
        os.replace(temp_path, path)
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                logger.warning("Could not remove temporary file %s", temp_path)


def save_table(parent, dataframe, path, added_columns=None, table_name=None):
    """
    Save dataframe to path (.xlsx or .csv, chosen by extension).

    added_columns lists the columns the tool added (e.g. the values of the
    names_used dict from add_result_columns). Every other column is treated
    as the user's data. For .xlsx, characters Excel cannot store are removed
    from added columns only; if the user's columns contain any, the user is
    asked first and may get a CSV instead (see _prepare_for_excel). If
    added_columns is None, every column is treated as the user's data.

    If the file is locked the user may Retry. If they Cancel, or saving keeps
    failing, a recovery CSV is written under a different name (first next to
    the intended file, then in the user's home folder).

    table_name: for .xlsx, write the data as an Excel table with this name
    (e.g. "Table1"). Recovery copies are always plain CSV.

    Returns the path actually written, or None if nothing could be saved.
    The caller must only report success when a path is returned.
    """
    to_write, path = _prepare_for_excel(parent, dataframe, path, added_columns)
    while True:
        try:
            _write_atomically(to_write, path, table_name=table_name)
            logger.info("Saved %s", path)
            return path
        except PermissionError:
            retry = messagebox.askretrycancel(
                "Output File Locked",
                f"Could not save because the file is open or locked:\n\n{path}\n\n"
                "Close it and select Retry, or Cancel to save a recovery copy instead.",
                parent=parent,
            )
        except Exception as exc:
            logger.exception("Saving %s failed", path)
            retry = messagebox.askretrycancel(
                "Save Failed",
                f"Could not save the results:\n\n{exc}\n\n"
                "Select Retry, or Cancel to save a recovery copy instead.",
                parent=parent,
            )
        if not retry:
            break

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    recovery_name = f"{os.path.splitext(os.path.basename(path))[0]}_RECOVERY_{stamp}.csv"
    for folder in (os.path.dirname(path), os.path.expanduser("~")):
        recovery_path = os.path.join(folder, recovery_name)
        try:
            _write_atomically(dataframe, recovery_path)
            logger.warning("Saved recovery copy %s", recovery_path)
            return recovery_path
        except Exception:
            logger.exception("Recovery save failed in %s", folder)
    return None


def choose_save_path(parent, default_path, title="Save results"):
    """
    Ask where to save, starting from default_path.

    If the user cancels, default_path is used rather than discarding results.

    Returns:
        (path, used_default) - used_default is True when the dialog was cancelled.
    """
    folder = os.path.dirname(default_path)
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        logger.warning("Could not create output folder %s", folder)
    extension = os.path.splitext(default_path)[1].lower() or ".xlsx"
    file_types = (("Excel files", "*.xlsx"), ("CSV files", "*.csv"))
    if extension == ".csv":
        file_types = file_types[::-1]
    chosen = filedialog.asksaveasfilename(
        parent=parent,
        initialdir=folder if os.path.isdir(folder) else None,
        initialfile=os.path.basename(default_path),
        title=title,
        defaultextension=extension,
        filetypes=file_types,
    )
    if not chosen:
        logger.info("No save location chosen; using default %s", default_path)
        return default_path, True
    if os.path.splitext(chosen)[1].lower() not in ACCEPTED_FORMATS:
        chosen += extension
    return chosen, False


def timestamped_output_path(base_path, source_file, suffix, extension=".xlsx"):
    """<base_path>/outputs/<input name>_<suffix>_<YYYYmmdd_HHMMSS><extension>"""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    name = os.path.splitext(os.path.basename(source_file))[0]
    return os.path.join(base_path, "outputs", f"{name}_{suffix}_{stamp}{extension}")


def save_with_dialog(parent, output, input_path, base_path, *, suffix, added_columns):
    """
    Ask where to save, then write the output with save_table.

    The suggested name is <input name>_<suffix>_<timestamp> in <base>/outputs
    with the input file's extension. If the dialog is cancelled the default
    path is used. A locked file can be retried; giving up writes a recovery
    copy.

    added_columns: the columns the tool added (names_used.values() from
    add_result_columns). Only these may be cleaned for .xlsx.

    Returns:
        (saved_path, notes) - saved_path is None if nothing could be saved
        (an error has been shown). notes are lines for the completion summary.
    """
    extension = ".csv" if input_path.lower().endswith(".csv") else ".xlsx"
    default_path = timestamped_output_path(base_path, input_path, suffix, extension)
    path, used_default = choose_save_path(parent, default_path)

    saved_path = save_table(parent, output, path, added_columns=list(added_columns))
    if saved_path is None:
        messagebox.showerror(
            "Save Failed",
            "The results could not be saved anywhere. Check the log before re-running.\n\n"
            f"Path attempted:\n{path}",
            parent=parent,
        )
        return None, []

    notes = []
    if used_default:
        notes.append("No save location was chosen, so the default location was used.")
    if "_RECOVERY_" in os.path.basename(saved_path):
        notes.append("The chosen file could not be written, so a RECOVERY copy was saved instead.")
    elif os.path.splitext(saved_path)[1].lower() != os.path.splitext(path)[1].lower():
        notes.append("Saved as CSV instead of .xlsx so your data is kept exactly "
                     "(it contains characters Excel cannot store).")
    return saved_path, notes


def save_and_report(parent, output, input_path, base_path, *, suffix, added_columns,
                    title, lines=(), original_rows=None):
    """
    Save a finished output with save_with_dialog and show a completion summary.

    For tools that do not call an API (matching / building files).

    original_rows: pass the input row count for row-preserving tools; the
    summary then shows "All input rows retained: YES/NO" and warns on NO.
    Leave as None for tools that deliberately build a new, smaller file.

    Returns the saved path, or None.
    """
    saved_path, notes = save_with_dialog(
        parent, output, input_path, base_path, suffix=suffix, added_columns=added_columns)

    summary = [title, "", *lines]
    problem = not saved_path
    if original_rows is not None:
        retained = len(output) == original_rows
        problem = problem or not retained
        summary += [
            "",
            f"Original rows: {original_rows}",
            f"Output rows: {len(output)}",
            f"All input rows retained: {'YES' if retained else 'NO - CHECK OUTPUT'}",
        ]
    if notes:
        summary += ["", *notes]
    if saved_path:
        summary += ["", f"Saved to:\n{saved_path}"]
    else:
        summary += ["", "THE OUTPUT FILE COULD NOT BE SAVED. Check the log."]
    show = messagebox.showwarning if problem else messagebox.showinfo
    show("Done", "\n".join(summary), parent=parent)
    return saved_path
