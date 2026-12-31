import sys
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import tkinter as tk
from tkinter import messagebox
import importlib
import pkgutil
import logging

from utils.root_utils import get_root

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

SCRIPTS_PACKAGE = "Scripts"

# ── Script discovery ──────────────────────────────────────────────────────────

def discover_tools():
    """
    Scan the Scripts package and return an ordered list of
    (display_name, module_path) tuples for every module that defines
    a TOOL_NAME string at the top level.

    Any .py file in Scripts/ that does NOT define TOOL_NAME is silently
    ignored, so helper modules or __init__.py won't appear in the menu.

    Returns:
        List of (display_name: str, module_path: str) tuples,
        sorted alphabetically by display name.
    """
    tools = []

    try:
        package = importlib.import_module(SCRIPTS_PACKAGE)
    except ImportError as e:
        logger.error(f"Could not import Scripts package: {e}")
        return tools

    package_path = getattr(package, "__path__", [])

    for finder, module_name, is_pkg in pkgutil.iter_modules(package_path):
        if is_pkg:
            continue  # skip sub-packages

        full_module_path = f"{SCRIPTS_PACKAGE}.{module_name}"

        try:
            module = importlib.import_module(full_module_path)
        except Exception as e:
            logger.warning(f"Could not import {full_module_path}: {e}")
            continue

        tool_name = getattr(module, "TOOL_NAME", None)

        if not tool_name:
            continue  # module doesn't opt in — skip it

        if not hasattr(module, "main"):
            logger.warning(
                f"{full_module_path} defines TOOL_NAME but has no main() — skipped"
            )
            continue

        tools.append((tool_name, full_module_path))

    return sorted(tools, key=lambda t: t[0])


# ── Launcher window ───────────────────────────────────────────────────────────

def build_launcher(root, tools):
    """
    Build and display the tool selector window.

    The tool list is scrollable so the launcher remains a fixed size
    regardless of how many scripts are discovered.

    Args:
        root:  The Tkinter root window.
        tools: List of (display_name, module_path) from discover_tools.
    """
    root.title("Degreed Admin Toolkit")

    # Keep the launcher at a sensible fixed size.
    root.geometry("520x600")
    root.minsize(430, 300)
    root.resizable(True, True)

    # ── Header ────────────────────────────────────────────────────────────────

    tk.Label(
        root,
        text="Degreed Admin Toolkit",
        font=("Segoe UI", 13, "bold"),
        pady=12,
    ).pack(padx=30)

    if not tools:
        tk.Label(
            root,
            text=(
                "No tools found in the Scripts folder.\n\n"
                "Make sure each script defines TOOL_NAME at the top."
            ),
            font=("Segoe UI", 10),
            fg="red",
            pady=10,
        ).pack(padx=30)

    else:
        tk.Label(
            root,
            text="Select a tool to run:",
            font=("Segoe UI", 10),
            pady=2,
        ).pack()

        # ── Scrollable tool area ─────────────────────────────────────────────

        scroll_container = tk.Frame(root)
        scroll_container.pack(
            fill="both",
            expand=True,
            padx=20,
            pady=(15, 10),
        )

        canvas = tk.Canvas(
            scroll_container,
            highlightthickness=0,
        )

        scrollbar = tk.Scrollbar(
            scroll_container,
            orient="vertical",
            command=canvas.yview,
        )

        btn_frame = tk.Frame(canvas)

        # Put the button frame inside the canvas.
        canvas_window = canvas.create_window(
            (0, 0),
            window=btn_frame,
            anchor="nw",
        )

        canvas.configure(
            yscrollcommand=scrollbar.set,
        )

        canvas.pack(
            side="left",
            fill="both",
            expand=True,
        )

        scrollbar.pack(
            side="right",
            fill="y",
        )

        # Update the canvas scrollable region whenever the button
        # frame changes size.
        def update_scroll_region(event=None):
            canvas.configure(
                scrollregion=canvas.bbox("all")
            )

        btn_frame.bind(
            "<Configure>",
            update_scroll_region,
        )

        # Make the button frame automatically match the width
        # of the canvas.
        def resize_button_frame(event):
            canvas.itemconfigure(
                canvas_window,
                width=event.width,
            )

        canvas.bind(
            "<Configure>",
            resize_button_frame,
        )

        # ── Mouse wheel support ──────────────────────────────────────────────

        def on_mousewheel(event):
            canvas.yview_scroll(
                int(-1 * (event.delta / 120)),
                "units",
            )

        def bind_mousewheel(event):
            canvas.bind_all(
                "<MouseWheel>",
                on_mousewheel,
            )

        def unbind_mousewheel(event):
            canvas.unbind_all("<MouseWheel>")

        canvas.bind(
            "<Enter>",
            bind_mousewheel,
        )

        canvas.bind(
            "<Leave>",
            unbind_mousewheel,
        )

        # ── Tool buttons ─────────────────────────────────────────────────────

        for display_name, module_path in tools:
            tk.Button(
                btn_frame,
                text=display_name,
                width=32,
                pady=6,
                command=lambda mp=module_path, dn=display_name: run_tool(
                    dn,
                    mp,
                ),
            ).pack(
                fill="x",
                pady=4,
                padx=10,
            )

    # ── Fixed Exit button ────────────────────────────────────────────────────

    tk.Button(
        root,
        text="Exit",
        width=15,
        command=root.destroy,
    ).pack(
        pady=(5, 15),
    )


def run_tool(display_name, module_path):
    """
    Re-import the chosen module (picks up any changes since launch)
    and call its main() function.

    Errors during import or execution are caught and shown in a popup
    so a broken tool cannot crash the launcher.

    Args:
        display_name: Human-readable tool name (used in error messages).
        module_path:  Dotted module path string.
    """
    logger.info(f"Launching: {display_name} ({module_path})")

    try:
        module = importlib.import_module(module_path)
        # Reload so that any edits made after launch are picked up
        importlib.reload(module)
    except Exception as e:
        messagebox.showerror(
            "Import Error",
            f"Could not load '{display_name}':\n\n{e}",
        )
        logger.error(f"Import error for {module_path}: {e}")
        return

    try:
        module.main()
    except SystemExit:
        # Tools call exit() on cancel — catch it so the launcher stays open
        logger.info(f"'{display_name}' called exit() — launcher stays open")
    except Exception as e:
        messagebox.showerror(
            "Tool Error",
            f"An unexpected error occurred in '{display_name}':\n\n{e}",
        )
        logger.error(f"Exception in {module_path}.main(): {e}", exc_info=True)


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    root = get_root()
    root.deiconify()  
    tools = discover_tools()
    build_launcher(root, tools)
    # Bind the X button to the same clean exit
    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()
    # After mainloop exits (window closed or Exit clicked), force process to end
    sys.exit(0)


if __name__ == "__main__":
    main()
