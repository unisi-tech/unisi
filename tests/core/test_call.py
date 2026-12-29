"""
The people of a session talk (unisi/call.py): each page knows who else is there and whose microphone is on, and the signals of the
browsers go between them. The sound itself does not come to the server.
"""
import asyncio

import pytest
import pytest_asyncio
from aiohttp import WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer

import unisi.call as call_mod
import unisi.server as server_mod
from unisi.common import Unishare

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("clean_state")]


class Person:
    def __init__(self, ws):
        self.ws = ws

    async def hears(self):
        return await self.ws.receive_json(timeout=1)

    async def told(self, others=None, live=None, active=True):
        """what the server says when there are so many others, so many of them with a microphone"""
        while True:
            message = await self.hears()
            if message["type"] == "people" and len(message["others"]) == others and message["active"] is active \
                    and sum(other["live"] for other in message["others"]) == (live or 0):
                return message

    async def says(self, **message):
        await self.ws.send_json(message)


@pytest_asyncio.fixture
async def talk(monkeypatch):
    """talk(browser, session='s') -> a page of the session"""
    monkeypatch.setattr(call_mod, "rooms", {})
    monkeypatch.setattr(Unishare, "sessions", {"s": object(), "other": object()})
    app = web.Application()
    app.add_routes([web.get("/call", call_mod.call_handler)])
    async with TestClient(TestServer(app)) as client:
        async def come(browser, session="s"):
            return Person(await client.ws_connect(f"/call?session={session}&browser={browser}"))
        yield come


async def test_who_is_there(talk):
    ann = await talk("a")
    message = await ann.told(others=0)
    assert message["live"] is False and message["ice"] == server_mod.config.ice_servers
    bob = await talk("b")
    await bob.told(others=1)
    await ann.told(others=1)
    await talk("c", session="other")            # nobody of this session
    await bob.ws.close()
    await ann.told(others=0)


async def test_a_microphone_is_seen_by_all_and_opens_nobody_elses(talk):
    ann, bob = await talk("a"), await talk("b")
    await ann.told(others=1)
    await ann.says(live=True)
    assert (await ann.told(others=1))["live"] is True
    assert (await bob.told(others=1, live=1))["live"] is False
    await ann.says(live=False)
    await bob.told(others=1, live=0)


async def test_a_signal_goes_to_one_page_with_the_name_of_who_sent_it(talk):
    ann, bob, eve = await talk("a"), await talk("b"), await talk("c")
    others = (await eve.told(others=2))["others"]
    # (`type` and `from` are the server's to say: nobody passes for the list of the people, or for another one)
    await eve.says(to=others[1]["id"], type="people", **{"from": "x"}, out=True, description={"type": "offer", "sdp": "x" * 9000})
    while (message := await bob.hears())["type"] == "people":
        me = message
    assert message["type"] == "signal" and message["description"]["sdp"] == "x" * 9000 and message["out"] is True
    assert message["from"] in [other["id"] for other in me["others"]] and message["from"] != others[0]["id"]
    await eve.says(to="nobody", candidate="c")
    await eve.says(live=True)                   # ... and is no harm to the talk
    while (message := await ann.hears())["type"] == "people" and not any(other["live"] for other in message["others"]):
        pass
    assert message["type"] == "people"          # ann has got no signal


async def test_a_signal_does_not_leave_the_session(talk):
    ann, eve = await talk("a"), await talk("e", session="other")
    await ann.told(others=0)
    await eve.told(others=0)
    await eve.says(to=call_mod.rooms["s"][0].id, candidate="c")
    await eve.says(live=True)
    assert (await eve.hears())["live"] is True
    with pytest.raises(asyncio.TimeoutError):
        await ann.ws.receive_json(timeout=0.1)


async def test_the_pages_of_one_browser_are_one_person(talk):
    first, second, bob = await talk("a"), await talk("a"), await talk("b")
    await bob.told(others=1)
    await first.told(others=1)
    await second.told(others=1, active=False)
    await second.says(live=True)                # the person talks in the other page now
    assert (await second.told(others=1))["live"] is True
    mine = (await bob.told(others=1, live=1))["others"][0]["id"]
    assert mine == call_mod.rooms["s"][0].id
    await first.told(others=1, active=False)
    await first.says(live=True)                 # ... and here again: the microphone there is off
    await first.told(others=1)
    assert (await second.told(others=1, active=False))["live"] is False
    await first.ws.close()                      # the page that is left hears
    await second.told(others=1)


async def test_no_more_than_ten(talk):
    pages = [await talk(f"b{n}") for n in range(call_mod.MOST + 1)]
    late = await pages[-1].hears()
    assert late["others"] == [] and late["active"] is False
    await pages[-1].says(live=True)
    await pages[0].says(live=True)
    await pages[1].told(others=9, live=1)
    assert sum(caller.live for caller in call_mod.rooms["s"]) == 1
    await pages[1].ws.close()                   # there is room for one more
    await pages[-1].told(others=9, live=1)


@pytest.mark.parametrize("query", ["session=unknown&browser=a", "browser=a", "session=s", ""])
async def test_only_a_live_session(talk, query):
    page = await talk("a")
    client = page.ws
    with pytest.raises(WSServerHandshakeError) as refused:
        async with TestClient(TestServer(web_app())) as other:
            await other.ws_connect(f"/call?{query}")
    assert refused.value.status == 403


async def test_a_page_of_another_site_is_refused():
    async with TestClient(TestServer(web_app())) as client:
        with pytest.raises(WSServerHandshakeError) as refused:
            await client.ws_connect("/call?session=s&browser=a", headers={"Origin": "https://evil.example"})
    assert refused.value.status == 403


def web_app():
    app = web.Application()
    app.add_routes([web.get("/call", call_mod.call_handler)])
    return app


async def test_the_room_goes_with_the_last_page(talk):
    ann, bob = await talk("a"), await talk("b")
    await ann.told(others=1)
    await ann.ws.close()
    await bob.told(others=0)
    await bob.ws.close()
    for _ in range(100):
        if not call_mod.rooms:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the room is still there")


@pytest.mark.parametrize("share", [True, False])
async def test_the_screen_tells_that_there_is_a_talk(app_client, monkeypatch, share):
    async with app_client.ws_connect("/ws?session=talk") as ws:
        await ws.receive_json(timeout=1)
        monkeypatch.setattr(server_mod.config, "share", share)
        await ws.send_json({"path": ["root"], "event": "changed", "value": Unishare.sessions["talk"].screen.name})
        while (message := await ws.receive_json(timeout=1)) is None or message["type"] != "screen":
            pass
    assert message.get("call") == ("talk" if share else None)


@pytest.mark.parametrize("share", [True, False])
async def test_the_address_is_there_when_sessions_are_shared(monkeypatch, share):
    apps = []
    monkeypatch.setattr(server_mod.config, "share", share)
    monkeypatch.setattr(server_mod.web, "run_app", lambda app, **_: apps.append(app))
    for name in ("run_tests", "setup_llmrag", "ensure_unisi_typings", "fix_app_root", "ensure_directory_exists"):
        monkeypatch.setattr(server_mod, name, lambda *_: None)
    server_mod.start()
    paths = [route.resource.canonical for route in apps[0].router.routes()]
    assert ("/call" in paths) is share
