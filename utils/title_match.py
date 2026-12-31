"""Title matching shared by the add-content tools."""


def normalise_title(title):
    """
    Collapse repeated whitespace and ignore case, so that
    'Getting  Started ' and 'getting started' compare as equal.
    """
    return " ".join(str(title).split()).casefold()
