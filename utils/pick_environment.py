import tkinter as tk
from tkinter import messagebox
from utils.root_utils import get_root

def pick_environment(parent=None):
    """
    Show a small modal dialog for the user to choose between
    'betatest' and 'prod' environments.

    Returns:
        str: 'betatest' or 'prod', or None if the user cancelled.
    """
    if parent is None:
        parent = get_root()

    env_window = tk.Toplevel(parent)
    env_window.title("Select Environment")
    env_window.resizable(False, False)
    # env_window.transient(parent)
    env_window.grab_set()

    selected_env = tk.StringVar(value="betatest")
    confirmed = {"value": False}

    tk.Label(
        env_window,
        text="Select the target environment:",
        font=("Segoe UI", 10, "bold"),
        pady=10,
    ).pack(padx=20)

    tk.Radiobutton(
        env_window,
        text="Betatest  (safe — use for testing)",
        variable=selected_env,
        value="betatest",
        anchor="w",
    ).pack(padx=30, fill="x")

    tk.Radiobutton(
        env_window,
        text="Production  !!  (live data)",
        variable=selected_env,
        value="prod",
        anchor="w",
    ).pack(padx=30, fill="x")

    def on_confirm():
        if selected_env.get() == "prod":
            if not messagebox.askyesno(
                "Confirm Production",
                "You have selected the PRODUCTION environment.\n\n"
                "Anything this tool reads or changes will be live Degreed data.\n\n"
                "Are you sure you want to continue?",
                parent=env_window,
            ):
                return
        confirmed["value"] = True
        env_window.destroy()

    def on_cancel():
        env_window.destroy()

    btn_frame = tk.Frame(env_window)
    btn_frame.pack(pady=15, padx=20)

    tk.Button(btn_frame, text="Confirm", width=12, command=on_confirm).pack(
        side="left", padx=5
    )
    tk.Button(btn_frame, text="Cancel", width=12, command=on_cancel).pack(
        side="left", padx=5
    )

    env_window.lift()
    env_window.focus_force()
    env_window.wait_window()

    return selected_env.get() if confirmed["value"] else None
