"""Occupancy and construction-type labels must be named by the text (made-up text)."""

from extract.labels import grounded, named_groups, named_types


def _app(occ=(), types=(), other=()):
    return {"occupancy": list(occ), "construction_type": list(types), "element": [], "hazard": [], "other": list(other)}


def test_group_lists_and_names():
    text = "Floors in Groups A, B and I-2 shall ... In mercantile occupancies ... DISPLAY IN GROUP M AND S AREAS"
    assert {"A", "B", "I-2", "M", "S"} <= named_groups(text)


def test_bare_subgroup_in_table():
    assert "H-1" in named_groups("Division 1.1 H-1 1e, g NA")


def test_single_letters_need_group_context():
    assert named_groups("A permit is required. Every widget shall be E-rated.") == set()


def test_types():
    assert named_types("In Types III and V construction ...") == {"III", "V"}
    assert named_types("buildings of Type IIB or heavy timber") == {"IIB", "HEAVY TIMBER"}


def test_named_labels_kept():
    app, dropped = grounded(_app(occ=["I", "R-2"], types=["Type II"]), "Groups I-1 and R-2 in Type IIA buildings")
    assert dropped == [] and app["occupancy"] == ["I", "R-2"] and app["construction_type"] == ["Type II"]


def test_invented_label_clears_the_key():
    # keeping only III and V would turn "all types" into exactly the exception's types
    text = "shall be noncombustible. Exception: In Types III and V construction, wood is permitted."
    app, dropped = grounded(_app(types=["Type I", "Type III", "Type V"]), text)
    assert app["construction_type"] == [] and dropped == ["construction_type 'Type I'"]


def test_groups_that_do_not_exist_are_dropped():
    app, dropped = grounded(_app(occ=["A", "K"]), "Group A occupancies")
    assert app["occupancy"] == [] and dropped == ["occupancy 'K'"]


def test_descriptions_move_to_other():
    app, dropped = grounded(_app(occ=["B", "live/work units"], other=["sprinklered"]), "in Groups B and M")
    assert dropped == [] and app["occupancy"] == ["B"] and app["other"] == ["sprinklered", "live/work units"]


def test_bare_construction_types_are_checked_not_moved():
    app, dropped = grounded(_app(types=["I", "II", "V"]), "sample text that names no construction type")
    assert app["construction_type"] == [] and app["other"] == [] and len(dropped) == 3
    app, dropped = grounded(_app(types=["II-B"]), "buildings of Type IIB construction")
    assert dropped == [] and app["construction_type"] == ["II-B"]
