# Degreed API Toolkit – Utils Reference

> **Draft – work in progress.** Written in batches from the actual code. See [Status](#status) at the end for which files are covered.

This is the developer reference for the shared modules in the `utils` folder. For what each tool does, see **TOOLKIT_USER_GUIDE.md**. For setup, the launcher and the root files `auth.py`, `config.py` and `scheduler.py`, see **README Setup.md**.

Each entry covers what the module does, its main functions, which other modules it uses and which use it, and anything to watch out for. "Used by" lists the other utils that import it. "Scripts" lists the scripts in `Scripts` that import it directly. Both come from the actual imports.

---

## Contents

1. [Sending requests](#sending-requests)
2. [Files and results](#files-and-results)
3. [Shared tool workflows](#shared-tool-workflows)
4. [Windows, input and paths](#windows-input-and-paths)
5. [URL checking](#url-checking)
6. [Status](#status)

---

## Sending requests

### `api_request.py`

Sends one request to the Degreed API. Almost every call in the toolkit goes through here, directly or through `api_call`.

**Main function:** `api_request(url, token_manager=None, method="GET", data=None, max_retries=5, max_token_refreshes=2, timeout=10)`

**Returns:** `{'Status': ..., 'Data': ...}`, plus `'Error'` when the request failed. `Error` holds Degreed's own error body (JSON or text) or a message from this module.

**How it handles problems:**

| Situation | What happens |
|---|---|
| 200 / 201 | `Data` is the parsed JSON. An empty body, or one that isn't JSON, gives `Data: None` |
| 204 | `Data: None` |
| 429 rate limit | Waits for `Retry-After` (if it's a number), otherwise 1, 2, 4 ... seconds up to 60, then tries again |
| 401 | Refreshes the token and tries again, up to 2 times. If the refresh itself fails, returns 401 saying nothing was changed |
| 500 / 502 / 503 / 504 | Retried automatically for GET and DELETE only |
| Any other status | Returned with `Error` |
| Network error, GET / DELETE | Retried with backoff |
| Network error, POST / PATCH | Only retried if the connection was never made. If the request may have reached Degreed, it is **not** sent again: `Status` is `None` and `Error` says the change may or may not have been made |

**Uses:** `auth` (root).

**Used by:** `api_call`, `add_resource`, `content_url_check`, `pathway_content_removal`.

**Watch out for:**
- Always check `Status` before using `Data`.
- Failed responses are also printed to the console.
- If no `token_manager` is passed, a betatest `TokenManager` is created. Tools should always pass their own.

**Scripts:** `add_content_pathways`, `add_content_skillplans`, `delete_tool`, `get_collaborators`, `get_content_attributes`, `get_content_locations`, `get_content_urls`, `get_groups_for_content`, `lookup_content_urls`.

### `pagination_request.py`

Fetches every page from a Degreed list endpoint by following `links.next`.

**Main function:** `get_pagination_request(url, token_manager=None, max_retries=5, max_token_refreshes=2)`

**Returns:** `{'Status', 'Data', 'Next', 'Debug'}`. `Data` is one flat list of items from all pages. `Debug` holds the original URL, item count, last next link and token refresh count.

**Behaviour:**
- GET only, 10-second timeout per page, 0.1-second pause between pages.
- 429, 401 and 5xx are handled as in `api_request`.
- If Degreed says the next link was already used (`already-used-next-value`), it starts again from the first page. This happens at most 3 times; the fourth time returns `Status` 400.
- On any failure it returns what it collected so far, with a non-200 `Status` (or `None`).

**Uses:** `auth` (root).

**Used by:** `export_all`.

**Watch out for:** `Data` can hold a partial list when `Status` isn't 200. Callers must check `Status` before saving anything (`export_all` does).

**Scripts:** none directly.

### `api_call.py`

A thin wrapper around `api_request` for write tools.

**Main functions:**
- `call_api(url, token_manager, method="GET", data=None, success_statuses=(200, 201, 204))` returns `{'ok', 'status', 'detail', 'data'}`. It never raises: an exception comes back as `ok: False` with the error in `detail`. `detail` can be filled on a success too, for example a PATCH that returned an `errors` list.
- `id_items(ids, item_type=None)` builds the `data` list for relationship POST/DELETE requests. With `item_type` each item is `{"id", "type"}`, without it just `{"id"}`. The different shapes are kept because different endpoints expect them.

**Uses:** `api_request`, `api_errors`.

**Used by:** `user_lookup`.

**Watch out for:** it doesn't decide what a failure means. That stays in the tool.

**Scripts:** `add_collaborators`, `complete_patch_pathways`, `content_clean_up`, `content_clean_up_actions`, `create_pathways`, `manage_pathway_groups`, `remove_collaborator`.

### `api_errors.py`

Turns API responses into readable error text.

**Main functions:**
- `api_details(response)` returns a list of messages found in `Error`, plus any `errors` or `detail` inside `Data` on a 2xx response.
- `describe_response(response)` returns `"Status 400 | detail | detail"`, or `"No response from API ..."` when `Status` is `None`.

It reads JSON:API `errors[].detail` (falling back to `title` or `message`) and top-level `detail`, `message` and `error`. Each message is cut to 1,000 characters. Only fields that are actually present are reported.

**Used by:** `api_call`, `add_resource`, `pathway_content_removal`.

**Scripts:** `add_content_pathways`, `add_content_skillplans`, `delete_tool`.

---

## Files and results

### `table_io.py`

Reads input files and saves output files for every row-preserving tool. Most of the "Your data is protected" promises in the user guide come from here.

**Reading:**

| Function | Purpose |
|---|---|
| `read_table(file_path, sheet=None)` | Reads every cell as text, keeps blank rows, and turns blank cells into `''`. CSV is read as UTF-8 (with or without BOM), then Windows-1252 if that fails. For .xlsx the first sheet is read unless `sheet` is given |
| `excel_sheet_names(file_path)` | Sheet names of an .xlsx file, or `None` for CSV |
| `pick_and_load_table(parent, initial_dir, title=...)` | File picker for .xlsx/.csv. A locked file or read error offers Retry/Cancel. Returns `(path, df)` or `(None, None)` |
| `match_columns(existing_columns, wanted_names)` | Finds each wanted column exactly, or after trimming spaces. Reports missing or ambiguous columns. Headers are never renamed |
| `load_table_with_columns(parent, base_path, required_columns, optional_columns=(), title=..., start_dir=None)` | Picker plus column check. Returns `(path, df, columns, missing_optional)`, so a tool can warn about a mistyped optional header |
| `spreadsheet_row_numbers(df)` / `is_blank_row(values)` | Spreadsheet row numbers (header is row 1) and a blank-row test |

**Adding columns:**
- `add_result_columns(df, new_columns)` returns a copy with the new columns added, plus the names actually used. A taken name gets `_1`, `_2`, ... Existing columns are never overwritten.
- `plan_result_column_names(...)` gives the same names in advance. `unique_column_name(...)` does it for one name. `renamed_columns(names_used)` lists any that were renamed, for the summary.

**Saving:**

| Function | Purpose |
|---|---|
| `save_table(parent, df, path, added_columns=None, table_name=None)` | Writes .xlsx or .csv (CSV as UTF-8 with BOM) to a temporary file, then moves it into place. A locked file can be retried; giving up writes `<name>_RECOVERY_<time>.csv` next to it, or in your user folder. Returns the path written, or `None` |
| `choose_save_path(parent, default_path, title=...)` | Save dialog. Cancel uses the default path. Returns `(path, used_default)` |
| `timestamped_output_path(base_path, source_file, suffix, extension=".xlsx")` | `<base>/outputs/<input name>_<suffix>_<YYYYmmdd_HHMMSS><ext>` |
| `save_with_dialog(parent, output, input_path, base_path, suffix=..., added_columns=...)` | The two above plus `save_table`. Returns `(saved_path, notes)` for the summary |
| `save_and_report(...)` | `save_with_dialog` plus a summary, for tools that don't call the API |

**Characters Excel can't store:** for .xlsx, control characters are removed from the columns the tool added. If the user's own columns contain any, the user is asked: Yes, Cancel or closing the message saves as CSV with the data unchanged; No saves .xlsx with the characters removed. CSV is always written exactly as it is.

**Used by:** `bulk_get`, `export_all`, `row_results`.

**Watch out for:**
- Pass `added_columns` to `save_table`. Without it every column is treated as the user's data, so Excel-illegal characters in the tool's own columns trigger the question to the user.
- `table_name` writes the .xlsx as a formatted Excel table. Recovery copies are always plain CSV.
- `bulk_get.save_output` does the same job as `save_with_dialog`. Both behave the same.

**Scripts:** 22 of the 29 scripts – every one except `get_content`, `get_groups`, `get_pathways`, `get_skillplans`, `get_skills`, `get_users`, `lookup_content_urls`.

### `row_results.py`

Keeps one result per input row for write tools, then adds the result columns, saves and shows the summary.

**Result values:** `SUCCESS`, `PARTIAL` (the main change was made but something wasn't), `FAILED`, `BLOCKED` (not sent because a row for the same item failed validation), `SKIPPED` and `NOT_PROCESSED`. Every row starts as `NOT_PROCESSED`, so if a run stops early you can see exactly which rows were never attempted.

**Main parts:**

| Name | Purpose |
|---|---|
| `RowResults(df, extra_columns=())` | Holds `result`, `reason`, `api_status_code`, `api_detail` plus any extra columns for each row. `set(positions, **values)` fills them in; an unknown column name raises an error |
| `group_rows(df, key_column)` | Groups row positions by a key such as `pathway_id`, in first-seen order. Blank-key rows are returned separately, not dropped |
| `skip_blank_key_rows(results, df, positions, key_label)` | Marks blank-key rows `SKIPPED`, saying whether the row was empty or just missing its key |
| `first_value(df, positions, column)` | The first non-blank value of a column across an item's rows |
| `find_conflicts(df, positions, columns, row_numbers, normalise=None)` | Lists columns where an item's rows give different values |
| `describe_rows(...)` / `describe_blocked(...)` | Readable row lists and blocked-item messages |
| `finish_run(parent, dataframe=..., results=..., input_path=..., base_path=..., suffix=..., title=..., run_error=None, extra_lines=())` | Adds `input_row` plus the result columns, saves with `table_io.save_with_dialog`, and shows the summary |

The summary is shown as a warning if anything failed or was partial, any row wasn't processed, rows were lost, the file couldn't be saved, or the run stopped with an error. In that last case it also says that rows marked `SUCCESS` or `PARTIAL` were already changed in Degreed.

**Uses:** `common`, `table_io`.

**Scripts:** `add_collaborators`, `complete_patch_pathways`, `content_clean_up_actions`, `create_pathways`, `manage_pathway_groups`, `match_columns`, `remove_collaborator`.

---

## Shared tool workflows

### `bulk_get.py`

The shared workflow for the lookup tools that take a file of IDs and add results to every row.

**Main functions:**

| Function | Purpose |
|---|---|
| `normalise_id(value)` | ID as trimmed text. Blank or NaN gives `''`; `12.0` gives `'12'` |
| `unique_ids(series)` | Unique non-blank IDs, in first-seen order |
| `count_blank_ids(series)` | Number of rows with a blank ID |
| `load_input(parent, base_path, required_columns, title=...)` | File picker (opens in `inputs`), loads as text and finds the required columns. Returns `(path, df, columns)` or `(None, None, None)` |
| `run_lookups(root, ids, fetch_one, title=..., failure_result=..., max_workers=5)` | Runs `fetch_one` for each ID, 5 at a time, behind a progress window. Returns `(results, failed_ids)`, or `(None, None)` if the run stopped unexpectedly |
| `results_to_columns(id_series, results, output_columns)` | Puts each ID's values on every row with that ID; blank-ID rows get blanks |
| `save_output(parent, output, input_path, base_path, suffix=..., added_columns=...)` | Save dialog with a default name, then `table_io.save_table`. Returns `(saved_path, notes)` |
| `show_completion_summary(...)` | Summary including a check that the row count didn't change |

**Guarantees:** every cell is read as text, rows are never removed or reordered, existing columns are never overwritten, and a lookup that raises is recorded with the tool's failure values.

**Uses:** `background_job`, `table_io`.

**Watch out for:** `fetch_one` must return a dict. If it returns something else or raises, that ID gets `failure_result`.

**Scripts:** `get_collaborators`, `get_content_attributes`, `get_content_locations`, `get_content_urls`, `get_groups_for_content`.

### `export_all.py`

The shared workflow behind the six Get All tools. Content Clean Up also uses `build_request_url`, `fetch_all_records` and `ExportFetchError` from here to fetch the full list of pathways or skill plans.

**Main function:** `run_export(endpoint, label, default_filename, query_params=None, id_column="id")`

**Steps:** choose the environment, choose where to save, start the token manager, fetch every page with `limit=1000`, check the status, flatten to `id` plus every `attributes.*` column (prefix removed), save, then show a summary.

**Other functions:** `pick_save_location`, `build_request_url`, `fetch_all_records`, `flatten_records`, `write_output_csv`.

**Behaviour:**
- If the fetch doesn't return 200, nothing is written (`ExportFetchError`).
- Query parameters are added as written, so bracketed filters such as `filter[internal_only]` are sent unchanged.
- Saved with `table_io.save_table`: a locked file can be retried, and giving up writes a `_RECOVERY_` copy.
- The scheduler it starts is always stopped, whether the export succeeds, fails or is cancelled.

**Uses:** `pagination_request`, `path_utils`, `root_utils`, `table_io`, `pick_environment`, plus `scheduler` and `config` (root).

**Scripts:** `content_clean_up`, `get_content`, `get_groups`, `get_pathways`, `get_skillplans`, `get_skills`, `get_users`.

### `background_job.py`

Runs a long job in a worker thread so the window stays responsive.

**Main function:** `run_job_and_wait(root, title, total, job)`. `job(state)` runs in the worker and updates `state["current"]` and `state["label"]`. Returns the state dict with `result` (the job's return value) and `error` (the exception, or `None`).

**Behaviour:**
- The progress window is updated every 200 ms from the Tk thread. The worker never touches Tkinter.
- It waits with `root.wait_variable`, so it never quits or destroys the root. That matters because tools run on the launcher's own window.
- Closing the progress window doesn't stop the job.

**Uses:** `progress`.

**Used by:** `bulk_get`.

**Scripts:** `add_collaborators`, `add_content_pathways`, `add_content_skillplans`, `complete_patch_pathways`, `content_clean_up`, `content_clean_up_actions`, `create_pathways`, `delete_content_pathways`, `delete_content_skillplans`, `delete_tool`, `manage_pathway_groups`, `remove_collaborator`.

### `add_resource.py`

POSTs one content item into a pathway lesson or skill plan section.

**Main function:** `post_resource(url, token_manager, content_id, type_candidates)` returns `{'ok', 'status', 'detail', 'type_sent', 'attempts'}`.

**Behaviour:** the types in `type_candidates` are tried in order. The next one is only tried when Degreed answers 400 (it didn't accept that type). Any other failure, including no response, stops straight away, so nothing is sent twice.

**Uses:** `api_request`, `api_errors`.

**Watch out for:** the calling tool decides the order of types to try.

**Scripts:** `add_content_pathways`, `add_content_skillplans`.

### `pathway_content_removal.py`

Removes one content item from a pathway lesson.

**Main function:** `remove_content(fields, token_manager, base_url)`. `fields` needs `pathway_id`, `section_id`, `lesson_id` and `content_id` as trimmed text. Returns `{'result', 'reason', 'api_detail', 'needs_re_adding'}`.

**How it removes:**
- **Only item in the lesson:** PATCHes in a placeholder (`nddwk0w`, type `Video`) in place of the item, then DELETEs the placeholder. The delete is retried up to 5 times, waiting 5, 10, 15 ... seconds.
- **Lesson has other items:** PATCHes the lesson with every other item, then re-reads the lesson to check nothing went missing. The check is repeated up to 3 times (waiting 3 and 6 seconds), because a re-read straight after a PATCH can be out of date.
- **Refused** if any other item has no ID or type (it would be lost), or if the lesson contains only copies of this item.

**Results:** `Deleted`, `Deleted - placeholder left in lesson`, `Needs attention`, `Failed`, `Skipped`. `needs_re_adding` lists anything that has to be put back.

**Uses:** `api_request`, `api_errors`.

**Watch out for:**
- The caller must do the URL safety check first (`content_url_check`).
- Rows must be processed one at a time, because several rows can touch the same lesson.
- Bulk Remove Pathway Content and Clean Up Actions both use this module, so a change here affects both tools.

**Scripts:** `content_clean_up_actions`, `delete_content_pathways`.

### `content_url_check.py`

The URL safety check used before removing content.

**Main functions:**
- `get_content_url(content_id, token_manager, base_url)` returns the URL Degreed holds for `/content/{id}` (`''` if it has none), or `None` if the request didn't return 200. A 404 also gives `None`.
- `review_url_mismatches(parent, mismatches, describe_item)` asks once whether to review the mismatches, then asks about each one. Returns `(approved, declined)`. Cancel declines everything left.

**Uses:** `api_request`.

**Scripts:** `content_clean_up_actions`, `delete_content_pathways`, `delete_content_skillplans`.

### `creation_review.py`

End-of-run prompts for the add tools, for rows held back because a section or lesson is missing.

**Main function:** `review_one_by_one(parent, items, describe_item, intro_title, intro_message, item_title, question)` returns `(approved, declined)`. No at the first question declines everything; Cancel during the review declines the current item and the rest.

**Scripts:** `add_content_pathways`, `add_content_skillplans`.

### `skill_plan_content_removal.py`

Removes one content item from a skill plan section.

**Main function:** `delete_content(fields, token_manager, base_url)`. `fields` needs `plan_id`, `section_id`, `content_id` and `content_type` as trimmed text. Returns `{'result', 'reason', 'api_status', 'api_detail'}` with `Deleted` or `Failed`.

**Behaviour:** sends DELETE to `/skill-plans/{plan}/sections/{section}/relationships/resources`. If Degreed answers 400 and the type is exactly `Video`, `Course`, `Article`, `Book` or `Event`, it tries once more with the plural lowercase form (for example `videos`).

**Uses:** `api_request`, `api_errors`.

**Watch out for:**
- The caller must do the URL safety check first (`content_url_check`).
- Bulk Remove Skill Plan Content and Clean Up Actions both use this module, so a change here affects both tools.
- The fallback is case-sensitive: `video` or `VIDEO` gets no second try.

**Scripts:** `content_clean_up_actions`, `delete_content_skillplans`.

### `user_lookup.py`

Finds Degreed user IDs from email addresses.

**Main parts:**
- `UserLookup(api_base, token_manager)` with `resolve(email)`, which returns `(user_id or None, outcome, reason)`, and `resolve_many(emails)`, which returns `(user_ids, problems)`. `user_ids` keeps input order with duplicates removed.
- `is_email(value)`: contains `@` and a `.` after it.

**Behaviour:**
- Calls `GET /users/{email}?identifier=email`, with the email encoded.
- Outcomes: `OK`, `NOT_FOUND` (Degreed answered 404) and `FAILED` (any other status, no response, or no ID in the answer).
- `OK` and `NOT_FOUND` are cached for the run, ignoring case. `FAILED` isn't cached, so a later row tries again. Safe to use from several threads.

**Uses:** `api_call`.

**Watch out for:** it assumes Degreed answers 404 for an unknown email. Any other status is reported as `FAILED` with the code, so nothing is hidden if that's wrong.

**Scripts:** `add_collaborators`, `create_pathways`, `remove_collaborator`.

### `resource_types.py`

Valid resource types and visibilities, and functions that turn what's in a file into the value Degreed expects.

| Function | Use | Podcasts sent as |
|---|---|---|
| `normalise_pathway_resource_type(raw)` | Pathways | `episodes` |
| `normalise_skill_plan_resource_type(raw)` | Skill plans (also accepts groups, pathways, users, skills and other skill plan item types) | `podcasts` |
| `normalise_resource_type(raw)` | Older general version | `podcast` becomes `episodes`, but `podcasts` stays `podcasts` |

The pathway and skill plan versions return `(value, recognised)`. Singular or plural and any case are accepted; an unrecognised type comes back lower-cased with `recognised` set to `False`, so the tool can decide what to do.

`VALID_VISIBILITIES`: public, author, group, profilevisible, unknown (lower case).

**Watch out for:** only `VALID_VISIBILITIES` and `normalise_pathway_resource_type` are used, both by Create Pathways. `normalise_resource_type` (which treats `podcast` and `podcasts` differently) and `normalise_skill_plan_resource_type` aren't used by any script or util.

**Scripts:** `create_pathways`.

### `title_match.py`

**Main function:** `normalise_title(title)` collapses repeated spaces and ignores case, so `'Getting  Started '` and `'getting started'` match. Used by the add tools to find sections and lessons by title.

**Scripts:** `add_content_pathways`, `add_content_skillplans`.

---

## Windows, input and paths

### `pick_environment.py`

**Main function:** `pick_environment(parent=None)` shows a small window with Betatest (selected by default) and Production. Returns `'betatest'`, `'prod'` or `None` if cancelled. Choosing Production asks for confirmation first.

**Uses:** `root_utils`.

**Used by:** `export_all`, `tool_setup`.

**Scripts:** none directly.

### `column_picker.py`

The window where users choose which of their columns holds each field.

**Main functions:**
- `choose_columns(parent, dataframe, fields, title="Choose Columns", intro=None)` returns `{field_key: column}` (`None` for an optional field left blank), or `None` if cancelled.
- `resolve_choices(raw_choices, fields, columns)` validates the choices. It's separate from the window so it can be tested without a display.
- `guess_column(columns, hints)` finds a likely column, ignoring case, spaces, `-` and `_`.

Each field is a dict with `key`, `label`, `hints`, and optionally `help` and `optional`. Required fields must be chosen, optional ones can be left as "(none - leave blank)", and no column can be used twice. An example value is shown next to each choice.

**Scripts:** `add_content_pathways`, `add_content_skillplans`, `delete_content_pathways`, `delete_content_skillplans`, `delete_tool`.

### `tool_setup.py`

Standard start and finish steps for a tool.

| Function | Purpose |
|---|---|
| `init_tool()` | Gets the root window, asks for the environment and looks up its API URL. Returns `(root, environment, api_base)`, or `(root, None, None)` if cancelled |
| `start_token_manager(parent, environment)` | Starts this run's token scheduler. Returns `(scheduler, token_manager)`, or `(None, None)` after showing an error |
| `stop_scheduler(scheduler)` | Stops it. Safe to call with `None` |

**Uses:** `root_utils`, `pick_environment`, plus `config` and `scheduler` (root).

**Watch out for:**
- `setup_scheduler()` creates a new scheduler every time, so always call `stop_scheduler()` in a `finally` block. Otherwise every run from the launcher leaves another refresh job running.
- `init_tool()` doesn't catch a problem reading the environment config, for example a missing `.env` key.

**Scripts:** `add_collaborators`, `add_content_pathways`, `add_content_skillplans`, `complete_patch_pathways`, `content_clean_up`, `content_clean_up_actions`, `create_pathways`, `delete_content_pathways`, `delete_content_skillplans`, `delete_tool`, `get_collaborators`, `get_content_attributes`, `get_content_locations`, `get_content_urls`, `get_groups_for_content`, `lookup_content_urls`, `manage_pathway_groups`, `remove_collaborator`.

### `root_utils.py`

**Main function:** `get_root()` returns the existing Tk root window, or creates a hidden one if there isn't one. When a tool runs from the launcher, this is the launcher's own window, so tools must never destroy it or call `quit()`.

**Used by:** `export_all`, `pick_environment`, `tool_setup`.

**Scripts:** `build_file_for_patch`, `check_urls`, `match_columns`, `match_urls_by_component_id`, `translate_ids_to_degreed`.

### `progress.py`

**Main function:** `create_progress_window(root, title="Processing", initial_text="Preparing...")` returns `(window, label, progress_bar)`: a small window with a label and a progress bar.

**Used by:** `background_job`.

**Scripts:** `check_urls`, `lookup_content_urls`.

### `requirements_popup.py`

**Main function:** `show_input_requirements(parent, tool_name=..., accepted_formats=None, required_columns=None, optional_columns=None, notes=None, output_changes=None, columns_chosen_in_tool=False)`

Shows the requirements window before the file picker: accepted formats, required and optional columns, notes, and what will be added to the output. With `columns_chosen_in_tool=True` the required items are described as fields the user will pick, rather than exact column names.

**Scripts:** 22 of the 29 scripts – every one except `content_clean_up`, `get_content`, `get_groups`, `get_pathways`, `get_skillplans`, `get_skills`, `get_users`.

### `common.py`

Small helpers.

| Function | Returns |
|---|---|
| `is_blank(value)` | `True` for `None`, NaN, or empty/whitespace text |
| `safe_str(value)` | Trimmed text, or `''` if blank |
| `optional_field(value)` | Trimmed text, or `None` if blank |
| `safe_update(window, label=None, text=None)` | Updates a progress window and ignores the error if the window was closed |

**Used by:** `row_results`.

**Scripts:** `add_collaborators`, `add_content_pathways`, `add_content_skillplans`, `build_file_for_patch`, `check_urls`, `complete_patch_pathways`, `content_clean_up`, `content_clean_up_actions`, `create_pathways`, `delete_content_pathways`, `delete_content_skillplans`, `delete_tool`, `lookup_content_urls`, `manage_pathway_groups`, `match_columns`, `match_urls_by_component_id`, `remove_collaborator`, `translate_ids_to_degreed`.

### `path_utils.py`

**Main functions:**
- `get_onedrive_path()` returns the synced toolkit folder: `C:\Users\<user>\Ericsson\Degreed Maintenance - Operations - Operations\Operations Engine (WOIP)\Degreed automations\Degreed Setup for API calls`.
- `get_shared_path()` returns the `Shared content` folder next to it.

Both raise `FileNotFoundError` if the folder isn't on this PC, for example if the SharePoint library hasn't been synced.

**Used by:** `export_all`.

**Scripts:** 23 of the 29 scripts – every one except `get_content`, `get_groups`, `get_pathways`, `get_skillplans`, `get_skills`, `get_users`.

---

## URL checking

Used by Check Content URLs. Content Clean Up imports only `login_sites` and `skip_providers` from here, so it presumably runs its checks through `check_urls` (not checked: that import isn't from `utils`). How it fits together:

1. `routing` decides which engine checks each URL and which site profile applies.
2. `engine_httpx` (plain requests) or `engine_async` (Chrome) loads the URL.
3. `classification` decides the flag using the site profile from `site_profiles`.
4. `login_sites` lists the sites whose login pages open at the start of a run.

### `routing.py`

**Main functions:**

| Function | Purpose |
|---|---|
| `classify(url)` | Engine for a URL: `httpx`, `chromium` (separate Chrome window) or `browser` (your real Chrome) |
| `profile_key(url)` | The `site_profiles` key for a URL, or `_default` |
| `domain_key(url)` | Lane name used to limit how many URLs per site run at once |
| `concurrency_for(dkey, engine)` / `delay_for(dkey, engine)` | Per-site limits, falling back to engine defaults |
| `is_unknown_domain(url)` | `True` when a URL matches no route and no profile |

**How the engine is chosen (first match wins):**
1. Explicit rules: SharePoint, `internal.ericsson.com`, Power Apps, any host containing `ericsson`, Performance Manager and Percipio go to `browser`. `app.pluralsight` goes to `httpx`; other Pluralsight hosts go to `browser`.
2. `HTTPX_HOST_FRAGMENTS` go to `httpx`.
3. `CHROMIUM_HOST_FRAGMENTS` (including YouTube) go to `chromium`.
4. A URL with a site profile but no route goes to `browser`.
5. Anything else goes to `httpx`.

**Limits:** `DOMAIN_CONCURRENCY` and `DOMAIN_DELAY`. Defaults are 8 at a time with 1.5 s gaps for httpx, 3 and 1.2 s for chromium, and 4 and 1.5 s for browser.

**Used by:** `engine_httpx`, `engine_async`.

**Watch out for:**
- To give a site its own profile, add it to `PROFILE_FRAGMENTS` here **and** to `SITE_PROFILES` in `site_profiles.py`. The keys must match.
- Any host containing `ericsson` goes to real Chrome, so new Ericsson sites don't need their own rule.

**Scripts:** `check_urls`.

### `engine_httpx.py`

Checks URLs with plain HTTP requests, without a browser.

**Main function:** `run_httpx_engine(urls, on_result, pause_event, stop_event, should_skip=None, transport=None)`

**Behaviour:**
- Follows redirects, uses a Chrome user agent and a 15-second timeout.
- Reads the headers first. A file sent as an attachment is `OK` without downloading it, and only HTML bodies are read.
- Timeouts and dropped connections are retried once after 3 seconds. Invalid URLs aren't retried.
- Supports Pause and Stop. `should_skip(url)` lets the caller hold URLs back (no result is reported for them).

**Uses:** `classification`, `routing`, `site_profiles`.

**Scripts:** `check_urls`.

### `engine_async.py`

Checks URLs in Chrome with Playwright.

**Main function:** `run_chromium_engine(urls, on_result, pause_event, stop_event, auth_wall_event, cdp_endpoint=None, user_data_dir=None, headless=False, global_concurrency=5, should_skip=None)`

**Behaviour:**
- With `cdp_endpoint` it connects to your real Chrome (`browser`). Otherwise it launches installed Chrome with its own profile in `user_data_dir` (`chromium`).
- URLs are grouped into one lane per site, each with its own limit, and at most 5 pages are open at once across all lanes.
- Downloads are cancelled straight away and count as `OK`. Nothing is kept.
- An `AUTH_WALL` result sets `auth_wall_event`; the caller decides what a run of them means.

**Uses:** `classification`, `routing`, `site_profiles`.

**Watch out for:** `user_data_dir` is required when `cdp_endpoint` isn't given.

**Scripts:** `check_urls`.

### `classification.py`

Decides the flag for a checked URL: `OK`, `DEAD`, `REMOVED`, `NO_ACCESS`, `AUTH_WALL` or `CHECK_MANUAL`. (`ERROR` is set by the engines.)

**Main functions:**
- `classify_rendered(page, profile, status, final_url, content_type="")` is for Chrome. It waits for the page to reach a clear state, in this order: rate limit; login page (after giving SSO time to redirect); 404/410; a direct file; then the profile's removed, no-access and content signals. Removed wins over content. After that come text fallbacks, other 4xx/5xx statuses, viewer shells and the profile's `probe_js`. Anything still unclear is `CHECK_MANUAL`.
- `classify_httpx(profile, status, final_url, text, content_type)` is for httpx. It is phrase-based only, because there's no rendered page. A 403, rate limit, or empty/JS-only page gives `CHECK_MANUAL`.

All phrase comparisons ignore case.

**Uses:** `site_profiles`.

**Used by:** `engine_httpx`, `engine_async`.

**Scripts:** none directly.

### `site_profiles.py`

Per-site settings that tell `classification` what removed, no-access and real-content pages look like.

**Main functions:** `get_profile(key)` (falls back to the default profile) and `is_http_status_dump(text)`.

**Profile fields:**

| Field | Meaning |
|---|---|
| `content_selectors` / `content_phrases` | Signs of real content |
| `unavailable_phrases` / `unavailable_class_prefix` | Signs the content was removed (`REMOVED`) |
| `no_access_phrases` / `no_access_selectors` | Signs of no access (`NO_ACCESS`) |
| `weak_removed_phrases` / `ambiguous_phrases` | Give `CHECK_MANUAL` |
| `loader_prefix` | Means the page is still loading, so keep waiting |
| `auth_wall_fragments` | URL text that means a login page |
| `viewer_shell_markers` | An embedded file viewer loaded (`OK`) |
| `content_overrides_no_access_phrases` | Visible content beats a phrase-only no-access match (used for Degreed) |
| `probe_js` | Script that reads page data directly (used for SharePoint) |
| `nav_timeout` / `render_timeout` | Milliseconds to load and to settle |

**Fully defined profiles:** `percipio`, `sharepoint`, `youtube`, `erilink`, `degreed`, `forms.office`. The rest are stubs that behave like the default until they are filled in.

**Used by:** `classification`, `engine_httpx`, `engine_async`.

**Watch out for:**
- A new profile also needs an entry in `routing.PROFILE_FRAGMENTS`.
- `broken_dump_phrases` is defined but not used. Raw status pages are caught by `is_http_status_dump` instead.

**Scripts:** none directly.

### `login_sites.py`

The list of sites whose login pages open at the start of a URL check. How to fill it in is in the user guide (**Setting up login sites and skipped providers**).

**Main functions:**
- `configured_sites(sites=None)` returns the sites with a `login_url` filled in.
- `site_for_url(url, sites)` returns the name of the first site whose fragment is in the URL.
- `sites_for_urls(urls, sites)` returns the sites that have at least one of the URLs, in list order.
- `get_site(name, sites)` returns a site by name.

**Scripts:** `check_urls`, `content_clean_up`.

### `skip_providers.py`

The providers whose content Content Clean Up doesn't URL-check. How to edit the list is in the user guide (**Setting up login sites and skipped providers**).

**Main functions:**
- `is_skipped_provider(provider, skip_list=None)` returns `True` if the provider is on the list. Blank providers are never skipped.
- `normalise_provider(name)` gives the comparison key (trimmed, ignoring case).

**Scripts:** `content_clean_up`.

---

## Status

**Covered (32 of 33):** every util except `__init__.py`, which marks `utils` as a package and normally holds no code.

**Removed as leftovers:** `fetch_export.py`, `file_io.py`, `login_profile.py`.
