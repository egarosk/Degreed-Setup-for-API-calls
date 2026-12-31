import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging

from utils.export_all import run_export

"""
Interactive utility for fetching the global Degreed content catalogue and
saving it to a CSV.

Calls GET /content with filter[internal_only]=false and
filter[include_restricted]=true. The shared workflow is in
utils/export_all.py.
"""

logging.basicConfig(level=logging.INFO)

TOOL_NAME = "Get All Content"


def main():
    run_export(
        endpoint="content",
        label="Content",
        default_filename="content_export.csv",
        query_params={
            "filter[internal_only]": "false",
            "filter[include_restricted]": "true",
        },
    )


if __name__ == "__main__":
    main()
