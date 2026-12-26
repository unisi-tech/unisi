"""
A session open in several pages (`config.share`).
A dialog is open in each page that shows it, a command in any of them answers it -- once -- and closes it in all. The dialog of
a handler was open only in the page of the handler: another page showed it too, could not answer it, and kept it on the screen
after a click in the first one.
"""
import pytest
import pytest_asyncio

import unisi.server as server_mod
from unisi.common import Info, Unishare
from unisi.containers import Dialog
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


@pytest_asyncio.fixture
async def open_pages(app_client, monkeypatch):
    """open_pages(*screens) -> the pages of one session, each on its screen"""
    opened = []

    async def pages(*screens):
        for screen in screens:
            ws = await app_client.ws_connect(f"/ws?session=dialogs&screen={screen}")
            opened.append(ws)
            await ws.receive_json(timeout=5)
            monkeypatch.setattr(server_mod.config, "share", True)       # the first page makes the session, the others join it
        root = Unishare.sessions["dialogs"]
        return [Page(ws, view) for ws, view in zip(opened, root.reflections or [root])]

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
