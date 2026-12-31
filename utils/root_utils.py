# utils/root_utils.py
import tkinter as tk

def get_root():
    root = tk._default_root #type:ignore

    if root is None:
        root = tk.Tk()
        root.withdraw()
    return root
