"""The left navigation's layout: its sections, which page sits in each, in what order, and their names.

An Application Admin edits this under Admin -> Settings -> General -> Sidebar (the
``yaml:ui.navigation`` setting). The names here are the single source of truth for
the sidebar *and* the Settings pages that belong to a sidebar section or page, so a
rename shows up in both (see ``settings_store``).

What this does not decide: whether a page is shown. That stays with the feature
flags, ``ui.tabs`` switches (Features & Navigation) and each page's capability or
permission check, keyed by the page ``id``, so they keep working wherever a page is
placed.

Storage keeps only what differs from the defaults (a section ``title`` or page
``label`` equal to its default is dropped), so a later release that renames a page
or adds one still reaches a deployment that customized its layout. ``expand`` fills
the names back in for display; a page missing from a stored layout is added to the
end of its default section.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

SETTING_KEY = "yaml:ui.navigation"
_CONFIG_PATH = ("ui", "navigation")


@dataclass(frozen=True)
class NavSection:
    id: str
    title: str
    # Earlier names, still matched when an embedded app's ``group`` uses one.
    aliases: tuple = ()


@dataclass(frozen=True)
class NavPage:
    id: str
    label: str
    section: str


# Default sections, in sidebar order. Embedded apps whose ``group`` names none of
# these (by id, name or earlier name) get a section of their own at the end.
SECTIONS: tuple = (
    NavSection("discover", "Discover & Request", ("Discover & Analyze",)),
    NavSection("data_ai", "Data & AI", ("Build & Customize",)),
    NavSection("learn", "Learn & Share"),
    NavSection("watch_tower", "Watch Tower"),
    NavSection("control_tower", "Control Tower"),
)

# Marks where, in its section, the embedded apps placed in that section appear
# (Links & Embedded Apps). Apps placed in any other section go at its end.
EMBEDDED_APPS = "embedded_apps"

# ``{brand}`` in a label is the brand's short name (Appearance).
BRAND_TOKEN = "{brand}"

# Every page or link the sidebar can show, in default order within its section.
# ``id`` is the page's ``ui.tabs`` key, which the frontend also uses to look up its
# route, icon and access check. Adding a page here (and in Sidebar.tsx) makes it
# placeable; existing custom layouts pick it up in its default section.
PAGES: tuple = (
    NavPage("home", "{brand} Agent", "discover"),
    NavPage("data_discovery", "Discover", "discover"),
    NavPage("requests", "My Requests & Approvals", "discover"),
    NavPage("reports", "Reports", "discover"),
    NavPage(EMBEDDED_APPS, "Embedded apps", "data_ai"),
    # Account-level Genie One, shown once an admin sets its address.
    NavPage("genie_one", "Talk to Your Data", "data_ai"),
    NavPage("workspaces", "Workspaces", "data_ai"),
    NavPage("training", "Training", "learn"),
    NavPage("event_calendar", "Event Calendar", "learn"),
    NavPage("templates_assets", "Templates & Assets", "learn"),
    NavPage("community_links", "Community Links", "learn"),
    NavPage("certification", "Data Certification (ODCS)", "watch_tower"),
    NavPage("odps", "Data Products (ODPS)", "watch_tower"),
    NavPage("allowlist", "Allowlist", "watch_tower"),
    NavPage("sentinel", "OmniGuard", "watch_tower"),
    NavPage("tag_management", "Metadata Manager", "watch_tower"),
    NavPage("access_rules", "Access Rules", "watch_tower"),
    NavPage("admin", "Admin", "control_tower"),
    NavPage("analytics", "Analytics", "control_tower"),
    NavPage("context_catalog", "Context Catalog", "control_tower"),
    NavPage("workflows", "Workflow Studio", "control_tower"),
    NavPage("tool_registry", "Tool Registry", "control_tower"),
    NavPage("preview_features", "Preview Features", "control_tower"),
    NavPage("training_admin", "Training Studio", "control_tower"),
)

SECTIONS_BY_ID: Dict[str, NavSection] = {s.id: s for s in SECTIONS}
PAGES_BY_ID: Dict[str, NavPage] = {p.id: p for p in PAGES}

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_MAX_NAME = 80


def _s(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _slug(value: Any) -> str:
    return _SLUG_RE.sub("_", _s(value).lower()).strip("_")


def _brand_short_name() -> str:
    try:
        from app.core.config import settings

        return _s(getattr(settings, "BRAND_SHORT_NAME", "")) or _s(getattr(settings, "BRAND_NAME", ""))
    except Exception:  # noqa: BLE001 - a label must never break the sidebar
        return ""


def _fill(label: str) -> str:
    """``label`` with ``{brand}`` replaced by the brand's short name."""
    return " ".join(label.replace(BRAND_TOKEN, _brand_short_name()).split())


def default_label(page_id: str) -> str:
    """The page's built-in label as shown (brand filled in)."""
    return _fill(PAGES_BY_ID[page_id].label)


def _fold(value: Any) -> str:
    return " ".join(_s(value).lower().split())


def default_layout() -> Dict[str, Any]:
    """The built-in layout in stored form (no names: every one is the default)."""
    return {
        "sections": [
            {"id": s.id, "items": [{"id": p.id} for p in PAGES if p.section == s.id]}
            for s in SECTIONS
        ]
    }


def normalize(value: Any) -> Dict[str, Any]:
    """Validate a layout and reduce it to stored form. Raises ``ValueError`` on a bad one.

    Accepts the expanded form the editor sends. Unknown pages and repeats are dropped,
    names equal to their default are dropped, and every known page not placed is
    appended to its default section (re-creating that section if it was removed).
    ``None`` or ``{}`` means the default layout.
    """
    if value in (None, "", {}):
        return default_layout()
    if not isinstance(value, dict):
        raise ValueError("Sidebar layout must be an object with a list of sections")
    raw_sections = value.get("sections")
    if not isinstance(raw_sections, list):
        raise ValueError("Sidebar layout must have a list of sections")

    sections: List[Dict[str, Any]] = []
    seen_sections: set = set()
    placed: set = set()
    for idx, raw in enumerate(raw_sections, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"Sidebar section {idx} must be an object")
        title = _s(raw.get("title"))
        sid = _slug(raw.get("id")) or _slug(title)
        if not sid:
            raise ValueError(f"Sidebar section {idx} needs a name")
        if sid in seen_sections:
            raise ValueError(f"Two sidebar sections have the id '{sid}'; give each a different name")
        default = SECTIONS_BY_ID.get(sid)
        if not title and not default:
            raise ValueError(f"Sidebar section {idx} needs a name")
        if len(title) > _MAX_NAME:
            raise ValueError(f"Sidebar section name '{title[:20]}…' is longer than {_MAX_NAME} characters")
        seen_sections.add(sid)

        items: List[Dict[str, Any]] = []
        for raw_item in raw.get("items") or []:
            pid = _s(raw_item.get("id") if isinstance(raw_item, dict) else raw_item)
            page = PAGES_BY_ID.get(pid)
            if page is None or pid in placed:
                continue
            placed.add(pid)
            item: Dict[str, Any] = {"id": pid}
            label = _s(raw_item.get("label")) if isinstance(raw_item, dict) else ""
            if len(label) > _MAX_NAME:
                raise ValueError(f"Sidebar label '{label[:20]}…' is longer than {_MAX_NAME} characters")
            if label and label not in (page.label, default_label(pid)):
                item["label"] = label
            items.append(item)

        section: Dict[str, Any] = {"id": sid}
        if title and (default is None or title != default.title):
            section["title"] = title
        section["items"] = items
        sections.append(section)

    by_id = {s["id"]: s for s in sections}
    for page in PAGES:
        if page.id in placed:
            continue
        target = by_id.get(page.section)
        if target is None:
            target = {"id": page.section, "items": []}
            sections.append(target)
            by_id[page.section] = target
        target["items"].append({"id": page.id})
    return {"sections": sections}


def expand(stored: Any) -> Dict[str, Any]:
    """A layout with every section title and page label filled in, ready to display.

    A stored layout that no longer validates (hand-edited config) falls back to the
    default rather than breaking the sidebar.
    """
    try:
        layout = normalize(stored)
    except ValueError:
        layout = default_layout()
    out = []
    for s in layout["sections"]:
        default = SECTIONS_BY_ID.get(s["id"])
        out.append({
            "id": s["id"],
            "title": s.get("title") or (default.title if default else s["id"]),
            "items": [
                {"id": i["id"], "label": _fill(i["label"]) if i.get("label") else default_label(i["id"])}
                for i in s["items"]
            ],
        })
    return {"sections": out}


def stored_value() -> Any:
    """The raw layout in the live config (``None`` until an admin saves one)."""
    from app.core.config import _yaml_config

    node: Any = _yaml_config
    for part in _CONFIG_PATH:
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return copy.deepcopy(node)


class Layout:
    """Lookups over one expanded layout (read once, used many times per request)."""

    def __init__(self, expanded: Dict[str, Any]):
        self.sections: List[Dict[str, Any]] = expanded["sections"]
        self.section_ids: List[str] = [s["id"] for s in self.sections]
        self._titles = {s["id"]: s["title"] for s in self.sections}
        self._labels: Dict[str, str] = {}
        self._page_section: Dict[str, str] = {}
        for s in self.sections:
            for i in s["items"]:
                self._labels[i["id"]] = i["label"]
                self._page_section[i["id"]] = s["id"]

    def section_title(self, section_id: str) -> Optional[str]:
        return self._titles.get(section_id)

    def page_label(self, page_id: str) -> Optional[str]:
        return self._labels.get(page_id)

    def page_section(self, page_id: str) -> Optional[str]:
        return self._page_section.get(page_id)

    def renamed_page_label(self, page_id: str) -> Optional[str]:
        """The page's label when an admin changed it from the default, else ``None``."""
        page = PAGES_BY_ID.get(page_id)
        label = self._labels.get(page_id)
        return label if page and label and label != default_label(page_id) else None

    def resolve_section(self, ref: Any) -> Optional[str]:
        """The id of the section ``ref`` names: by id, current title or default title."""
        folded = _fold(ref)
        if not folded:
            return None
        slug = _slug(ref)
        for s in self.sections:
            default = SECTIONS_BY_ID.get(s["id"])
            names = [s["title"]] + ([default.title, *default.aliases] if default else [])
            if slug == s["id"] or folded in {_fold(n) for n in names}:
                return s["id"]
        return None


def current() -> Layout:
    """The live layout."""
    return Layout(expand(stored_value()))
