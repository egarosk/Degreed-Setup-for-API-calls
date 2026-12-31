"""
Content URL safety check shared by the Pathway and Skill Plan content-removal
tools.

Before removing a content item, the tools compare the URL in the input file
with the URL Degreed holds for /content/{id}. Rows that do not match are held
back during the main pass and reviewed together at the end.
"""

from tkinter import messagebox

from utils.api_request import api_request


def get_content_url(content_id, token_manager, base_url):
    """
    Return the content's URL ('' if it has none), or None if the fetch failed.

    Parsing preserved from the original scripts: data -> attributes -> url.
    """
    response = api_request(
        url=f"{base_url}/content/{content_id}",
        token_manager=token_manager,
        method="GET",
    )
    if response.get("Status") != 200:
        return None
    data = response.get("Data") or {}
    return data.get("data", {}).get("attributes", {}).get("url", "") or ""


def review_url_mismatches(parent, mismatches, describe_item):
    """
    Ask once whether to review URL mismatches, then ask about each one.

    Args:
        mismatches: list of pending items (any structure).
        describe_item: callable(item) -> text shown for that item.

    Returns:
        (approved_items, declined_items). If the user chooses not to review,
        or presses Cancel during review, the remaining items are declined.
    """
    if not mismatches:
        return [], []

    count = len(mismatches)
    review = messagebox.askyesno(
        "URL Mismatches",
        f"{count} row(s) were skipped because the URL in your file did not match "
        "the URL Degreed holds for that content.\n\n"
        "Do you want to review them one by one and choose which to remove anyway?\n\n"
        "No = leave them all skipped.",
        parent=parent,
    )
    if not review:
        return [], list(mismatches)

    approved, declined = [], []
    for position, item in enumerate(mismatches, start=1):
        answer = messagebox.askyesnocancel(
            f"URL Mismatch {position} of {count}",
            f"{describe_item(item)}\n\n"
            "Remove this content anyway?\n\n"
            "Yes = remove   No = skip this row   Cancel = skip all remaining",
            parent=parent,
        )
        if answer is None:
            declined.extend(mismatches[position - 1:])
            break
        (approved if answer else declined).append(item)
    return approved, declined
