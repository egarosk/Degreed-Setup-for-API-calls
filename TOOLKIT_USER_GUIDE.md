# Degreed API Toolkit – User Guide

> **Draft – work in progress.** Tools are added in batches. See [Guide status](#guide-status) at the end for what is covered and what still has to be checked.

Each tool has a name in the launcher and a script file; both are shown, as they don't always match. This guide explains what each tool does, what file it needs and what it gives back. For installing and starting the toolkit, see **README Setup.md**, which stands on its own.

---

## Contents

1. [Before you start](#before-you-start)
2. [How the tools work](#how-the-tools-work)
3. [Your data is protected](#your-data-is-protected)
4. [Tools at a glance](#tools-at-a-glance)
5. [Tool reference](#tool-reference)
6. [Setting up login sites and skipped providers](#setting-up-login-sites-and-skipped-providers)
7. [URL check flags](#url-check-flags)
8. [Adding a new tool](#adding-a-new-tool)
9. [Guide status](#guide-status)

---

## Before you start

- Complete the one-time setup in **README Setup.md**, then open the toolkit with the launcher.
- **Google Chrome** must be installed in its normal location (`C:\Program Files\Google\Chrome\...` or `C:\Program Files (x86)\Google\Chrome\...`) for the URL checks.
- Only one person should use the shared toolkit at a time.
- **Test in `betatest` first.** Only use `prod` when you are ready to make live changes.

---

## How the tools work

Most tools follow the same steps:

1. **Choose the tool** in the launcher.
2. **Choose the environment** (`betatest` or `prod`). Tools that do not call Degreed (Build Patch File, Check Content URLs, Match Files On Columns, Match URLs by componentID token, Resolve Resource IDs) skip this. If you choose `prod` you are asked to confirm, because it uses live data.
   - Some tools then ask what you are working on, for example Pathways or Skill Plans, or what to delete.
3. **Read the requirements window.** It lists the file types accepted (.xlsx or .csv), the columns needed and what will be added to the output.
4. **Choose your input file.** The file picker opens in your `inputs` folder, but any file can be chosen. For .xlsx files only the **first sheet** is read (Check Content URLs lets you choose the sheet). CSV files saved from Excel in either "CSV UTF-8" or plain "CSV" format both work. (The Get All exports have no input file; they ask where to save instead.)
5. **Match columns** (Bulk tools and Delete Tool only). You pick which of your columns holds each value. A likely column is pre-selected (matching ignores upper/lower case, spaces, `-` and `_`), and an example value from that column is shown so you can check it. Optional fields can be set to "(none - leave blank)". The same column can't be used for two fields. The other tools need the exact column names shown in the requirements window (spaces around a header are ignored).
6. **Confirm.** A confirmation window shows the tool, environment, file and row counts. Nothing is sent to Degreed before you confirm.
7. **Progress window** while it runs. Closing it doesn't stop the run (except in Lookup Content URLs, where closing it stops and saves), so wait for the summary.
8. **Save and summary.** The summary shows counts and where the results were saved. Where the file goes depends on the tool (see below).

### Where results are saved

| Tools | Where |
|---|---|
| Most tools | You are asked where to save. The window opens in `outputs` with a suggested name, `<input name>_<suffix>_<date_time>`, in the same format as your input (.xlsx or .csv). If you cancel, it is saved there anyway |
| Bulk Add / Bulk Remove tools, Delete Tool | Saved straight to `outputs` as `<input name>_<suffix>_<date_time>.xlsx`, without asking |
| Check Content URLs | A working copy next to your input file |
| Content Clean Up | Its own files; see the tool |
| Get All exports, Lookup Content URLs | You are asked where to save a new CSV |

The suffix for each tool is shown under **File** in the tool's section, where it isn't obvious.

### Result columns

Most tools that change Degreed add these columns to your file (Delete Tool uses its own set, listed under the tool):

| Column | Meaning |
|---|---|
| `input_row` | The row's number in your spreadsheet |
| `result` | What happened to that row (values are listed under each tool) |
| `reason` | Why, in plain words. Blank when everything worked |
| `api_status_code` | The HTTP status Degreed returned (`api_status` in Bulk Remove Skill Plan Content) |
| `api_detail` | Degreed's own error message, when it gave one |

Some tools add more columns; these are listed under the tool.

**If Degreed doesn't answer.** A request that changes something (creating, adding, updating) is never sent twice once it may have reached Degreed. If no response comes back, the row is marked as failed and `api_detail` says the change **may or may not have been made**. Check that item in Degreed before running the row again, or you could end up with a duplicate.

### Lookup tools

The **Get …** tools that take a file (Get Collaborator Emails, Get Content Attributes, Get Content Locations, Get Content URLs, Get Groups for Content) are **read-only** and work the same way:

- Each unique ID is looked up **once**, however many rows it appears on, and the answer is written to every matching row. Several IDs are looked up at the same time to save time.
- Rows with a blank ID are kept but not looked up.
- If a lookup fails, the row is marked (usually `FETCH_FAILED`) rather than removed.
- They don't add `input_row`, `result` or `reason`; their own columns are listed under each tool.

---

## Your data is protected

- **Your input file is never changed.** Results are written to a new file.
- **Every row is kept**, in the original order, including blank rows, duplicates and skipped rows. The summary confirms the row count.
- **Every column is kept.** If your file already has a column with the same name as a result column, the new one gets `_1`, `_2`, ... added.
- **Values are read as text**, so IDs and dates are not changed.
- **Files are never half-written.** Results are written to a temporary file first and only moved into place when complete.
- **If the output file can't be written** (for example it is open in Excel), you can close it and retry. If you give up, a `<name>_RECOVERY_<date_time>.csv` copy is saved next to it (or in your user folder if that fails too), so no results are lost.
- **Characters Excel can't store.** Some text contains invisible control characters that .xlsx can't hold. In the columns the tool added, these are removed. If **your own** columns contain them, you're asked first: **Yes** saves as CSV with your data exactly as it was (recommended), **No** saves .xlsx with those characters removed.

Exceptions:

- **Build Patch File** builds a new file with a fixed set of columns.
- **Check Content URLs** writes to a working copy next to your input file, not to `outputs`.
- **Get All** exports don't use an input file; they create a new export.
- **Lookup Content URLs** saves a separate summary with one row per unique content ID, not a copy of your file.
- **Match Files On Columns** only keeps the File 1 columns you select.
- **Resolve Resource IDs** replaces `resource_id` in the output where it finds a match; the old value is kept in `original_resource_id`.
- **Get Content Attributes:** if your file already has a column named after an attribute you chose, the new one is called `<name> (API)` instead (and `_1`, `_2`, ... if that is taken too).
- **Delete Tool** also saves a second file with only the rows that were not successful.

---

## Tools at a glance

| Tool (name in the launcher) | Script | Changes Degreed? | What it does |
|---|---|---|---|
| Add Pathway Collaborators | `add_collaborators.py` | **Yes** – adds | Adds collaborators to existing pathways |
| Bulk Add Pathway Content | `add_content_pathways.py` | **Yes** – adds | Adds content to pathway lessons |
| Bulk Add Skill Plan Content | `add_content_skillplans.py` | **Yes** – adds | Adds content to skill plan sections |
| Bulk Remove Pathway Content | `delete_content_pathways.py` | **Yes** – removes | Removes content from pathway lessons |
| Bulk Remove Skill Plan Content | `delete_content_skillplans.py` | **Yes** – removes | Removes content from skill plan sections |
| Build Patch File | `build_file_for_patch.py` | No | Builds a pathway file with `pathway_id` filled in from a reference file |
| Check Content URLs | `check_urls.py` | No | Checks whether URLs still work |
| Create Pathways | `create_pathways.py` | **Yes** – creates | Creates new pathways, with structure, owners, collaborators, groups and skills |
| Delete Tool | `delete_tool.py` | **Yes** – permanently deletes | Deletes pathways, skill plans, content or users |
| Get All Content | `get_content.py` | No | Exports the whole content catalogue to a CSV |
| Get All Groups | `get_groups.py` | No | Exports all groups to a CSV |
| Get All Pathways | `get_pathways.py` | No | Exports all pathways to a CSV |
| Get All Skill Plans | `get_skillplans.py` | No | Exports all skill plans to a CSV |
| Get All Skills | `get_skills.py` | No | Exports all organisation skills to a CSV |
| Get All Users | `get_users.py` | No | Exports all users to a CSV |
| Get Collaborator Emails | `get_collaborators.py` | No | Adds collaborator emails to a list of pathways or skill plans |
| Get Content Attributes | `get_content_attributes.py` | No | Adds chosen details (title, visibility, URL, ...) to a list of pathways or skill plans |
| Get Content Locations | `get_content_locations.py` | No | Finds which section/lesson a content item sits in |
| Get Content URLs | `get_content_urls.py` | No | Adds each content item's source URL |
| Get Groups for Content | `get_groups_for_content.py` | No | Adds the group IDs assigned to each pathway or skill plan |
| Lookup Content URLs | `lookup_content_urls.py` | No | Lists the URL, title and type of each content ID; can pause and resume |
| Manage Pathway Groups | `manage_pathway_groups.py` | **Yes** – adds / removes / replaces | Changes the groups on existing pathways |
| Match Files On Columns | `match_columns.py` | No | Brings columns from one file into another by matching a column |
| Match URLs by componentID token | `match_urls_by_component_id.py` | No | Matches URLs to content IDs using the componentID in the URL |
| Patch Pathways | `complete_patch_pathways.py` | **Yes** – replaces | Updates existing pathways, including their structure |
| Remove Pathway Collaborators | `remove_collaborator.py` | **Yes** – removes | Removes collaborators from existing pathways |
| Resolve Resource IDs | `translate_ids_to_degreed.py` | No | Fills in Degreed content IDs in a pathway creation file |
| -Pathway/Skill Plan Content Clean Up- | `content_clean_up.py` | No | Finds broken content and builds the emailing files |
| -Pathway/Skill Plan Content Clean Up Actions- | `content_clean_up_actions.py` | **Yes** – removes / hides | Acts on the Clean Up results |

The full Content Clean Up process, including emailing collaborators with Power Automate, has its own **Content Clean Up guide**.

---

## Tool reference

### Add Pathway Collaborators

**Script:** `add_collaborators.py`

Adds collaborators to **existing** pathways.

**Input columns (exact names):**

| Column | What to put in it |
|---|---|
| `pathway_id` | The pathway's ID |
| `collaborators` | Degreed user IDs and/or email addresses, separated by spaces or commas. Emails are looked up in Degreed |

- One request is sent per row. Two rows for the same pathway are sent separately.
- Rows with a blank `pathway_id` or `collaborators` are kept but not sent.
- This cannot be undone by the tool.

**Results:** `SUCCESS`, `PARTIAL` (the collaborators that were found were added; some emails were not), `FAILED`, `SKIPPED`, `NOT_PROCESSED`.

**Extra columns:** `resolved_ids` (user IDs sent), `unresolved` (emails not found, and why).

---

### Bulk Add Pathway Content

**Script:** `add_content_pathways.py`

Adds content items to lessons in **existing** pathways.

**Input (columns chosen in the tool):**

| Field | Required? |
|---|---|
| Pathway Id | Yes |
| Content Id (item to add) | Yes |
| Content Type | Yes |
| Section Id and/or Section Title | At least one |
| Lesson Id and/or Lesson Title | At least one |
| Pathway Title | Optional – only used in messages |

**Finding the lesson:**

- If a **Section Id / Lesson Id** is given, only the ID is used. If it isn't found, the row is skipped; the title is not used instead.
- Otherwise the **title** is matched, ignoring upper/lower case and extra spaces.
- If two sections or lessons have the same title, the row is skipped rather than guessed.
- Content already in the lesson is skipped (this also stops duplicate rows adding the same item twice).

**Missing sections and lessons:** nothing is created while the rows are being processed. Rows that need a missing section or lesson are held back. At the end you are told how many are missing and can approve each one. Approved ones are created and the held-back rows added; declined ones are marked Skipped.

**Content types:** article, assessment, book, course, event, video and podcast (singular or plural, any case). The plural is sent first; the singular is only tried if Degreed rejects the plural. Podcasts are sent as `episodes`. Unrecognised types are sent as written.

Rows are processed one at a time.

**Results:**

| Result | Meaning |
|---|---|
| `Added` | The content was added |
| `Already present` | It was already in the lesson |
| `Needs attention` | Degreed reported success but also an error. Check the lesson and `api_detail` |
| `Skipped` | Not processed (see `reason`) |
| `Failed` | Degreed rejected it |
| `Not processed` | Not reached |

**Extra columns:** `section_id_used`, `lesson_id_used`, `content_type_sent`.

---

### Bulk Add Skill Plan Content

**Script:** `add_content_skillplans.py`

Adds content items to sections in skill plans. Works like Bulk Add Pathway Content, but skill plans have sections only (no lessons).

**Input (columns chosen in the tool):** Skill Plan Id, Content Id (item to add), Content Type, and Section Id and/or Section Title (at least one).

**Differences from the pathway tool:**

- Missing sections are offered for creation at the end. New sections are created with section type **Content**.
- Known types: article, book, course, event, video, podcast. The plural is sent first; if Degreed rejects it, the type is sent exactly as written in your file. Any other type (including assessment) is sent as written.

**Results:** as Bulk Add Pathway Content.

**Extra columns:** `section_id_used`, `content_type_sent`.

---

### Bulk Remove Pathway Content

**Script:** `delete_content_pathways.py`

Removes content items from pathway lessons. Use this for removals outside the Content Clean Up process.

**Input (columns chosen in the tool):** Pathway Id, Section Id, Lesson Id, Content Id (item to remove), Content URL (safety check). The content type is not needed; it is read from the lesson.

**URL safety check:** before anything changes, the URL in your file is compared with the URL Degreed holds for that content. Rows that don't match are skipped during the main pass. At the end you can review them one by one and choose which to remove anyway. If Degreed can't return the content's details, the row is skipped.

**How removal works:**

- **Only item in the lesson:** Degreed won't delete it directly, so the tool swaps in a temporary placeholder item and then deletes the placeholder (retrying a few times if needed).
- **Lesson has other items:** the tool sends back the lesson's list without the item, then re-reads the lesson to check nothing else went missing.
- If any other item in the lesson has no ID or type, the row is **refused**, because that item would be lost.

Rows are processed one at a time.

**Results:**

| Result | Meaning |
|---|---|
| `Deleted` | Removed |
| `Deleted - placeholder left in lesson` | Removed, but the placeholder couldn't be deleted. Remove it by hand |
| `Needs attention` | Something unexpected happened. Check the lesson; `needs_re_adding` lists anything that has to be put back |
| `Failed` | Nothing removed |
| `Skipped` | Not processed (see `reason`) |
| `Not processed` | Not reached |

**Extra column:** `needs_re_adding`.

---

### Bulk Remove Skill Plan Content

**Script:** `delete_content_skillplans.py`

Removes content items from skill plan sections.

**Input (columns chosen in the tool):** Skill Plan Id, Section Id, Content Id (item to remove), Content Type (for example Video, Article), Content URL (safety check). Unlike pathways, **Content Type is required**, because Degreed needs it to remove the item.

- Same URL safety check and end-of-run review as Bulk Remove Pathway Content.
- If Degreed rejects the type (HTTP 400) and it is exactly `Video`, `Course`, `Article`, `Book` or `Event`, the plural lowercase form (for example `videos`) is tried once.
- Rows are processed one at a time.

**Results:** `Deleted`, `Failed`, `Skipped`, `Not processed`.

**Added columns:** `input_row`, `result`, `reason`, `api_status`, `api_detail`.

---

### Build Patch File

**Script:** `build_file_for_patch.py`

Builds a new pathway file: content rows from **File 1** plus the matching `pathway_id` from a reference file (**File 2**), matched on `pathway_title`. Nothing is sent to Degreed and no environment is chosen.

**File 1 (exact columns):** `pathway_title`, `section_title`, `lesson_title`, `resource_id`, `resource_type`.
**File 2 (exact columns):** `pathway_title`, `pathway_id`.

**This tool deliberately builds a smaller file:**

- Output columns are only `pathway_title`, `pathway_id`, `section_title`, `lesson_title`, `resource_id`, `resource_type`. Other File 1 columns are **not** carried over.
- File 1 rows that are blank in all five content columns are left out.
- Values are trimmed.

**Matching:** exact after trimming spaces, and case-sensitive. If a title appears more than once in File 2, the first non-blank `pathway_id` is used; titles with different IDs are listed in the summary. File 2 rows with a blank `pathway_id` are ignored. The summary also lists titles that weren't matched.

---

### Check Content URLs

**Script:** `check_urls.py`

Checks whether URLs still work. **Read-only** – nothing is changed in Degreed or in your input file. Built to run unattended (for example overnight).

**Input:** a .xlsx or .csv file with a `url` column. For .xlsx you choose the sheet. Other columns are kept.

**Steps:**

1. Choose the file (and sheet).
2. Optionally filter which rows to check: tick a column and enter the value(s) it must contain, separated by commas. Leave everything unticked to check every row.
3. Confirm.
4. **Log in.** Login pages open for the sites your URLs need. Sign in on each tab (including MFA), then click OK.
5. The check runs. You can **Pause** or **Stop & Save** at any time.

**Output:** a working copy next to your input file, `<name>_annotated.xlsx` (or `.csv`), with:

- `check_status` – the flag (see [URL check flags](#url-check-flags))
- `check_detail` – more information

Rows with a blank URL are marked `Skipped - blank url`; rows left out by the filter are marked `Skipped`. Duplicate URLs are checked once and the result is written to every matching row. A log file `<name>_annotated_log_<time>.txt` is written next to it.

**What it handles by itself:**

- **Progress is saved as it goes.** If you stop, or the computer crashes, run it again on the same original file and choose **Resume**. Starting over backs up the old annotated file rather than deleting it.
- **Sleep and lost internet:** it pauses until the connection is back; after 30 minutes without internet it saves and stops so you can resume later.
- **Logouts:** if a site seems to have logged you out, its URLs are held. When everything else is done you are asked once to log in again.
- **Errors and unclear results** are re-checked once in your real Chrome at the end.
- Windows is asked not to sleep during the run (this can't stop sleep when the lid is closed or if company policy forces it).
- Only one run per file and sheet at a time.

**Chrome:** some URLs are opened in your real Chrome with remote debugging. If Chrome can't start this way, **close all Chrome windows** and try again. That Chrome uses its own profile folder (`C:\chrome-debug-profile`), so you may need to log in to sites there once.

**Where progress is saved:** `<OneDrive>\outputs\Checkpoints\Check Content URLs\`. A checkpoint left in the old location (`Scripts\checkpoints`) by an earlier version is moved there automatically the next time you run the same file. Sites set to `chromium` in `utils/routing.py` are checked in a second Chrome window that keeps its own profile on your PC (`%LOCALAPPDATA%\Degreed_Toolkit\chromium_profile`).

---

### Create Pathways

**Script:** `create_pathways.py`

Creates **new** pathways from a flat file with one resource per row. Rows with the same `pathway_title` become one pathway.

**Input:** all of these columns must exist (exact names). Only `pathway_title` and `pathway_visibility` have to be filled on every row.

| Column | What to put in it |
|---|---|
| `pathway_title` | The pathway's title. Rows with the same title become one pathway |
| `pathway_summary` | Summary |
| `pathway_visibility` | One of Public, Author, Group, ProfileVisible or Unknown (not case-sensitive; sent as written) |
| `section_title`, `section_description` | Rows with the same section title become one section |
| `lesson_title`, `lesson_description` | Rows with the same lesson title (within a section) become one lesson |
| `resource_id`, `resource_type` | The content to put in the lesson. Fill both or neither |
| `resource_requirement`, `resource_note` | Optional, per resource |
| `owner_ids` | Owner **emails**, separated by spaces. User IDs aren't accepted |
| `collaborators` | Collaborator emails, separated by spaces. User IDs aren't accepted |
| `groups` | Group IDs, separated by spaces. Only allowed when visibility is Public or Group |
| `skills` | `name,proficiency` pairs separated by spaces, e.g. `Sales Management,2 Python,3` |

**How it works:**

- Sections, lessons and resources are created in the order they appear in the file.
- Pathway values (summary, visibility, owners, collaborators, groups, skills) can be on any of the pathway's rows. Section and lesson descriptions can be on any of their rows.
- **A pathway is blocked (nothing is created for it)** if any of its rows has a blank or invalid visibility, only one of `resource_id` / `resource_type`, a resource or lesson with nowhere to go (no `lesson_title` or `section_title`), groups with the wrong visibility, a badly written skill, or two rows giving different values for the same pathway value or description.
- Blocked pathways are listed before you confirm; the others can still go ahead. If every pathway is blocked, nothing is sent.
- `podcast` / `podcasts` are sent as episodes. Other types Degreed may not recognise are sent as written and listed in the confirmation window.
- For each pathway the tool looks up the owners, creates the pathway, then adds collaborators, groups and skills. An owner or collaborator email that isn't found doesn't stop the pathway; it is left out and the row is marked `PARTIAL`.
- Pathways are created one at a time.
- ⚠️ **Running the same file twice creates the pathways twice.**

**Results:** `SUCCESS`, `PARTIAL` (created, but something wasn't added – see `reason`), `FAILED`, `BLOCKED`, `SKIPPED` (blank `pathway_title`), `NOT_PROCESSED`. Every row of a pathway gets the same result.

**Extra columns:** `pathway_id`, `pathway_url`.

---

### Delete Tool

**Script:** `delete_tool.py`

**Permanently** deletes pathways, skill plans, content items or users. Use with care, and test in `betatest` first.

**Steps:**

1. Choose what to delete: Pathways, Skill Plans, Content or Users.
2. Choose your file, then pick the column holding the ID. For Content, also pick the column holding the content type.
3. Confirm. For **Pathways** and **Users** you must also type `DELETE`.

**Rules:**

- Content types: article, assessment, book, course, event, podcast, video, post, task (singular or plural, any case). Other types are not sent and the row is marked `failed`.
- Rows with a blank ID (or blank content type) are kept but not sent (`skipped`).
- Duplicate IDs are deleted once; the result is copied to every matching row, and `duplicate_of_row` shows which row was sent.
- Items are deleted one at a time.

**Results (`status`):** `success`, `not_found` (404 – may already be deleted), `failed`, `skipped`, `not_processed`.

**Added columns:** `input_row`, `delete_url`, `status`, `api_status_code`, `failure_reason`, `duplicate_of_row`.

**Files:** `<input>_<type>_deletion_results_<time>` with every row, and `<input>_<type>_deletion_failed_<time>` with only the rows that weren't `success` (only created if there are any).

---

### Get All exports (Content, Groups, Pathways, Skill Plans, Skills, Users)

**Scripts:** `get_content.py`, `get_groups.py`, `get_pathways.py`, `get_skillplans.py`, `get_skills.py`, `get_users.py` (all use `utils/export_all.py`)

Export everything of one kind to a CSV. **Read-only**, and there is no input file.

| Tool | What it exports | Suggested file name |
|---|---|---|
| Get All Content | The whole content catalogue, including restricted content (filters `internal_only=false`, `include_restricted=true`) | `content_export.csv` |
| Get All Groups | All groups | `groups_export.csv` |
| Get All Pathways | All pathways | `pathways_export.csv` |
| Get All Skill Plans | All skill plans. The ID column is called `Skill Plan Id`, so the file can go straight into the Get tools | `skill_plans_export.csv` |
| Get All Skills | All organisation skills | `skills_export.csv` |
| Get All Users | All users | `users_export.csv` |

**Steps:** choose the environment, choose where to save (the window opens in `outputs`), then wait.

- Every page is fetched. **If the fetch fails part way, no file is written**, so you never get an export that looks complete but isn't.
- The CSV has an `id` column (`Skill Plan Id` for skill plans) plus one column for every attribute Degreed returns. New fields appear automatically.
- It is saved so that accents and special characters show correctly in Excel.
- If the file is open in Excel, you can close it and retry. If you give up, a `<name>_RECOVERY_<date_time>.csv` copy is saved, so the export doesn't have to be fetched again.

---

### Get Collaborator Emails

**Script:** `get_collaborators.py`

Adds the collaborators of each pathway or skill plan. **Read-only.**

**Steps:** choose the environment, then type `1` for Pathway or `2` for Skill Plan.

**Input (exact column):** `Pathway Id` or `Skill Plan Id`.

**Output:** a `collaborators` column with the emails, separated by commas. The organisation email is used, or the personal email if there isn't one.

- A collaborator without an email is shown as `<user id> (no email)`; one that couldn't be looked up as `<user id> (lookup failed)` or `(lookup error)`. Nobody is silently left out.
- If the collaborator list itself couldn't be fetched, the cell says `FETCH_FAILED`.
- Each user is only looked up once per run.
- Assumes fewer than 1,000 collaborators per pathway or skill plan.

**File:** `<input>_with_collaborators_<time>`.

---

### Get Content Attributes

**Script:** `get_content_attributes.py`

Adds chosen details of each pathway or skill plan. **Read-only.**

**Steps:** choose the environment, choose **Yes** for Pathways or **No** for Skill Plans, then tick the fields you want (`degreed-url` is ticked to start with). Ticking more fields doesn't make the run slower.

**Input (exact column):** `Pathway Id` or `Skill Plan Id`.

| Type | Fields you can choose |
|---|---|
| Pathways | title, summary, visibility, degreed-url, created-at, modified-at, is-endorsed, share-author-permission, header-image-disabled, duration-display-disabled, image-url, primary-contact-resource-id, primary-contact-resource-type, primary-contact-name |
| Skill Plans | name, description, visibility, degreed-url, created-at, modified-at, plan-type, is-endorsed, can-collaborate, external-id, subtitle, can-follow, has-image, image-url |

**Output:** one column per chosen field, named after the field. If your file already has a column with that name, the new one is `<name> (API)`. If a lookup fails, every chosen column says `FETCH_FAILED` for that row.

**File:** `<input>_pathways_with_attributes_<time>` or `<input>_skill_plans_with_attributes_<time>`.

---

### Get Content Locations

**Script:** `get_content_locations.py`

Finds where each content item sits inside a pathway or skill plan. **Read-only.** Handy for filling in section and lesson IDs for the Bulk Remove tools.

**Steps:** choose the environment, then type `1` for Pathway or `2` for Skill Plan.

**Input (exact columns):** `Pathway Id` or `Skill Plan Id`, plus `content_id`.

**Added columns:**

| Type | Columns |
|---|---|
| Pathways | `section_id`, `section_title`, `lesson_id`, `lesson_title`, `Location Count`, `Lookup Status` |
| Skill Plans | `section_id`, `section_title`, `section_resource_id`, `Location Count`, `Lookup Status` |

- `Lookup Status`: `FOUND`, `NOT_FOUND` (the pathway/plan was read but the content isn't in it), `FETCH_FAILED`, or blank if the ID or `content_id` was blank.
- If the content is in more than one place, the values are joined with ` | ` and `Location Count` says how many.
- Each pathway or skill plan is read once, however many rows refer to it.

**File:** `<input>_with_locations_<time>`.

---

### Get Content URLs

**Script:** `get_content_urls.py`

Adds the source URL of each content item. **Read-only.**

**Input (exact column):** `content_id`.

**Added columns:** `content_url` and `url_lookup_status`:

| Status | Meaning |
|---|---|
| `OK` | URL found |
| `NO_URL` | The item exists but has no URL |
| `NOT_FOUND` | Degreed returned 404 |
| `FAILED` | The lookup failed |

**File:** `<input>_with_content_urls_<time>`.

For a one-row-per-ID list with title, type and HTTP details that can resume if stopped, use **Lookup Content URLs** instead.

---

### Get Groups for Content

**Script:** `get_groups_for_content.py`

Adds the groups assigned to each pathway or skill plan. **Read-only.**

**Steps:** choose the environment, then type `1` for Pathway or `2` for Skill Plan.

**Input (exact column):** `Pathway Id` or `Skill Plan Id`.

**Added columns:** `Group Ids` (separated by commas) and `Lookup Status` (`OK` or `FETCH_FAILED`). `OK` with a blank `Group Ids` means it has no groups.

- Assumes fewer than 1,000 groups per pathway or skill plan.

**File:** `<input>_with_groups_<time>`.

---

### Lookup Content URLs

**Script:** `lookup_content_urls.py`

Looks up the URL, title and type of each content ID and saves them as a **separate summary**, one row per unique ID. **Read-only.** Built for long lists: it can be paused, stopped and resumed. For your own file with a URL column added, use **Get Content URLs** instead.

**Input (exact column):** `content_id`. Other columns are ignored.

**Steps:** choose the environment, choose the file, confirm. Six IDs are looked up at a time. You can **Pause** or **Stop & Save** at any time; closing the progress window also stops and saves.

**Output:** a new CSV, `<input>_content_urls_<time>.csv`. You are asked where to save it (the window opens in `outputs`); if you cancel, it is saved in `outputs` anyway. Columns:

| Column | Meaning |
|---|---|
| `content_id` | The ID |
| `status` | `OK`, `NO_URL` (found but no URL), `NOT_FOUND` (404) or `FAILED` |
| `content_type`, `title`, `url` | From Degreed |
| `api_status_code`, `detail` | HTTP status and more information |

- Blank and duplicate rows in your file don't appear in the summary; each ID appears once.
- **Resume:** progress is saved every 25 IDs. Run the tool again on the same file and choose **Yes** to carry on. `FAILED` IDs are tried again and their new result replaces the old one. Choosing **No** starts over.
- Progress is saved in `<OneDrive>\outputs\Checkpoints\Lookup Content URLs\` and removed once a full run has been saved. A checkpoint left in `Scripts\checkpoints` by an earlier version is moved there automatically.

---

### Manage Pathway Groups

**Script:** `manage_pathway_groups.py`

Adds, removes or replaces the groups on existing pathways.

**Steps:** choose the environment, then **Add**, **Remove** or **Replace**.

**Input (exact columns):** `pathway_id`, `group_id` (one or more group IDs separated by spaces). Rows with the same `pathway_id` are combined into one change.

| Action | What happens | `group_id` |
|---|---|---|
| Add | The listed groups are added | Required on every row with a `pathway_id`; otherwise nothing is sent |
| Remove | The listed groups are removed if the pathway has them | ⚠️ If **every** row for a pathway has a blank `group_id`, **all** its groups are removed. The confirmation window says how many pathways this affects |
| Replace | The pathway's groups become exactly the listed groups | Required on every row with a `pathway_id`; otherwise nothing is sent |

- **Replace** adds the new groups first and only removes the old ones if that worked, so a pathway is never left with no groups. Groups in both lists aren't touched.
- Remove and Replace first read the pathway's current groups. If that fails, nothing is changed for that pathway.
- Assumes fewer than 1,000 groups per pathway.
- Pathways are changed one at a time. This cannot be undone by the tool.

**Results:** `SUCCESS`, `PARTIAL` (Replace: new groups added but old ones not removed), `FAILED`, `SKIPPED`, `NOT_PROCESSED`.

**Extra columns:** `groups_added`, `groups_removed`, `groups_not_found` (Remove: groups you listed that the pathway didn't have).

---

### Match Files On Columns

**Script:** `match_columns.py`

Brings columns from one file into another by matching a column in each (like VLOOKUP). Nothing is sent to Degreed and no environment is chosen.

**Steps:**

1. Choose **File 1** (the file you want to keep), then **File 2** (where the extra values come from). Any columns are fine.
2. Pick the column to match on in each file.
3. Pick which File 1 columns to keep (all are selected to start with) and which File 2 columns to add (none to start with).

**Output:** every File 1 row, in order, with:

- the File 1 columns you kept (the match column is always kept),
- the File 2 columns you chose, from the matching File 2 row,
- `match_status`: `matched`, `no match` or `blank key`,
- `file2_matches`: how many File 2 rows had that value.

**Matching:** spaces at the ends are ignored, but it is case-sensitive. If several File 2 rows match, the first is used. File 2 rows with a blank match value are ignored.

⚠️ File 1 columns you **don't** select are left out of the output; the confirmation window lists them.

**File:** `<File 1>_matched_<time>`.

---

### Match URLs by componentID token

**Script:** `match_urls_by_component_id.py`

Matches the URLs in File 1 to content in File 2, using the `componentID` value in the URL where there is one. Nothing is sent to Degreed and no environment is chosen.

**File 1 (exact columns):** `url`, `content_id`.
**File 2 (exact columns):** `url`, `id` – for example a Get All Content export.

**How each File 1 row is matched:**

- **URL contains `componentID`:** finds File 2 URLs with the same componentID value (not case-sensitive). If the File 1 URL also has a `revisionDate`, it is compared too.
- **No `componentID`:** finds File 2 URLs that are exactly the same (spaces at the ends ignored, case-sensitive).
- If several File 2 rows match, the one whose `id` equals the row's `content_id` is used, otherwise the first.
- The words `componentID` and `revisionDate` must be written with exactly that case in the URL to be recognised.

**Added columns:** `match_type`, `matched_url`, `matched_id`, `matched_token`, `f1_revision`, `f2_revision`, `match_count`.

| `match_type` | Meaning |
|---|---|
| `full` | Matched. For componentID URLs, the revisionDate is the same, or File 1 has none |
| `partial` | Same componentID, but the revisionDate is different or missing in File 2 |
| `no_match` | Nothing matched |
| `blank_url` | File 1 URL is blank |

Check rows where `match_count` is more than 1.

**File:** `<File 1>_url_matches_<time>`.

---

### Patch Pathways

**Script:** `complete_patch_pathways.py`

Updates existing pathways.

**Input:** `pathway_id` (required). Each row holds at most one resource. Optional columns:

| Group | Columns |
|---|---|
| Pathway text | `title`, `summary`, `image-url` |
| Pathway settings (TRUE/FALSE) | `is-endorsed`, `share-author-permission`, `header-image-disabled`, `duration-display-disabled` |
| Owner | `created_by_user_id` |
| Section | `section_seq`, `section_title`, `section_description` |
| Lesson | `lesson_seq`, `lesson_title`, `lesson_description` |
| Resource | `resource_id`, `resource_type`, `resource_requirement`, `resource_seq`, `resource_note` |

**How it works:**

- Rows with the same `pathway_id` become one update.
- Pathway values can be on any of the pathway's rows. If two rows disagree, the run stops.
- `section_seq`, `lesson_seq` and `resource_seq` must be whole numbers. TRUE/FALSE also accepts 1/0, yes/no, y/n.
- ⚠️ **Sending sections replaces the pathway's whole structure.** List every section, lesson and resource you want to keep.
- At most **250** sections + lessons + resources combined per pathway.
- **If any row has a problem, nothing is sent at all**; the problems are listed so you can fix them.
- Columns the tool doesn't use are listed before you confirm, so typos are easy to spot.
- `resource_type` is sent exactly as written.
- This cannot be undone.

**Results:** `SUCCESS`, `FAILED`, `SKIPPED`, `NOT_PROCESSED`.

**Extra columns:** `attributes_sent`, `sections_sent`, `lessons_sent`, `resources_sent`, `created_by_sent`.

---

### Remove Pathway Collaborators

**Script:** `remove_collaborator.py`

Removes collaborators from existing pathways.

**Input (exact columns):** `pathway_id`, `collaborator` (**one** email address per row; it is looked up in Degreed. User IDs aren't accepted).

- Rows for the same pathway are removed in one request.
- Each row gets its own result: if an email can't be found, only that row is `FAILED`.
- Rows with a blank `pathway_id` or `collaborator` are kept but not sent.
- Pathways are changed one at a time. This cannot be undone by the tool.

**Results:** `SUCCESS`, `FAILED`, `SKIPPED`, `NOT_PROCESSED`.

**Extra column:** `user_id`.

---

### Resolve Resource IDs

**Script:** `translate_ids_to_degreed.py`

Fills in Degreed content IDs in a pathway creation file, so it can go into Create Pathways. Nothing is sent to Degreed and no environment is chosen.

**File 1 – pathway creation file (exact columns):** `lesson_title`, `resource_id`.
**File 2 – content file (exact columns):** `id`, `external-id`, `title`, `provider` – for example a Get All Content export.

**How each `resource_id` is looked up:**

- `open sesame content` → a File 2 row with provider `OpenSesame` and a title exactly the same as the row's `lesson_title`.
- Anything else → File 2 rows whose `external-id` **contains** the `resource_id`.
- Comparisons ignore spaces at the ends but are case-sensitive.

⚠️ **When exactly one Degreed ID is found, `resource_id` is replaced with it in the output.** The old value is kept in `original_resource_id`. If nothing or more than one ID matches, `resource_id` is left as it was.

**Added columns:** `original_resource_id`, `resolve_status`, `resolve_note`.

| `resolve_status` | Meaning |
|---|---|
| `RESOLVED_OPENSESAME` | Found by OpenSesame title |
| `RESOLVED_EXTERNAL_ID` | Found by external-id |
| `NOT_FOUND` | Nothing matched; left unchanged |
| `AMBIGUOUS` | More than one ID matched; left unchanged. `resolve_note` lists them |
| `BLANK` | `resource_id` was blank |

**File:** `<File 1>_resolved_<time>`.

---

### -Pathway/Skill Plan Content Clean Up-

**Script:** `content_clean_up.py`

Finds broken content in **all** pathways or **all** skill plans, in chunks, and produces the files used to email their collaborators. **Read-only** – nothing is changed in Degreed. This section summarises the tool; the full process is in the **Content Clean Up guide**.

**Cycles and chunks:**

- **Starting a cycle** fetches the full list of pathways (or skill plans). You choose once which visibility, AllEricsson and content type values to URL-check; this applies to the whole cycle.
- **Each run does one chunk.** You enter how many URL checks to do (for example 5000). Whole pathways/plans are added until that number is reached, so a chunk can go slightly over.
- URLs checked earlier in the cycle are reused and don't count towards the chunk size.
- If a run stops, run the tool again to resume. Starting a **new** cycle deletes the old cycle's temporary files; master files are kept.

**What isn't URL-checked:**

| Status | Why |
|---|---|
| `Skipped - provider` | The provider is listed in `utils/skip_providers.py` |
| `Skipped - checked via API` | The item is a pathway or skill plan inside a skill plan. It has no URL; looking it up through the API already shows whether it exists |
| `Skipped - not selected` | Excluded by the scope chosen at the start of the cycle |
| `Skipped - content not found` | Degreed returned 404 (deleted). It still goes into the emailing file as `NOT_FOUND` |
| `Skipped - item type not checked` | Skills, users, groups, providers or opportunities in a skill plan |
| Other `Skipped - …` | No URL, no content, or the lookup failed |

**Files:**

| File | Contents |
|---|---|
| `For Emailing\Pathways_For_Emailing.xlsx` / `Skill_Plans_For_Emailing.xlsx` | **Overwritten** each chunk with that chunk's broken items only, one row per collaborator. Includes `issue`, `planned_change` and `parent_degreed_url` |
| `outputs\Content_Clean_Up_<Pathways/Skill_Plans>_Master_<cycle start>.xlsx` | Every row of every finished chunk in the cycle; added to after each chunk |
| `outputs\Content Clean Up\<environment>_<Pathways/Skill Plans>\` | The cycle's saved progress. Don't edit these files |

`planned_change` says what Clean Up Actions will do:

| Issue | Planned change |
|---|---|
| `DEAD`, `ERROR`, `REMOVED`, `NOT_FOUND` | Removal of content |
| `AUTH_WALL`, `NO_ACCESS` | Visibility of pathway / skill plan limited |

---

### -Pathway/Skill Plan Content Clean Up Actions-

**Script:** `content_clean_up_actions.py`

Acts on the Content Clean Up files (or any file with the same column names).

| Action | Required columns | Rows in scope when limited to `issue` |
|---|---|---|
| Delete content from Pathways | `parent_id`, `section_id`, `lesson_id`, `content_id`, `url` | `DEAD`, `ERROR`, `REMOVED`, `NOT_FOUND` |
| Delete content from Skill Plans | `parent_id`, `section_id`, `content_id`, `url`, plus `content_type` or `resource_type` | `DEAD`, `ERROR`, `REMOVED`, `NOT_FOUND` |
| Hide Pathways | `parent_id` | `AUTH_WALL`, `NO_ACCESS` |
| Hide Skill Plans | `parent_id` | `AUTH_WALL`, `NO_ACCESS` |

**How it works:**

- The file picker opens in the `For Emailing` folder.
- After the file loads, choose **only the flagged rows** (using `issue`) or **every row**. Every row is for ad hoc files without an `issue` column.
- **Deletes:** each unique item is removed once, even though the emailing file has a row per collaborator; the result is written to all its rows. The same URL safety check as the Bulk Remove tools is used. Content that no longer exists in Degreed (404) is removed without the URL comparison, and the reason says so.
- **Hide:** each pathway/skill plan is changed once, setting visibility to **ProfileVisible**. It is hidden if **any** of its rows is in scope.
- This cannot be undone by the tool.

**Results:** `SUCCESS`, `PARTIAL` (removed but a placeholder was left in the lesson), `FAILED`, `SKIPPED`, `NOT_PROCESSED`.

**Extra columns:** deletes from pathways add `removal_outcome`, `needs_re_adding`; deletes from skill plans add `removal_outcome`, `content_type_sent`.

---

## Setting up login sites and skipped providers

Both lists are plain Python files in `utils`. Edit them in a text editor, keep the quotes and commas as they are, and save. The change applies the next time a tool is started.

### Login sites (`utils/login_sites.py`)

Used by Check Content URLs and Content Clean Up so you can sign in to sites before the check starts.

Each entry in `LOGIN_SITES` has:

| Field | What to put |
|---|---|
| `name` | Name shown in messages |
| `url_fragments` | Lowercase text that appears in that site's URLs, for example `["pluralsight"]` |
| `login_url` | Page opened so you can sign in. Leave as `""` if the site isn't set up |
| `test_url` | A page that only loads when you are signed in. Used to check whether you have been logged out |

**How they are used:**

- A site is only used once `login_url` is filled in. Login pages from a site that isn't set up are recorded as `AUTH_WALL` and the run carries on. In Content Clean Up, `AUTH_WALL` means the pathway or skill plan is listed for hiding, so set up any site you can log in to before a cycle.
- At the start of a run, the login page of every set-up site that has URLs in the file opens as a tab. Sign in to each, then click OK.
- If one site gives 5 login pages in a row (or 1 soon after the computer wakes), you may have been logged out. That site's remaining URLs are held and everything else carries on. At the end, `test_url` is loaded. If it shows a login page, you are asked to sign in again and the held URLs, plus that site's `AUTH_WALL` results, are checked again. If it loads normally, the items were genuinely restricted.
- If `test_url` is blank, 5 login pages in a row are always treated as a logout.
- The first entry whose fragment appears in the URL is used, so put more specific fragments first.
- Tabs open in the browser that checks that site: the second Chrome window for sites set to `chromium` in `utils/routing.py`, your real Chrome otherwise.

### Skipped providers (`utils/skip_providers.py`)

Used by Content Clean Up only. Content from a provider in `SKIP_PROVIDERS` is not URL-checked.

- Add one provider per line, in quotes and followed by a comma, exactly as it appears in the content's `provider` attribute in Degreed.
- Upper/lower case and spaces at either end are ignored; otherwise the name must match exactly (`Coursera` does not match `Coursera Plus`).
- Content with no provider is never skipped.
- Skipped content stays in the master file as `Skipped - provider` and never goes into the emailing files.

---

## URL check flags

Used by Check Content URLs and Content Clean Up.

| Flag | Meaning | In the Clean Up emailing file? |
|---|---|---|
| `OK` | Page loaded with real content, or a file download started (downloads are cancelled, not kept) | No |
| `DEAD` | HTTP 404/410, or another error status with no clearer signal | Yes – removal |
| `REMOVED` | The page says the content was removed or is unavailable, or the page is only a raw server status message | Yes – removal |
| `NO_ACCESS` | The page says you don't have access | Yes – visibility |
| `AUTH_WALL` | The page stayed on a login page | Yes – visibility |
| `CHECK_MANUAL` | Unclear (for example rate-limited or no recognised content). Check by hand | No |
| `ERROR` | The check itself failed (for example a timeout or not a valid URL) | Yes – removal |

---

## Adding a new tool

The launcher finds tools by itself, so nothing has to be registered:

1. Put the new `.py` file in the `Scripts` folder.
2. The script must set `TOOL_NAME`, which becomes the button text in the launcher, and have a `main()` function. A file without `TOOL_NAME` doesn't appear in the launcher.
3. Open the launcher. If the button isn't there, close the launcher and open it again.
4. Test the tool in betatest before using it in prod.

How to write the code (the path setup, choosing the environment, starting and stopping the token, reading and saving files) is in **README Setup.md**, under **Writing a New Tool**. The shared modules a tool can use are described in **UTILS_README.md**.

**Then update the documents:**

- Add a row to [Tools at a glance](#tools-at-a-glance): launcher name, script name, whether it changes Degreed, and what it does.
- Add a section under [Tool reference](#tool-reference) in the same layout as the other tools: script name, what it does, input columns, steps, results and extra columns.
- If the tool doesn't call Degreed, add it to the list of tools that skip choosing an environment in [How the tools work](#how-the-tools-work).
- If you add or change a module in `utils`, update **UTILS_README.md** as well.

---

## Guide status

**Tools covered (29 – all scripts):** add_collaborators, add_content_pathways, add_content_skillplans, build_file_for_patch, check_urls, complete_patch_pathways, content_clean_up, content_clean_up_actions, create_pathways, delete_content_pathways, delete_content_skillplans, delete_tool, get_collaborators, get_content, get_content_attributes, get_content_locations, get_content_urls, get_groups, get_groups_for_content, get_pathways, get_skillplans, get_skills, get_users, lookup_content_urls, manage_pathway_groups, match_columns, match_urls_by_component_id, remove_collaborator, translate_ids_to_degreed (Resolve Resource IDs).

**Confirmed from the utils (batch 1):** environment choice, the `inputs` / `outputs` folders, output names, the `_1`, `_2` column naming, recovery copies, characters Excel can't store, and the requirements window. Launcher button names come from each script's `TOOL_NAME`.

**Confirmed from the utils (batch 2):** column matching window, environment and progress windows, lookup tools (one lookup per unique ID, save dialog), Get All exports, valid visibilities and resource types, and email lookups (emails only).

**Confirmed from the utils (batch 3):** URL routing, the httpx and browser check engines, login sites, skipped providers, the URL safety check, removal from pathways and skill plans, adding resources, title matching and the held-back rows prompt in the add tools.

**Confirmed from the utils (batch 4):** how each URL check flag is decided (`classification.py`, `site_profiles.py`) and token handling (`auth.py`).
