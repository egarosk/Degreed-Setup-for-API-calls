import math
import tkinter as tk


def is_blank(value):
    """Return True if value is None, NaN, or an empty/whitespace string."""
    return (
        value is None
        or (isinstance(value, float) and math.isnan(value))
        or str(value).strip() == ""
    )


def safe_str(value):
    """Return a stripped string, or empty string if value is blank."""
    if is_blank(value):
        return ""
    return str(value).strip()


def optional_field(value):
    """Return stripped string if value has content, else None."""
    if is_blank(value):
        return None
    return str(value).strip()


def safe_update(window, label=None, text=None):
    """
    Update a progress window and optionally set label text.

    Silently ignores TclError so closing the window mid-run
    doesn't crash the script.
    """
    try:
        if label and text is not None:
            label.config(text=text)
        window.update()
    except tk.TclError:
        pass