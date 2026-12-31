"""Reusable input-requirements popup for interactive toolkit scripts."""

from tkinter import messagebox


def show_input_requirements(
    parent,
    *,
    tool_name,
    accepted_formats=None,
    required_columns=None,
    optional_columns=None,
    notes=None,
    output_changes=None,
    columns_chosen_in_tool=False,
):
    """
    Show input requirements immediately before a user selects their file.

    columns_chosen_in_tool:
        False (default) - required column names must match exactly.
        True - the user picks which of their columns to use after loading the
        file, so the listed items are fields rather than exact header names.
    """
    accepted_formats = list(accepted_formats or [])
    required_columns = list(required_columns or [])
    optional_columns = list(optional_columns or [])
    notes = list(notes or [])
    output_changes = list(output_changes or [])

    sections = [
        f"{tool_name}\n\n"
        "Before selecting your input file, make sure it meets these requirements."
    ]

    if accepted_formats:
        sections.append(
            "Accepted file formats:\n"
            + "\n".join(f"  - {value}" for value in accepted_formats)
        )
    if required_columns:
        heading = (
            "Required fields (after loading the file you will choose which of\n"
            "your columns holds each one, so column names do not need to match):\n"
            if columns_chosen_in_tool
            else "Required columns (names must match exactly):\n"
        )
        sections.append(
            heading
            + "\n".join(f"  - {value}" for value in required_columns)
        )
    if optional_columns:
        sections.append(
            "Optional columns:\n"
            + "\n".join(f"  - {value}" for value in optional_columns)
        )
    if notes:
        sections.append(
            "Important:\n" + "\n".join(f"  - {value}" for value in notes)
        )
    if output_changes:
        sections.append(
            "Output:\n" + "\n".join(f"  - {value}" for value in output_changes)
        )

    sections.append("Click OK to choose your input file.")
    messagebox.showinfo(
        "Input File Requirements",
        "\n\n".join(sections),
        parent=parent,
    )
