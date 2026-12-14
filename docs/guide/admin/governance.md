# Governance tools

The **Watch Tower** section of the sidebar holds the governance tools. Super
Admins and Governance Admins can use them; Ops Admins can also open
OmniGuard to watch its runs. For the policy model behind these
tools, see the [Governance operating guide](../../GOVERNANCE.md).

## OmniGuard

**OmniGuard** scans your monitored workspaces for policy violations.

Pick which workspaces it monitors under **Admin → Settings → OmniGuard →
Monitored workspaces**. The choices are the workspaces under **Admin →
Settings → Service Principals → Workspaces**, and OmniGuard signs in to each
as the service principal assigned to it there, so add a workspace and its
service principal there first. With nothing ticked, OmniGuard scans every
workspace on that list; with no workspace on it at all, it scans
{{brand_name}}'s own workspace. Data certification doesn't depend on this
choice: it runs once per scan, as the service principal of the workspace set
under **Data Certification → Data certification workspace**.

- **Run Scan** checks every resource against every policy. Safe, reversible
  fixes, such as certifying or uncertifying data or warning its owner, are
  applied automatically. Anything destructive is never automated: it's listed
  for you to review. Scans also run on a schedule; the next run is shown on the
  page.
- **Advanced options** narrows a scan to one monitored workspace or
  environment.
- **Email Digest** emails a summary of the findings.
- **Run History** lists past scans with how many violations each found. The
  bin icon on a row deletes that run, which also stops a scan that's still in
  progress. **Clear old runs** removes older history in bulk. Both are for
  Super, Application and Ops Admins.
- **Keep scan results (days)**, under **Admin → Settings → OmniGuard →
  Retention**, deletes old scans automatically. Scans run every 30 minutes by
  default and each keeps every finding, so the history can grow large. Set it to
  the number of days to keep, for example 30. Every hour, scans older than that
  are deleted with their findings, enforcement audit rows and saved workflow
  state. The newest completed scan and any scan still running are always kept.
  0, the default, keeps everything. The first cleanup of a large history runs
  over a few hours. The space is reused for new scans, but the database only
  gets smaller on disk after a database admin runs `VACUUM FULL`.

Ops Admins see the runs and their reports, but not **Run Scan**, **Email
Digest**, **Advanced options** or the enforcement actions, which need the
Governance Admin role.

Open a run to see its report. **Violations** lists one row per resource and
policy; **Checklist** itemizes every rule that failed. Tabs above the list
separate open violations from data products that are **ready to certify** and
findings covered by **approved exceptions**. Select **Review and Act** on a
violation to see the details and choose what to do.

### Stopping apps automatically

Apps are the one exception to "never automated". Under **Admin → Settings →
OmniGuard → Auto-enforcement** there are two separate switches:

- **Auto-enforce App policy** stops apps in enterprise production that aren't
  on the allowlist and removes everyone's access except admins'.
- **Auto-stop new apps not on the approval list** stops new apps in any
  environment that aren't on the allowlist. Set **New apps created on or
  after** first: only apps created on or after that date count as new, so apps
  that already existed are left alone. Leave the date blank to turn the rule
  off. The app's access is left alone, so its owner can start it again once
  their exception is approved. Until you turn the switch on, new apps that
  aren't approved are reported and their owners warned, but the apps keep
  running.

When an app is stopped, OmniGuard emails its owner the reason and how to
request an exception. Protected apps are never stopped. **Max auto-stopped apps
per run** limits how many apps one scan can stop, and each app is checked again
just before it's stopped.

## Allowlist

The **Enforcement Allowlist** records approved exceptions that OmniGuard should
leave alone. Select **Add Exception** and give the resource, its type and
workspace, a justification and, optionally, an expiry date.

## Data Certification

**Data Certification (ODCS)** tracks which datasets meet your standards. For
each dataset it shows the data contract, data quality results and
certification status. Search by table or location, and open a dataset to see
its checklist and version history.

## Data Products

**Data Products (ODPS)** catalogs your data products. Draft a new one by
combining certified data contracts with the interfaces people use to reach the
data.

## Metadata Manager

**Metadata Manager** keeps the tags and descriptions on catalogs, schemas,
tables, views and columns correct. {{brand_name}} holds the list of what each
object should carry, and a reconciler makes Unity Catalog match it. Owners edit
their own objects, sensitive changes go for approval, and pipelines can make
changes through an API. See [Metadata Manager](metadata-manager.md) and
[Metadata API and MCP](metadata-api.md).

## Access Rules

**Access Rules** records which groups hold which privileges on Unity Catalog
securables, metastore objects and workspace items, and exports it for the
Terraform pipeline. Unlike the other Watch Tower pages, members of the access
rule approver groups can open it too. See [Access rules](access-rules.md).
