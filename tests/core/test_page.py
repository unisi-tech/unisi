"""
What goes to a page, unisi/page.py: each message has what was changed before it and nothing that is changed after, and they come
in that order; an answer can be told from a message that the server sends by itself (`push`). One message is one answer.
"""
import asyncio
import json
import threading

import pytest
import pytest_asyncio

import unisi.server as server_mod
from unisi.common import Info, ReceivedMessage, Unishare
from unisi.containers import Dialog
from unisi.page import Page

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("clean_state")]

SAVE = ["Save", "Root"]


class Client:
    """A page on the screen Home: `user` is its user, `home` the module of the screen."""
    def __init__(self, ws):
        self.ws, self.user = ws, Unishare.sessions["paged"]
        self.home = self.user.screen_module

    async def receive(self):
        return await self.ws.receive_json(timeout=5)

    async def say(self, path, value=None, event="changed"):
        await self.ws.send_json({"path": path, "event": event, "value": value})

    async def save(self, handler):
        """the button Save does it -> what comes, up to the answer"""
        self.user.handlers[self.home.save_button, "changed"] = handler
        await self.say(SAVE)
        came = [await self.receive()]
        while came[-1] and came[-1].get("push"):
            came.append(await self.receive())
        return came


@pytest_asyncio.fixture
async def client(app_client):
    async with app_client.ws_connect("/ws?session=paged") as ws:
        first = await ws.receive_json(timeout=5)
        assert first["type"] == "screen" and first["push"] is True      # nobody has asked for it
        yield Client(ws)


def plain(message):
    """the value of the field Plain that came with it"""
    return [u["data"]["value"] for u in message["updates"] if u["path"][0] == "Plain"]


# ── push ────────────────────────────────────────────────────────────────────────────────────────────────────────

async def test_a_message_of_the_server_itself_is_marked_and_an_answer_is_not(client):
    async def save(*_):
        client.home.plain_edit.value = "on the way"
        await client.user.send(None)
        await client.user.send(None)            # nothing has changed since: nothing is sent, `null` is an answer
        await client.user.progress("Saving")
        await client.user.send(Info("almost"), persist=False)
        client.home.plain_edit.value = "saved"
    way, progress, info, answer = await client.save(save)
    assert way["push"] is progress["push"] is info["push"] is True
    assert (way["type"], plain(way), progress["value"], info["value"]) == ("update", ["on the way"], "Saving", "almost")
    assert "push" not in answer and plain(answer) == ["saved"]


async def test_nothing_changed_is_an_answer_too(client):
    assert await client.save(lambda *_: None) == [None]


@pytest.mark.parametrize("path, value", [(["root"], "Other"), (["No such", "Root"], 1), (["Plain", "Root"], "x")])
async def test_any_message_has_one_answer(client, path, value):
    await client.say(path, value)
    await client.say(path, value)
    for answer in await client.receive(), await client.receive():
        assert answer is None or "push" not in answer


async def test_what_goes_to_the_other_pages_of_the_session_is_no_answer_there(client, app_client, monkeypatch):
    monkeypatch.setattr(server_mod.config, "share", True)
    async with app_client.ws_connect("/ws?session=paged") as other:
        await other.receive_json(timeout=5)
        assert "push" not in (await client.save(lambda *_: Info("saved")))[0]
        message = await other.receive_json(timeout=5)
        assert (message["type"], message["value"], message["push"]) == ("info", "saved", True)
        await client.say(["Plain", "Root"], "typed")
        assert await client.receive() is None
        message = await other.receive_json(timeout=5)
        while not plain(message):               # (the button comes too)
            message = await other.receive_json(timeout=5)
        assert plain(message) == ["typed"] and message["push"] is True


async def test_a_dialog_of_background_work_does_not_take_what_a_handler_has_changed(client):
    """It carries no units, and what the handler had changed by then went to nobody."""
    async def ask():
        await client.user.dialog(Dialog("Ready?", lambda *_: None))

    async def save(*_):
        client.home.plain_edit.value = "saved"
        await asyncio.create_task(ask())
    dialog, answer = await client.save(save)
    assert dialog["type"] == "dialog" and plain(answer) == ["saved"]


# ── the order ───────────────────────────────────────────────────────────────────────────────────────────────────

class SlowSocket:
    """A long message takes longer to go than a short one: aiohttp compresses it in a thread."""
    def __init__(self):
        self.sent = []

    async def send_str(self, text):
        await asyncio.sleep(len(text) / 100_000)
        self.sent.append(json.loads(text))


@pytest_asyncio.fixture
async def page(new_user):
    user = new_user()
    page = Page(SlowSocket(), user)
    user.send = page.send
    return page


async def test_messages_come_in_the_order_they_are_given_in(page):
    texts = [Info("long" * 1000), Info("short"), Info("last")]
    await asyncio.gather(*(page.send(text) for text in texts))
    assert [m["value"] for m in page.ws.sent] == [text.value for text in texts]


async def test_a_message_has_what_was_changed_before_it(page):
    field = page.user.screen_module.plain_edit
    page.user.last_message = ReceivedMessage({"path": SAVE, "event": "changed", "value": None})
    field.value = "one"
    first = page.send(None)
    field.value = "two"
    await asyncio.gather(page.send(None), first)
    assert [plain(m) for m in page.ws.sent] == [["one"], ["two"]]


async def test_who_waits_for_a_message_to_go_may_be_cancelled(page):
    """The messages of the others go, and it goes as well: the page is told of what has been done."""
    waiting = asyncio.create_task(page.send(Info("long" * 5000)))
    await asyncio.sleep(0.01)
    waiting.cancel()
    await page.send(Info("next"))
    assert [m["value"][:4] for m in page.ws.sent] == ["long", "next"]


async def test_a_message_of_another_thread(page):
    """as hot reload sends the screen"""
    thread = threading.Thread(target=page.user.sync_send, args=(Info("from a thread"),))
    thread.start()
    while thread.is_alive():
        await asyncio.sleep(0.01)
    assert [(m["value"], m["push"]) for m in page.ws.sent] == [("from a thread", True)]


async def test_a_page_that_is_gone(page):
    async def gone(text):
        raise ConnectionResetError
    page.ws.send_str = gone
    assert (await page.send(Info("late"))).value == "late"
