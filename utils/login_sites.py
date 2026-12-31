"""
Login pages used by the URL checker (Scripts/check_urls.py).

FILL IN login_url AND test_url FOR THE SITES THAT NEED A LOGIN.

Each entry:
    name           shown in messages
    url_fragments  lowercase text that appears in that site's content URLs
                   (pre-filled from utils/routing.py)
    login_url      page opened so you can sign in              ("" = not set up)
    test_url       a page that ONLY loads when you are signed in, used to
                   confirm whether you have been logged out    ("" = not set up)

How the checker uses them:
    - A site is only used once login_url is filled in. Until then the
      checker records login walls for it as AUTH_WALL and carries on.
    - At the start of a run, the login pages of every set-up site that has
      URLs in the file are opened as tabs, and you are asked to sign in once.
    - During the run, a run of login walls from one site (5 in a row, or 1
      soon after the computer wakes from sleep) means "possibly logged out".
      That site's remaining URLs are held back and everything else carries
      on. At the end, test_url is loaded: if it shows a login page you are
      asked to sign in again (its tabs are reopened), then the held URLs and
      that site's login-wall results are checked again. If test_url loads
      fine, it was just restricted items: no prompt, nothing held.
    - If test_url is blank, a run of login walls is treated as a logout.

Tabs open in the browser that checks that site: the separate Chrome profile
for sites routed to 'chromium' in utils/routing.py, real Chrome otherwise.

Entries you do not need can be deleted. Matching uses the first entry whose
fragment appears in the URL, so keep more specific fragments first.
"""

LOGIN_SITES = [
    # ── Checked in real Chrome (routing 'browser') ──
    {"name": "SharePoint / OneDrive", "url_fragments": ["sharepoint"],
     "login_url": "https://ericsson.sharepoint.com/sites/DigitalWorkspace/SitePages/Sharepoint.aspx", "test_url": "https://ericsson.sharepoint.com/sites/DigitalWorkspace/SitePages/Sharepoint.aspx"},  # TODO
    {"name": "Ericsson Play", "url_fragments": ["play.ericsson"],
     "login_url": "https://play.ericsson.net/", "test_url": "https://play.ericsson.net/"},  # TODO
    {"name": "Erilink", "url_fragments": ["erilink.ericsson"],
     "login_url": "https://erilink.internal.ericsson.com/eridoc/erl/objectId/09004cff88f3f5e6?action=approved", "test_url": "https://erilink.internal.ericsson.com/eridoc/erl/objectId/09004cff88f3f5e6?action=approved"},  # TODO
    {"name": "Ericsson internal", "url_fragments": ["internal.ericsson.com"],
     "login_url": "https://eridoc.internal.ericsson.com/eridoc/#d2", "test_url": "https://eridoc.internal.ericsson.com/eridoc/#d2"},  # TODO
    {"name": "Power Apps", "url_fragments": ["apps.powerapps.com"],
     "login_url": "", "test_url": ""},  # TODO
    {"name": "Percipio", "url_fragments": ["percipio"],
     "login_url": "https://ericssonlearning.percipio.com/", "test_url": "https://ericssonlearning.percipio.com/"},  # TODO
    {"name": "Performance Manager", "url_fragments": ["performancemanager"],
     "login_url": "https://performancemanager12.successfactors.eu/sf/intent/CareerJobSearch-display?bplte_company=Ericsson&_s.crb=SZtsOkM3C4Ak7Q2vFE9zkgKQfly0eHICCqETtHuzUBM%3d", "test_url": "https://performancemanager12.successfactors.eu/sf/intent/CareerJobSearch-display?bplte_company=Ericsson&_s.crb=SZtsOkM3C4Ak7Q2vFE9zkgKQfly0eHICCqETtHuzUBM%3d"},  # TODO
    {"name": "Pluralsight", "url_fragments": ["pluralsight"],
     "login_url": "https://app.pluralsight.com/library/courses/kubernetes-getting-started/table-of-contents", "test_url": "https://app.pluralsight.com/library/courses/kubernetes-getting-started/table-of-contents"},  # TODO
    {"name": "Degreed", "url_fragments": ["degreed.com"],
     "login_url": "https://degreed.com/learning/search?term=&orgId=671", "test_url": "https://degreed.com/learning/search?term=&orgId=671"},  # TODO
    {"name": "Microsoft Forms", "url_fragments": ["forms.office"],
     "login_url": "https://forms.cloud.microsoft/Pages/ResponsePage.aspx?id=60zokv37q0e-UggMa4eVP3IYPMRdemhFkKNHnSFjBKNUNTRMUzJJTDZER1o0VE5ZWlVGU00zVFZHTC4u", "test_url": "https://forms.cloud.microsoft/Pages/ResponsePage.aspx?id=60zokv37q0e-UggMa4eVP3IYPMRdemhFkKNHnSFjBKNUNTRMUzJJTDZER1o0VE5ZWlVGU00zVFZHTC4u"},  # TODO

    # ── Checked in the separate Chrome profile (routing 'chromium') ──
    {"name": "Coursera", "url_fragments": ["coursera"],
     "login_url": "", "test_url": ""},  # TODO
    {"name": "SuccessFactors", "url_fragments": ["successfactors"],
     "login_url": "https://performancemanager12.successfactors.eu/sf/intent/CareerJobSearch-display?bplte_company=Ericsson", "test_url": "https://performancemanager12.successfactors.eu/sf/intent/CareerJobSearch-display?bplte_company=Ericsson"},  # TODO
    {"name": "OpenSesame", "url_fragments": ["opensesame"],
     "login_url": "", "test_url": ""},  # TODO
    {"name": "Kaltura", "url_fragments": ["kaltura"],
     "login_url": "", "test_url": ""},  # TODO
    {"name": "SocialTalent", "url_fragments": ["socialtalent"],
     "login_url": "", "test_url": ""},  # TODO
    {"name": "Mursion", "url_fragments": ["mursion"],
     "login_url": "", "test_url": ""},  # TODO
    {"name": "QuickHelp", "url_fragments": ["quickhelp"],
     "login_url": "", "test_url": ""},  # TODO
    {"name": "Blanchard", "url_fragments": ["blanchard"],
     "login_url": "", "test_url": ""},  # TODO
    {"name": "Learnlight", "url_fragments": ["learnlight"],
     "login_url": "", "test_url": ""},  # TODO
    {"name": "ComponentSoft", "url_fragments": ["componentsoft"],
     "login_url": "", "test_url": ""},  # TODO
    {"name": "Virtual Campus", "url_fragments": ["virtualcampus"],
     "login_url": "", "test_url": ""},  # TODO
    {"name": "Vonage", "url_fragments": ["confluence.vonage.com", "vonage-apps"],
     "login_url": "", "test_url": ""},  # TODO
    # No sign-in needed: opened so Google's cookie page can be accepted once.
    {"name": "YouTube", "url_fragments": ["youtube.com", "youtu.be"],
     "login_url": "https://www.youtube.com/", "test_url": ""},
]


def configured_sites(sites=None):
    """Sites with a login_url filled in (the only ones the checker uses)."""
    sites = LOGIN_SITES if sites is None else sites
    return [site for site in sites if (site.get("login_url") or "").strip()]


def site_for_url(url, sites):
    """Name of the first site whose fragment appears in url, or None."""
    url_l = (url or "").lower()
    for site in sites:
        if any(fragment and fragment.lower() in url_l for fragment in site["url_fragments"]):
            return site["name"]
    return None


def sites_for_urls(urls, sites):
    """Names of the sites that have at least one of urls, in LOGIN_SITES order."""
    found = {site_for_url(url, sites) for url in urls}
    return [site["name"] for site in sites if site["name"] in found]


def get_site(name, sites):
    for site in sites:
        if site["name"] == name:
            return site
    return None
