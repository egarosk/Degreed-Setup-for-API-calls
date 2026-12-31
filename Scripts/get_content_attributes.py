import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
import tkinter as tk
from tkinter import messagebox, ttk

from utils.api_request import api_request
from utils.bulk_get import (
    load_input,
    unique_ids,
    count_blank_ids,
    run_lookups,
    results_to_columns,
    save_output,
    show_completion_summary,
)
from utils.path_utils import get_onedrive_path
from utils.requirements_popup import show_input_requirements
from utils.table_io import add_result_columns, plan_result_column_names
from utils.tool_setup import init_tool, start_token_manager, stop_scheduler

"""
Read-only utility for Pathways and Skill Plans.

For each unique content ID in the selected input file, this tool calls:
    GET /pathways/{id}
        or
    GET /skill-plans/{id}

The user chooses which top-level `data.attributes` fields to retrieve. All chosen
fields are taken from the same API response, so selecting several fields does
not create extra API calls.

Required input column:
    Pathways:    Pathway Id
    Skill Plans: Skill Plan Id

All input rows and columns are kept. The selected fields are added as columns.
"""

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOOL_NAME = "Get Content Attributes"
MAX_WORKERS = 5  # Keep conservative unless the API's rate limits allow more.
DEFAULT_FIELD = "degreed-url"
FETCH_FAILED_VALUE = "FETCH_FAILED"

CONTENT_TYPES = {
    "pathways": {
        "display_name": "Pathways",
        "singular_name": "pathway",
        "id_column": "Pathway Id",
        "endpoint": "pathways",
        "fields": [
            "title",
            "summary",
            "visibility",
            "degreed-url",
            "created-at",
            "modified-at",
            "is-endorsed",
            "share-author-permission",
            "header-image-disabled",
            "duration-display-disabled",
            "image-url",
            "primary-contact-resource-id",
            "primary-contact-resource-type",
            "primary-contact-name",
        ],
    },
    "skill-plans": {
        "display_name": "Skill Plans",
        "singular_name": "skill plan",
        "id_column": "Skill Plan Id",
        "endpoint": "skill-plans",
        "fields": [
            "name",
            "description",
            "visibility",
            "degreed-url",
            "created-at",
            "modified-at",
            "plan-type",
            "is-endorsed",
            "can-collaborate",
            "external-id",
            "subtitle",
            "can-follow",
            "has-image",
            "image-url",
        ],
    },
}


def choose_content_type(parent):
    """Choose Pathways or Skill Plans."""
    choice = messagebox.askyesnocancel(
        "Choose Content Type",
        "What type of content do you want to process?\n\n"
        "Yes = Pathways\n"
        "No = Skill Plans\n"
        "Cancel = Exit",
        parent=parent,
    )

    if choice is None:
        return None, None

    content_type = "pathways" if choice else "skill-plans"
    return content_type, CONTENT_TYPES[content_type]


def choose_fields(parent, display_name, available_fields):
    """Show a checkbox window and return the selected attribute names."""
    dialog = tk.Toplevel(parent)
    dialog.title(f"Choose {display_name} Fields")
    dialog.transient(parent)
    dialog.grab_set()
    dialog.resizable(False, False)

    selected_fields = {"value": None}
    variables = {}

    outer = ttk.Frame(dialog, padding=14)
    outer.grid(row=0, column=0, sticky="nsew")

    ttk.Label(
        outer,
        text=f"Choose which {display_name.lower()} attributes to add:",
        font=("TkDefaultFont", 10, "bold"),
    ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))

    ttk.Label(
        outer,
        text=(
            "All selected fields are retrieved from the same API response.\n"
            "Selecting more fields does not create more requests."
        ),
    ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 10))

    fields_frame = ttk.LabelFrame(outer, text="Available fields", padding=10)
    fields_frame.grid(row=2, column=0, columnspan=2, sticky="nsew")

    split_at = (len(available_fields) + 1) // 2

    for index, field in enumerate(available_fields):
        variable = tk.BooleanVar(value=(field == DEFAULT_FIELD))
        variables[field] = variable

        column = 0 if index < split_at else 1
        row = index if index < split_at else index - split_at

        ttk.Checkbutton(
            fields_frame,
            text=field,
            variable=variable,
        ).grid(row=row, column=column, sticky="w", padx=(0, 24), pady=2)

    def select_all():
        for variable in variables.values():
            variable.set(True)

    def clear_all():
        for variable in variables.values():
            variable.set(False)

    def submit():
        chosen = [
            field for field in available_fields
            if variables[field].get()
        ]

        if not chosen:
            messagebox.showerror(
                "No Fields Selected",
                "Select at least one field to retrieve.",
                parent=dialog,
            )
            return

        selected_fields["value"] = chosen
        dialog.destroy()

    def cancel():
        selected_fields["value"] = None
        dialog.destroy()

    controls = ttk.Frame(outer)
    controls.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(12, 0))

    ttk.Button(controls, text="Select All", command=select_all).pack(
        side="left"
    )
    ttk.Button(controls, text="Clear All", command=clear_all).pack(
        side="left", padx=(8, 0)
    )
    ttk.Button(controls, text="Cancel", command=cancel).pack(
        side="right"
    )
    ttk.Button(controls, text="Continue", command=submit).pack(
        side="right", padx=(0, 8)
    )

    dialog.protocol("WM_DELETE_WINDOW", cancel)
    dialog.update_idletasks()

    x = parent.winfo_rootx() + max(
        0, (parent.winfo_width() - dialog.winfo_width()) // 2
    )
    y = parent.winfo_rooty() + max(
        0, (parent.winfo_height() - dialog.winfo_height()) // 2
    )
    dialog.geometry(f"+{x}+{y}")

    parent.wait_window(dialog)
    return selected_fields["value"]


def normalise_output_value(value):
    """Convert API values into safe scalar values for CSV/Excel output."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return value
    if isinstance(value, (str, int, float)):
        return value
    return str(value)


def main():
    root, environment, api_base = init_tool()
    if not environment:
        return

    content_type, content_config = choose_content_type(root)
    if content_type is None or content_config is None:
        return

    display_name = content_config["display_name"]
    singular_name = content_config["singular_name"]
    id_column = content_config["id_column"]
    endpoint = content_config["endpoint"]

    selected_fields = choose_fields(
        parent=root,
        display_name=display_name,
        available_fields=content_config["fields"],
    )
    if not selected_fields:
        return

    items_url = f"{api_base}/{endpoint}"
    logger.info("Content type: %s | ID column: %s | Fields: %s",
                display_name, id_column, ", ".join(selected_fields))

    show_input_requirements(
        root,
        tool_name=TOOL_NAME,
        accepted_formats=(".xlsx", ".csv"),
        required_columns=(id_column,),
        notes=(
            "Other columns are allowed and will be preserved.",
            f"Duplicate {singular_name} IDs are allowed and their rows are preserved.",
            f"Rows with a blank {id_column} are preserved but not sent to the API.",
            f"The selected environment must have API access to /{endpoint}/{{id}}.",
            "If the file already has a column with the same name as a selected "
            'attribute, it is left untouched and the API value goes in "<name> (API)".',
        ),
        output_changes=(
            "Each selected attribute is added as a new column.",
            f'Failed API requests are marked "{FETCH_FAILED_VALUE}" in the attribute columns.',
        ),
    )

    base_path = get_onedrive_path()
    file_path, df, columns = load_input(root, base_path, (id_column,),
                                        title=f"Select {display_name} input file")
    if df is None:
        return
    id_header = columns[id_column]

    ids = unique_ids(df[id_header])
    if not ids:
        messagebox.showerror(
            "Nothing to Do",
            f"No valid IDs were found in '{id_header}'.\n\nNo rows have been changed.",
            parent=root,
        )
        return

    # Never overwrite an existing input column. If a selected attribute name
    # is already a column, the API value goes into "<name> (API)" instead.
    # If that is also taken, table_io adds _1, _2, ... on top.
    api_names = {
        field: f"{field} (API)" if field in df.columns else field
        for field in selected_fields
    }
    wanted_columns = [api_names[field] for field in selected_fields]
    final_names = plan_result_column_names(df.columns, wanted_columns)
    output_columns = [final_names[name] for name in wanted_columns]
    renamed = [f"{field} -> {final_names[api_names[field]]}" for field in selected_fields
               if final_names[api_names[field]] != field]
    rename_note = (
        "\nThese names already exist in your file, so the existing columns are "
        "kept and the API values go into new columns:\n"
        + "\n".join(f"- {item}" for item in renamed) + "\n"
        if renamed else ""
    )
    fields_text = "\n".join(f"- {name}" for name in output_columns)

    if not messagebox.askyesno(
        "Confirm",
        f"Content type: {display_name}\n"
        f"Input rows: {len(df)}\n"
        f"Unique {singular_name} IDs to fetch: {len(ids)}\n"
        f"Rows with blank IDs (kept): {count_blank_ids(df[id_header])}\n\n"
        f"Fields to add:\n{fields_text}\n"
        f"{rename_note}\n"
        "Every original row and column will be kept. Continue?",
        parent=root,
    ):
        return

    scheduler, token_manager = start_token_manager(root, environment)
    if token_manager is None:
        return

    failure_result = {name: FETCH_FAILED_VALUE for name in wanted_columns}

    def fetch_one(item_id):
        response = api_request(url=f"{items_url}/{item_id}", token_manager=token_manager, method="GET")
        status = response.get("Status")
        payload = response.get("Data")
        if status not in (200, 201) or not isinstance(payload, dict):
            logger.warning("Could not fetch %s %s (HTTP %s)", singular_name, item_id, status)
            return dict(failure_result)

        attributes = (payload.get("data") or {}).get("attributes") or {}
        return {
            api_names[field]: normalise_output_value(attributes.get(field))
            for field in selected_fields
        }

    try:
        results, failed_ids = run_lookups(
            root, ids, fetch_one,
            title=f"Get {display_name} Attributes",
            failure_result=failure_result,
            max_workers=MAX_WORKERS,
        )
    finally:
        stop_scheduler(scheduler)
    if results is None:
        return

    output, added = add_result_columns(df, results_to_columns(df[id_header], results, wanted_columns))
    suffix = f"{content_type.replace('-', '_')}_with_attributes"
    save_path, notes = save_output(root, output, file_path, base_path, suffix=suffix,
                                   added_columns=added.values())
    if save_path:
        show_completion_summary(
            root,
            original_rows=len(df),
            output_rows=len(output),
            unique_total=len(ids),
            failed_total=len(failed_ids),
            save_path=save_path,
            extra_lines=("", "Columns added:", *(f"- {name}" for name in output_columns)),
            notes=notes,
        )


if __name__ == "__main__":
    main()
