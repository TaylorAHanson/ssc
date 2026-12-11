# Settings, features and access

Super Admins and Application Admins configure {{brand_name}} under
**Admin → Settings**, without a
redeploy. This page explains how the settings are organized and covers the
ones you're most likely to change.

## How Settings works

The settings menu on the left is organized like the sidebar: **General**,
**Discover & Request**, **Requests & Approvals**, **Learn & Share**, **Watch
Tower**, **Control Tower** and **Platform**. Each page starts with a short
description of what it controls. The page you're on is part of the address, so
refreshing keeps you there, **Back** returns to the page before, and you can
bookmark or share a link to a page, such as
`/admin/settings?group=links-and-embedded-apps`. The sections that match a
sidebar section take its name and order, so if you rename or reorder the
sidebar under [Sidebar](#sidebar), this menu changes to match.

- Change as many values as you like, then select **Save**. The button shows
  how many changes you're saving. **Discard** throws them away.
- Saved changes are live straight away. Some take effect the next time people
  load a page.
- Settings for a capability that's switched off are folded away under
  **Inactive settings**, with a link to turn it on. The page itself is marked
  **Off** in the settings menu.
- **Platform → Infrastructure** shows settings that are managed by your
  deployment configuration. They're there for reference, and only change on a
  redeploy.

## Appearance

**General → Appearance** controls how the app presents itself:

- **Brand name**, **Short name** and **Logo**. The brand name is used
  throughout the app, including this guide. For the logo, choose **Upload
  file** to add an SVG, PNG, JPEG or WebP image of up to 256 KB, or paste the
  address of an image hosted elsewhere. An uploaded logo is saved with the
  settings, so it stays in place across redeploys. The logo also becomes the
  browser tab icon. Emails show the logo only when it is a hosted address,
  because most mail apps block images embedded in the message.
- **Logo position**: where the sidebar shows the logo. **above** stacks it
  over the brand name, which suits a wide wordmark. **left** puts it beside
  the name on one line, which suits a square icon.
- The colors: primary, secondary, sidebar, and the colors used for
  information, alerts, warnings and success.
- The **System banner**: a message shown across the top of every page. Turn on
  **Show banner**, pick a **Banner style** and write the **Banner message**.
  Use it for planned maintenance or important announcements.

## Features & Navigation

**General → Features & Navigation** lists every capability in one place,
grouped like the sidebar. Each capability has one main switch. Underneath it,
you can show or hide the sidebar pages it owns.

- Turning a capability off disables it completely: its pages, its background
  jobs and the assistant's tools for it. It also disappears from the sidebar.
- Capabilities marked **Sidebar only** just show or hide a page. Hiding one
  removes it from the menu, but the page still works if someone has a link to
  it.
- New capabilities appear automatically under **Other**.

For example, to hide this guide, switch off **Guide** under **Learn & Share**.
That removes it from the account menu and removes the help links that point to
it from other pages.

## Sidebar

**General → Sidebar** controls how the left navigation is laid out: its
sections, which pages sit in each and in what order, and what each section and
page is called. Until you change it, the sidebar looks as it always has.

- Type a new name over a section or page to rename it. Leave a page's name
  blank to go back to its original name, which is shown under the box once you
  change it.
- Use the arrows to move a section or a page up or down, and the menu next to
  a page to move it to another section.
- The **Embedded apps** row marks where, in its section, the apps from
  **Links & Embedded Apps** whose **Sidebar section** names that section appear.
  It starts at the top of **Data & AI**. Apps that name another section go at
  the end of it.
- **Add section** creates an empty section; move pages into it. A section can
  only be removed once it's empty, and an empty section isn't shown in the
  sidebar.
- **Reset to default** puts every section and page back where it started, with
  its original name. Select **Save** to apply it.

Moving or renaming a page doesn't change who can see it. Each page still
follows its switch in [Features & Navigation](#features--navigation) and its
own role check, so a page marked **Hidden in Features & Navigation** stays
hidden wherever you put it.

The names flow through to these settings too. Renaming a sidebar section
renames the matching section of the settings menu. Renaming a page renames its
settings page and its row in Features & Navigation (for example, renaming
**Discover** renames the **Discover** settings page), and moving a page moves
its settings page to the matching section. Embedded apps are placed by the
**Sidebar section** you give each one under **Links & Embedded Apps**, which
can be a section's current name or its original one.

## Role Mappings

**General → Role Mappings** controls who holds which role. A mapping links a
group, role or user in Databricks to a role in {{brand_name}}. Someone with
several roles gets everything each of them allows.

| Role | What it's for |
|---|---|
| **Super Admin** | Everything except other people's approvals. The only role that changes role mappings. Sees every approval, but approves only the ones addressed to it, unless [break-glass](#approvals) is turned on. |
| **Application Admin** | Runs the app: settings, the Admin pages, the Tool Registry, Workflow Studio, Edit & Restart, and Application Admin approvals that don't name another approver. Doesn't hold governance or security permissions. This role used to be called Platform Admin. |
| **Governance Admin** | The governance tools in Watch Tower, Access Rules administration, Governance Admin approvals and the assistant's contract and data product drafting tools. |
| **Security Admin** | Security Admin approvals. |
| **Ops Admin** | Operations: sees every request and delegation, watches OmniGuard runs and clears stuck ones, and uses the workspace diagnostics tools, including the URL reachability check. |
| **User** | Self-service: asking the assistant, filing and tracking your own requests. |

The assistant no longer has its own cost, audit-log or privilege-audit tools.
Cost and usage analysis, audit-log investigations and Unity Catalog-wide access
audits are better done in Databricks Genie Code, which runs as you in your
workspace; ask the assistant and it gives you a prompt to start from. See
[Work that happens in Databricks](../using-the-assistant.md#work-that-happens-in-databricks).

A new deployment starts with one mapping: the person who created the app is
**Super Admin**. To make someone else the first Super Admin (for example when a
pipeline's service principal deploys the app), set `PLATFORM_ADMIN_EMAIL` in
the app's environment before its first start. Every other mapping is yours to
add. A mapping you delete stays deleted. The only exception is the owner, who
is added back if no Super Admin is left, so the app can't be locked out.

Below the mappings, **Roles** lists each role with the groups and people mapped
to it.

To add a mapping, select **Add Mapping**, enter the **External Identity
(SCIM)** exactly as it's named in Databricks (a group name, role or user
email), and pick the **Internal Role**. Everyone in that group gets the role.
Someone whose groups, roles and email match no mapping gets no role from this
page, on every deployment, including development ones. To give everyone a role,
map a group everyone is in, such as Databricks' built-in `users` group.
Only Super Admins see **Add Mapping**, **Edit** and **Delete**; Application
Admins see the page read-only.

When the Platform Admin role was renamed, every mapping to it became an
Application Admin mapping, and the same group or person was also mapped to
Super Admin so nobody lost access. Delete the Super Admin mappings you don't
want to keep. {{brand_name}} won't delete or change the last mapping that lets
anyone manage roles; map someone else to Super Admin first.

## Role Permissions

**General → Role Permissions** shows what each role can do: every permission,
grouped by area, with a check under each role that holds it. The Super Admin
column is checked everywhere except the approval steps addressed to other
roles, such as Application Admin or Governance Admin steps (see
[Approvals](#approvals)). A permission marked with a number also goes to
the roles listed in a setting, named in the footnote with its current value:
for example the Metadata Manager editor roles, or the Access Rules viewer
roles. The table under [Role Mappings](#role-mappings) describes what each
role can do out of the box; a Super Admin can change it here (see
[Editing permissions](#editing-permissions)). Change who holds a role on
[Role Mappings](#role-mappings).

### Editing permissions

Super Admins see a checkbox in each cell of **What each role can do**. Tick or
untick the boxes you want to change; each changed row is marked **Unsaved**
until you select **Save** (the button counts the changed rows), which applies
them all together, or **Discard**. Saved changes take effect within about 30
seconds for everyone; ask people whose permissions changed to reload the page
so their menus catch up.

- **Super Admin's column can't be changed.** Super Admin always holds every
  permission.
- **Changes from the default are highlighted.** A changed row is marked
  **Changed** and lists its default roles, and each changed box is shaded.
  **Reset** on a row puts that permission back to its default; **Reset all to
  defaults** does it for every row. If a later release changes a default, rows
  you haven't touched follow the new default, and on a row you changed only the
  roles you ticked or unticked stay as you set them.
- **Some rows are fixed.** The **Approvals** rows follow the approval rules, and
  who may use each **Assistant tools** row is set per tool on the Tool registry
  page, so those rows show a lock and their reason instead of checkboxes.
- **Roles added by a setting stay.** A box ticked and greyed out comes from a
  setting such as the Metadata Manager editor roles, named in the footnote;
  change it in that setting.
- **You can't lock everyone out.** {{brand_name}} refuses a change that would
  leave nobody mapped to a role that can manage role mappings, that takes that
  permission away from yourself (unless you're a Super Admin), that gives it to
  the **User** role (everyone signed in), or that gives it to a role that can't
  also view role mappings. The message says which rule the change broke and
  nothing is saved.

Every save and reset is logged with who made it. **Recent permission changes**,
under the grid, lists the latest ones with the roles before and after.

## Approvals

Each approval goes only to its **designated approvers**: the person, group or
role its workflow step names, such as a data owner, the approver group for a
type of access rule, or Governance Admins. An Application Admin step that
names nobody goes to Application Admins, and so does a manual task nobody was
assigned. Holding an admin role doesn't make you an approver. Super and
Application Admins still see the approvals their role covers, marked **View
only**, but they can't approve or reject them. A Super Admin who also has to
approve Application Admin steps needs an Application Admin mapping as well.

**Requests & Approvals → Approvals** holds settings that apply to every
workflow:

- **Block approving your own request** is on by default: nobody can approve a
  request they submitted, Super Admins included, so another approver must.
  Rejecting your own request, which withdraws it, is still allowed.
- **Super Admins can act on any approval (break-glass)** is off by default.
  Turn it on when an approval is stuck, for example because its approver has
  left or its step names nobody, and turn it off again afterwards. While it's
  on, Super Admins can approve or reject any approval; the row is marked
  **Break-glass** and asks them to confirm. Each such decision is marked
  break-glass on the request and recorded in its history with who decided and
  who the approval was addressed to. Break-glass approvals are left out of
  **Approve selected**, so each one is made on its own.

Some approvals go to a Databricks group rather than a role, such as the
approver groups for [access rules](access-rules.md). Anyone in that group sees
the approval and can act on it; there's no role mapping to add. The approval
card names the group, or says Application Admins approve because none is set.

A manager or data owner step that couldn't find anyone has no approver. The
request waits there until an admin gives the workflow's step an approver in
Workflow Studio and the request is filed again, or a Super Admin uses
break-glass.

## Other settings

The remaining pages each sit with the feature they configure. The ones admins
visit most often:

- **Notifications**: how emails are sent, and what a requester is told when a
  request is rejected.
- **Agent**: the assistant's model, limits and guardrails, and where it may
  look things up on the web.
- **Discover**: which Unity Catalog catalogs are governed, how often
  Discover is refreshed, the most rows a **Data preview** shows
  (**Data preview rows**), and how many assets each person can pin
  (**Pinned assets per user**). Under **Star rating**, set how much each
  signal counts toward the [star rating](../discover-data.md#star-ratings-and-sorting)
  on Discover cards: certified (30 by default), data quality (25), popularity
  (25), freshness (20), documented (0) and has owner (0). Weights are
  relative, so each signal's share is its weight divided by the total, and 0
  leaves a signal out. A signal that isn't known for an asset is skipped and
  the rest are rescaled. When the known signals carry less than half the
  total weight, the asset shows **Not enough data to rate**. Weight changes
  apply straight away. **Rating window (days)** sets how many days of reads
  and data-quality results the catalog refresh uses (30 by default), and
  **Freshness half-life (days)** sets how quickly a table's freshness score
  fades: data that changed one half-life ago scores half. Quality needs the
  **ADOC history schema** set; popularity needs the catalog sync's identity
  to read `system.access.table_lineage`, and it counts people, not service
  principals. **Hide from Discover tag keys** keeps assets
  out of Discover and the assistant's catalog search: add a key such as
  `hide_from_discover`, then put a tag with that key (any value) on a
  catalog, schema, table, view, metric view or column in Unity Catalog, or on
  a dashboard, Genie space, app or job in the workspace. Leave the list empty
  to hide nothing. Changing the list applies straight away; a tag you add or
  remove in Unity Catalog applies after the next catalog refresh, and on
  dashboards, Genie spaces and apps within about ten minutes. Hiding isn't
  access control: people with access can still open the asset in Databricks.
  Discover's domains and subdomains are the ones defined in Databricks
  Discover (**Manage Domains**), read at each catalog refresh. The identity
  the catalog sync runs as needs the **MANAGE DISCOVER** permission there;
  without it, Discover keeps the last domains it read, and shows everything
  under **Other** if it has never read any.
  **Find dashboards for tables and views** (on by default) lets the catalog
  refresh record the dashboards that read each table, shown on its
  **Lineage** tab and its card; turn it off to skip that extra lineage query. **Metric views checked
  per table** (default 100) caps how many metric view definitions are read
  to find the ones built on a table; 0 turns that lookup off. **Claim
  approver group (fallback)** decides who approves a
  [claim](../discover-data.md#claim-data) when the domain has no owner; left
  blank, the metadata governance group does. With neither set, such a claim
  has no approver and waits for a Super Admin using
  [break-glass](#approvals). When someone claims data into a
  subdomain nobody owns, {{brand_name}} makes them its business owner, which
  needs **MANAGE DISCOVER** for the governance identity too; without it, an
  admin gets a task to set the owner by hand.
- **Legacy Dashboards** (under **Discover & Request**): map dashboards people
  used before, for example in Tableau, to the metric views that replace them.
  People then find them in Discover under **Legacy Dashboards** and when they
  search for the old name. Select **Add mapping**, or **Import** to paste a
  list from a spreadsheet. The page is marked **Off** while Discover is
  switched off, because nobody would see the mappings.
- **Links & Embedded Apps**: the links on the **Community Links** page, and
  other apps reached from the sidebar. **Open as** sets how each app opens:
  **Embedded in this app** shows it inside {{brand_name}}, and **Link** opens
  its address in a new tab, from the sidebar and the Welcome page alike. Use
  **Link** for a site that shows blank when embedded, because it doesn't allow
  other sites to frame it. An app
  with no **Sidebar section** goes under **Data & AI**; apps saved under the old
  **Build & Customize** or **Discover & Analyze** groups move to **Data & AI**
  and **Discover & Request**. **Genie One link** is the address of Genie One
  for your Databricks account, such as the one you open from the account
  console. While it's blank, **Talk to Your Data** is hidden from the sidebar and the
  assistant links each workspace's own Genie One instead. **Pre-fill the question
  in Genie One links** (on by default) gives the assistant's suggested Genie One
  questions an **Ask in Genie One** button that opens Genie One with the question
  already asked. Account-level Genie One can't be opened with a question, so the
  button opens a workspace's own Genie One. **Workspace for Ask in Genie One**
  lists the workspaces to use, most preferred first. Each person gets the first
  of these their Access Rules give them a workspace rule on. Failing that, they
  get any production workspace they can use. With no production workspace, they
  see only **Copy**. The pre-fill relies on a Genie One link format Databricks
  hasn't documented, so if it stops working the button still opens Genie One,
  and you can turn it off to leave only **Copy**. **Support contact**
  holds the name, email and hours or channel of whoever handles day-to-day
  help. It shows on the **Team & Support** tab of every dataset in Discover,
  and the assistant gives it when someone asks who to contact. It is blank
  until you fill it in, and nothing is shown while it is.
  **Command Center link** is where Discover's **Create widget in Command
  Center** button sends people. Turn the button on under **Features &
  Navigation → Create widget in Command Center**; it's off by default. If the
  link is blank, the button uses the embedded app with id `command_center`,
  and with neither the button stays hidden. The Command Center must also
  allow these links in its own settings.
- **Calendar**: where events on the **Event Calendar** come from, and how
  often they're synced.
- **Training** (under **Learn & Share**): the Databricks Academy catalog that
  Training Studio links courses to (its address, how often it syncs, and which
  course languages to keep), and the upload for a CSV of training completions
  from your learning system. Uploaded completions update people's progress on
  the **Training** page and satisfy any workflow step that requires a course.
- **Service Principals** (under **Platform**): every identity {{brand_name}}
  can act as besides its own, and the workspaces it works in.
  - **Secret scope** is the one Databricks secret scope that holds every
    service principal's client ID and client secret. {{brand_name}}'s own
    service principal needs READ on it.
  - **Service principals** lists them. Each row has a name, the names of the
    keys holding its client ID and client secret in the secret scope (never
    the values), and a note on what it's for. Workspaces and other settings
    pick one by name, such as **Access Rules → Export service principal**.
    Adding a row grants nothing; give the service principal its permissions
    in Databricks. Save the list before picking a new row on another page.
  - **Workspaces** lists the account's workspaces, taken from the workspace
    list the data catalog sync saves, so you pick them rather than type them.
    Only running workspaces are offered, each address once. The account also
    keeps cancelled and failed attempts at creating a workspace; those are
    hidden unless one is already in use, when it's listed with its status so
    you can move it. Choose the
    service principal {{brand_name}} signs in as in each one, its
    environment and its workspace type. A workspace set to **Not used** isn't
    used at all; **The app's own** signs in as {{brand_name}}, which only
    works in its own account. Add a workspace that isn't listed, such as one
    in another account, by its address. These workspaces are the ones
    OmniGuard can monitor, the preview feature tracker reads, and Data
    Certification can run as. Search the list, or tick **Only workspaces in
    use** to hide the rest. You can't remove a workspace that OmniGuard
    monitors or that runs data certification until you pick another there.
  - **Check** signs in as a saved service principal and shows who it is, or
    what's wrong: a key name that isn't in the scope, a scope {{brand_name}}
    can't read, or a client ID and secret that don't belong together.
  - **Who uses which service principal** lists each part of {{brand_name}},
    including each workspace and whether OmniGuard monitors it, the identity
    it runs as and where to change it, from the saved settings. A row picking
    a service principal that isn't in the list is flagged.

  Workspaces used to be set up under **Watch Tower → Target Workspaces**,
  each with its own key names. That page is gone. On upgrade, each set of key
  names became a service principal on this list, each workspace was assigned
  it, and every workspace was ticked under **OmniGuard → Monitored
  workspaces**, so scans, preview features and data certification carry on
  as before.
- **Infrastructure → Logging**: **Log page views and browser errors** writes
  each page a person opens, and any error their browser hits, to
  {{brand_name}}'s own log, with their email and app roles. It's on by
  default. Nothing is sent outside the app, and no page content, chat text or
  query results are included. Turn it off to stop the browser reporting
  anything. Every line in the log, not only these, now names the person's app
  roles, and a bug report with diagnostics attached shows a request ID for
  each failed call, which you can search the log for.

For the governance settings, see [Governance tools](governance.md). For
Workflow Studio and Preview Features, see
[Workflows, tools and knowledge](workflows-and-tools.md).
