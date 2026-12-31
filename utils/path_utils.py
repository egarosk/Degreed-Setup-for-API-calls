# utils/path_utils.py

import os

def get_onedrive_path():
    """
    Resolve the OneDrive folder used for generated output files.

    Returns:
        str: Absolute path to the output directory.

    Raises:
        FileNotFoundError: If the expected directory does not exist.
    """
    user = os.environ["USERNAME"]
    base_path = os.path.join(
        "C:\\Users", user,
        "Ericsson",
        "Degreed Maintenance - Operations - Operations",
        "Operations Engine (WOIP)",
        "Degreed automations",
        "Degreed Setup for API calls"
    )
    if not os.path.exists(base_path):
        raise FileNotFoundError(f"Output folder not found: {base_path}")
    return base_path

def get_shared_path():
    
    """
    Resolve the shared folder used for storing checkpoint and shared data files.

    Returns:
        str: Absolute path to the shared directory.

    Raises:
        FileNotFoundError: If the expected directory does not exist.
    """

    user = os.environ["USERNAME"]
    base_path = os.path.join(
        "C:\\Users", user,
        "Ericsson",
        "Degreed Maintenance - Operations - Operations",
        "Operations Engine (WOIP)",
        "Degreed automations",
        "Shared content"
    )
    if not os.path.exists(base_path):
        raise FileNotFoundError(f"Output folder not found: {base_path}")
    return base_path