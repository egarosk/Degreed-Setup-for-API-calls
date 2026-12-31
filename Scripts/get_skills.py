import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging

from utils.export_all import run_export

"""
Interactive utility for fetching all Degreed Organisation Skills and saving
them to a CSV.

Calls GET /organization-skills. The shared workflow is in
utils/export_all.py.
"""

logging.basicConfig(level=logging.INFO)

TOOL_NAME = "Get All Skills"


def main():
    run_export(
        endpoint="organization-skills",
        label="Skills",
        default_filename="skills_export.csv",
    )


if __name__ == "__main__":
    main()
