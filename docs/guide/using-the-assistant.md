# Using the assistant

The assistant is the chat that opens when you start {{brand_name}}. You can
also reach it from **{{brand_short_name}} Agent** at the top of the sidebar.
Ask in plain language: it finds data, checks your access, answers questions
about this app, and starts requests for you. Analyzing data happens in Genie
One; see [Workspaces and Genie One](workspaces.md).

## Ask a question

Type in the **Ask a question...** box and press Enter. Some things to try:

- "Which datasets do we have about customer orders?"
- "Where can I find shipments data, and can I read it?"
- "I need read access to the sales orders table."

Once you've hidden **See what's possible** on the home screen, the assistant
suggests a few prompts when you start. After each reply it also
offers two to four suggested next steps as buttons under its latest message.
When it asks you to choose between options, the options are the buttons, so
you can answer in one click. Clicking a button sends its text as your message,
exactly as if you'd typed it, so the assistant still asks you to confirm
before it submits anything. The buttons disappear as soon as you send
something.

For a broad request, such as "What data should I look at?", the assistant
asks one short question about your role or what you're working on, with a few
suggested answers and the one it recommends based on what it knows about you,
such as your groups and recent requests. If that already makes the answer
clear, it skips the question and tells you what it assumed. It asks at most
once per conversation.

While the assistant works, you see each step it takes, such as a catalog
search or a data query, as a small label in the conversation. Expand a step's
**Raw output** to see exactly what came back. When the assistant has explained
its thinking, **Show reasoning** at the end of the conversation reveals it. It
starts hidden on every reply.

The conversation follows new messages only while you're at the bottom. If you
scroll up to reread something, it stays where you are, and **Jump to latest**
takes you back down. When a long reply arrives, the conversation scrolls to the
start of the reply, not the end.

To stop a reply, select the square **Stop** button that replaces the send
button while the assistant works. If a reply is taking a while or many steps,
a **Still working on this** note offers the same **Stop** link. The steps
already shown stay in the conversation, so you can rephrase and ask again.

The assistant remembers what it looked up earlier in the conversation, such
as a table's owner or the workspaces it can reach, and answers follow-ups from
that instead of looking it up again.

## Answers about your data

The assistant helps you find data and get to it, but it doesn't analyze it in
the chat. Totals, averages, rankings, trends, breakdowns, comparisons and
forecasts are for Genie One, which is built for them. When you ask something
like "How many orders did we ship last month, by region?", the assistant sends
you to Genie One with a link, the full name of the table to use, and a suggested
question. The question appears in a small card with **Copy** and **Ask in Genie
One**, which opens Genie One in a new tab and asks it for you. If Genie One ever
opens without the question, use **Copy** and paste it in. When there's no
account-level Genie One link, or an admin has turned the button off, the card
shows **Copy** only. See [Workspaces and Genie One](workspaces.md).

It still looks inside a table when that helps you find or check data:

- a few sample rows, the number of rows, the range of dates it covers or the
  values a column holds;
- whether you can read it, with a one-row read as you.

A query's rows appear once, under the assistant's reply, when the reply is
ready. They don't appear while it's still working. To see the SQL it ran and
exactly what came back, expand **Raw output** on the query step.

Ask "What table is that from?" and the assistant answers from the query it
already ran, by full table name, without running it again. When a table isn't
certified or has failed quality checks, it says so, and it prefers certified
tables when more than one could answer.

Charts are rare. Admins asking about this app's own activity, such as "plot
requests over time", get a chart of it in the chat. Click **Customize** on a
chart to change its type, its axes, the field that sets the colors, and how
values are combined.

The assistant uses your own Databricks permissions, so it can only see and
query the data you already have access to.

### Ask about one table

Ask about a table by name, for example "Tell me about the product table", and
the assistant puts together what it knows: the description, owner, domain and
tags, whether it's certified, its data quality results and refresh promise
(SLA) when they're recorded, and its columns with their types and comments. It
also says when the table's definition last changed. That isn't the same as when
its data was last refreshed, so for freshness the assistant checks the table's
history or quotes the SLA, and says which it used. If a table has no quality
result or SLA, the assistant says none is recorded rather than guessing.

The owner it names is the same one Discover shows: the business owner of the
table's subdomain, else of its domain, else the owner recorded on the table.
Ask "Who owns this?" and it also says where that owner came from, and gives
the Databricks owner separately when that's a different, often technical,
account.

The assistant searches a copy of the data catalog that {{brand_name}} keeps for
the catalogs it's set up to sync. For a catalog outside that set, or a table
created since the last refresh, it looks in Unity Catalog directly, as you, so
not finding something in the copy doesn't stop it from finding it.

If several tables share the name you typed, the assistant says how many matched,
lists a few and asks which one you mean. It doesn't answer for one of them
until you choose, so give the catalog or schema name to skip the question.

### Ask what you can access

Ask "Do I have access to this schema?" or "What can I access?" and the
assistant checks the access rules against the groups you belong to. It tells
you which of your groups holds the access, or that none of them is recorded as
holding it. The recorded rules don't include every grant, so when none of your
groups holds it, the assistant also tries a one-row read of the table as you
and tells you the result. It says you don't have access only when Databricks
refuses the read, and says it couldn't check if something else went wrong.
It then offers to help you join a group or ask for access.

Access goes to groups, so when you ask for access for yourself the assistant
asks which group you mean instead of choosing one. If a group already has the
access, it tells you to join that group rather than starting a request that
wouldn't change anything.

Ask "Which group do I need to read this table?" and the assistant names the
groups that hold access in the access rules, and where that access comes
from. Many tables and views get their access from their schema or catalog
rather than their own rule, so it looks there too and says so, for example
"access to this view comes from its schema, through the planning-readers
group". If nothing is recorded at any of those levels, it may mention groups
with access to nearby tables in the same schema, clearly labelled as a hint.
A group named in a table's access-group tag is included too. It never suggests
the built-in groups everyone is already in, such as "users". It tells you
which of the groups you're already a member of.

### Report a problem with data

If a table looks stale, wrong or broken, tell the assistant. It looks up the
owner and offers to report the problem to the team. Before anything is sent it
shows you what the report says and asks whether to send it, and it sends it
once you say yes. If you say how you feel without saying what went wrong, such
as "this app sucks", it asks what happened first instead of filing anything.
You can also say "log this as a feature request: ..." with the details in the
same message, and it files that straight away. You don't need to pick a
category. A repeat of the same report within a few minutes is recorded once.

For a problem with a particular table, you can also use **Report data issue**
in the table's details in [Discover data](discover-data.md). That starts a
request for the team to work on, rather than a note for the admins.

A question about feedback, such as how it works or who reads it, is answered
and not filed. Super, Application and Governance Admins read what has been sent in
**Admin → Feedback**; if you ask the assistant where to see it, it points you
there. Anyone else is told that the admins review it. The assistant can't read
what has been filed, so it won't tell you the status of a report.

### Work that happens in Databricks

The assistant answers questions about data, but it doesn't write queries for
you to keep, build dashboards, or change tables and their data. If you ask for
one of these, it sends you to the right place in your Databricks workspace,
such as the SQL editor, Dashboards or Genie Code. It does this straight away:
it doesn't look the table up or run your query first, so if it suggests a fix
to a query it tells you it is a likely fix it hasn't run. It brings the full
table name you gave, and for a change to a table or its data it tells you the
change is made by someone with write access to the table, following your
organization's process where one is documented. For a dashboard it gives you the
next step in Dashboards first, without searching for data, and then offers to
help you find a dataset to build it on.

Some questions are better answered by Genie Code, which runs as you in your
Databricks workspace and can explore the system tables freely: cost and usage
analysis (such as spend by workspace last month), audit-log investigations
(such as who dropped a table), access audits across all of Unity Catalog, and
exploratory SQL or notebook work. When you ask one of these, the assistant says
so and gives you a short prompt to paste into Genie Code. It can still check
who has access to one specific catalog, schema, table, volume, function or
model.

Changing a table's tags or description is still done here, in the Metadata
Manager, which is limited to data owners and governance. If you don't have
access to it and spot a wrong description or tag, the assistant tells you who
can change it and offers to report the problem where feedback is switched on.

## Make a request

Ask for what you need, for example access to a table or a new resource.

Before it asks for any details, the assistant checks what already exists.
If your request could mean more than one thing, or what you asked for
already exists, it tells you what it found and asks which option you want.
For example, if you ask for a new domain workspace and one already exists, it
asks whether you need access to it, a new environment for it, or something
else. Only once the right request is clear does it ask for the details it
needs.

Before submitting, the assistant also checks for open or recently completed
requests for the same thing. If you already have one, it links it. If a
colleague does, it tells you one exists and its status. Either way, it asks
whether to submit anyway, wait, or change your request.

Access to data and workspace items is given to groups, not to individual
people. If you ask for access to a table or schema for yourself, the assistant
tells you which groups already have it, so you can ask to join one. To give a
group access, name the group, what it needs and why. If the group already has
that access, the assistant says so. An ask that covers both workspace and data
access becomes linked requests, one for each, because different people approve
them.

The assistant then shows you its plan. Nothing changes until you confirm.
If another open request changes the same rule, the plan says which request and
which object it's for. It's a warning when both requests ask for that rule,
so you can check one won't undo the other. It's a note, with nothing to
resolve, when one of them only needs the rule as a prerequisite, such as access
to a schema that's needed to read a table in it.

To confirm, click **Submit request**, or **Submit and share this chat** to
let approvers read this conversation too. By default they see only the plan
you confirmed. See
[Requests and approvals](requests-and-approvals.md#make-a-request).

Once you confirm, the request is created and tracked under **My Requests & Approvals** → **My requests**.
Requests that need sign-off go to the right approvers first. See
[Requests and approvals](requests-and-approvals.md).

## Ask about a governance notice

When OmniGuard, the platform's governance scanner, stops one of your apps or
otherwise acts on something you own, it emails you what it did and why. Select
**Ask the {{brand_name}} assistant about this notice** in that email and a chat
opens with the question already asked. The assistant looks the notice up and
explains, in plain words, what happened, which rule the resource broke and what
that rule requires, and what you can do now. It uses your organization's own
guidance on the policy where there is some.

If you think the resource should be allowed, the assistant can request an
exception for you. It asks for your reason in your own words and only submits
once you say yes. If an exception is already pending or approved, it tells you
instead of filing another one.

You can also just ask, for example "Why was my app sales-forecast stopped?" or
"What does the governance policy for apps require?". The assistant shows a
notice's details only to the resource's creator, the people its technical
contact tag names, and governance admins. If a colleague forwards you their
notice, the assistant won't share its details, and tells you who can look it up.

## Start over, go back, or keep a copy

- The **New chat** pencil icon on the **{{brand_short_name}} Agent** row in
  the sidebar starts a fresh conversation. **New Chat** next to the send
  button does the same. The conversation you leave isn't deleted. It moves to
  **Recent chats**.
- The **Recent chats** clock icon, next to **New chat** on the same row, opens
  a list of your conversations, newest first, named after your first question.
  Click one to pick it up where you left off. The open conversation is
  highlighted, and **Show more** loads older ones.
- To rename or delete a conversation, open **Recent chats** and point at it,
  then use the pencil or bin icon. Deleting asks you to confirm and can't be
  undone.
- **Download transcript** saves the whole conversation, including each step
  the assistant took, as a Markdown file.

Your conversations are saved, so they're still there when you come back, even
on another device. **Clear my data** in the account menu deletes all of them at
once. When the sidebar is collapsed to icons, **New chat** and **Recent chats**
are hidden. Expand the sidebar to use them.

## The home screen

Under the greeting, a line says what the assistant is for: requests, access and
platform questions, not data analysis. Where your administrator has set up Genie
One, the line sends you to **Talk to Your Data** for analysis, the same link as
in the sidebar.

**See what's possible** walks you through what you can get done in
{{brand_name}}, one short story at a time: getting access, finding data you can
trust, setting something up, tracking and approving requests, scheduled reports,
learning the platform and reporting a data problem. Each story shows what you say
or do, what happens next step by step, and the result. It covers only what you do
in {{brand_name}} itself, so **Talk to Your Data**, which opens Genie One, stays in
the sidebar instead. Only stories for pages that are switched on for you appear.

- The stories play one after another. They pause while your pointer or keyboard
  focus is on them, and stop once you pick one. **Pause** and **Play** control
  them. If your device is set to reduce motion, they don't animate or move on
  by themselves.
- **Try it now** starts that conversation with the assistant, and the open
  button goes to the page the story covers. **How it works** opens the matching
  guide page.
- **Hide** removes it, and the suggested prompts take its place under the chat
  box. The choice is saved for you in this browser, and **See what's possible**
  brings it back.

Before you start a conversation, the home screen may also show your data
catalog:

- **Your Pinned Items** lists data products and datasets you've pinned. Click
  the pin icon on any card to pin or unpin it. Pins are saved in your browser.
- **Data Products** and **Datasets** show some of what's available. Click a
  card to open its details in Discover, or **Browse all** to see everything.

See [Discover data](discover-data.md) for more about browsing the catalog.

## Tips

- Be specific about the data you mean: name the table, the business area or
  the time period.
- If an answer looks wrong, say so and explain what you expected. The
  assistant takes the whole conversation into account.
- To share exactly what you're looking at in the catalog, use **Copy link** on
  the Discover page rather than a screenshot of the chat.
