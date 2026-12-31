import re
# site_profiles.py
"""
Single source of truth for per-site page-state detection.

Each profile describes how to decide a URL's terminal state for that site:
  - unavailable_phrases:      body-text phrases meaning "gone / no licence"
  - unavailable_class_prefix: a class-name prefix whose presence == unavailable
  - loader_prefix:            a class-name prefix meaning "still loading"
  - content_selectors:        selectors that indicate REAL content rendered
  - auth_wall_fragments:      URL fragments meaning "bounced to login"
  - nav_timeout / render_timeout (ms)

Percipio is fully defined. Every other provider has a STUB you can fill in
later; until then it inherits from _default via `get_profile`.
"""

# ── Shared building blocks ──────────────────────────────────────────────────

# Viewer/embed shells. If one of these is present, the host viewer
# successfully instantiated => the underlying file loaded (treat as OK).
# Site-agnostic: Office Online/WOPI, Chromium's PDF plugin, Kaltura/Stream.
VIEWER_SHELL_MARKERS = [
    'type="application/x-google-chrome-pdf"',   # Chromium PDF viewer <embed>
    'id="WopiDocWACContainer"',                 # Office Online / WOPI
    'id="owl-container"',                        # Office web viewer
    'wacframe',                                  # WOPI iframe id prefix (lowercased)
    'class="oneplayer-root"',                    # SharePoint/Stream player
]

AUTH_WALL_FRAGMENTS = [
    "login.microsoftonline.com",
    "login.live.com",
    "login.windows.net",
    "/adfs/",
    "/oauth2/authorize",
    "/saml",
]

# Generic "real content" selectors for sites without bespoke logic.
GENERIC_CONTENT_SELECTORS = ["h1", "[class*='title']", "[class*='asset']", "main"]

# Generic removal / access phrases (fallback text detection for _default and
# for the httpx classifier, which has no live DOM to poll).
GENERIC_UNAVAILABLE_PHRASES = [
    "the item might have been deleted",
    "this item might not exist",
    "the file you are looking for might have been removed",
    "the requested item could not be found",
    "no longer available",
    "page not found",
    "the resource cannot be found",
    "server error in '/' application",
    "404 not found",
    "404 file not found"
]

GENERIC_NO_ACCESS_PHRASES = [
    "access denied",
    "you need permission to access",
    "request access",
    "you don't have access",
    "sorry, you don't have access",
    "current permissions",
    "You are not authorized to view this media",
    "Library is not available",
    "You do not have access to the library for this product"
]

GENERIC_WEAK_REMOVED_PHRASES = [
    "does not exist",
    "has been removed",
]

GENERIC_AMBIGUOUS_PHRASES = [
    "sorry, something went wrong",
    "hmmm",
    "can't reach this page",
    "an unexpected error has occurred",
]

GENERIC_BROKEN_DUMP_PHRASES = [
    "http/1.1 200 ok",
    "http/1.0 200 ok",
    "server: microsoft-iis",
]


HTTP_DUMP_RE = re.compile(r"^\s*HTTP/\d\.\d\s+\d{3}\b", re.IGNORECASE)


def is_http_status_dump(body_text):
    """True if the page is just a raw HTTP status dump (dead 200)."""
    text = (body_text or "").strip()
    if not text:
        return False
    if not HTTP_DUMP_RE.match(text):   # must start with the status line
        return False
    if len(text) > 600:                # real pages have far more content
        return False
    return True

# ── Default profile (used for any site not explicitly filled in) ────────────

_DEFAULT_PROFILE = {
    "name": "_default",
    "content_selectors": GENERIC_CONTENT_SELECTORS,
    "unavailable_phrases": GENERIC_UNAVAILABLE_PHRASES,
    "no_access_phrases": GENERIC_NO_ACCESS_PHRASES,
    "weak_removed_phrases": GENERIC_WEAK_REMOVED_PHRASES,
    "ambiguous_phrases": GENERIC_AMBIGUOUS_PHRASES,
    "broken_dump_phrases": GENERIC_BROKEN_DUMP_PHRASES,
    "unavailable_class_prefix": None,
    "loader_prefix": None,
    "auth_wall_fragments": AUTH_WALL_FRAGMENTS,
    "viewer_shell_markers": VIEWER_SHELL_MARKERS,   # <-- new
    "nav_timeout": 25000,
    "render_timeout": 25000,
}


def _stub(name):
    """Return a copy of the default profile tagged with a provider name.

    Fill in the real selectors/phrases/prefixes for a provider by editing its
    entry in SITE_PROFILES below. Until then it behaves like _default.
    """
    p = dict(_DEFAULT_PROFILE)
    p["name"] = name
    return p


# ── Per-provider profiles ───────────────────────────────────────────────────
# Keys MUST match what routing.profile_key(url) returns.

SITE_PROFILES = {
    # ---- Fully defined ----
    "percipio": {
        "name": "percipio",
        "content_selectors": ["h1", "[class*='title']", "[class*='asset']", "main"],
        "unavailable_phrases": [
            "this content is not available",
            "you don't have access to this content in your library",
            "you may need a license for it",
            "contact your training administrator",
        ],
        "no_access_phrases": GENERIC_NO_ACCESS_PHRASES,
        "weak_removed_phrases": GENERIC_WEAK_REMOVED_PHRASES,
        "ambiguous_phrases": GENERIC_AMBIGUOUS_PHRASES,
        "unavailable_class_prefix": "LicensedContent---root---",
        "loader_prefix": "PageLoader---loader---",
        "auth_wall_fragments": AUTH_WALL_FRAGMENTS,
        "viewer_shell_markers": VIEWER_SHELL_MARKERS,   # <-- new
        "nav_timeout": 25000,
        "render_timeout": 45000,
    },
    "sharepoint": {
        "name": "sharepoint",

        "content_selectors": [
            "[data-automationid='list-content']",
            "[data-automationid='spgrid']",
            "[data-automationid='breadcrumb-container']",
            ".oneplayer-root",
            "#appRoot .sp-Stream-root",
            "video[name='media'] > source",
            "video",
            "audio",
            "iframe[src]",
            "embed[src]",
            "object[data]",
            "main",
        ],

        "no_access_phrases": [
            "you need access",
            "you need permission to access",
            "don't have access to this item",
            "you don't have access",
            "sorry, you don't have access",
            "access denied",
            "request access",
            "sign in with a different account",
            "current permissions",
            "sorry, something went wrong"
        ],

        "no_access_selectors": [
            "[class*='ModernAccessDeniedRoot']",
            "[data-automationid='accessDeniedPage']",
        ],

        "unavailable_phrases": GENERIC_UNAVAILABLE_PHRASES,
        "weak_removed_phrases": GENERIC_WEAK_REMOVED_PHRASES,
        "ambiguous_phrases": GENERIC_AMBIGUOUS_PHRASES,
        "broken_dump_phrases": GENERIC_BROKEN_DUMP_PHRASES,

        # Access denied is not removed.
        "unavailable_class_prefix": None,
        "loader_prefix": None,

        "auth_wall_fragments": AUTH_WALL_FRAGMENTS,
        "viewer_shell_markers": VIEWER_SHELL_MARKERS,
        "nav_timeout": 25000,
        "render_timeout": 30000,
        "probe_js": """() => {
            const r = {};
            const ld = window.g_listData;
            if (ld && ld.ListData) {
                r.rows = Array.isArray(ld.ListData.Row) ? ld.ListData.Row.length : 0;
                r.itemCount = parseInt(ld.ListData.ItemCount || "0", 10) || 0;
            }
            const c = window._spPageContextInfo;
            if (c) {
                r.listTitle = c.listTitle || "";
                r.listItemCount = c.listItemCount;
                r.listBaseTemplate = c.listBaseTemplate;
                r.webTitle = c.webTitle || "";
            }
            return r;
        }""",
    },
    "youtube": {
        "name": "youtube",
        # These selectors represent rendered video metadata/playback rather than
        # the generic YouTube shell, which is also present on unavailable pages.
        "content_selectors": [
            "ytd-watch-metadata",
            "#above-the-fold #title h1",
            "meta[itemprop='videoId']",
            "video.html5-main-video",
        ],
        # Keep these specific. Broad phrases such as "video unavailable" can
        # occur in YouTube's bundled localisation/configuration data.
        "unavailable_phrases": [
            "this video has been removed by the uploader",
            "this video is unavailable",
            "this video isn't available anymore",
            "this video has been removed for violating youtube's terms of service",
            "this video is private",
            "the youtube account associated with this video has been terminated",
        ],
        "no_access_phrases": [
            "sign in to confirm your age",
            "this video may be inappropriate for some users",
            "members-only content",
        ],
        "weak_removed_phrases": [
            "video unavailable",
        ],
        "ambiguous_phrases": GENERIC_AMBIGUOUS_PHRASES,
        # YouTube marks unavailable watch pages with a player-unavailable HTML
        # attribute rather than a stable class-name prefix, so phrase detection
        # is the reliable option within the current profile schema.
        "unavailable_class_prefix": None,
        "loader_prefix": None,
        "auth_wall_fragments": AUTH_WALL_FRAGMENTS,
        "viewer_shell_markers": VIEWER_SHELL_MARKERS,   # <-- new
        "nav_timeout": 25000,
        "render_timeout": 30000,
    },
    "erilink": {
        "name": "erilink",

        "content_selectors": [
            "app-link a[href*='/eridoc/erl/objectId/']",
            "a[href*='/eridoc/erl/objectId/'][href*='option=locate']",
        ],

        "content_phrases": [
            "locate in eridoc",
            "click to locate the document",
        ],

        "no_access_phrases": [
            *GENERIC_NO_ACCESS_PHRASES,
            "not authorised to access this document",
            "not authorized to access this document",
        ],

        "no_access_selectors": [],

        "unavailable_phrases": [
            *GENERIC_UNAVAILABLE_PHRASES,
            "The object does not exist"
        ],
        "weak_removed_phrases": GENERIC_WEAK_REMOVED_PHRASES,
        "ambiguous_phrases": GENERIC_AMBIGUOUS_PHRASES,

        "unavailable_class_prefix": None,
        "loader_prefix": None,
        "auth_wall_fragments": AUTH_WALL_FRAGMENTS,
        "viewer_shell_markers": VIEWER_SHELL_MARKERS,

        "nav_timeout": 25000,
        "render_timeout": 25000,
    },
    "degreed": {
        **_DEFAULT_PROFILE,
        "name": "degreed",
        # Only present on a real, rendered pathway.
        "content_selectors": [
            "dgx-pathway-page h1.pathway-header__title",
            "dgx-learning-resource-card",
        ],
        # Item descriptions can contain "request access" etc.,
        # so ignore phrase-only no-access matches when content is visible.
        "content_overrides_no_access_phrases": True,
        "content_override_wait": 8000,
        # Degreed's error page ("Oops. Something went wrong.").
        "unavailable_phrases": [
            *GENERIC_UNAVAILABLE_PHRASES,
            "oops. something went wrong",
        ],
        "render_timeout": 30000,
    },

    "forms.office": {
            **_DEFAULT_PROFILE,
            "name": "forms.office",
            "unavailable_phrases": [
                *GENERIC_UNAVAILABLE_PHRASES,
                "This form doesn't exist",
                "Please make sure the link is correct and try again",
                "We can't find that form"
            ],
        },
    # ---- Stubs (fill in later) ----
    "coursera":               _stub("coursera"),
    "play.ericsson":          _stub("play.ericsson"),
    "performancemanager":     _stub("performancemanager"),
    "quickhelp":              _stub("quickhelp"),
    "blanchard":              _stub("blanchard"),
    "kaltura":                _stub("kaltura"),
    "mursion":                _stub("mursion"),
    "socialtalent":           _stub("socialtalent"),
    "successfactors":         _stub("successfactors"),
    "plateau":                _stub("plateau"),
    "lmera":                  _stub("lmera"),
    "componentsoft":          _stub("componentsoft"),
    "learnlight":             _stub("learnlight"),
    "opensesame":             _stub("opensesame"),
    "virtualcampus":          _stub("virtualcampus"),
    "confluence.vonage.com":  _stub("confluence.vonage.com"),
    "vonage-apps":            _stub("vonage-apps"),
    "fss.ericsson":           _stub("fss.ericsson"),
    "calstore":               _stub("calstore"),

    # ---- Browser (SSO) providers ----
    "internal.ericsson.com":  _stub("internal.ericsson.com"),
    "apps.powerapps.com":     _stub("apps.powerapps.com"),
    "pluralsight":            _stub("pluralsight"),
}


def get_profile(profile_key):
    """Return the profile for a key, falling back to the default."""
    return SITE_PROFILES.get(profile_key, _DEFAULT_PROFILE)