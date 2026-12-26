"""
Whoever changes the rows of a table of the database -- a page, a handler, a task in the background, a thread -- every page that
shows them is told of it at once, in the order of the changes (docs/protocol.md, 3.6). The changes waited in a queue for the next
answer to any page, and went out as if that page had made them: the one who had deleted a row got its deletion back, and
another row went from the screen; the others did not know of it; what was done in the background nobody knew.
"""
import asyncio
import threading

import pytest

from conftest import TABLE

pytestmark = pytest.mark.asyncio

PLAIN = TABLE + "blocks = [Block('B', [], t)]\n"


async def same(app, *pages):
    """each page shows what is in the database"""
    names = app.names()
    for page in pages:
        await page.sync()
        assert len(page.rows) == len(names)
        await page.load()
        assert page.shows == names


# ── who is told, and of what ────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("does", [lambda a: a.delete(5), lambda a: a.delete(12, 3, 24), lambda a: a.edit(14, "new"),
                                  lambda a: a.say("", "append"), lambda a: a.delete(24), lambda a: a.delete(*range(25))],
                         ids=["delete", "delete several", "edit", "append", "delete the last", "delete all"])
async def test_what_a_page_does_the_others_see_and_it_is_not_told(run, does):
    app = await run(PLAIN)
    a, b, c = await app.pages(3)
    await does(a)
    await same(app, a, b, c)
    assert a.told() == [] and b.told() and b.told() == c.told()


async def test_the_messages(run):
    app = await run(TABLE + "blocks = [Block('Outer', [], Block('B', [], t))]\n")
    a, b = await app.pages(2, path=["T", "B", "Outer"])
    since = len(b.log)
    await a.delete(5)
    await a.edit(1, "new")
    row = (await a.say("", "append"))["value"]
    await b.sync()
    where = {"path": ["T", "B", "Outer"], "element": "T", "block": "Outer"}
    assert b.log[since:-1] == [{"type": "action", "push": True, **change, **where} for change in (
        {"update": "delete", "index": 5, "key": 6}, {"update": "update", "index": 1, "data": ["new", 1, 2]},
        {"update": "add", "index": 24, "data": row})]


async def test_it_is_told_while_the_handler_is_still_at_work(run):
    app = await run(TABLE + """
async def on_delete(table, value):
    delete_table_row(table, value)
    await table.go.wait()
t.delete, t.go = on_delete, asyncio.Event()
blocks = [Block('B', [], t)]
""")
    a, b = await app.pages(2)
    await a.send(a.taken(5), "delete")
    assert (await b.until(lambda m: m and m["type"] == "action"))["index"] == 5
    await b.edit(7, "by the other")             # its answer goes before that of the first one
    b.rows[:] = [None] * 24                     # what it reads now has the deletion already
    await same(app, b)
    user = app.users[0]
    user.screen_module.t.go.set()
    await a.answer()
    await same(app, a, b)
    assert a.told() == [("update", 7)]


@pytest.mark.parametrize("how", ["await asyncio.to_thread(delete_table_row, t, value)", "await asyncio.create_task(task())"])
async def test_a_handler_that_works_in_a_thread_or_in_a_task(run, how):
    app = await run(TABLE + f"""
async def on_delete(t, value):
    async def task(): delete_table_row(t, value)
    {how}
t.delete = on_delete
blocks = [Block('B', [], t)]
""")
    a, b = await app.pages(2)
    await a.delete(5)
    await same(app, a, b)
    assert a.told() == []


@pytest.mark.parametrize("work, change", [
    ("t.rows.append(['background', 1])", ("add", 25)), ("t.rows[12][0] = 'background'", ("update", 12)),
    ("del t.rows[3]", ("delete", 3)), ("t.rows.extend([[f'more{i}', i] for i in range(40)])", ("updates", 20)),
    ("t.rows.clear()", ("updates", 0))])
@pytest.mark.parametrize("where", ["in the loop", "in a thread"])
async def test_work_in_the_background(run, where, work, change):
    """Nobody knew of it until somebody sent a message."""
    app = await run(TABLE + f"""
def work(): {work}
blocks = [Block('B', [], t)]
""")
    a, b = await app.pages(2)
    work = app.users[0].screen_module.work
    if where == "in the loop":
        work()
    else:
        await asyncio.to_thread(work)
    for page in a, b:
        await page.until(lambda m: m and m["type"] == "action")
        assert page.told() == [change]
    await same(app, a, b)


async def test_a_portion_has_what_has_been_told_before_it(run, monkeypatch):
    """It was read, and changed before it went (a thread; the monitor writes its file between): the row that was told as deleted came
    back with it."""
    app = await run(PLAIN)
    a, b = await app.pages(2)
    user, page = app.users[0], a
    process = user.answer4message

    async def slow(message):
        answer = await process(message)
        if message.event == "get":
            del app.table.list[3]
        return answer
    monkeypatch.setattr(user, "answer4message", slow)
    page.rows[10:20] = [None] * 10
    await page.load()
    monkeypatch.undo()
    await same(app, a, b)


async def test_what_a_handler_has_changed_is_not_lost_when_another_one_changes_a_row(run):
    app = await run(TABLE + """
status, go = Edit('Status', ''), asyncio.Event()
async def work(*_):
    status.value = 'done'
    await go.wait()
blocks = [Block('B', [Button('Work', work), status], t)]
""")
    a, b = await app.pages(2)
    await a.send(None, path=["Work", "B"])
    await b.edit(3, "new")
    await a.until(lambda m: m and m["type"] == "action")
    app.users[0].screen_module.go.set()
    assert [(u["path"][0], u["data"]["value"]) for u in (await a.answer())["updates"]] == [("Status", "done")]


# ── what the page that asks is told ─────────────────────────────────────────────────────────────────────────────

BEYOND = {
    "a button deletes": ("def press(*_): del t.rows[5]", lambda a: a.press("Do")),
    "another cell of the row": ("""
def on_modify(table, value):
    accept_cell_value(table, value)
    table.rows.update_cell(value['delta'], 1, len(value['value']))
t.modify = on_modify""", lambda a: a.edit(3, "four")),
    "another row": ("""
def on_modify(table, value):
    accept_cell_value(table, value)
    table.rows[20][0] = 'twenty'
t.modify = on_modify""", lambda a: a.edit(3, "four")),
    "the same cell once more": ("""
def on_modify(table, value):
    accept_cell_value(table, value)
    table.rows[value['delta']][0] = value['value'].upper()
t.modify = on_modify""", lambda a: a.edit(3, "four")),
    "rows around the deleted one, before it": ("""
def on_delete(table, value):
    del table.rows[1]
    del table.rows[value + 3]
    table.rows[value + 1][0] = 'moved'
    table.rows.append(['one more', 1])
    del table.rows[value - 1]
t.delete = on_delete""", lambda a: a.delete(5)),
    "rows around the deleted one, after it": ("""
def on_delete(table, value):
    delete_table_row(table, value)
    del table.rows[1]
    del table.rows[value + 3]
t.delete = on_delete""", lambda a: a.delete(5)),
    "two rows instead of one": ("""
def on_append(table, value):
    table.rows.append(['first', 1])
    row = table.rows.append(['second', 2])
    del table.rows[4]
    return row
t.append = on_append""", lambda a: a.say("", "append")),
    "a new row, and one that is deleted before it": ("""
def on_append(table, value):
    del table.rows[4]
    return table.rows.append(['second', 2])
t.append = on_append""", lambda a: a.say("", "append")),
    "the rows are read from a file": ("""
def on_append(table, value):
    table.rows.clear()
    table.rows.extend([[f'line{i}', i] for i in range(7)])
    return table.rows.append(['last', 2])
t.append = on_append""", lambda a: a.say("", "append")),
}


@pytest.mark.parametrize("handler, does", BEYOND.values(), ids=BEYOND)
async def test_what_a_handler_does_beyond_the_request(run, handler, does):
    app = await run(TABLE + "def press(*_): ...\n" + handler + "\nblocks = [Block('B', [Button('Do', press)], t)]\n")
    a, b = await app.pages(2)
    await does(a)
    await same(app, a, b)
    assert [r and r[1] for r in a.rows] == [r and r[1] for r in b.rows] == [row[1] for row in app.table.read_rows(limit=100)]
    assert a.told()


async def test_the_text_in_the_editor_is_not_changed_while_it_is_typed(run):
    """The client sends a cell at each letter: 1. is a 1 for the database, and 1.5 would come out as 15."""
    app = await run(TABLE + """
def on_modify(table, value):
    accept_cell_value(table, value)
    table.rows.update_cell(value['delta'], 0, 'counted')
t.modify = on_modify
blocks = [Block('B', [], t)]
""")
    a, b = await app.pages(2)
    await a.edit(3, "1.", cell=1)
    await b.sync()
    assert a.rows[3][:2] == ["counted", "1."] and b.rows[3][:2] == ["counted", 1]


async def test_another_user_adds_a_row_while_the_handler_adds_one(run):
    app = await run(TABLE + """
begun, go = asyncio.Event(), asyncio.Event()
async def on_append(table, value):
    begun.set()
    await go.wait()
    return table.rows.append(['mine', 1])
t.append = on_append
blocks = [Block('B', [], t)]
""")
    a, b = await app.pages(2)
    home, other = (user.screen_module for user in app.users)
    await a.send("", "append")
    await home.begun.wait()
    other.t.rows.append(["another's", 2])
    home.go.set()
    await a.answer()
    await same(app, a, b)
    assert app.names()[-2:] == ["another's", "mine"]


async def test_another_user_changes_the_row_whose_cell_is_being_changed(run):
    app = await run(TABLE + """
begun, go = asyncio.Event(), asyncio.Event()
async def on_modify(table, value):
    begun.set()
    await go.wait()
    accept_cell_value(table, value)
t.modify = on_modify
blocks = [Block('B', [], t)]
""")
    a, b = await app.pages(2)
    home, other = (user.screen_module for user in app.users)
    await a.send(a.typed(3, "typed"), "modify")
    await home.begun.wait()
    other.t.rows[3][1] = 333
    assert (await a.receive())["data"] == ["typed", 333, 4]     # not the cell as it was before
    home.go.set()
    await a.answer()
    await same(app, a, b)
    assert b.rows[3] == ["typed", 333, 4]


async def test_a_handler_shows_the_new_row_before_it_gives_it(run):
    app = await run(TABLE + """
async def on_append(table, value):
    row = table.rows.append(['mine', 1])
    await context_user().progress('Added', table)
    return row
t.append = on_append
blocks = [Block('B', [], t)]
""")
    a, b = await app.pages(2)
    await a.say("", "append")
    assert len(a.rows) == 27                                    # it came with the table, and with the answer
    await same(app, a, b)                                       # the table goes once more after that
    assert len(a.rows) == 26


async def test_several_messages_in_one(run):
    """There is one answer, and one new row in it."""
    app = await run(PLAIN)
    a, b = await app.pages(2)
    screen, path = {"screen": "X"}, {"path": ["T", "B"]}
    await a.ws.send_json([{**screen, **path, "event": "append", "value": ""}, {**screen, **path, "event": "append", "value": ""},
                          {**screen, **path, "event": "delete", "value": a.taken(3, 5)},
                          {**screen, **path, "event": "modify", "value": a.typed(7, "new")}])
    assert (await a.answer())["value"][-1] == 27
    await same(app, a, b)


async def test_a_row_that_is_not_deleted_comes_back(run):
    """The page has taken it away: the handler asks first."""
    app = await run(TABLE + """
def on_delete(table, value):
    return Dialog('Sure?', lambda dialog, command: delete_table_row(table, value) if command == 'Ok' else None)
t.delete = on_delete
blocks = [Block('B', [], t)]
""")
    a, b = await app.pages(2)
    assert (await a.delete(5))["type"] == "dialog"
    await same(app, a, b)
    await a.say("Ok", path=["Sure?"])
    await same(app, a, b)
    assert len(a.rows) == 24


async def test_a_row_that_the_database_does_not_delete_stays(run):
    """Other rows refer to it: it went from the screens, and was there again after a restart."""
    app = await run(TABLE + """
goods = Table('Goods', id='Goods', limit=10, fields={'name': 'TEXT'}, link=t)
if not goods.rows:
    goods.rows.append(['apple', 1])
blocks = [Block('B', [], t)]
""")
    a, b = await app.pages(2)
    answer = await a.delete(0)
    assert answer["type"] == "error"
    await same(app, a, b)
    assert len(app.names()) == 25 and b.told() == []


async def test_a_table_that_the_answer_brings_is_not_told_of_as_well(run):
    app = await run(TABLE + """
def on_delete(table, value):
    del table.rows[value]
    del table.rows[0]
    return table
t.delete = on_delete
blocks = [Block('B', [], t)]
""")
    a, b = await app.pages(2)
    await a.delete(5)
    await same(app, a, b)
    assert a.told() == []


# ── a selection ─────────────────────────────────────────────────────────────────────────────────────────────────

async def test_what_is_done_to_the_found_rows_the_others_see(run):
    """Nobody was told of a cell that was edited and of a row that was added while a search was on."""
    app = await run(PLAIN)
    a, b = await app.pages(2)
    await a.say("n2", "search")                     # n2, n20 ... n24
    assert a.shows == ["n2", "n20", "n21", "n22", "n23", "n24"]
    await a.edit(1, "edited")
    await a.delete(3)
    row = (await a.say("n2", "append"))["value"]
    assert b.told() == []
    await same(app, b)
    assert b.told() == [("update", 20), ("delete", 22), ("add", 24)] and b.rows[-1] == row
    assert a.shows == ["n2", "edited", "n21", "n23", "n24", None] and a.told() == []


async def test_a_page_with_found_rows_gets_no_numbers_of_the_others(run):
    app = await run(PLAIN)
    a, b = await app.pages(2)
    await a.say("n2", "search")
    await b.delete(5)
    await b.edit(7, "new")
    await a.sync()
    assert a.told() == [] and len(a.rows) == 6
    since = len(b.log)
    app.table.list[20]
    await a.say("", "search")
    await b.sync()
    assert not any(b.tables(message) for message in b.log[since:])      # the rows are read again for that, and they are the same
    await b.delete(0)
    await same(app, a, b)


async def test_a_handler_changes_the_found_rows(run):
    app = await run(TABLE + """
def drop(*_): del t.rows[0]
blocks = [Block('B', [Button('Drop', drop)], t)]
""")
    a, b = await app.pages(2)
    await a.say("n2", "search")
    await a.press("Drop")
    assert a.shows == ["n20", "n21", "n22", "n23", "n24"] and a.told() == []        # the table: a page counts all its rows
    await same(app, b)


# ── where the table is ──────────────────────────────────────────────────────────────────────────────────────────

async def test_a_table_in_a_dialog(run):
    app = await run(TABLE + """
second = Table('T2', id='Tab', limit=10, fields={'name': 'TEXT', 'n': 'INTEGER'}, value=None)
def show(*_): return Dialog('Rows', lambda *_: None, second)
blocks = [Block('B', [Button('Show', show)], t)]
""")
    a, b = await app.pages(2)
    assert (await b.press("Show"))["type"] == "dialog"
    await a.delete(5)
    await b.sync()
    assert [m["path"] for m in b.log if m and m["type"] == "action"] == [["T", "B"], ["T2", "Rows"]]
    await b.say("Ok", path=["Rows"])
    since = len(b.log)
    await a.delete(5)
    await b.sync()
    assert [m["path"] for m in b.log[since:] if m and m["type"] == "action"] == [["T", "B"]]
    assert len(app.table.list.viewers) == 2


async def test_two_tables_of_the_same_rows_on_one_page(run):
    app = await run(TABLE + """
second = Table('T2', id='Tab', limit=10, fields={'name': 'TEXT', 'n': 'INTEGER'}, value=None)
blocks = [Block('B', [], t, second)]
""")
    a, = await app.pages(1)
    await a.delete(5)
    await a.sync()
    assert [(m["update"], m["index"], m["path"]) for m in a.log if m and m["type"] == "action"] == [("delete", 5, ["T2", "B"])]


async def test_the_pages_of_one_session(run):
    """The others did not know of a change that was made in another session, and got one of their own session twice."""
    app = await run(PLAIN, share=True)
    x, y = await app.pages(2)
    z = await app.open(session=app.users[1].session)
    await x.delete(5)
    await same(app, x, y, z)
    for page in y, z:
        await page.delete(5)
        await same(app, x, y, z)
        await page.edit(3, "new")
        await same(app, x, y, z)
        await page.say("", "append")
        await same(app, x, y, z)


async def test_a_page_that_is_on_another_screen(run):
    app = await run(PLAIN, "from unisi import *\nname = 'Y'\norder = 2\nblocks = [Block('B', Edit('Field', ''))]\n")
    a, b = await app.pages(2)
    await b.say("Y", path=["root"])
    b.screen = "Y"
    await a.delete(5)
    await b.sync()
    assert b.told() == []
    await b.say("X", path=["root"])
    b.screen = "X"
    await a.delete(5)
    await same(app, a, b)
    assert b.told() == [("delete", 5)]


async def test_a_page_that_has_not_got_its_screen_yet(run):
    """The place of a table is that on the screen the page shows, not on the one that comes."""
    app = await run("from blocks.common import *\nname = 'X'\nblocks = [Block('B', [], t)]\n",
                    "from blocks.common import *\nname = 'Y'\nblocks = [Block('Other', [], t)]\n", common=TABLE)
    a, b = await app.pages(2)
    user, since = app.users[0], len(a.log)
    user.set_screen("Y")
    await b.delete(5)
    await b.sync()
    assert [message["type"] for message in a.log[since:]] == []
    await user.send(True)
    assert (await a.receive())["type"] == "screen" and len(a.rows) == 24
    a.path, a.screen = ["T", "Other"], "Y"
    await b.delete(5)
    await a.receive()
    assert a.told(since) == [("delete", 5)]


async def test_a_page_that_has_gone_is_forgotten(run):
    app = await run(PLAIN)
    a, b = await app.pages(2)
    assert len(app.table.list.viewers) == 2
    await b.ws.close()
    for _ in range(100):
        if len(app.table.list.viewers) == 1:
            break
        await asyncio.sleep(0.01)
    await a.delete(5)
    await same(app, a)
    assert len(app.table.list.viewers) == 1


# ── how many, and of what nobody can tell ───────────────────────────────────────────────────────────────────────

async def test_many_changes_go_as_the_table(run):
    """More than 500 at once were lost."""
    app = await run(TABLE.replace("range(25)", "range(1000)") + "blocks = [Block('B', [], t)]\n")
    a, b = await app.open(), await app.open(whole=False)
    since = len(b.log)
    await a.delete(*range(600))
    await b.sync()
    assert len(b.log) - since == 2 and b.shows == app.names()[:10] + [None] * 390
    assert a.told() == [] and not any(a.tables(message) for message in a.log[1:])


async def test_a_slow_page_gets_the_table_instead_of_what_it_has_not_got_yet(run):
    app = await run(PLAIN)
    a, b = await app.pages(2)
    page, go = app.users[1].page, asyncio.Event()
    socket = page.ws

    class Slow:
        async def send_str(self, text):
            await go.wait()
            await socket.send_str(text)
    page.ws, since = Slow(), len(b.log)
    for i in range(150):
        await a.edit(i % 25, f"edit {i}")
    assert len(page.line) == 0 and sum(len(shown.news) for shown in page.tables.values()) == 1
    go.set()
    await same(app, a, b)
    assert len(b.told(since)) == 1


async def test_what_waits_for_a_slow_page_does_not_grow(run):
    app = await run(PLAIN)
    a, b = await app.pages(2)
    page, may = app.users[1].page, asyncio.Semaphore(0)
    socket = page.ws

    class Slow:
        async def send_str(self, text):
            await may.acquire()
            await socket.send_str(text)
    page.ws = Slow()
    for i in range(8):
        for number in range(25):
            await a.edit(number, f"edit {i}")
            await a.edit(number, f"edit {i}", cell=1)
        may.release()
        await asyncio.sleep(0.01)
        assert len(page.line) <= 100
    for _ in range(200):
        may.release()
    await same(app, a, b)


async def test_changes_from_several_threads(run):
    app = await run(PLAIN)
    a, b = await app.pages(2)
    rows = app.table.list

    def work(number):
        for i in range(40):
            match i % 4:
                case 0 | 1: rows.append([f"{number}.{i}", i])
                case 2: del rows[number]
                case _: rows.update_cell(number, 0, f"{number}!{i}")
    threads = [threading.Thread(target=work, args=(number,)) for number in range(6)]
    for thread in threads:
        thread.start()
    while any(thread.is_alive() for thread in threads):
        b.rows[:] = [None] * len(b.rows)
        await b.load()
    await same(app, a, b)
    assert len(app.names()) == 25 + 6 * 10


# ── what is changed by the ID of a row, through Dbtable ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("work, changes", [
    ("d.append_row(['background', 1])", [("add", 25)]), ("d.append_rows([[f'more{i}', i] for i in range(40)])", [("updates", 20)]),
    ("d.update(13, {'name': 'background'})", [("update", 12)]), ("d.db.update_row('Tab', 13, {'n': 77})", [("update", 12)]),
    ("d.assign_row(['background', 1, 13])", [("update", 12)]), ("d.delete_row(4)", [("delete", 3)]),
    ("d.delete_rows([25, 4, 1])", [("delete", 24), ("delete", 3), ("delete", 0)]), ("d.clear()", [("updates", 0)])])
@pytest.mark.parametrize("where", ["in the loop", "in a thread"])
async def test_what_a_web_hook_or_a_script_changes(run, where, work, changes):
    """It was in the database, and nobody saw it until the screen was opened again."""
    app = await run(TABLE + f"""
d = t.rows.dbtable
def work(): {work}
blocks = [Block('B', [], t)]
""")
    a, b = await app.pages(2)
    work = app.users[0].screen_module.work
    if where == "in the loop":
        work()
    else:
        await asyncio.to_thread(work)
    for page in a, b:
        await page.until(lambda m: m and m["type"] == "action")
        await page.sync()
        assert page.told() == changes
    await same(app, a, b)
    assert [row[1:] for row in a.rows] == [row[1:] for row in app.table.read_rows(limit=100)]


@pytest.mark.parametrize("handler, does, told", [
    ("def on_delete(table, value): d.delete_row(table.rows[value][-1])\nt.delete = on_delete", lambda a: a.delete(5), []),
    ("def on_delete(table, value): d.delete_rows([table.rows[i][-1] for i in value])\nt.delete = on_delete", lambda a: a.delete(5, 11, 3), []),
    ("def on_append(table, value): return d.append_row(['new', 1])\nt.append = on_append", lambda a: a.say("", "append"), []),
    ("def on_modify(table, value): d.update(table.rows[value['delta']][-1], {'name': value['value'] + '!'})\nt.modify = on_modify",
     lambda a: a.edit(3, "four"), [("update", 3)])], ids=["delete", "delete several", "append", "modify"])
async def test_a_handler_that_changes_the_row_by_its_ID(run, handler, does, told):
    app = await run(TABLE + "d = t.rows.dbtable\n" + handler + "\nblocks = [Block('B', [], t)]\n")
    a, b = await app.pages(2)
    await does(a)
    await same(app, a, b)
    assert a.told() == told and b.told()


async def test_a_row_that_is_put_back(run):
    app = await run(TABLE + """
d, bin = t.rows.dbtable, []
def on_delete(table, value):
    bin.append(d.get(table.rows[value][-1]))
    delete_table_row(table, value)
def undo(*_): d.append_row(bin.pop())
t.delete, t.value = on_delete, 7
blocks = [Block('B', [Button('Undo', undo)], t)]
""")
    a, b = await app.pages(2)
    await a.delete(5)
    other = app.users[1].screen_module.t
    assert other.value == 6
    await a.press("Undo")
    await same(app, a, b)
    assert a.shows[4:8] == ["n4", "n5", "n6", "n7"] and other.value == 7


async def test_a_handler_puts_a_row_back_as_the_new_one(run):
    """The page adds the row of the answer at the end, so the table goes after it."""
    app = await run(TABLE + """
d = t.rows.dbtable
t.append = lambda table, value: d.append_row({'name': 'back', 'ID': 4})
blocks = [Block('B', [], t)]
""")
    a, b = await app.pages(2)
    await b.delete(3)
    await a.sync()
    await a.say("", "append")
    await same(app, a, b)
    assert a.shows[2:5] == ["n2", "back", "n4"] and a.shows.count("back") == 1


async def test_the_statements_of_the_app(run):
    """What an SQL statement has changed nobody can tell: init_list reads the rows again, and the pages get them."""
    app = await run(PLAIN)
    a, b = await app.pages(2)
    app.db.execute("UPDATE Tab SET name = name || '!' WHERE ID > 15")
    await a.sync()
    assert a.shows[20] == "n20"
    app.table.init_list()
    await same(app, a, b)
    assert a.shows[20] == "n20!" and a.told() == []


async def test_clear_of_the_found_rows(run):
    """All the rows of the table were deleted."""
    app = await run(TABLE + """
def drop(*_): t.rows.clear()
blocks = [Block('B', [Button('Drop', drop)], t)]
""")
    a, b = await app.pages(2)
    await a.say("n2", "search")
    await a.press("Drop")
    assert a.shows == [] and len(app.names()) == 19
    await same(app, b)
    assert b.told() == [("delete", i) for i in (24, 23, 22, 21, 20, 2)]
    await a.say("", "search")
    await same(app, a)


async def test_a_link_that_is_set_or_taken_away(run):
    """The rows of the others kept the old one until the screen was opened again."""
    app = await run(TABLE + """
goods = Table('Goods', id='Goods', limit=10, fields={'name': 'TEXT'}, link=t, filter=False, editing=True, value=None)
if not goods.rows:
    goods.rows.extend([['apple'], ['pear']])
blocks = [Block('B', [], t, goods)]
""")
    a, b = await app.pages(2, path=("Goods", "B"))
    await a.say(3, path=["T", "B"])
    await a.say(1)                                  # the pear goes to n3
    await b.sync()
    assert b.rows == [["apple", None, 1], ["pear", 4, 2]]
    await a.say(None)
    await b.sync()
    assert b.rows == [["apple", None, 1], ["pear", None, 2]] and b.told() == [("update", 1)] * 2
