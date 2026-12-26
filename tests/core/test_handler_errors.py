"""
What a page gets when its message fails (User.answer4message, `send` of websocket_handler): an error -- the log gets the
traceback, and the session goes on. An exception of a handler used to close the connection, and what the user had entered went
with it; an answer that could not be made was lost without a line in the log.
"""
import pytest
import pytest_asyncio

import unisi.server as server_mod
from unisi.common import Info, Unishare
from unisi.containers import Dialog
from unisi.tables import Table
from unisi.units import HTML

config = server_mod.config

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("clean_state")]


def boom(*_):
    raise ValueError("boom")


class Stateless:
    def __getstate__(self):
        raise RuntimeError("no state")


class Page:
    """A page of a session on the screen Home: `user` is its user, `home` the module of the screen."""
    def __init__(self, ws, session):
        self.ws, self.user = ws, Unishare.sessions[session]
        self.home = self.user.screen_module

    def on(self, unit, handler, event="changed"):
        self.user.handlers[unit, event] = handler

    def add(self, unit):
        self.home.root.value = [*self.home.root.value, unit]
        self.user.changed_units.clear()
        return unit

    async def say(self, path, value=None, event="changed"):
        await self.ws.send_json({"path": path, "event": event, "value": value})
        return await self.ws.receive_json(timeout=5)

    async def is_alive(self):
        answer = await self.say(["Plain", "Root"], "alive")
        return self.home.plain_edit.value == "alive" and (answer is None or answer["type"] == "update")


@pytest_asyncio.fixture
async def page(app_client):
    async with app_client.ws_connect("/ws?session=failing") as ws:
        await ws.receive_json()
        yield Page(ws, "failing")


def updates(answer):
    return {u["path"][0]: u["data"]["value"] for u in answer["updates"]}


async def test_the_session_goes_on_after_a_handler_that_raises(page, caplog):
    page.on(page.home.save_button, boom)
    answer = await page.say(["Save", "Root"])
    assert (answer["type"], answer["value"]) == ("error", "Save@Root has failed: ValueError: boom")
    assert "Traceback" in caplog.text and "ValueError: boom" in caplog.text
    assert await page.is_alive()


async def test_what_the_handler_changed_before_goes_with_the_error(page):
    def half(*_):
        page.home.plain_edit.value = "half"
        raise ValueError("boom")
    page.on(page.home.save_button, half)
    answer = await page.say(["Save", "Root"])
    assert answer["type"] == "error" and updates(answer) == {"Plain": "half"}


async def test_a_value_that_is_not_accepted_is_taken_back(page):
    page.on(page.home.plain_edit, boom)
    assert updates(await page.say(["Plain", "Root"], "typed")) == {"Plain": "default"}


async def test_a_value_accepted_before_the_failure_is_not_sent_back(page):
    # the page has it: sent once more it would only take the focus from the field
    def accept(edit, value):
        edit.value = value
        raise ValueError("boom")
    page.on(page.home.plain_edit, accept)
    assert (await page.say(["Plain", "Root"], "typed"))["updates"] == []


@pytest.mark.parametrize("event, value", [("delete", 1), ("modify", {"value": "x", "id": 1, "delta": 1, "cell": 0}), ("changed", 1)])
async def test_a_table_comes_back_as_the_server_has_it(page, event, value):
    # the page has already taken the rows away, put the cell in, selected the row
    table = page.add(Table("Rows", headers=["n"], rows=[["1"], ["2"]]))
    page.on(table, boom, event)
    answer = await page.say(["Rows", "Root"], value, event)
    assert answer["type"] == "error" and answer["updates"][0]["data"]["rows"] == [["1"], ["2"]]


async def test_an_event_is_not_a_value_to_take_back(page):
    # drawn anew under the pointer an HTML unit gets the next mouseover, and so on without end
    page.on(page.add(HTML("Doc", "<b>text</b>")), boom)
    answer = await page.say(["Doc", "Root"], {"type": "mouseover", "target": {"tagName": "B"}})
    assert answer["type"] == "error" and answer["updates"] == []


@pytest.mark.parametrize("content", [5, True, ["text"]])
async def test_a_block_keeps_its_units_when_it_gets_what_is_not_units(page, content):
    # the value stayed in the block, and each event of its units failed after that
    root, units = page.home.root, [*page.home.root.value]
    page.on(page.home.save_button, lambda *_: setattr(root, "value", content))
    answer = await page.say(["Save", "Root"])
    assert answer["type"] == "error" and [u["name"] for u in updates(answer)["Root"]] == [u.name for u in units]
    assert await page.is_alive()


async def test_the_callback_of_a_dialog_that_raises(page):
    page.on(page.home.save_button, lambda *_: Dialog("Sure?", boom))
    assert (await page.say(["Save", "Root"]))["type"] == "dialog"
    assert (await page.say(["Sure?"], "Ok"))["value"] == "Sure? has failed: ValueError: boom"
    assert page.user.active_dialog is None and await page.is_alive()


async def test_a_screen_that_fails_in_prepare_is_shown_and_the_error_after_it(page):
    vars(page.user.ensure_screen("Other").screen)["prepare"] = boom
    assert (await page.say(["root"], "Other"))["name"] == "Other"
    assert (await page.ws.receive_json(timeout=5))["value"] == "Other has failed: ValueError: boom"


async def test_a_screen_that_is_not_loaded_leaves_the_page_where_it_is(page):
    page.user.compile_screen = boom
    assert (await page.say(["root"], "Other"))["value"] == "Other has failed: ValueError: boom"
    assert page.user.screen.name == "Home" and await page.is_alive()
    del page.user.compile_screen                # the app is mended
    assert (await page.say(["root"], "Other"))["name"] == "Other"


async def test_the_rest_of_a_batch_is_processed(page):
    page.on(page.home.save_button, boom)
    await page.ws.send_json([{"path": ["Save", "Root"], "event": "changed", "value": None},
                             {"path": ["Plain", "Root"], "event": "changed", "value": "next"}])
    assert (await page.ws.receive_json(timeout=5))["type"] == "error"
    assert page.home.plain_edit.value == "next"


@pytest.mark.parametrize("path", [[], None, 5, ["Save"], [1, 2]])
async def test_a_path_of_nothing_is_an_error(page, path):
    assert (await page.say(path))["type"] == "error"
    assert await page.is_alive()


async def test_a_list_of_no_units_spoils_its_own_answer_only(page):
    # it stayed among the changed units: no answer was sent any more, and the log was empty
    page.on(page.home.save_button, lambda *_: [page.home.plain_edit, 1])
    answer = await page.say(["Save", "Root"])
    assert answer["type"] == "error" and "1 in a list of units" in answer["value"]
    assert await page.is_alive()


async def test_an_answer_that_can_not_be_made_is_an_error(page, caplog):
    page.on(page.home.save_button, lambda *_: setattr(page.home.plain_edit, "value", Stateless()))
    answer = await page.say(["Save", "Root"])
    assert (answer["type"], answer["value"]) == ("error", "The answer can not be sent: RuntimeError: no state")
    assert "RuntimeError: no state" in caplog.text
    assert await page.is_alive()


async def test_a_dialog_that_is_not_sent_is_not_open(page):
    # a path of one name goes to the open dialog as its command: the switch of the screen would have gone there
    page.on(page.home.save_button, lambda *_: Dialog("Sure?", boom, HTML("Doc", Stateless())))
    assert (await page.say(["Save", "Root"]))["value"] == "The answer can not be sent: RuntimeError: no state"
    assert (await page.say(["root"], "Other"))["name"] == "Other"


async def test_what_is_not_saved_does_not_fail_the_request(page, caplog):
    page.user._save_persist_if_needed = boom
    assert await page.is_alive()
    assert "ValueError: boom" in caplog.text


async def test_what_the_others_do_not_get_does_not_fail_the_request(page, caplog, monkeypatch):
    # the changes of a persistent table go to the pages of all the sessions
    monkeypatch.setattr(server_mod, "dbupdates", {"id": [{"update": "row"}]})
    monkeypatch.setattr(page.user, "sync_dbupdates", boom, raising=False)
    assert await page.is_alive() and await page.is_alive()
    assert "ValueError: boom" in caplog.text


async def test_a_stranger_is_not_told_what_the_exception_was(page, caplog, monkeypatch):
    monkeypatch.setattr(config, "screens", ["Home"])
    page.on(page.home.save_button, boom)
    assert (await page.say(["Save", "Root"]))["value"] == "Save@Root has failed"
    assert "ValueError: boom" in caplog.text


@pytest_asyncio.fixture
async def other(app_client, page, monkeypatch):
    """one more page of the same session"""
    monkeypatch.setattr(config, "share", True)
    async with app_client.ws_connect("/ws?session=failing") as ws:
        await ws.receive_json()
        yield ws


async def test_a_command_of_a_dialog_does_not_close_a_shared_session(page, other):
    # the answer came, then the unit of the path [<dialog>] was looked for to be shown in the other pages
    page.on(page.home.save_button, lambda *_: Dialog("Sure?", lambda dialog, command: Info(command)))
    assert (await page.say(["Save", "Root"]))["type"] == "dialog"
    assert (await page.say(["Sure?"], "Ok"))["value"] == "Ok"
    assert await page.is_alive()


async def test_a_result_the_other_pages_can_not_get_does_not_close_the_connection(page, other):
    def put(*_):
        page.home.plain_edit.value = Stateless()
        return page.home.plain_edit
    page.on(page.home.save_button, put)
    assert (await page.say(["Save", "Root"]))["value"] == "The answer can not be sent: RuntimeError: no state"
    assert await page.is_alive()
