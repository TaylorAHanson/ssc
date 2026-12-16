# Workflows, tools and knowledge

The Control Tower pages let Super, Application and Governance Admins decide what the
assistant can do, which approvals each request needs, and what the assistant
knows. None of it needs code or a redeploy.

## Workflow Studio

**Workflow Studio** is where you define what happens when someone makes a
request. A workflow has two parts:

- **Details & instructions**: what the request is for and the instructions the
  assistant follows when someone asks for it, such as which details to collect.
- **Workflow graph**: the steps it runs, in order. A step is either an
  approval the request waits for, such as a manager or data owner, or an
  action, such as creating a schema or recording an access change.

Each published workflow becomes something the assistant can do. People can
then ask for it in chat.

The **data issue** workflow is what **Report data issue** in Discover starts:
it emails the data governance group, then waits as a manual task for someone to
look into the problem. Edit it here to change who is emailed (add a recipient
to the email step), who gets the task, or how many days it has. The report text
and the data's owner are filled in for you.

### Create or edit a workflow

- **Build with assistant** lets you describe the workflow in plain language.
  The assistant drafts the graph, the instructions and a few test cases, and
  you edit from there. With a workflow open, the button reads **Edit with
  assistant** and works on that workflow.
- **New workflow** starts from an empty form, if you'd rather build it
  yourself.
- **Duplicate** copies an existing workflow as a new draft.

Select **Save** to keep your changes as a draft. A draft doesn't affect any
real request.

### Check it before you publish

On the **Workflow graph** tab:

- **Validate** checks the structure: that every approval type and action is
  real and every value is well formed.
- **Evaluate** scores the workflow for risk and completeness, and lists what
  to fix.
- **Test** runs a dry run against a sample request. It shows which approvals
  would be granted automatically and exactly what each step would receive,
  without running anything.

The **Tests** tab holds saved test cases you can run again whenever the
workflow changes.

### Publish, turn off and roll back

- **Publish** makes the workflow live. You see a summary of its approvals and
  the changes it can make before you confirm. **Unpublish** takes it offline.
- **Turn off** takes a workflow away from the assistant without changing it,
  and **Turn on** brings it back. While it's off, the assistant doesn't list it,
  can't read its instructions even if someone names it, and can't submit a
  request with it. If you turn off every workflow, the assistant offers none.
- **History** lists earlier published versions. Restoring one creates a new
  draft, so nothing changes until you publish again.
- **Delete** removes the workflow.

### Move workflows between environments

Use **Export** to download workflows as a file, and **Import** in another
environment to load them. Some environments, typically production, lock
authoring: Workflow Studio shows a banner, and the only way to change
workflows there is to import ones you've built and tested elsewhere. You can
still turn individual workflows on or off.

An import copies each workflow's on/off switch too, so a workflow turned off in
the source environment is turned off where you import it, and one turned on is
turned on. The import result lists every workflow whose switch it changed. If
you turned one off here on purpose, for example to stop it in production, check
that list and turn it off again. A file exported before this change has no
switches and leaves them as they are.

The [Workflow administration](../../PLATFORM_ADMINISTRATION.md) reference covers
the authoring loop, versioning and environment promotion in more depth.

## Tool Registry

**Tool Registry** is the catalog of every action the assistant and workflows
can use. For each tool you choose:

- where it's available: in the main assistant chat, to the workflow authoring
  assistant, or as a building block inside workflows;
- which roles may use it;
- whose identity it runs as: the app's own service principal, or the person
  making the request.

Tools are grouped by what they're for, such as **Data & catalog**,
**Access & identity** or **GitHub**, and tools from a connected MCP server are
grouped under that server. Sections start collapsed, each showing how many
tools it holds and how many are on for the main assistant; select one to open
it. **Expand all** and **Collapse all** open or close every section, and the
page remembers which you left open. Searching or filtering, including by
**category**, opens every section that has a match.

**Enabled** is the master switch. Turning it off also clears the tool's
**Main Agent**, **Workflow Agent**, **Used in Workflows** and **MCP** boxes, so
the row no longer looks available somewhere it isn't. Turning it back on
leaves those boxes clear for you to tick the ones you want.

Governance Admins see the registry read-only; changing it, syncing tools and
adding MCP sources need the Super or Application Admin role.

Three tools always keep a role restriction, because they read data as the app
or make requests from the app's own network: contract drafting, data product
drafting and the URL reachability check. If one is set to all roles, the next
sync restricts it to its default roles again. You can still choose different
roles for them.

**Sync Local Tools** refreshes the list with the tools built into
{{brand_name}}. You can also connect tools from other servers.

### Moving tool settings between environments

**Export** downloads a file with every tool's settings: where it's available,
its roles, identity, mutating flag and success check, plus your MCP sources.
In the other environment, select **Import**, paste the file or select
**Load file**, and select **Preview** to see each setting that would change.
**Import** then applies them.

- Tools are matched by name, and MCP tools by their source's name too. A tool
  the environment doesn't have is listed as skipped. Nothing is ever deleted.
- A missing MCP source is created. An existing one keeps its own server
  address, since that usually differs between environments. Its tools appear
  after you sync it, so sync the source and import again to apply their
  settings.
- If any entry in the file is invalid, nothing is changed and the problems are
  listed.

Anyone who can see the registry can export it; importing needs the Super or
Application Admin role.

## Context Catalog

The **Context Catalog** holds the house rules and reference material the
assistant reads, such as internal processes and standards. Good content here
steers people toward the right choice before a request ever reaches an
approver.

- Organize content into domains. Select **Add** to create one.
- Write documents in Markdown, or upload Word, PowerPoint or PDF files.
  Published documents become searchable by the assistant.
- Use the **Test retrieval** box to search the catalog the way the assistant
  would, to check it finds the right passage.
- **Export** and **Import** move the catalog between environments.

### How search works

The assistant finds passages by **words** and by **meaning**. A question like
"how expensive can tools get" finds a document about purchase approval limits
even though they share no words, and a search for an exact term still finds the
passage that contains it. Results from both are combined, and each result in
**Test retrieval** says whether it matched by keyword, by meaning or both.

- **A new or edited document is searchable by words at once.** Searching by
  meaning follows within about half a minute, once the document's passages have
  been processed. Only the passages you changed are processed again.
- **If searching by meaning isn't available, nothing breaks.** The assistant
  falls back to words only, the way search worked before. That happens when the
  database doesn't support it (a local SQLite database, or a Postgres database
  without the `vector` extension), when the embedding model can't be reached,
  or when you switch it off.
- **See which mode you're in.** The line under the **Test retrieval** box says
  whether search uses words only or words and meaning, and how many passages
  have been processed. When it's words only, it says why. It also shows the
  embedding model's last error, if there was one.
- **Change it** under **Admin → Settings → Context Catalog → Search**: turn
  semantic search on or off and choose the embedding model. The model must
  return 1024-dimension vectors, and the app's service principal must be
  allowed to use it. Changing the model reprocesses the whole catalog in
  the background while search keeps working by words.

### Keeping documents current

Every document has an **owner**, the person responsible for keeping it
accurate. It starts as whoever created the document; change it in the
**Owner (email)** box in the document editor. A document with no owner falls
back to its domain's primary owner for reminders.

- The document list shows each document's owner and how long ago it was last
  updated. Sort it by last updated, title or owner, or filter it by owner (or
  **No owner**).
- A published document is marked **Stale** when nobody has edited it or marked
  it reviewed within the stale threshold (90 days unless changed). Only
  changes to the title, body, link or type count as an edit. The assistant
  reading a document doesn't, and neither do changes to the status or owner.
- A published document that no one has ever marked reviewed is marked
  **Never reviewed**, however new it is.
- If a stale or never-reviewed document is still accurate, open it and select
  **Mark reviewed**. That restarts its clock without changing the content.
- **Needs review**, above the domain tree, filters the
  whole catalog to the published documents that are stale or never reviewed.
  Its badge shows how many there are. While it's on, the domain tree shows only
  the domains that hold one (and the domains above them), each with its count,
  and each domain's list shows only those documents. Select it again to show
  everything. Drafts are never included, and AI review grades don't affect it.
- **Assigned to me**, next to **Needs review**, filters the whole catalog to
  the documents you're responsible for: the ones you own, plus documents with
  no owner in domains where you're the primary owner. Its badge shows how many
  there are, drafts included. Turn on both filters to see only your documents
  that need review.
- Change the threshold under **Admin → Settings → Context Catalog**.

### AI review

An AI reviewer can read a document the way someone new to Databricks would,
and tell you what to fix. It grades the document from 1 to 5 on five
measures, with a reason for each:

- **Completeness**: does it cover what someone needs, or leave steps, links,
  prerequisites or contacts out?
- **Newcomer clarity**: would someone new to the platform and to your
  organization follow it, or does it assume jargon and context they don't
  have?
- **Accuracy**: is it consistent with Confluence and with the rest of the
  catalog?
- **Actionability**: does it say exactly what to do next and who to ask?
- **Findability**: would the title, tags and headings match how a newcomer
  searches?

The scores add up to an overall score out of 100 and a letter grade, shown
next to each document in the list. Hover over the grade for details. A faded
grade means the document has been edited since it was reviewed.

To review one document, open it and select **Review** in the **AI review**
box under the editor. To review the whole catalog, select **Review all** at
the top of the page. **Review all** skips documents that haven't changed
since their last review, and the button shows its progress. A review usually
takes a minute or two per document, and you can leave the page while it
runs.

A finished review shows:

- **Recommendations**, most important first. Each one quotes the passage it
  refers to and says what to change.
- **Suggested owners**, when the document has no owner. Each suggestion says
  why the person fits, such as owning the domain or a Confluence page on the
  topic. Select **Set as owner** to assign one.
- **Related sources** in Confluence or the catalog that the reviewer checked
  against, marked as overlapping, conflicting, newer or the source.
- **Proposed changes**: a cleaned-up rewrite of the document, plus a better
  title and tags where useful. The rewrite keeps every fact from the original
  and marks missing information with `[TODO: ...]` instead of inventing it.
  It starts rolled up to one line that says what would change; select it to
  show the rewrite. Compare it with the original under **Changes** or
  **Full diff**, or read it under **Preview**.

Nothing changes until you choose. Tick the parts you want and select
**Apply selected** to save them, or **Edit before saving** to copy them into
the editor and adjust them first. If the document was edited after the
review, review it again before applying.

The reviewer reads Confluence as you, so it only sees pages you can see.
Before your first review, sign in to Atlassian once on the Confluence
connection in Databricks (your platform administrator can tell you which
one). If Confluence isn't connected or can't be reached, the review still
runs against the catalog alone, and a note in the review says why and how to
fix it. The reviewer's instructions, model and limits are under
**Admin → Settings → Context Catalog → AI review**.

### Teams reminders

{{brand_name}} can post a weekly message to a Microsoft Teams channel that
lists the stale published documents, grouped by owner. Each owner is
@mentioned once, and each document links straight to its editor.

1. Ask your platform administrator to connect a Teams channel (see
   *Platform Administration*).
2. Select **Reminders** at the top of the Context Catalog. The panel shows
   whether a channel is connected, the schedule, the documents due a reminder,
   and the last run. Select **Send test message** to check the channel works.
3. Turn on **Send stale-document reminders** under **Admin → Settings →
   Context Catalog**, where you also set the schedule, how often the same
   document can be reminded about again, and how many documents to list per
   owner.

**Run now** in the panel sends reminders straight away, even with scheduled
reminders turned off. A document isn't reminded about again until the
re-notify interval passes, it's edited, or it's marked reviewed. The links
in each message point at this app's own address, which is filled in
automatically when the app is deployed; you don't need to set it.

**Request review from owners** in the panel asks owners to review every
published document that is stale **or has never been marked reviewed**, using
the same Teams message. Use it after assigning owners for the first time: new
documents aren't stale yet, so scheduled reminders and **Run now** wouldn't
include them. Documents reminded within the re-notify interval are skipped.
Each owner's list is capped at the per-owner limit, so for a large first
round, select it again to send the rest.

To ask about one document, open it and select **Request update** next to
**Mark reviewed**. It posts a message mentioning that document's owner (or its
domain's primary owner) straight away, whether or not the document is stale
and even if it was reminded recently.

### Keeping the catalog in Git

Your platform administrator can connect the catalog to a GitHub repository.
Each environment then keeps its catalog in its own branch, so every change
has a history and can be reviewed and promoted with pull requests. In the
repository, each domain is a folder and each document is a Markdown file
named after its title. Uploaded Word, PowerPoint and PDF files are stored as
the text {{brand_name}} extracted from them.

- **Saving in {{brand_name}}** commits the change to the environment's branch
  within a few seconds, with you as the author. If GitHub can't be reached,
  your save still goes through and is committed once the connection is back.
- **Changes merged in Git** appear in {{brand_name}} on a schedule (every 15
  minutes unless changed). Select **Sync from Git** in the **Git sync** bar
  to bring them in straight away.
- If the same document was changed in {{brand_name}} and in Git since the
  last sync, the version saved in {{brand_name}} wins. The other version stays
  in the branch's history, and the file is listed under **Recent conflicts**.
- Expand the **Git sync** bar to see the branch, the last commit, the last
  import, changes still waiting to be committed, any error, and files that
  couldn't be imported (for example because of a typo in their front matter).

Some environments only *read* a branch. Staging, for example, shows exactly
what production's branch holds, so any change made in staging itself is
replaced at the next sync.

When **Allow editing in the app** is turned off under **Admin → Settings →
Context Catalog**, the catalog becomes read-only in that environment. A banner
links to the branch, and changes are made there through pull requests.
**Sync from Git** keeps working.

## Training Studio

**Training Studio** is where you author the learning tracks and courses people
see on the **Training** page, upload their media, and see how much each one is
used. Completions from another learning system can be uploaded with
**Academy CSV** here, or under **Admin → Settings → Training**, which also
shows how many rows were skipped or failed.

### Linking courses to Databricks Academy

{{brand_name}} keeps a copy of the public Databricks Academy course catalog,
refreshed nightly. The bar at the top of Training Studio shows when it last
synced; select **Sync Academy catalog** to refresh it now.

- When adding or editing a course, search **Pick from Academy** and choose a
  course. Its title, code, link, type and duration are filled in, and the
  course is *linked*: from then on, every sync keeps the code, link, type and
  duration current. The title also follows Academy unless you change it.
- When Academy replaces a course with a new version, linked courses move to
  the new version automatically. A linked course Academy no longer lists, with
  no newer version, is marked **Retired** and keeps its last details.
- Courses that aren't linked are listed under the sync bar with a suggested
  match where one is found (same code, a newer version of the same course, or
  a closely matching title). Open the list, check each match, and select
  **Link**, or **Link all suggested**. Courses with no match can be linked by
  hand with **Pick from Academy**, or left as custom courses.
- Workflow steps that require a course accept a completion of any version or
  delivery of that course. A step written against an older course code still
  passes for someone who completed the current version.

The catalog address, sync schedule and course languages are under
**Admin → Settings → Training**.

## Preview Features

**Preview Features** lists the Databricks Beta, Public Preview and visible
Private Preview features available in your workspaces (those under **Admin → Settings → Service Principals → Workspaces**), refreshed daily.
**Account previews** and **Workspace previews** are on separate tabs.

- Select **Request** to ask for a preview to be turned on in one or more
  workspaces, or **Request turn off** to switch one off. Both go through
  approval.
- After approval, workspace previews are turned on automatically and checked.
  Account previews, and any change that couldn't be made automatically, become
  a task for a person to complete.
- **Add feature** adds a preview that Databricks hasn't listed yet, such as one
  your account team is enabling for you.

Who approves these requests is set on the Preview Feature Request workflow in
Workflow Studio.
