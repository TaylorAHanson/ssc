# Discover data

The **Discover** page is the data catalog. Open it from **Discover** in the
sidebar to browse data by business area, search for a specific asset, and
see where data comes from and who looks after it.

## Search the catalog

Type in **Search metric views, tables, dashboards…** at the top of the page.
Results appear as you type. Press `/` anywhere on the page to jump to the
search box.

You don't need the exact name. Any word you type can match, and the best
matches come first: an asset with all your words beats one with only some,
and a word in the name counts for more than one in the description, tags,
KPIs, owner, catalog or schema. Plurals and endings are ignored, so
"shipments" also finds "shipment", and words like "the" or "data" are
skipped. Certified assets come first among equally good matches.

Inside a domain or subdomain, the search box covers only that area, across
every type including dashboards and apps. If it finds little there but more
elsewhere, a note above the results offers **Search the whole catalog**. Your
search stays in place as you move between a domain and its subdomains, and
it's part of the page's link, so a copied link or a reload keeps it.

If you leave Discover for another page and come back from the sidebar, it
opens where you left it: the same search, filters, domain and open details
panel. To start over, select **All Domains** or clear the search.

Pressing Enter only searches. To describe what you need instead, select
**Ask the assistant** next to the search box. An **Assistant** panel opens on
the page. It knows which domain, subdomain and asset you have open and what's
in the search box, so you can ask about "this table" or "these dashboards".
Keep asking follow-up questions there, or select **Open in full chat** to
carry the conversation over to the main chat.

## Browse by business area

Data is organized into the business domains, such as finance or supply
chain, and subdomains your organization defines in Databricks Discover. Each
card shows the domain's icon and subtitle from Databricks. An asset belongs to
a domain when it carries the domain's tag, or its catalog or schema does. An
asset in a subdomain also counts in its parent domain, and an asset can be in
several domains.

Data that isn't in any domain yet is under **Other**, the last card, so it's
still easy to find. To move it into a domain, ask a data owner to tag it in
Databricks Discover; it moves at the next catalog refresh.

1. Under **What domain are you interested in?**, pick a domain card.
2. In **Step 2**, the left column lists the domain's subdomains. Click one to
   open it. The right column, **All of** the domain, jumps straight to one
   type across the whole domain, such as **Legacy Dashboards** or **Tables &
   Views**. **Explore all** opens everything.

If a domain has no subdomains, clicking its card skips Step 2 and opens the
domain's assets directly.

The domain view lists everything in that area by type: **Metric Views**,
**Tables & Views**, **Dashboards** and **Apps**. Some organizations also list
**Legacy Dashboards** from older reporting tools. These are filters: the
chips in the **Show** row, each with a checkbox and a count, pick which types
are listed. Click a chip to show or hide that type; at least one stays on.
Use **All Domains** and **All Subdomains** at the top to move back up.

**Dashboards** lists the dashboards built on the domain's metric views,
including ones in other Databricks workspaces. A dashboard from another
workspace shows that workspace's name, and **Open Dashboard** opens it there.
Whether it loads depends on your access in that workspace. If
{{brand_name}} can't read its name, the card is titled **Dashboard in**
followed by the workspace name.

Two switches narrow the list, and like the search they're kept in the page's
link:

- **Accessible to me** shows only the data you already have permission to
  query.
- **Certified Only** shows only data that has been certified as meeting your
  organization's standards for quality, documentation and access control. It
  is also available on search results from the Discover start page, beside
  **Clear search**.

Unless your screen is very wide, these switches show only an icon. Hover over
one to see what it does.

### Star ratings and sorting

Each table, view and metric view card shows a star rating from 0 to 5, so the
data most people trust and use rises to the top. Hover over (or tab to) the
stars to see what went into them, for example "Certified ✓", "Quality: 96% of
25 checks pass (checked 2 hours ago)", "Popular: 42 readers in 30d" and
"Updated 3 days ago". Cards with data-quality checks also show their pass rate
as a small **DQ** chip.

The rating combines these signals, each weighted by your administrator:

- **Certified**: whether the asset is certified.
- **Quality**: the share of the asset's data-quality checks that passed, using
  the latest result of each check over a recent window.
- **Popularity**: how many different people read the asset in that window,
  plus the dashboards built on it, compared with the rest of the catalog.
- **Freshness**: how recently a table's data changed. Views and metric views
  don't have this signal, because their change time only moves when their
  definition changes.

Some organizations also count whether an asset has a description and tags, or
a named owner.

A signal that isn't known for an asset is left out rather than counted as
zero. An asset nobody runs quality checks on is rated on its other signals, so
it doesn't rank below one that fails half of them. If too little is known
about an asset, its card says **Not enough data to rate** instead of showing
stars that would mislead.

The **Sort** menu beside the type chips orders the cards by **Rating** (the
default), **Name** or **Recently updated**. While you're searching it also
offers **Relevance**, the default there. Your choice is kept in the page's
link.

## Asset details

Click an asset to open its details. Tables, views, metric views, dashboards
and apps all open in the same layout:

- **The header** shows the asset's domain and subdomain, its owner and its
  service level. For a table it also shows when the data last changed, its
  size and its key, read with your own permissions (this is separate from
  **Last synced**, which says when the catalog's listing refreshed), and the
  metric views built on it.
- **The action bar** has **Pin**, **Open in Databricks**, **Copy link**,
  **Edit** (if you can use the [Metadata Manager](admin/metadata-manager.md)),
  **Report issue**, **Claim this data** or **Release claim** where it applies
  (see [Claim data](#claim-data)), and **Request Access**. If you can already
  read the asset, **You have access** appears instead of **Request Access**.

Below that, you'll see some of these tabs, depending on the asset:

- **Overview**: the description, owner and tags. The owner is the business
  owner of the asset's subdomain, or of its domain if the subdomain has none.
  When Databricks has neither, it shows the owner recorded on the asset
  itself, which is often a service principal's ID.
- **Columns** (or **Schema** for a dataset): the fields it contains. Primary
  keys (PK), foreign keys (FK) and column tags appear under each column's
  name.
- **Who can access** (tables, views and metric views): the groups, users and
  service principals that hold a grant on the asset and each privilege they
  hold, such as SELECT. A privilege granted on the asset's catalog or schema
  says where it comes from. Your own grants and your groups' are listed
  first and marked **You** or **Your group**, and a line at the top says
  whether you can read the asset and through which group. Unity Catalog only
  lets an asset's owner, someone who manages it, or a metastore admin list
  every grant. Anyone else sees the grants made through the access rules,
  with a note that ownership and grants made directly in Unity Catalog
  aren't listed. The tab and **Request Access** use the same check, so they
  always agree.
- **Lineage**: where the data comes from and what uses it. Click **Sources**
  on a table to see what feeds it, or **Consumers** to see what depends on it.
  Dashboards, notebooks, jobs and queries that read the data end the graph,
  each with a link. If Databricks doesn't let {{brand_name}} read live lineage
  on your behalf, the tab reads Databricks' lineage records with your own
  permissions instead. If that isn't possible either, it shows what the last
  catalog refresh recorded and says so. A note on the tab tells you which one
  you're seeing. None of this means you lack access to the table: if
  **Data preview** shows rows, you can query it.
- **Data preview** (tables and views): a sample of the rows, read with your
  own permissions, so you only see data you're allowed to query. Search
  across all columns, click a column header to sort, or type in a column's
  filter box. Filters accept text, `null`, or comparisons such as `>20` on
  number columns. The preview only loads when you open the tab, and it shows
  at most a set number of rows, which your administrator chooses.

  If a view or metric view says a column in one of its source tables changed
  type, the view's stored definition no longer matches its source, and every
  query of it fails until it's recreated. Ask its owner (on the **Overview**
  tab) to recreate it.
- **Tags & governance** (metric views): its tags, data quality, service
  level and when the catalog last refreshed.
- **Quality**: service levels and data quality. Where your organization runs
  data-quality checks, this shows the share of checks passing, when they last
  ran and each failing check with its quality dimension, column, score and
  threshold. For a table it also shows when the data last changed. A data
  contract's own checks from its last certification scan are listed
  separately.
- **Team & Support**: the people responsible for a dataset and how to get
  help, plus the day-to-day support contact your administrator has set.

Dashboard cards show what each dashboard is built on: select a chip to open
that metric view or table. App cards show who created the app. Select
**Details** on a card for a panel you can pin or copy a link to, or **Open
dashboard** / **Launch app** to go to Databricks.

### Report a data issue

If something is wrong with a table, view, metric view or data set, such as
stale rows, wrong numbers or missing data, select **Report issue** in the
action bar. Say what's wrong in a few words and add detail if you can. The
team is emailed and given a task to look into it; you can follow it under
**Requests**. The request names the data's owner so the team knows who to
contact.

To make the details panel wider or narrower, drag its left edge. Double-click
the edge to reset it. The width you choose is remembered.

## Pin assets you use often

Select the pin icon on an asset card, or **Pin** in its details panel, to add
it to the **Pinned** row at the top of the Discover page. Click a pinned item
to open it, or its **×** to unpin it. Pins stay on one line: if they don't
all fit, the rest appear under **+N**. Your pins follow you between browsers
and devices. If a pinned asset is removed from the catalog, it's shown
crossed out until you unpin it.

## Claim data

Data in a domain but not in a subdomain, or in **Other**, has no subdomain
owner answering for it. Open it and select **Claim this data**, then choose
the subdomain it belongs to: select a domain to see its subdomains, or type in
the search box to find one by domain or subdomain name. Subdomains you own are
listed first and marked **Yours**. If the data is already in a domain, the
dialog opens on that domain's subdomains. A subdomain marked **No owner** can
be chosen too, and approving the claim makes you its business owner.
Subdomains other people own are shown but can't be chosen.

The domain's business owners approve the request; if you're one of them, it
goes straight through. Follow it under **Requests**. After approval the asset
gets the subdomain's tag, and Discover shows the move after the next catalog
refresh. Until then the asset's header says **Claim pending** or **Claim
approved**. If Unity Catalog refuses the tag, it shows **Claim not applied**
with the reason.

To undo a claim, a subdomain owner selects **Release claim**. The asset goes
back to its domain, and the subdomain's owners don't change. If the asset is
in the subdomain because its schema or catalog carries the tag, release it
there instead.

## Build a Command Center widget

If your admin has turned it on, a table's, view's or metric view's action bar
has **Create widget in Command Center**. It opens the Command Center's Widget
Studio in a new tab with a request about that asset already written. Read it,
change it if you like, and send it there; the studio reads the data as you,
so it sees only what you can. Only the asset's name, the name of the domain
you're browsing and a link back to {{brand_name}} are passed.

## Assets you won't see here

An admin can keep some assets out of Discover by tagging them in Databricks
with a tag key they choose, such as `hide_from_discover`. A tagged table,
view or metric view doesn't appear anywhere on this page, in search, in the
domain counts, in your pins or in lineage, and the assistant won't suggest it
when you ask what data exists. Tagging a catalog or schema hides everything
in it. This only affects what {{brand_name}} lists: if you already have
access to the asset, you can still open it in Databricks.

## Request access

If you can't query an asset yet, select **Request Access** on it. {{brand_name}}
hides the button when it can confirm you already have access: the asset is
in your **Accessible to me** list, you own it, or you or one of your groups
holds SELECT on it or on its schema or catalog. **Who can access** shows
which. This opens
the assistant with an access request already written for you. Check it,
answer any questions, and confirm. Your request then appears under **My
Requests**. See [Requests and approvals](requests-and-approvals.md).

## Share what you're looking at

Every domain, subdomain and asset has its own link. Select **Copy link** to
copy it. Anyone who opens the link lands on the same view, as long as they
have access to {{brand_name}}.
