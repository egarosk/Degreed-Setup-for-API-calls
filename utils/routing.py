# routing.py
"""Route each URL to its checking engine + site profile."""
from urllib.parse import urlparse

DOMAIN_CONCURRENCY = {
    "percipio":            4,
    "coursera":            5,
    "play.ericsson":       4,
    "sharepoint":          5,
    "performancemanager":  3,
    "youtube":             1,
    "youtu.be":            1,
    "quickhelp":           3,
    "blanchard":           2,
    "_default_chromium":   3,
    "_default_browser":    4,
    "_default_httpx":      8,
}

DOMAIN_DELAY = {
    "percipio":            0.8,
    "coursera":            1.0,
    "play.ericsson":       1.5,
    "youtube":             2.0,
    "youtu.be":            2.0,
    "_default_chromium":   1.2,
    "_default_browser":    1.5,
    "_default_httpx":      1.5,
}

HTTPX_HOST_FRAGMENTS = [
    "app.pluralsight", "degreedmeta", "duarte", "googlebooks",
    "google.com/books", "s4k", "vimeo.com",
    "whil", "ariscloud",
]

CHROMIUM_HOST_FRAGMENTS = [
    "coursera.org",
    "kaltura", "vonage-apps",
    "confluence.vonage.com", "mursion", "socialtalent", "successfactors",
    "quickhelp", "componentsoft", "blanchard", "learnlight",
    "opensesame", "virtualcampus",
    "youtube.com", "youtu.be",
]

# Maps a URL fragment -> the SITE_PROFILES key it should use.
# Order matters: first match wins.
PROFILE_FRAGMENTS = [
    ("percipio.com",             "percipio"),
    ("coursera",                 "coursera"),
    ("play.ericsson",            "play.ericsson"),
    ("performancemanager",       "performancemanager"),
    ("quickhelp",                "quickhelp"),
    ("blanchard",                "blanchard"),
    ("kaltura",                  "kaltura"),
    ("mursion",                  "mursion"),
    ("socialtalent",             "socialtalent"),
    ("successfactors",           "successfactors"),
    ("plateau.com",              "plateau"),
    ("degreed.com",              "degreed"),
    ("lmera.ericsson",           "lmera"),
    ("erilink.ericsson",         "erilink"),
    ("componentsoft",            "componentsoft"),
    ("learnlight",               "learnlight"),
    ("opensesame",               "opensesame"),
    ("virtualcampus",            "virtualcampus"),
    ("confluence.vonage.com",    "confluence.vonage.com"),
    ("vonage-apps",              "vonage-apps"),
    ("fss.ericsson",             "fss.ericsson"),
    ("calstore",                 "calstore"),
    ("sharepoint",               "sharepoint"),
    ("internal.ericsson.com",    "internal.ericsson.com"),
    ("apps.powerapps.com",       "apps.powerapps.com"),
    ("pluralsight",              "pluralsight"),
    ("forms.office",             "forms.office"),
    ("youtube.com",              "youtube"),
    ("youtu.be",                 "youtube"),
]


# URLs with no route above AND no site profile go to httpx first. Anything
# inconclusive (CHECK_MANUAL / AUTH_WALL / NO_ACCESS / ERROR) is re-checked in
# real Chrome by check_urls' end-of-run retry pass. URLs that do have a site
# profile (e.g. degreed, forms.office) still default to real Chrome, because
# httpx only recognises Microsoft login redirects and could report a
# non-Microsoft login page as OK.
UNKNOWN_DOMAIN_ENGINE = "httpx"


def classify(url):
    """Return the engine ('httpx' | 'chromium' | 'browser') for a URL."""
    engine = _known_engine(url)
    if engine:
        return engine
    if profile_key(url) != "_default":
        return "browser"
    return UNKNOWN_DOMAIN_ENGINE


def is_unknown_domain(url):
    """True when a URL matches no route and no site profile."""
    return _known_engine(url) is None and profile_key(url) == "_default"


def _known_engine(url):
    """Engine for URLs matched by an explicit rule, else None."""
    url_l = (url or "").lower()
    host = (urlparse(url_l).netloc or "").lower()

    if "sharepoint" in host or "sharepoint" in url_l:
        return "browser"
    if "internal.ericsson.com" in host:
        return "browser"
    if "apps.powerapps.com" in host:
        return "browser"
    if "play.ericsson.net" in host:
            return "browser"
    if "erilink.ericsson" in host:
            return "browser"
    if "ericsson" in host:
            return "browser"
    if "performancemanager" in host:
                return "browser"
    if "percipio" in host:
                return "browser" 

    if host.startswith("app.pluralsight"):
        return "httpx"
    if "pluralsight" in host:
        return "browser"

    for frag in HTTPX_HOST_FRAGMENTS:
        if frag in url_l:
            return "httpx"

    for frag in CHROMIUM_HOST_FRAGMENTS:
        if frag in url_l:
            return "chromium"

    return None


def profile_key(url):
    """Return the SITE_PROFILES key for a URL (falls back to '_default')."""
    url_l = (url or "").lower()
    for frag, key in PROFILE_FRAGMENTS:
        if frag in url_l:
            return key
    return "_default"


def domain_key(url):
    """Stable lane key for per-domain concurrency."""
    url_l = (url or "").lower()
    host = (urlparse(url_l).netloc or "").lower()
    known = [
        "percipio", "coursera", "play.ericsson", "performancemanager",
        "quickhelp", "blanchard", "sharepoint", "internal.ericsson.com",
        "apps.powerapps.com", "pluralsight", "plateau", "degreed",
        "kaltura", "lmera", "erilink", "successfactors", "vimeo",
        "youtube", "youtu.be",
    ]
    for frag in known:
        if frag in host or frag in url_l:
            return frag
    return host or "unknown"


def concurrency_for(dkey, engine):
    if dkey in DOMAIN_CONCURRENCY:
        return DOMAIN_CONCURRENCY[dkey]
    return DOMAIN_CONCURRENCY.get(f"_default_{engine}", 3)


def delay_for(dkey, engine):
    if dkey in DOMAIN_DELAY:
        return DOMAIN_DELAY[dkey]
    return DOMAIN_DELAY.get(f"_default_{engine}", 2.0)