"""
The rows linked to the one selected in another table (docs/persistent_tables.md, 4 - 6), when several users look at them.
"""
import pytest
import pytest_asyncio

from conftest import TABLE

pytestmark = pytest.mark.asyncio

LINKED = TABLE + """
goods = Table('Goods', id='Goods', limit=10, fields={'name': 'TEXT'}, link=%s, editing=True, value=None)
if not goods.rows.dbtable.length:
    goods.rows.dbtable.append_rows([['apple'], ['pear'], ['plum']])
blocks = [Block('B', [], t, goods)]
"""
FIELDS = {"to one": "t", "to many": "[t, {'price': 'INTEGER'}]"}


@pytest_asyncio.fixture(params=FIELDS.values(), ids=FIELDS)
async def users(run, request):
    """two of them: the first has selected n3, then the second n7"""
    app = await run(LINKED % request.param)
    a, b = await app.pages(2, path=("Goods", "B"))
    await a.say(3, path=["T", "B"])
    await b.say(7, path=["T", "B"])
    assert a.rows == b.rows == []
    return app, a, b


async def test_regression_a_new_row_is_linked_to_the_one_its_user_has_selected(users):
    """It was linked to the one selected by the user that has come last, or to none."""
    app, a, b = users
    for page in a, b, a:
        await page.say("", "append")
    for page in a, b:
        shown = page.rows
        await page.say(None, path=["T", "B"])
        await page.say(3 if page is a else 7, path=["T", "B"])
        assert page.rows == shown                       # the same rows are read from the database
    assert (len(a.rows), len(b.rows)) == (2, 1)


async def test_regression_after_a_link_is_deleted_its_user_sees_the_rows_of_the_same_one(users):
    """The rows linked to the one that the other had selected."""
    app, a, b = users
    for page in a, a, b:
        await page.say("", "append")
    left, other = a.rows[1], b.rows
    await a.delete(0)
    module = app.users[0].screen_module
    assert a.rows == [left] and module.goods.rows.cache == [left] and module.t.value == 3
    assert b.rows == other and app.users[1].screen_module.t.value == 7


async def test_regression_the_field_of_a_link_is_written_to_the_link_of_that_table(run):
    """The same rows may be linked to another table on another screen: the price went to that link."""
    app = await run(LINKED % FIELDS["to many"], (LINKED % "[u, {'sort': 'TEXT'}]").replace("name = 'X'", "name = 'Y'").replace(
        "goods =", "u = Table('U', id='U', fields={'name': 'TEXT'}, rows=[['one']], value=None)\ngoods ="))
    a = await app.open(path=("Goods", "B"))
    await a.say(3, path=["T", "B"])
    await a.say("", "append")
    b = await app.open(path=("Goods", "B"), screen="Y")
    assert b.log[0]["name"] == "Y"
    await a.edit(0, 15, cell=2)
    assert [row["price"] for row in app.db.execute("SELECT price FROM Goods2Tab")] == [15]
    assert app.users[0].screen_module.goods.rows.cache[0][2] == 15


@pytest.mark.parametrize("link", FIELDS.values(), ids=FIELDS)
async def test_many_rows_are_linked_and_unlinked_with_one_commit(run, link):
    """Each took 5 - 10 ms, and all the pages waited: a user selects all the rows of a table with one button."""
    app = await run(LINKED % link)
    a = await app.open(path=("Goods", "B"))
    app.db.tables["Goods"].append_rows([[f"g{i}"] for i in range(20)])
    await a.say(3, path=["T", "B"])
    await a.say(False, "filter")
    commits = []
    app.db._conn.set_trace_callback(lambda query: commits.append(query) if query == "COMMIT" else None)
    every = [*range(len(await linked(a, False)))]
    await a.say(every)
    assert len(commits) == 1 and len(await linked(a, True)) == 23
    commits.clear()
    await a.say(every, "delete")
    assert len(commits) == 1 and await linked(a, True) == [] and app.db.tables["Goods"].length == 23


@pytest.mark.parametrize("link", FIELDS.values(), ids=FIELDS)
async def test_regression_a_search_among_all_the_rows_shows_which_of_them_are_linked(run, link):
    """None was marked after it, and those that were linked already were linked once more when all of them were selected."""
    app = await run(LINKED % link)
    a = await app.open(path=("Goods", "B"))
    await a.say(3, path=["T", "B"])
    await a.say(False, "filter")
    await a.say([1, 2])
    await a.say("pl", "search")
    assert (a.shows, a.value) == (["apple", "plum"], [1])
    await a.say([0, 1])
    await a.say("", "search")
    assert (a.shows, a.value) == (["apple", "pear", "plum"], [0, 1, 2])
    await linked(a, True)
    assert a.shows == ["apple", "pear", "plum"]


@pytest.mark.parametrize("link", FIELDS.values(), ids=FIELDS)
async def test_regression_another_row_is_selected_during_a_search_among_all_the_rows(run, link):
    """The rows linked to it were marked by their numbers in the whole table: others were marked instead, and lost their link."""
    app = await run(LINKED % link)
    a = await app.open(path=("Goods", "B"))
    app.db.tables["Goods"].append_rows([["fig"], ["grape"], ["peach"]])
    await a.say(False, "filter")
    for number, goods in (3, [4]), (7, [5]):
        await a.say(number, path=["T", "B"])
        await a.say(goods)
    await a.say("p", "search")                      # there is no fig, and the grape has another number
    await a.say(3, path=["T", "B"])
    assert (a.shows, a.value) == (["apple", "pear", "plum", "grape", "peach"], [3])
    await a.say([0, 3])
    await a.say("", "search")
    assert a.value == [0, 4]
    await a.say(7, path=["T", "B"])
    assert a.value == [5]


async def test_regression_a_row_that_another_user_has_linked_meanwhile_is_not_linked_twice(run):
    app = await run(LINKED % FIELDS["to many"])
    a, b = await app.pages(2, path=("Goods", "B"))
    for page in a, b:
        await page.say(3, path=["T", "B"])
        await page.say(False, "filter")
    await a.say([0, 1])
    await b.say([0, 1, 2])
    await linked(b, True)
    assert b.shows == ["apple", "pear", "plum"]


async def linked(page, only):
    """the rows of the page: only those that are linked to the selected one, or all"""
    await page.say(only, "filter")
    await page.load()
    return page.rows
