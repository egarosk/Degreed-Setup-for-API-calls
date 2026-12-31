import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging

from utils.export_all import run_export

"""
Interactive utility for fetching all Degreed Skill Plans and saving them
to a CSV.

Calls GET /skill-plans. The id column is exported as 'Skill Plan Id'.
The shared workflow is in utils/export_all.py.
"""

logging.basicConfig(level=logging.INFO)

TOOL_NAME = "Get All Skill Plans"


def main():
    run_export(
        endpoint="skill-plans",
        label="Skill Plans",
        default_filename="skill_plans_export.csv",
        id_column="Skill Plan Id",
    )


if __name__ == "__main__":
    main()
