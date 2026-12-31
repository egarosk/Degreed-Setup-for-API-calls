# Content Clean Up Guide

How to find broken content in pathways and skill plans, remove the content or hide the pathway or skill plan, and then tell the collaborators what was changed.

The process uses two toolkit tools and two Power Automate flows:

| Step | What | Changes Degreed? |
|---|---|---|
| 1 | **-Pathway/Skill Plan Content Clean Up-** (`content_clean_up.py`) finds broken content and builds the emailing file | No |
| 2 | **-Pathway/Skill Plan Content Clean Up Actions-** (`content_clean_up_actions.py`) removes the content or hides the pathway or skill plan | **Yes** |
| 3 | **Power Automate** (**MessagePathwayOwners** or **MessageSkillPlanOwners**) emails the collaborators about the changes | No |

The emails tell collaborators the changes **have been made**, so they are sent last.

Pathways and skill plans are done separately. Each one has its own cycle, emailing file, master file and flow.

## Contents

1. [Before you start](#before-you-start)
2. [How a cycle works](#how-a-cycle-works)
3. [Step 1: Find broken content](#step-1-find-broken-content)
4. [Step 2: Remove or hide](#step-2-remove-or-hide)
5. [Step 3: Email the collaborators](#step-3-email-the-collaborators)
6. [Next chunk and finishing the cycle](#next-chunk-and-finishing-the-cycle)
7. [Setting up the flows](#setting-up-the-flows)

---

## Before you start

- Complete the setup in **README Setup.md** and open the toolkit with the launcher.
- Google Chrome must be installed, because the URL checks use it.
- **Set up login sites** in `utils/login_sites.py` for every site you can sign in to. A login page from a site that isn't set up is recorded as `AUTH_WALL`, which puts that pathway or skill plan on the list to be hidden. See **Setting up login sites and skipped providers** in **TOOLKIT_USER_GUIDE.md**.
- Check the provider list in `utils/skip_providers.py`. Content from these providers isn't URL-checked and never goes into the emailing file.
- You must be added as a run-only user on both Power Automate flows. See [Setting up the flows](#setting-up-the-flows).
- Test the whole process in `betatest` before using `prod`.

---

## How a cycle works

A **cycle** is one complete pass through **all** pathways or **all** skill plans. Because there is too much content to check in one go, a cycle is split into **chunks**.

- Starting a cycle fetches the full list of pathways or skill plans. At the start you choose which visibility, AllEricsson and content type values to check. This choice applies to the whole cycle.
- Each run of the tool does **one chunk**. You enter how many URL checks to do, for example 5000. Whole pathways or skill plans are added until that number is reached, so a chunk can go slightly over.
- URLs already checked earlier in the cycle are reused and don't count towards the chunk size.
- Each chunk goes through all three steps before the next chunk is run, because the next chunk overwrites the emailing file.

---

## Step 1: Find broken content

1. In the launcher, choose **-Pathway/Skill Plan Content Clean Up-**.
2. Choose the environment.
3. Choose Pathways or Skill Plans.
4. If it's the first run of a cycle, choose what to check (visibility, AllEricsson and content type).
5. Enter the chunk size.
6. Sign in to the login pages that open, then click OK.
7. Wait for the summary.

If a run stops part way, run the tool again and it carries on from where it stopped.

Nothing is changed in Degreed during this step.

**What it produces:**

| File | Contents |
|---|---|
| `For Emailing\Pathways_For_Emailing.xlsx` or `Skill_Plans_For_Emailing.xlsx` | The broken items from this chunk only, one row per collaborator. **Overwritten** every chunk. Used in Steps 2 and 3 |
| `outputs\Content_Clean_Up_<Pathways/Skill_Plans>_Master_<cycle start>.xlsx` | Every row from every finished chunk in the cycle, including content that was fine or skipped. Added to after each chunk |
| `outputs\Content Clean Up\<environment>_<Pathways/Skill Plans>\` | The cycle's saved progress. Don't edit these files |

The `issue` column says what was found and `planned_change` says what Step 2 will do:

| Issue | Planned change |
|---|---|
| `DEAD`, `ERROR`, `REMOVED`, `NOT_FOUND` | Removal of content |
| `AUTH_WALL`, `NO_ACCESS` | Visibility of pathway / skill plan limited |

What each flag means is in **URL check flags** in **TOOLKIT_USER_GUIDE.md**.

Open the emailing file and check the rows look right before going on to Step 2.

---

## Step 2: Remove or hide

This step changes live content in the environment you choose. The tool can't undo it.

1. In the launcher, choose **-Pathway/Skill Plan Content Clean Up Actions-**.
2. Choose the **same environment** as Step 1.
3. Choose the action:
   - **Delete content from Pathways** or **Delete content from Skill Plans** for rows marked for removal.
   - **Hide Pathways** or **Hide Skill Plans** for rows marked for limited visibility.
4. Choose the emailing file. The file picker opens in the `For Emailing` folder.
5. Choose **only the flagged rows**. (Every row is for ad hoc files that don't have an `issue` column.)
6. Confirm and wait for the summary.

Run it once for the delete action and once for the hide action, so both kinds of row are dealt with.

**What happens:**

- **Deletes:** each item is removed once, even though the file has a row for each collaborator. The result is written to all its rows. Before removing anything, the tool checks the item's URL in Degreed still matches the URL in the file, the same check the Bulk Remove tools use. Content that no longer exists in Degreed (`NOT_FOUND`) is removed without this check.
- **Hide:** each pathway or skill plan is set to **ProfileVisible** once, if any of its rows is in scope.

**Results:** `SUCCESS`, `PARTIAL` (removed, but a placeholder was left in the lesson), `FAILED`, `SKIPPED`, `NOT_PROCESSED`. Pathway deletes also add `removal_outcome` and `needs_re_adding`; skill plan deletes add `removal_outcome` and `content_type_sent`.

**Check the results before Step 3.** The emails list every row in the emailing file as a change that has been made, whatever its result here. Sort out anything that didn't succeed before sending.

---

## Step 3: Email the collaborators

| Working on | Flow | Reads |
|---|---|---|
| Pathways | **MessagePathwayOwners** | `For Emailing/Pathways_For_Emailing.xlsx` |
| Skill Plans | **MessageSkillPlanOwners** | `For Emailing/Skill_Plans_For_Emailing.xlsx` |

Both files are in `Operations Engine (WOIP)/Degreed automations/Degreed Setup for API calls/For Emailing` on the **Degreed Change and maintenance – Operations** SharePoint site. This is the same `For Emailing` folder the toolkit saves to.

1. Make sure OneDrive has finished syncing the emailing file, so the flow reads the latest version.
2. In Power Automate, open the flow and click **Run**, then **Run flow**.
3. Wait for the Teams message from Flow bot saying all emails have been sent. It goes to Oliver.

**What the flow sends:**

- **One email per collaborator**, from Oliver's address, with replies going to Oliver. The subject is "Updates to content in your Degreed Pathways" (or "Skill Plans").
- The email explains that broken links have been removed and that, where content isn't open to the same audience, visibility has been limited to collaborators. It notes that empty sections no longer show in the standard view.
- It includes a table of that collaborator's items: **Pathway Name** (or **Plan Name**), the **URL**, **Content Name** and **Change Made**.
- **Rows with no collaborator** are sent to Oliver in one separate email, so he has a record of those changes.

**Columns the flows use:** `parent_title`, `parent_degreed_url`, `content_title`, `collaborator` and `planned_change`. If any of these are renamed in the Python, the flows must be updated to match.

---

## Next chunk and finishing the cycle

- Once Step 3 is done for a chunk, run Step 1 again for the next chunk, then repeat Steps 2 and 3.
- When every pathway or skill plan has been checked, the cycle is finished. The master file holds the results of the whole cycle.
- Starting a **new** cycle deletes the old cycle's saved progress. Master files are kept.

---

## Setting up the flows

This is done once, and again whenever the connections need changing. Both flows should run on **Oliver's connections**, so the emails are sent from his own Outlook and the flows keep working whoever runs them.

A connection is signed in as one person, so **Oliver has to do steps 2 and 3 himself**, signed in to Power Automate as himself. Nobody else can create a connection for him.

Do all of these steps for **MessagePathwayOwners** and for **MessageSkillPlanOwners**.

**1. Make Oliver an owner** (any current owner can do this)

1. In Power Automate, open the flow's details page.
2. On the **Owners** card, click **Edit**, add Oliver and save.

Changing the main **Owner** needs an environment admin, so adding Oliver as a co-owner is enough here. If the owner leaves, ask the admin to change the owner to Oliver.

**2. Use Oliver's connections in the flow**

1. Open the flow and click **Edit**.
2. The flow uses four connections: **SharePoint**, **Excel Online (Business)**, **Office 365 Outlook** and **Microsoft Teams**. For each one, choose Oliver's connection, or add a new connection and sign in.
3. Click **Save**.

**3. Make everyone who runs the flow use Oliver's connections**

1. On the flow's details page, click **Edit** on the **Run only users** card.
2. Add the people who run the clean up.
3. Under **Connections Used**, change each connection from **Provided by run-only user** to **Use this connection** (Oliver's).
4. Click **Save**.

Anyone added as a run-only user can start the flow, and it then acts with Oliver's access to SharePoint, Excel, Outlook and Teams. Only add the people who run the clean up.

**If a connection stops working** (for example after a password change), Oliver opens the flow, signs the connection in again or picks a new one, and checks the **Run only users** settings are still **Use this connection**.
