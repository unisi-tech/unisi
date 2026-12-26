"""
Two users at the same rows: what one of them has selected, edits or deletes stays the same row while the other deletes those above it
(docs/protocol.md 4.1, `rows`; docs/persistent_tables.md 3.8).
"""
import asyncio

import pytest

from conftest import TABLE

pytestmark = pytest.mark.asyncio

# what the handlers of the table have been given
LOG = TABLE + """
log = []
def heard(event, handler, result=None):
    def on(table, value):
        log.append((event, value))
        return handler(table, value) if handler else result
    return on
t.changed = heard('changed', lambda table, value: setattr(table, 'value', value))
t.modify = heard('modify', accept_cell_value)
t.delete = heard('delete', delete_table_row)
t.update = heard('update', None)
t.complete = heard('complete', None, ['a', 'b'])
"""
PLAIN = LOG + "blocks = [Block('B', [], t)]\n"
MANY = PLAIN.replace("value=None", "value=[]")
SOURCE = {"one": PLAIN, "several": MANY}


def chosen(app, number=0, name="t"):
    """the first cells of the rows that a handler finds by the selection"""
    table = getattr(app.users[number].screen_module, name)
    return [table.rows[number][0] for number in table.selected_list]


# ── what is selected ────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("select, delete, left", [
    (10, 5, ["n10"]), (10, 10, []), (10, 15, ["n10"]), ([3, 12], 5, ["n3", "n12"]), ([3, 12], 3, ["n12"]), ([12, 3], 0, ["n12", "n3"])])
async def test_regression_the_same_row_is_selected_after_another_user_has_deleted_one(run, select, delete, left):
    """The one below it was: a button that deletes or edits what is selected took another row."""
    app = await run(MANY if isinstance(select, list) else PLAIN)
    a, b = await app.pages(2)
    await a.say(select)
    await b.delete(delete)
    assert chosen(app) == left
    assert app.users[0].screen_module.t.value == ([app.names().index(name) for name in left] if isinstance(select, list) else
                                                  app.names().index(left[0]) if left else None)


async def test_the_selection_on_a_screen_that_is_not_shown(run):
    app = await run(PLAIN, PLAIN.replace("name = 'X'", "name = 'Y'"))
    a, b = await app.pages(2)
    await a.say(10)
    await a.send("Y", path=["root"])
    await a.answer()
    a.screen = "Y"
    await a.say(20)
    await b.delete(5)
    assert chosen(app) == ["n20"]
    await a.send("X", path=["root"])
    await a.answer()
    assert chosen(app) == ["n10"]


@pytest.mark.parametrize("work, left", [
    ("del t.rows[5]", "n10"), ("del t.rows[2:6]", "n10"), ("del t.rows[-1]", "n10"), ("t.rows.pop(9); t.rows.remove(t.rows[3])", "n10"),
    ("t.rows.clear()", None), ("t.rows.append(['new', 1]); t.rows[0][0] = 'x'", "n10"), ("del t.rows[t.value]", None)])
async def test_the_selection_after_the_work_of_a_handler(run, work, left):
    app = await run(PLAIN.replace("blocks = [", f"def work(*_): {work}\nblocks = [Block('C', [Button('Work', work)]), "))
    a = await app.open()
    await a.say(10)
    await a.say(None, path=["Work", "C"])
    assert chosen(app) == ([left] if left else []) and (left or app.users[0].screen_module.t.value is None)


async def test_the_selection_of_found_rows_has_numbers_of_its_own(run):
    app = await run(PLAIN.replace("blocks = [", "def work(*_): del t.rows[0]\nblocks = [Block('C', [Button('Work', work)]), "))
    a, b = await app.pages(2)
    await a.say("n2", "search")                     # n2, n20 ... n24
    await a.say(2)
    await b.delete(1)
    assert chosen(app) == ["n21"]
    await a.say(None, path=["Work", "C"])           # n2, the first that is found
    assert chosen(app) == ["n21"] and app.users[0].screen_module.t.value == 1 and "n2" not in app.names()


async def test_a_session_that_has_gone_is_not_kept(run):
    import gc
    app = await run(PLAIN)
    a = await app.open()
    screen, units = app.users[0].screen_module, app.table.list.units
    assert {*units} == {screen.t, app.users[0].page.tables[screen.t]}
    screen.t.rows = app.table.search_rows("n2")
    assert screen.t in screen.t.rows.units
    del screen.t.rows[0]
    assert len(app.names()) == 24


# ── rows are named in a message ─────────────────────────────────────────────────────────────────────────────────

async def late(run, source=PLAIN):
    """the page a has not been told yet that n5 is not there: its numbers are of the time before"""
    app = await run(source)
    a, b = await app.pages(2)
    await b.delete(5)
    return app, a


def heard(app):
    return app.users[0].screen_module.log


@pytest.mark.parametrize("source, value, there", [("one", 10, 9), ("several", [10, 3], [9, 3]), ("several", [12, 5], [11]),
                                                  ("one", 5, None), ("several", [5], [])])
async def test_changed(run, source, value, there):
    app, a = await late(run, SOURCE[source])
    await a.say(value, rows=a.keys(*(value if isinstance(value, list) else [value])))
    assert heard(app) == [("changed", there)] and app.users[0].screen_module.t.value == there
    await a.sync()
    assert a.value == there and a.told()[-1] == ("value", None)


async def test_nothing_is_selected(run):
    app, a = await late(run)
    await a.say(None, rows=[])
    assert heard(app) == [("changed", None)]


async def test_modify(run):
    app, a = await late(run)
    keys = a.keys(10)
    await a.edit(10, "edited", rows=keys)
    assert heard(app) == [("modify", {"delta": 9, "cell": 0, "value": "edited", "id": 9})]
    await a.sync()
    assert a.shows == app.names() and app.names()[8:11] == ["n9", "edited", "n11"]


async def test_modify_of_a_row_that_is_not_there(run):
    app, a = await late(run)
    keys = a.keys(5)
    assert await a.edit(5, "edited", rows=keys) is None
    await a.sync()
    assert heard(app) == [] and a.shows == app.names() and "edited" not in app.names()


@pytest.mark.parametrize("numbers, there", [([10], 9), ([10, 3], [9, 3]), ([12, 5, 3], [11, 3]), ([3, 5], [3])])
async def test_delete(run, numbers, there):
    app, a = await late(run)
    keys, names = a.keys(*numbers), [a.shows[number] for number in numbers]
    await a.delete(*numbers, rows=keys)
    assert heard(app) == [("delete", sorted(there, reverse=True) if isinstance(there, list) else there)]
    assert not {*names} & {*app.names()} and len(app.names()) == 25 - len({*names, "n5"})
    await (await a.sync()).load()
    assert a.shows == app.names()


@pytest.mark.parametrize("count", [25, 22])
async def test_delete_of_a_row_that_is_not_there(run, count):
    """The page has taken away one row more, its own and the one that it was told of: the last portion would not be read."""
    app, a = await late(run, PLAIN.replace("range(25)", f"range({count})"))
    assert await a.say(a.taken(5), "delete", rows=[6]) is None
    await (await a.sync()).load()
    assert heard(app) == [] and a.shows == app.names() and len(app.names()) == count - 1


async def test_delete_of_a_row_whose_deletion_has_not_been_told_yet(run):
    app = await run(PLAIN.replace("blocks = [", "def work(*_): del t.rows[5]\nblocks = [Block('C', [Button('Work', work)]), "))
    a, b = await app.pages(2)
    await a.ws.send_json([{"path": ["Work", "C"], "event": "changed", "value": None, "screen": "X"},
                          {"path": ["T", "B"], "event": "delete", "value": a.taken(5, 7), "rows": [6, 8], "screen": "X"}])
    await a.answer()
    await a.sync()
    assert heard(app) == [("delete", [6])] and a.told() == [] and a.shows == app.names() and len(app.names()) == 23
    assert (await b.sync()).shows == app.names()


async def test_enter_and_the_list_of_a_cell(run):
    app, a = await late(run)
    assert await a.say(["text", [10, 0]], "update", rows=a.keys(10)) is None
    answer = await a.say(["te", [10, 0]], "complete", rows=[11])
    assert heard(app) == [("update", ["text", [9, 0]]), ("complete", ["te", [9, 0]])]
    # (the client finds its query by the message as it has sent it)
    assert answer["value"] == ["a", "b"] and answer["message"]["value"] == ["te", [10, 0]]


async def test_enter_and_the_list_of_a_cell_that_is_not_there(run):
    app, a = await late(run)
    assert await a.say(["text", [5, 0]], "update", rows=[6]) is None
    answer = await a.say(["te", [5, 0]], "complete", rows=[6])
    assert heard(app) == [] and answer["type"] == "complete" and answer["value"] == []


async def test_without_rows_a_number_is_a_number(run):
    app, a = await late(run)
    await a.say(10)
    assert heard(app) == [("changed", 10)] and chosen(app) == ["n11"]
    await a.sync()
    assert a.told() == [("delete", 5)]


async def test_the_rows_that_are_found(run):
    """The page shows them by numbers of their own; the search may be another one by the time the message comes."""
    app = await run(PLAIN)
    a = await app.open()
    keys = a.keys(20, 12)
    await a.send("n2", "search")
    await a.say(20, rows=keys[:1])
    assert chosen(app) == ["n20"] and app.users[0].screen_module.t.value == 1
    since = len(a.log)
    await a.answer()
    await a.sync()
    assert a.value == 1 and not any(a.tables(message) for message in a.log[since:])     # that alone: the rows are the same
    await a.say(12, rows=keys[1:])
    assert chosen(app) == []


# ── where the selected rows are ─────────────────────────────────────────────────────────────────────────────────

def choosing(work, source=PLAIN):
    """the handler of what is selected does this"""
    return source.replace("t.modify =", f"""
go = asyncio.Event()
async def choose(table, value):
    log.append(('changed', value))
    {work}
t.changed = choose
t.modify =""")


@pytest.mark.parametrize("value, delete, there", [(10, 5, 9), (10, 10, None), (10, 15, 10), ([12, 3], 5, [11, 3]), ([12, 3], 3, [11])])
async def test_the_rows_are_told_where_they_are_when_the_answer_goes(run, value, delete, there):
    """Another user deletes a row while the handler is at work, before it does its own and after that."""
    several = isinstance(value, list)
    app = await run(choosing("table.value = value; await go.wait()", MANY if several else PLAIN))
    a, b = await app.pages(2)
    await a.send(value, rows=a.keys(*(value if several else [value])))
    while not heard(app):
        await asyncio.sleep(.001)
    await b.delete(delete)
    app.users[0].screen_module.go.set()
    await a.answer()
    await a.sync()
    assert a.value == there == app.users[0].screen_module.t.value


@pytest.mark.parametrize("work, there, told", [
    ("await user.progress('...', table); table.value = value", 10, True),       # the page has got the table as it was before
    ("table.value = value; await user.progress('...', table)", 10, False),
    ("await user.progress('...', table)", None, False),                         # it does not take it
    ("table.value = 3; return table", 3, False), ("table.value = value; return table", 10, False), ("table.value = value", 10, True)])
async def test_what_is_selected_is_in_the_table_that_the_handler_shows(run, work, there, told):
    app = await run(choosing(work))
    a = await app.open()
    await a.say(10, rows=a.keys(10))
    await a.sync()
    await a.sync()
    assert app.users[0].screen_module.t.value == there and a.value == there and a.told() == [("value", None)] * told


# ── the page has deleted rows, and the server has not come to it yet ────────────────────────────────────────────

BUSY = PLAIN.replace("blocks = [", """
go = asyncio.Event()
async def work(*_): await go.wait()
def more(*_): t.rows.extend([[f'more{i}', i] for i in range(12)])
blocks = [Block('C', [Button('Work', work), Button('More', more)]), """)


@pytest.mark.parametrize("whole", [True, False], ids=["read", "not read"])
@pytest.mark.parametrize("does", [lambda b: b.delete(2), lambda b: b.delete(7), lambda b: b.delete(5), lambda b: b.delete(9, 5, 0),
                                  lambda b: b.delete(12), lambda b: b.delete(24), lambda b: b.edit(3, "new"), lambda b: b.edit(5, "new"),
                                  lambda b: b.edit(20, "new"), lambda b: b.say("", "append"), lambda b: b.say(None, path=["More", "C"])],
                         ids=["above", "between", "the same", "several", "below", "the last", "edit above", "edit the same", "edit below",
                              "append", "append several"])
async def test_others_change_the_rows_that_the_page_has_not_got_any_more(run, does, whole):
    """The numbers count the rows that it has taken away: it finds the others by their keys, and nothing has to be read again."""
    app = await run(BUSY)
    a, (b, other) = await app.open(whole=whole), await app.pages(2)
    await a.send(None, path=["Work", "C"])
    await a.send(a.taken(5, 8), "delete", rows=[6, 9])
    await does(b)
    await other.sync()
    while len(a.told()) < len(other.told()):
        await a.receive()
    left = [row for row in other.rows if not row or row[-1] not in (6, 9)]
    assert len(a.rows) == len(left) and all(None in (row, there) or row == there for row, there in zip(a.rows, left))
    assert not whole or a.rows.count(None) in (0, 12)       # (the new ones that came several at once)
    app.users[0].screen_module.go.set()
    await a.answer()
    await a.answer()
    await (await a.sync()).load()
    assert a.shows == app.names() and not {"n5", "n8"} & {*a.shows}


async def test_a_row_that_the_page_has_not_read(run):
    """It is selected, and the page knows only its number: a number is a number then."""
    app, a = await late(run, MANY)
    await a.say([20, 10], rows=[None, 11])
    await a.say([99, 10, -1], rows=[None, 11, None])
    assert heard(app) == [("changed", [20, 9]), ("changed", [9])]
    await a.say("n24", "search")
    await a.say([5], rows=[None])                   # there is one row, and it is not that one
    assert heard(app)[-1] == ("changed", [])


@pytest.mark.parametrize("event", ["changed", "delete"])
async def test_a_row_is_named_once(run, event):
    """The number of a row that the page has not read may be that of another one of these by now."""
    app, a = await late(run)
    await a.say([10, 9, 3], event, rows=[11, None, 4])
    assert heard(app) == [(event, [9, 3])] and ("n11" in app.names()) and len(app.names()) == (22 if event == "delete" else 24)


# ── a page has selected all the rows, and has read some of them ────────────────────────────────────────────────

FORGETS = MANY.replace("lambda table, value: setattr(table, 'value', value)", "lambda table, value: None").replace("value=[]", "value=[3]")


async def all_but(run, source, spare, *portions):
    """the page has read the first portion and these ones, and has selected all the rows but this one of them"""
    app = await run(source)
    a = await app.open(whole=False)
    for start in portions:
        await a.say(start, "get")
    await select(a, *range(25))
    await select(a, *(number for number in range(25) if number != spare))
    return app, a


async def select(page, *numbers):
    return await page.say([*numbers], rows=page.keys(*numbers))


@pytest.mark.parametrize("source", [MANY, FORGETS], ids=["the handler keeps it", "it does not"])
@pytest.mark.parametrize("theirs", [(), (5,), (15,), (22,), (20,), (0, 12, 24), (19, 21)])
async def test_the_rows_that_a_page_has_not_read_are_deleted_and_no_others(run, source, theirs):
    """It knows their numbers only, and another user has deleted some rows meanwhile: the row that it has left went, and one of these stayed."""
    app, a = await all_but(run, source, 20, 20)
    b = await app.open()
    if theirs:
        await b.delete(*theirs)
    numbers = [number for number in range(25) if number != 20]
    await a.delete(*numbers, rows=a.keys(*numbers))
    left = [] if 20 in theirs else ["n20"]
    assert app.names() == left and app.users[0].screen_module.t.value == []
    for page in a, b:
        await (await page.sync()).load()
        assert page.shows == left


async def test_one_row_that_a_page_has_not_read_is_deleted(run):
    """The app has selected it."""
    app = await run(PLAIN.replace("value=None", "value=17"))
    a, b = await app.open(whole=False), await app.open()
    await b.delete(3)
    await a.delete(17, rows=[None])
    assert "n17" not in app.names() and len(app.names()) == 23
    await (await a.sync()).load()
    assert a.shows == app.names()


async def test_all_the_rows_are_selected_and_it_is_not_all_read_for_that(run):
    app, a = await all_but(run, MANY, 20, 20)
    table, reads, read = app.table, [], app.table.read_rows
    await a.say([], rows=[])
    table.list.past()
    table.read_rows = lambda *args, **how: reads.append(how.get("skip")) or read(*args, **how)
    await select(a, *range(25))
    assert heard(app)[-1] == ("changed", [*range(25)]) and set(reads) <= {0, 20}
    await a.sync()
    assert a.value == [*range(25)]


@pytest.mark.parametrize("rows", [[], [1, 2], 11, "k", {"a": 1}])
async def test_a_wrong_list_of_rows_is_an_error(run, rows):
    app, a = await late(run)
    assert (await a.say(10, "delete", rows=rows))["type"] == "error"
    assert heard(app) == [] and len(app.names()) == 24
