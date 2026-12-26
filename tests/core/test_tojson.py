"""
toJson: what an app may put into a unit reaches the page as plain JSON, with orjson and without it.
"""
import collections
import dataclasses
import datetime
import decimal
import enum
import json
import pathlib
import types
import uuid

import pytest

from unisi import tojson
from unisi.common import Message, toJson
from unisi.containers import Block
from unisi.units import Button, ChangedProxy, Edit


@pytest.fixture(params=["orjson", "json"], autouse=True)
def encoder(request, monkeypatch):
    if request.param == "json":
        monkeypatch.setattr(tojson, "orjson", None)
    elif not tojson.orjson:
        pytest.skip("orjson is not installed")


def sent(value):
    def constant(name):
        raise AssertionError(f"{name} is not JSON: a page can not read the message")
    return json.loads(toJson(value), parse_constant=constant)


class Color(enum.Enum):
    RED = "r"


class Text(str):
    pass


@dataclasses.dataclass
class Row:
    name: str
    _hidden: int = 2


Point = collections.namedtuple("Point", "x y")


class Slots:
    __slots__ = "a", "b"

    def __init__(self):
        self.a, self.b = 1, [2]


class Called:
    def __init__(self):
        self.a = 1

    def __call__(self):
        pass


def function():
    pass


@pytest.mark.parametrize("value, expected", [
    ("текст \"\\\n", "текст \"\\\n"),
    ([1, 1.5, True, None], [1, 1.5, True, None]),
    ({1: "a", 2.5: "b", None: "c", False: "d", "e": {}}, {"1": "a", "2.5": "b", "null": "c", "false": "d", "e": {}}),
    ({(1, 2): "a"}, {"(1, 2)": "a"}),
    ([float("nan"), float("inf"), 1.0], [None, None, 1.0]),
    (2 ** 70, 2 ** 70),
    ("\ud800", "\ud800"),
    ((1, (2,)), [1, [2]]),
    (Point(1, 2), [1, 2]),
    ({7}, [7]),
    (range(3), [0, 1, 2]),
    (collections.deque([1, 2]), [1, 2]),
    (collections.OrderedDict(a=1), {"a": 1}),
    (Text("t"), "t"),
    (Color.RED, "r"),
    (decimal.Decimal("1.10"), "1.10"),
    (uuid.UUID(int=1), str(uuid.UUID(int=1))),
    (pathlib.PurePosixPath("a/b"), "a/b"),
    (datetime.date(2026, 1, 2), "2026-01-02"),
    (datetime.datetime(2026, 1, 2, 3, 4, 5), "2026-01-02T03:04:05"),
    (types.SimpleNamespace(a=types.SimpleNamespace(b=1)), {"a": {"b": 1}}),
    (Row("n"), {"name": "n", "_hidden": 2}),
    (Slots(), {"a": 1, "b": [2]}),
    (Called(), {"a": 1}),
    ([function, Row, json, object()], [None] * 4),
])
def test_a_value(value, expected):
    assert sent(value) == expected
    assert sent({"value": [value]}) == {"value": [expected]}


def test_numpy():
    np = pytest.importorskip("numpy")
    assert sent([np.int64(1), np.float32(.5), np.array([[1, 2], [3, 4]]), np.array([1, float("nan")])]) \
        == [1, .5, [[1, 2], [3, 4]], [1, None]]


def test_a_unit_goes_without_its_handlers_and_inner_fields():
    edit = Edit("Name", [1], lambda *_: None)
    edit.value = ChangedProxy([1, {"a": ChangedProxy([2], edit)}], edit)
    assert sent(Message(edit)) == {"type": "update", "updates": [{"data": {**sent(edit)}}]}
    assert sent(edit)["value"] == [1, {"a": [2]}]
    assert not [name for name in sent(edit) if name[0] == "_"]


def test_units_that_refer_to_one_another():
    # their screen has to open: a unit that is met inside itself is null there, one that has its copy goes as this copy
    first, second = Edit("First", 1), Edit("Second", 2)
    first.pair, second.pair = second, first
    units = sent(Block("Both", first, second))["value"]
    assert [unit["name"] for unit in units] == ["First", "Second"]
    assert units[0]["pair"] == {**units[1], "pair": None}


def test_many_objects_that_refer_to_one_another_take_no_time():
    # a copy for each way that leads to an object would be a factorial of their number
    group = [types.SimpleNamespace(n=n) for n in range(12)]
    for one in group:
        one.others = group
    assert [one["n"] for one in sent(group)] == list(range(12))


def test_the_same_object_in_two_places_is_in_both():
    shared, cycle = Button("Go"), []
    cycle.append(cycle)
    for value in ([shared, shared], [shared, shared, cycle]):       # the second one goes the slow way
        assert [unit["name"] for unit in sent(value)[:2]] == ["Go", "Go"]


def test_an_error_of_the_object_itself_is_raised():
    class Stateless:
        def __getstate__(self):
            raise RuntimeError("no state")
    with pytest.raises(Exception, match="no state|Type is not JSON serializable"):
        toJson({"value": Stateless()})
