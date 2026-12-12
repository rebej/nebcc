"""The list_controls filter, without the database."""

from mcp_server.tools import matches

APP = {"occupancy": ["R-3"], "element": ["smoke alarm"], "hazard": []}


def test_value_matches_substring():
    assert matches(APP, ["R314.3"], {"occupancy": "r-3"}, None)


def test_value_mismatch_drops_control():
    assert not matches(APP, ["R314.3"], {"occupancy": "a-2"}, None)


def test_empty_or_missing_key_is_unlimited():
    assert matches(APP, ["R314.3"], {"hazard": "flood"}, None)
    assert matches(APP, ["R314.3"], {"construction_type": "v-b"}, None)


def test_all_filters_must_pass():
    assert matches(APP, ["R314.3"], {"occupancy": "r-3", "element": "smoke"}, None)
    assert not matches(APP, ["R314.3"], {"occupancy": "r-3", "element": "deck"}, None)


def test_section_prefix():
    assert matches(APP, ["R314.3", "R315.2"], {}, "R315")
    assert not matches(APP, ["R314.3"], {}, "R5")


def test_clean_applicability_drops_placeholders():
    from extract.validate import clean_applicability

    raw = {
        "occupancy": ["[]", "[all]", "[R-3]", "R-3"],
        "hazard": ["[none]", "no hazard specified", "flood hazard area"],
        "element": ["none specified"],
        "other": ["[other]", "N/A"],
    }
    assert clean_applicability(raw) == {"occupancy": ["R-3"], "construction_type": [], "element": [],
                                        "hazard": ["flood hazard area"], "other": []}  # fmt: skip
