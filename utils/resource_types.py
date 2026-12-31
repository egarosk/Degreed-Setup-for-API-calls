import logging

logger = logging.getLogger(__name__)

VALID_RESOURCE_TYPES = {
    "articles", "assessments", "books", "courses", "events",
    "podcasts", "videos",
}

RESOURCE_TYPE_ALIASES = {
    "article": "articles",
    "assessment": "assessments",
    "book": "books",
    "course": "courses",
    "event": "events",
    "podcast": "episodes",
    "video": "videos",
}

VALID_VISIBILITIES = {"public", "author", "group", "profilevisible", "unknown"}


def normalise_resource_type(raw_type):
    """Normalise a resource type string to the expected API value."""
    normalised = raw_type.lower().strip()
    if normalised in VALID_RESOURCE_TYPES:
        return normalised
    if normalised in RESOURCE_TYPE_ALIASES:
        corrected = RESOURCE_TYPE_ALIASES[normalised]
        logger.info(f"    resource_type '{raw_type}' normalised to '{corrected}'")
        return corrected
    logger.warning(f"    ✗ Unrecognised resource_type '{raw_type}' — passing through as-is")
    return normalised

# ── Endpoint-specific mappings ───────────────────────────────────────────────
# Pathways and Skill Plans name podcasts differently, so each has its own
# explicit mapping. normalise_resource_type() above is unchanged for any
# existing callers.

# Pathways: podcasts are sent as 'episodes' (matches add_content_pathways).
PATHWAY_RESOURCE_TYPES = {
    "articles", "assessments", "books", "courses", "events", "episodes", "videos",
}
PATHWAY_RESOURCE_ALIASES = {
    "article": "articles",
    "assessment": "assessments",
    "book": "books",
    "course": "courses",
    "event": "events",
    "episode": "episodes",
    "podcast": "episodes",
    "podcasts": "episodes",
    "video": "videos",
}

# Skill Plans: podcasts are sent as 'podcasts' (as create_plans always did).
SKILL_PLAN_RESOURCE_TYPES = {
    "articles", "assessments", "books", "courses", "events",
    "podcasts", "videos", "groups", "opportunities", "pathways",
    "users", "skill-plans", "providers", "skills",
}
SKILL_PLAN_RESOURCE_ALIASES = {
    "article": "articles",
    "assessment": "assessments",
    "book": "books",
    "course": "courses",
    "event": "events",
    "podcast": "podcasts",
    "video": "videos",
    "group": "groups",
    "opportunity": "opportunities",
    "pathway": "pathways",
    "user": "users",
    "skill-plan": "skill-plans",
    "provider": "providers",
    "skill": "skills",
}


def _normalise_with(raw_type, valid_types, aliases):
    """(api_value, recognised). Unrecognised values pass through lowercased."""
    value = raw_type.lower().strip()
    if value in valid_types:
        return value, True
    if value in aliases:
        return aliases[value], True
    return value, False


def normalise_pathway_resource_type(raw_type):
    """Pathway resource type -> (api_value, recognised)."""
    return _normalise_with(raw_type, PATHWAY_RESOURCE_TYPES, PATHWAY_RESOURCE_ALIASES)


def normalise_skill_plan_resource_type(raw_type):
    """Skill Plan resource type -> (api_value, recognised)."""
    return _normalise_with(raw_type, SKILL_PLAN_RESOURCE_TYPES, SKILL_PLAN_RESOURCE_ALIASES)
