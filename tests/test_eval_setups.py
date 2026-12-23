import re

import core
from evals import setups


def test_setup_a_is_the_five_gateway_tools_and_b_is_one_tool_per_action():
    a, b = setups.tools_a(), setups.tools_b()
    assert {t["name"] for t in a} == {"find_actions", "run_read_action", "run_write_action", "list_connections", "find_setup"}
    assert len(b) == len(setups.all_actions()) == 86
    names = [t["name"] for t in b]
    assert len(set(names)) == len(names) and all(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", n) for n in names)
    assert all(t["description"] and t["input_schema"]["type"] == "object" for t in a + b)


def test_search_registry_gives_a_the_same_86_actions(monkeypatch):
    monkeypatch.setattr(core, "ACTIONS", {})
    setups.search_registry()
    assert len(core.ACTIONS) == 86
