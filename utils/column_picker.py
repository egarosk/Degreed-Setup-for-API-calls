"""
Let the user choose which of their columns holds each field a tool needs.

Every column in the loaded file is offered in each dropdown. A likely column
is pre-selected when its header matches one of the field's hints (ignoring
case, spaces, '-' and '_'), but the user always confirms the choice.

Fields can be required or optional:
    - Required fields must be mapped to a column.
    - Optional fields (field["optional"] = True) may be left as
      "(none - leave blank)". The tool then treats that value as blank for
      every row.
No column can be used for two fields.
"""

import re
import tkinter as tk
from tkinter import messagebox, ttk

PLACEHOLDER = "— choose a column —"
NONE_OPTION = "(none - leave blank)"
SAMPLE_LENGTH = 45


def _simplify(name):
    """'Pathway Id' / 'pathway_id' / 'pathway-id' -> 'pathwayid'."""
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def guess_column(columns, hints):
    """Return the first column whose simplified name matches a hint, else None."""
    simplified = {_simplify(column): column for column in reversed(list(columns))}
    for hint in hints:
        match = simplified.get(_simplify(hint))
        if match is not None:
            return match
    return None


def _sample_value(dataframe, column):
    for value in dataframe[column]:
        text = str(value).strip()
        if text:
            return text if len(text) <= SAMPLE_LENGTH else text[:SAMPLE_LENGTH] + "…"
    return "(column is empty)"


def resolve_choices(raw_choices, fields, columns):
    """
    Validate the user's dropdown selections (kept separate from the window so
    it can be tested without a display).

    Args:
        raw_choices: {field_key: selected text}
        fields: the field definitions given to choose_columns
        columns: the file's column names

    Returns:
        (choices, error_title, error_message)
        choices maps each field key to a column name, or None for an optional
        field left blank. On a problem choices is None and the error fields
        describe it.
    """
    labels = {field["key"]: field["label"] for field in fields}
    optional = {field["key"] for field in fields if field.get("optional")}

    choices = {}
    missing = []
    for key, selected in raw_choices.items():
        if selected in columns:
            choices[key] = selected
        elif key in optional and selected in (NONE_OPTION, "", None):
            choices[key] = None
        else:
            missing.append(labels[key])
    if missing:
        return None, "Column Not Chosen", (
            "Please choose a column for:\n\n" + "\n".join(f"- {name}" for name in missing)
        )

    used_by = {}
    for key, column in choices.items():
        if column is not None:
            used_by.setdefault(column, []).append(labels[key])
    clashes = {column: names for column, names in used_by.items() if len(names) > 1}
    if clashes:
        return None, "Column Used Twice", (
            "Each field needs its own column:\n\n"
            + "\n".join(f"- '{column}' chosen for {', '.join(names)}"
                        for column, names in clashes.items())
        )
    return choices, None, None


def choose_columns(parent, dataframe, fields, title="Choose Columns", intro=None):
    """
    Show one dropdown per field and return the user's choices.

    Args:
        fields: list of dicts with keys:
            key      - internal name used by the tool
            label    - text shown to the user
            hints    - list of likely header names for pre-selection
            help     - optional short explanation
            optional - optional; True lets the user leave the field blank
        intro: optional text shown above the dropdowns.

    Returns:
        {field_key: column_name} (None for an optional field left blank),
        or None if cancelled.
    """
    columns = [str(column) for column in dataframe.columns]
    result = {"value": None}

    window = tk.Toplevel(parent)
    window.title(title)
    window.transient(parent)
    window.grab_set()

    frame = ttk.Frame(window, padding=16)
    frame.grid(row=0, column=0, sticky="nsew")

    row_index = 0
    if intro:
        ttk.Label(frame, text=intro, wraplength=520, justify="left").grid(
            row=row_index, column=0, columnspan=3, sticky="w", pady=(0, 12)
        )
        row_index += 1

    variables = {}
    for field in fields:
        guessed = guess_column(columns, field.get("hints", []))
        is_optional = bool(field.get("optional"))
        default = guessed or (NONE_OPTION if is_optional else PLACEHOLDER)
        variable = tk.StringVar(value=default)
        variables[field["key"]] = variable

        label_text = field["label"] + (" (optional)" if is_optional else "")
        ttk.Label(frame, text=label_text, font=("Segoe UI", 9, "bold")).grid(
            row=row_index, column=0, sticky="w", padx=(0, 10), pady=4
        )
        values = ([NONE_OPTION] if is_optional else []) + columns
        combo = ttk.Combobox(
            frame, textvariable=variable, values=values, state="readonly", width=32
        )
        combo.grid(row=row_index, column=1, sticky="ew", pady=4)

        sample_label = ttk.Label(frame, foreground="grey")
        sample_label.grid(row=row_index, column=2, sticky="w", padx=(10, 0))

        def refresh_sample(_event=None, var=variable, label=sample_label):
            chosen = var.get()
            label.config(
                text=f"e.g. {_sample_value(dataframe, chosen)}" if chosen in columns else ""
            )

        combo.bind("<<ComboboxSelected>>", refresh_sample)
        refresh_sample()
        row_index += 1

        if field.get("help"):
            ttk.Label(frame, text=field["help"], foreground="grey", wraplength=380).grid(
                row=row_index, column=1, columnspan=2, sticky="w", pady=(0, 6)
            )
            row_index += 1

    def confirm():
        raw_choices = {key: variable.get() for key, variable in variables.items()}
        choices, error_title, error_message = resolve_choices(raw_choices, fields, columns)
        if choices is None:
            messagebox.showerror(error_title, error_message, parent=window)
            return
        result["value"] = choices
        window.destroy()

    buttons = ttk.Frame(frame)
    buttons.grid(row=row_index, column=0, columnspan=3, sticky="e", pady=(12, 0))
    ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side="right")
    ttk.Button(buttons, text="Continue", command=confirm).pack(side="right", padx=(0, 8))

    window.protocol("WM_DELETE_WINDOW", window.destroy)
    parent.wait_window(window)
    return result["value"]
