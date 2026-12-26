"""
A session open in several pages (`config.share`).
A dialog is open in each page that shows it, a command in any of them answers it -- once -- and closes it in all. The dialog of
a handler was open only in the page of the handler: another page showed it too, could not answer it, and kept it on the screen
after a click in the first one.
An answer is the page's own: when another page opened a screen, the first one got its whole screen instead of the next answer,
and an answer to a query of one page (`get`, `complete`, `append`) went to the others, which showed an error -- with a table of
the database on the screen two pages asked each other for its rows without end.
A dialog of background work is the session's: a page that comes while it is open shows it too.
"""
import asyncio

import pytest
import pytest_asyncio

import unisi.server as server_mod
from unisi.common import Info, Redesign, Unishare
from unisi.containers import Block, Dialog
from unisi.tables import Table
from unisi.units import Edit

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("clean_state")]

CLICK, ENTER, ESC = (["Ok", "Sure?"], None), (["Sure?"], "Ok"), (["Sure?"], None)       # what the client sends


class Page:
    def __init__(self, ws, view):
        self.ws, self.view = ws, view

    async def say(self, path, value=None, event="changed"):
        await self.ws.send_json({"path": path, "event": event, "value": value})

    async def until(self, type, value=None):
        """the message of this type (and value); those before it are left out"""
        while True:
            message = await self.ws.receive_json(timeout=5)
            if message and message["type"] == type and (value is None or message["value"] == value):
                return message

    async def leave(self):
        await self.ws.close()
        for _ in range(500):
            if getattr(self.view, "gone", False):
                return
            await asyncio.sleep(0.01)
        raise AssertionError("the server did not see the page go")


@pytest_asyncio.fixture
async def open_pages(app_client, monkeypatch):
    """open_pages(*screens) -> the pages of one session, each on its screen"""
    opened = []

    async def pages(*screens):
        came = []
        for screen in screens:
            ws = await app_client.ws_connect(f"/ws?session=dialogs&screen={screen}")
            opened.append(ws)
            await ws.receive_json(timeout=5)
            monkeypatch.setattr(server_mod.config, "share", True)       # the first page makes the session, the others join it
            root = Unishare.sessions["dialogs"]
            came.append(Page(ws, (root.reflections or [root])[-1]))
        return came

    yield pages
    for ws in opened:
        await ws.close()


@pytest.fixture
def answers():
    return []


@pytest.fixture
def dialog(answers):
    def answered(_, command):
        answers.append(command)
        return Info(f"answered {command}")
    return Dialog("Sure?", answered, Edit("Field", ""))


async def opens(page, dialog):
    """the button Save of the screen Home opens the dialog"""
    page.view.handlers[page.view.screen_module.save_button, "changed"] = lambda *_: dialog
    await page.say(["Save", "Root"])


@pytest.mark.parametrize("answering", [0, 1])
@pytest.mark.parametrize("answer", [CLICK, ENTER], ids=["click", "Enter"])
async def test_any_page_answers_the_dialog_and_all_close_it(open_pages, dialog, answers, answering, answer):
    pages = await open_pages("Home", "Home")
    await opens(pages[0], dialog)
    for page in pages:
        await page.until("dialog")
    assert all(page.view.active_dialog is dialog for page in pages)

    await pages[answering].say(*answer)
    for page in pages:
        if answer is CLICK or page is not pages[answering]:     # by Enter the page has closed it itself
            await page.until("action", "close")
        await page.until("info", "answered Ok")
    assert answers == ["Ok"] and not any(page.view.active_dialog for page in pages)

    await pages[1 - answering].say(*CLICK)                      # both have answered: the second one is late
    assert "does not exist" in (await pages[1 - answering].until("error"))["value"] and answers == ["Ok"]


async def test_a_field_of_the_dialog_is_filled_in_any_page(open_pages, dialog):
    first, second = await open_pages("Home", "Home")
    await opens(first, dialog)
    await second.until("dialog")
    await second.say(["Field", "Sure?"], "typed")
    update, = (await first.until("update"))["updates"]
    assert (update["path"], update["data"]["value"]) == (["Field", "Sure?"], "typed")
    assert dialog.value[1].value == "typed"


async def test_a_page_on_another_screen_has_no_dialog(open_pages, dialog, answers):
    first, second = await open_pages("Home", "Other")
    await opens(first, dialog)
    await first.until("dialog")
    await second.say(["OtherField", "Root"], "typed")
    assert await second.ws.receive_json(timeout=5) is None                  # the first message it gets
    assert second.view.active_dialog is None and second.view.screen_module.field.value == "typed"
    await first.say(*ENTER)
    assert await first.until("info", "answered Ok") and answers == ["Ok"]


@pytest.mark.parametrize("answer", [CLICK, ENTER, ESC], ids=["click", "Enter", "Esc"])
async def test_a_dialog_of_background_work_closes_on_every_screen(open_pages, dialog, answers, answer):
    first, second = await open_pages("Home", "Other")
    await first.view.dialog(dialog)
    for page in (first, second):
        await page.until("dialog")
    await first.say(*answer)
    assert (await second.ws.receive_json(timeout=5))["value"] == "close"
    assert len(answers) == 1 and second.view.active_dialog is None


async def test_a_late_answer_is_not_one_to_the_next_dialog(open_pages, dialog, answers):
    first, second = await open_pages("Home", "Home")
    await opens(first, Dialog("Delete it?", lambda *_: dialog))
    for page in (first, second):
        await page.until("dialog")
    await first.say(["Delete it?"], "Ok")
    await first.until("dialog")
    await second.say(["Delete it?"], "Ok")                      # sent before the page has got the next dialog
    assert await second.until("error")
    assert answers == [] and first.view.active_dialog is second.view.active_dialog is dialog


async def test_an_open_dialog_does_not_take_what_is_not_addressed_to_it(open_pages, dialog, answers):
    # the voice, a command of a progress window, a switch of the screen (after F5 the page does not show the dialog)
    page, = await open_pages("Home")
    await page.view.progress("Working", commands=["Stop"], on_command=lambda command: Info(f"command {command}"))
    await opens(page, dialog)
    await page.until("dialog")
    await page.say(["voice"], False, event="listen")
    await page.say(["Stop", "progress"])
    assert await page.until("info", "command Stop")
    await page.say(["root"], "Other")
    assert (await page.until("screen"))["name"] == "Other"
    assert answers == [] and page.view.active_dialog is dialog
    await page.say(*CLICK)
    assert await page.until("info", "answered Ok")


async def test_what_has_changed_before_the_answer_is_not_lost_with_the_closing(open_pages, dialog):
    # a page closes its dialog without applying the updates of the message
    page, = await open_pages("Home")
    await opens(page, dialog)
    await page.until("dialog")
    page.view.screen_module.plain_edit.value = "background"
    await page.say(*CLICK)
    assert (await page.until("action", "close"))["updates"] == []
    answer = await page.until("info", "answered Ok")
    assert [(u["path"][0], u["data"]["value"]) for u in answer["updates"]] == [("Plain", "background")]


# -- the screen ------------------------------------------------------------------------------------------------------

def save_does(page, handler):
    """what the button Save of the screen Home does, in any page"""
    page.view.handlers[page.view.screen_module.save_button, "changed"] = handler


SAVE = ["Save", "Root"]


@pytest.mark.parametrize("opening", ["another page comes", "a switch of the screen", "its own screen again"])
async def test_an_answer_is_not_replaced_by_the_screen_when_another_page_opens_one(open_pages, opening):
    first, second = await open_pages("Home", "Home")
    save_does(first, lambda *_: Info("saved"))
    await first.say(SAVE)
    await first.until("info", "saved")                          # the session has got a message already
    if opening == "another page comes":
        await open_pages("Other")
    else:
        await second.say(["root"], "Other" if "switch" in opening else "Home")
        await second.until("screen")
    await first.say(SAVE)
    assert (await first.ws.receive_json(timeout=5))["value"] == "saved"


async def test_a_progress_window_is_shown_after_another_page_has_come(open_pages):
    first, = await open_pages("Home")

    async def work(*_):
        await first.view.progress("Working", commands=["Stop"], on_command=lambda _: None)
    save_does(first, work)
    first.view.screen_module.plain_edit.value = "typed"
    await first.say(["Plain", "Root"], "typed")
    assert await first.ws.receive_json(timeout=5) is None
    await open_pages("Home")
    await first.say(SAVE)
    message = await first.ws.receive_json(timeout=5)
    assert (message["type"], message["value"], message["commands"]) == ("progress", "Working", ["Stop"])


@pytest.mark.parametrize("acting", [0, 1])
@pytest.mark.parametrize("answer", [None, True, Redesign], ids=["None", "True", "Redesign"])
async def test_a_changed_screen_goes_to_all_its_pages_once(open_pages, acting, answer):
    pages = await open_pages("Home", "Home", "Other")

    def add_block(*_):
        pages[acting].view.screen.blocks = [*pages[acting].view.screen_module.blocks, Block("New", Edit("Fresh", ""))]
        return answer
    save_does(pages[0], add_block)
    await pages[acting].say(SAVE)
    for page in pages[:2]:
        assert [block["name"] for block in (await page.until("screen"))["blocks"]] == ["Root", "New"]
    save_does(pages[0], lambda *_: Info("saved"))
    for page in (pages[1 - acting], pages[acting]):             # and the next answers are answers
        await page.say(SAVE)
        while (message := await page.ws.receive_json(timeout=5)) is None or message["type"] != "info":
            assert message is None or message["type"] == "update"
        await pages[0 if page is pages[1] else 1].until("info", "saved")
    await pages[2].say(["OtherField", "Root"], "typed")
    assert await pages[2].ws.receive_json(timeout=5) is None    # a page on another screen has got nothing


@pytest.mark.parametrize("screens", [("Home",), ("Home", "Home"), ("Other", "Home")], ids=["alone", "two pages", "the first is elsewhere"])
async def test_the_cross_of_a_block_closes_it_in_all_the_pages(open_pages, screens):
    # its path is one name, and that ended the connection
    pages = await open_pages(*screens)
    page, home = pages[-1], pages[-1].view.screen_module
    page.view.screen.blocks = [home.root, Block("Extra", Edit("Inside", ""), closable=True)]
    page.view.screen.set_reactivity(pages[0].view)
    await page.say(["Extra"], True, event="close")
    for shown in pages if screens[0] == "Home" else [page]:
        assert [block["name"] for block in (await shown.until("screen"))["blocks"]] == ["Root"]
    await page.say(["Extra"], True, event="close")              # it is closed already
    assert "does not exist" in (await page.until("error"))["value"]


async def test_an_answer_to_a_query_is_only_for_the_page_that_asks(open_pages):
    first, second = await open_pages("Home", "Home")
    root = first.view.screen_module.root
    root.value = [*root.value, table := Table("Rows", headers=["n"], rows=[["one"]])]
    table.complete, table.get = lambda *_: ["a", "b"], lambda *_: {"update": "updates", "index": 0, "data": []}
    first.view.handlers[first.view.screen_module.plain_edit, "changed"] = lambda *_: Info("changed")
    for page, other in (first, second), (second, first):
        for event in "complete", "get":
            await page.say(["Rows", "Root"], 0, event=event)
            assert await page.until(event)
        await page.say(["Plain", "Root"], "x")                  # what comes to the other page next is this
        assert (await other.ws.receive_json(timeout=5))["value"] == "changed"
        await other.until("update")
        await page.until("info")

        count = len(table.rows)
        await page.say(["Rows", "Root"], "", event="append")
        assert (await page.until("append"))["value"] == [None]
        update, = (await other.ws.receive_json(timeout=5))["updates"]       # the table with the new row, once
        assert update["path"] == ["Rows", "Root"] and len(update["data"]["rows"]) == count + 1
        await page.say(["Plain", "Root"], "y")
        assert (await other.ws.receive_json(timeout=5))["value"] == "changed"
        await other.until("update")
        await page.until("info")


async def test_a_menu_is_a_change_of_the_screen_only_if_it_differs(open_pages):
    page, = await open_pages("Home")
    await page.say(["Plain", "Root"], "typed")
    await page.ws.receive_json(timeout=5)
    user = page.view
    user.update_menu()
    assert not user.changed_units
    user.screen_registry[0].icon, icon = "star", user.screen_registry[0].icon
    try:
        user.update_menu()
        assert user.changed_units == {user.screen} and [user.screen_registry[0].name, "star"] in user.screen.menu
    finally:
        user.screen_registry[0].icon = icon
        user.changed_units.clear()


# ── a page that comes while a dialog is open ─────────────────────────────────────────────────────────────────────

async def works(page):
    """background work goes on in the session: it lives without a page"""
    await page.view.progress("Working", commands=["Stop"], on_command=lambda *_: None)


async def types(page, count):
    return [(await page.ws.receive_json(timeout=5))["type"] for _ in range(count)]


@pytest.mark.parametrize("comes", ["one more", "after F5", "after F5, the dialog opened without a page"])
async def test_a_page_that_comes_shows_the_dialog_of_background_work(open_pages, dialog, answers, comes):
    # the work waited for the answer to a dialog that no page showed
    first, = await open_pages("Home")
    await works(first)
    if comes == "one more":
        await first.view.dialog(dialog)
    elif comes == "after F5":
        await first.view.dialog(dialog)
        await first.leave()
    else:
        await first.leave()
        await first.view.dialog(dialog)
    page, = await open_pages("Other")
    assert await types(page, 2) == ["progress", "dialog"]
    await page.say(*ENTER)
    assert (await page.until("info"))["value"] == "answered Ok"
    if comes == "one more":
        assert (await first.until("action"))["value"] == "close"
    late, = await open_pages("Home")                            # it is answered: not for the one that comes now
    await late.say(*ENTER)
    assert await types(late, 2) == ["progress", "error"]
    assert answers == ["Ok"]


@pytest.mark.parametrize("opener", ["work", "handler"])
async def test_a_dialog_answered_after_the_first_page_has_gone_is_not_open_again(open_pages, dialog, answers, opener):
    first, second = await open_pages("Home", "Home")
    await works(first)
    await (first.view.dialog(dialog) if opener == "work" else opens(first, dialog))
    await second.until("dialog")
    await first.leave()
    await second.say(*ENTER)
    await second.until("info")
    await second.leave()
    page, = await open_pages("Home")                            # it takes over the user of the first page
    assert page.view is first.view
    await page.say(*ENTER)
    assert await types(page, 2) == ["progress", "error"]
    assert answers == ["Ok"]


async def test_a_dialog_of_background_work_opened_when_the_first_page_has_gone(open_pages, dialog, answers):
    first, second = await open_pages("Home", "Home")
    await works(first)
    await first.leave()
    await second.view.dialog(dialog)
    await second.leave()
    page, = await open_pages("Home")
    assert await types(page, 2) == ["progress", "dialog"]
    await page.say(*CLICK)
    await page.until("info")
    assert answers == ["Ok"]


@pytest.mark.parametrize("left", [1, 2], ids=["one page", "two pages"])
async def test_a_page_that_comes_back_has_the_dialog_of_a_handler(open_pages, dialog, answers, left):
    # a page that connects again without a reload has the dialog on its screen, and answers it
    pages = await open_pages(*["Home"] * left)
    await works(pages[0])
    if left == 2:
        await pages.pop(0).leave()
    await opens(pages[0], dialog)
    await pages[0].until("dialog")
    await pages[0].leave()
    page, = await open_pages("Home")
    assert await types(page, 2) == ["progress", "dialog"]
    await page.say(*CLICK)
    await page.until("info")
    assert answers == ["Ok"]
