import tkinter as tk
from tkinter import ttk


def create_progress_window(root, title="Processing", initial_text="Preparing..."):
    """
    Create a Tk progress window with a label and determinate progress bar.

    Returns:
        (progress_window, progress_label, progress_bar)
    """
    progress_window = tk.Toplevel(root)
    progress_window.title(title)

    progress_label = tk.Label(progress_window, text=initial_text)
    progress_label.pack(pady=10, padx=20)

    progress_bar = ttk.Progressbar(
        progress_window, orient="horizontal", length=350, mode="determinate"
    )
    progress_bar.pack(pady=10, padx=20)

    progress_window.update()
    return progress_window, progress_label, progress_bar