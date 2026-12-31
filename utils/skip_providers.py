"""
Providers whose content is NOT URL-checked by Content Clean Up.

Add one provider name per line, exactly as Degreed shows it in the content's
"provider" attribute. Matching ignores upper/lower case and spaces at either
end, but is otherwise exact ("Coursera" does not match "Coursera Plus").

Skipped content is still listed in the full results file, marked
"Skipped - provider", and is never put in the emailing files.
"""

SKIP_PROVIDERS = [
    "GoogleBooks",
    "YouTube",
    "Skillsoft",
    "percipio",
    "Coursera",
    "DegreedatEricsson",
    "Pluralsight",
    "SuccessFactors",
    "EricssonPlay",
    "KenBlanchardCompanies",
    "TheLinuxFoundation",
    "Mursion",
    "ComponentSoft",
    "MicrosoftLearn",
    "AWS",
    "DegreedMeta",
    "Duarte",
    "QuickHelp",
    "VirtualCampus",
    "S4K",
    "Learnlight"
]


def normalise_provider(name):
    """Comparison key: trimmed and case-insensitive."""
    return str(name or "").strip().casefold()


def is_skipped_provider(provider, skip_list=None):
    """True if provider is on the skip list (blank providers are never skipped)."""
    key = normalise_provider(provider)
    if not key:
        return False
    names = SKIP_PROVIDERS if skip_list is None else skip_list
    return key in {normalise_provider(name) for name in names}
