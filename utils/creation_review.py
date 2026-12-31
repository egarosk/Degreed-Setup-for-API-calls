"""
End-of-run review prompts for the "add content" tools.

During the main pass the tools add everything that can be added straight away.
Anything that needs a missing section or lesson to be created is held back.
This module then asks the user about those held-back items, so the long-running
part of the job is finished before any questions are asked.
"""

from tkinter import messagebox


def review_one_by_one(parent, items, describe_item, intro_title, intro_message,
                      item_title, question):
    """
    Ask once whether to review the held-back items, then ask about each one.

    Args:
        items: list of held-back items (any structure).
        describe_item: callable(item) -> text describing that item.
        intro_title / intro_message: the first Yes/No question. No declines
            every item.
        item_title: format string with {number} and {total}, e.g.
            "Missing item {number} of {total}".
        question: the question shown under each description.

    Returns:
        (approved_items, declined_items). Pressing Cancel during the review
        declines the current item and every remaining one.
    """
    if not items:
        return [], []

    if not messagebox.askyesno(intro_title, intro_message, parent=parent):
        return [], list(items)

    approved, declined = [], []
    total = len(items)
    for number, item in enumerate(items, start=1):
        answer = messagebox.askyesnocancel(
            item_title.format(number=number, total=total),
            f"{describe_item(item)}\n\n{question}\n\n"
            "Yes = create   No = skip these rows   Cancel = skip all remaining",
            parent=parent,
        )
        if answer is None:
            declined.extend(items[number - 1:])
            break
        (approved if answer else declined).append(item)
    return approved, declined
