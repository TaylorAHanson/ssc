"""The configurable sidebar layout and the Settings names that follow it."""
import copy

import pytest

from app.api.v1 import branding
from app.core import navigation as nav
from app.core import settings_store as ss
from app.core.config import _yaml_config, settings
from app.core.default_config import DEFAULT_CONFIG


@pytest.fixture
def live_config():
    snapshot = copy.deepcopy(_yaml_config)
    yield _yaml_config
    _yaml_config.clear()
    _yaml_config.update(snapshot)


class _Query:
    def filter(self, *_a, **_k):
        return self

    def first(self):
        return None


class _FakeDb:
    def __init__(self):
        self.added = []

    def query(self, _model):
        return _Query()

    def add(self, row):
        self.added.append(row)

    def commit(self):
        pass


def _save(layout):
    return ss.set_many(_FakeDb(), {nav.SETTING_KEY: layout})


def _expanded_default():
    return nav.expand(None)


def _section(layout, sid):
    return next(s for s in layout["sections"] if s["id"] == sid)


# --- the registry ----------------------------------------------------------

def test_every_page_has_a_known_default_section_and_a_unique_id():
    assert len({p.id for p in nav.PAGES}) == len(nav.PAGES)
    assert len({s.id for s in nav.SECTIONS}) == len(nav.SECTIONS)
    for page in nav.PAGES:
        assert page.section in nav.SECTIONS_BY_ID, page.id


def test_every_sidebar_item_is_in_the_registry():
    # A sidebar item missing here could never be placed, renamed or moved.
    import re
    from pathlib import Path

    sidebar = Path(__file__).resolve().parents[4] / "src" / "components" / "layout" / "Sidebar.tsx"
    ids = set(re.findall(r"\bid: '([a-z_]+)'", sidebar.read_text()))
    assert ids, "no sidebar items found"
    assert ids <= set(nav.PAGES_BY_ID), sorted(ids - set(nav.PAGES_BY_ID))
    assert set(nav.PAGES_BY_ID) - {nav.EMBEDDED_APPS} <= ids


def test_tab_pages_have_ui_tabs_switches():
    # A page is hidden through its ui.tabs switch; Talk to Your Data (shown once its
    # address is set), the combined Requests page and the embedded-apps marker are
    # gated in the sidebar instead.
    tabs = DEFAULT_CONFIG["ui"]["tabs"]
    for page in nav.PAGES:
        if page.id not in {"genie_one", "requests", nav.EMBEDDED_APPS}:
            assert page.id in tabs, page.id


def test_default_layout_matches_the_previous_sidebar(monkeypatch):
    monkeypatch.setattr(settings, "BRAND_SHORT_NAME", "Hub")
    layout = _expanded_default()
    assert [(s["id"], s["title"]) for s in layout["sections"]] == [
        ("discover", "Discover & Request"),
        ("data_ai", "Data & AI"),
        ("learn", "Learn & Share"),
        ("watch_tower", "Watch Tower"),
        ("control_tower", "Control Tower"),
    ]
    items = {s["id"]: [(i["id"], i["label"]) for i in s["items"]] for s in layout["sections"]}
    assert items == {
        "discover": [("home", "Hub Agent"), ("data_discovery", "Discover"),
                     ("requests", "My Requests & Approvals"), ("reports", "Reports")],
        "data_ai": [(nav.EMBEDDED_APPS, "Embedded apps"), ("genie_one", "Talk to Your Data"),
                    ("workspaces", "Workspaces")],
        "learn": [("training", "Training"), ("event_calendar", "Event Calendar"),
                  ("templates_assets", "Templates & Assets"), ("community_links", "Community Links")],
        "watch_tower": [("certification", "Data Certification (ODCS)"), ("odps", "Data Products (ODPS)"),
                        ("allowlist", "Allowlist"), ("sentinel", "OmniGuard"),
                        ("tag_management", "Metadata Manager"), ("access_rules", "Access Rules")],
        "control_tower": [("admin", "Admin"), ("analytics", "Analytics"), ("context_catalog", "Context Catalog"),
                          ("workflows", "Workflow Studio"), ("tool_registry", "Tool Registry"),
                          ("preview_features", "Preview Features"), ("training_admin", "Training Studio")],
    }


def test_the_agent_label_follows_the_brand_until_renamed(monkeypatch):
    monkeypatch.setattr(settings, "BRAND_SHORT_NAME", "Hub")
    layout = _expanded_default()
    assert nav.normalize(layout) == nav.default_layout()  # "Hub Agent" is the default, not a rename
    monkeypatch.setattr(settings, "BRAND_SHORT_NAME", "Portal")
    assert _section(nav.expand(None), "discover")["items"][0]["label"] == "Portal Agent"
    assert nav.Layout(nav.expand(None)).renamed_page_label("home") is None


# --- normalize / expand ----------------------------------------------------

def test_normalize_drops_default_names_and_unknown_or_repeated_pages():
    layout = _expanded_default()
    _section(layout, "discover")["items"].insert(0, {"id": "no_such_page", "label": "x"})
    _section(layout, "learn")["items"].append({"id": "home", "label": "Again"})
    stored = nav.normalize(layout)
    assert stored == nav.default_layout()
    assert "title" not in stored["sections"][0]
    assert "label" not in stored["sections"][0]["items"][0]


def test_normalize_keeps_renames_moves_and_new_sections():
    layout = _expanded_default()
    _section(layout, "discover")["title"] = "Explore"
    discover_items = _section(layout, "discover")["items"]
    reports = next(i for i in discover_items if i["id"] == "reports")
    discover_items.remove(reports)
    layout["sections"].insert(0, {"id": "custom_1", "title": "Insights", "items": [{**reports, "label": "My reports"}]})

    stored = nav.normalize(layout)
    assert stored["sections"][0] == {"id": "custom_1", "title": "Insights",
                                     "items": [{"id": "reports", "label": "My reports"}]}
    assert _section(stored, "discover")["title"] == "Explore"
    assert "reports" not in [i["id"] for i in _section(stored, "discover")["items"]]


def test_missing_pages_return_to_their_default_section():
    stored = nav.normalize({"sections": [{"id": "discover", "items": [{"id": "reports"}]}]})
    assert [s["id"] for s in stored["sections"]] == ["discover", "data_ai", "learn", "watch_tower", "control_tower"]
    assert [i["id"] for i in _section(stored, "discover")["items"]] == [
        "reports", "home", "data_discovery", "requests",
    ]


def test_blank_names_fall_back_to_defaults_but_a_new_section_needs_one():
    layout = _expanded_default()
    _section(layout, "learn")["title"] = "  "
    _section(layout, "learn")["items"][0]["label"] = ""
    expanded = nav.expand(nav.normalize(layout))
    assert _section(expanded, "learn")["title"] == "Learn & Share"
    assert _section(expanded, "learn")["items"][0]["label"] == "Training"

    layout["sections"].append({"id": "", "title": "", "items": []})
    with pytest.raises(ValueError, match="needs a name"):
        nav.normalize(layout)


def test_duplicate_section_ids_are_rejected():
    layout = _expanded_default()
    layout["sections"].append({"id": "learn", "title": "More", "items": []})
    with pytest.raises(ValueError, match="different name"):
        nav.normalize(layout)


@pytest.mark.parametrize("bad", ["text", ["a"], {"sections": "x"}, {"sections": ["x"]}])
def test_malformed_layouts_are_rejected(bad):
    with pytest.raises(ValueError):
        nav.normalize(bad)


def test_expand_survives_a_broken_stored_layout():
    assert nav.expand({"sections": "nonsense"}) == _expanded_default()


def test_resolve_section_matches_id_current_or_default_title():
    layout = _expanded_default()
    _section(layout, "data_ai")["title"] = "Tools"
    lookup = nav.Layout(nav.expand(nav.normalize(layout)))
    assert lookup.resolve_section("Build & Customize") == "data_ai"  # earlier name
    assert lookup.resolve_section("Data & AI") == "data_ai"
    assert lookup.resolve_section("Discover & Analyze") == "discover"
    assert lookup.resolve_section("tools") == "data_ai"
    assert lookup.resolve_section("data_ai") == "data_ai"
    assert lookup.resolve_section("Elsewhere") is None
    assert lookup.resolve_section("") is None


# --- the setting -----------------------------------------------------------

def test_setting_is_stored_trimmed_and_shown_expanded(live_config):
    layout = _expanded_default()
    _section(layout, "discover")["items"][1]["label"] = "Find data"
    state = _save(layout)

    stored = live_config["ui"]["navigation"]
    assert _section(stored, "discover")["items"][1] == {"id": "data_discovery", "label": "Find data"}
    field = next(f for f in state["fields"] if f["key"] == nav.SETTING_KEY)
    assert field["group"] == ss.SIDEBAR_GROUP
    assert _section(field["value"], "discover")["items"][1]["label"] == "Find data"
    assert field["default"] == _expanded_default()


def test_unset_setting_reports_the_default(live_config):
    field = next(f for f in ss.get_state()["fields"] if f["key"] == nav.SETTING_KEY)
    assert field["value"] == _expanded_default()


def test_refresh_does_not_reapply_an_unchanged_layout(live_config):
    layout = _expanded_default()
    _section(layout, "learn")["title"] = "Learning"
    _save(layout)
    stored = copy.deepcopy(live_config["ui"]["navigation"])

    class _Row:
        key = nav.SETTING_KEY
        value = stored

    class _RefreshQuery:
        def filter(self, *_a, **_k):
            return self

        def all(self):
            return [_Row()]

    class _Db:
        def query(self, _model):
            return _RefreshQuery()

        def rollback(self):
            pass

    assert ss.refresh_overrides(_Db(), "yaml:ui.") == []


# --- Settings names and placement follow the sidebar -----------------------

def test_renaming_sections_and_pages_flows_into_settings(live_config):
    layout = _expanded_default()
    _section(layout, "watch_tower")["title"] = "Governance"
    for item in _section(layout, "discover")["items"]:
        if item["id"] == "data_discovery":
            item["label"] = "Data Finder"
    for item in _section(layout, "watch_tower")["items"]:
        if item["id"] == "certification":
            item["label"] = "Contracts"
    state = _save(layout)

    titles = [s["title"] for s in state["sections"]]
    assert "Governance" in titles and "Watch Tower" not in titles
    assert state["group_labels"] == {ss.DISCOVER_GROUP: "Data Finder", "Data Certification": "Contracts"}

    caps = {c["id"]: c for c in state["capabilities"]}
    assert caps["data_discovery"]["label"] == "Data Finder"
    assert caps["sentinel"]["section"] == "Governance"
    assert caps["governance"]["section"] == "Governance"
    assert caps["governance"]["tabs"][0]["label"] == "Show Contracts"
    assert "Governance" in state["capability_sections"]


def test_moving_a_page_moves_its_settings_page(live_config):
    layout = _expanded_default()
    ct = _section(layout, "control_tower")["items"]
    workflows = next(i for i in ct if i["id"] == "workflows")
    ct.remove(workflows)
    _section(layout, "watch_tower")["items"].append(workflows)
    state = _save(layout)

    by_title = {s["title"]: s["groups"] for s in state["sections"]}
    assert by_title["Watch Tower"][-1] == "Workflow Studio"
    assert "Workflow Studio" not in by_title["Control Tower"]
    caps = {c["id"]: c for c in state["capabilities"]}
    assert caps["workflow_studio"]["section"] == "Watch Tower"


def test_reordering_and_new_sections_reorder_settings(live_config):
    layout = _expanded_default()
    sections = layout["sections"]
    control = _section(layout, "control_tower")
    sections.remove(control)
    sections.insert(0, control)
    # A new section holding Discover gets a Settings section of its own.
    discover_items = _section(layout, "discover")["items"]
    page = next(i for i in discover_items if i["id"] == "data_discovery")
    discover_items.remove(page)
    sections.append({"id": "custom_1", "title": "Data", "items": [page]})
    state = _save(layout)

    titles = [s["title"] for s in state["sections"]]
    assert titles == ["General", "Control Tower", "Discover & Request", "Requests & Approvals",
                      "Learn & Share", "Watch Tower", "Data", "Platform"]
    assert dict((s["title"], s["groups"]) for s in state["sections"])["Data"] == [ss.DISCOVER_GROUP]
    # Every group is still shown exactly once.
    groups = [g for s in state["sections"] for g in s["groups"]]
    assert sorted(groups) == sorted(g for s in ss.SECTIONS for g in s["groups"])


def test_removing_a_section_keeps_its_unlinked_settings_pages(live_config):
    layout = _expanded_default()
    learn = _section(layout, "learn")
    layout["sections"].remove(learn)
    _section(layout, "discover")["items"].extend(learn["items"])
    state = _save(layout)

    by_title = {s["title"]: s["groups"] for s in state["sections"]}
    # Calendar and Training follow their pages; Links & Embedded Apps keeps the old section.
    assert by_title["Learn & Share"] == ["Links & Embedded Apps"]
    assert by_title["Discover & Request"][-2:] == ["Calendar", ss.TRAINING_GROUP]


# --- branding --------------------------------------------------------------

@pytest.mark.asyncio
async def test_branding_serves_the_layout_and_places_embedded_apps(live_config):
    layout = _expanded_default()
    _section(layout, "data_ai")["title"] = "Tools"
    _save(layout)
    live_config["embedded_apps"] = [
        {"id": "a", "title": "A", "url": "https://a.example.com"},
        {"id": "b", "title": "B", "url": "https://b.example.com", "group": "Elsewhere"},
        {"id": "c", "title": "C", "url": "https://c.example.com", "group": "learn"},
    ]
    body = await branding.get_branding()

    assert _section(body["ui"]["navigation"], "data_ai")["title"] == "Tools"
    apps = {a["id"]: a for a in body["embedded_apps"]}
    assert apps["a"]["section"] == "data_ai"
    assert "section" not in apps["b"] and apps["b"]["group"] == "Elsewhere"
    assert apps["c"]["section"] == "learn"


def test_the_assistant_names_the_discover_page_as_the_sidebar_does(live_config):
    from app.agents import prompts

    live_config["ui"]["tabs"]["data_discovery"] = True
    live_config["features"]["data_discovery"] = True
    assert "[Discover](/discovery)" in prompts._get_pages_section()

    layout = _expanded_default()
    _section(layout, "discover")["items"][1]["label"] = "Data Finder"
    _save(layout)
    assert "[Data Finder](/discovery)" in prompts._get_pages_section()
