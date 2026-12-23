import pytest

import core
from core import GatewayError

FIELDS = {"name", "type", "use_for", "steps", "checked_on"}


def test_known_name_returns_steps():
    (item,) = core.find_setup(["xlsx"])["items"]
    assert item["name"] == "xlsx" and item["type"] == "skill" and item["steps"]
    assert core.find_setup(["google drive"])["items"][0]["name"] == "Google Drive"  # exact name, any case
    assert "checked_on" not in item


def test_no_names_returns_whole_catalog_without_steps():
    items = core.find_setup()["items"]
    assert len(items) == len(core.CATALOG) == 10
    assert all("steps" not in i for i in items)


def test_empty_names_same_as_no_names():
    assert core.find_setup([]) == core.find_setup() == core.find_setup(None)


def test_zoho_note_and_team_note():
    zoho = core.find_setup(["Zoho CRM"])["items"][0]["steps"]
    assert any("Connect Claude to Zoho CRM" in s for s in zoho)
    for i in core.CATALOG:
        assert (i["type"] == "skill") or any("Team or Enterprise" in s for s in i["steps"])
        assert i["checked_on"] == "unconfirmed"


def test_unknown_name_is_refused_and_lists_valid_names():
    with pytest.raises(GatewayError) as e:
        core.find_setup(["xlsx", "Notion"])
    assert e.value.code == "UNKNOWN_SETUP_NAME" and "Slack" in e.value.message


def test_more_than_three_names_refused():
    with pytest.raises(GatewayError) as e:
        core.find_setup(["xlsx", "pptx", "docx", "pdf"])
    assert e.value.code == "INVALID_INPUT"


def test_every_catalog_entry_is_complete():
    names = [i["name"].lower() for i in core.CATALOG]
    assert len(names) == len(set(names))
    for i in core.CATALOG:
        assert set(i) == FIELDS and i["type"] in ("skill", "connector")
        assert all(i[k] for k in FIELDS) and all(isinstance(s, str) and s for s in i["steps"])
