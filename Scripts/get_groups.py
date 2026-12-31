import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging

from utils.export_all import run_export

"""
Interactive utility for fetching all Degreed Groups and saving them to a CSV.

Calls GET /groups. The shared workflow is in utils/export_all.py.
"""

logging.basicConfig(level=logging.INFO)

TOOL_NAME = "Get All Groups"


def main():
    run_export(
        endpoint="groups",
        label="Groups",
        default_filename="groups_export.csv",
    )


if __name__ == "__main__":
    main()
