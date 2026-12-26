"""
A page of another site that the user has open must not act in the app. Not every browser stops it, but each says in `Origin`
whose page it is (unisi/origin.py, `config.origins`).
"""
import logging

import pytest
from aiohttp import FormData, WSServerHandshakeError

import unisi.origin as origin_mod
import unisi.server as server_mod

config = server_mod.config
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("clean_state")]


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setattr(config, "mcp", True)
    monkeypatch.setattr(config, "origins", [])
    monkeypatch.setattr(config, "upload_dir", "downloads")
    monkeypatch.setattr(origin_mod, "refused", set())


async def by_socket(client, headers):
    try:
        async with client.ws_connect("/ws", headers=headers) as ws:
            assert (await ws.receive_json())["type"] == "screen"
            return 200
    except WSServerHandshakeError as e:
        return e.status


async def by_agent(client, headers):
    # as a page can send it without asking: no header but the ordinary ones
    async with client.post("/mcp", data='{"jsonrpc": "2.0", "id": 1, "method": "ping"}', headers={"Content-Type": "text/plain", **headers}) as answer:
        return answer.status


async def by_upload(client, headers):
    form = FormData()
    form.add_field("file", b"x", filename="a.txt")
    async with client.post("/", data=form, headers=headers) as answer:
        return answer.status


@pytest.fixture(params=[by_socket, by_agent, by_upload])
def way(request):
    return request.param


@pytest.mark.parametrize("origin", ["https://evil.example", "http://evil.example:8000", "null", "", "http://localhost.evil.example",
                                    "http://127.0.0.1.evil.example", "https://evil.example/localhost", "file://", "http://["])
async def test_a_page_of_another_site_is_refused(client, way, origin):
    assert await way(client, {"Origin": origin}) == 403


@pytest.mark.parametrize("headers", [
    {}, {"Origin": "http://127.0.0.1"}, {"Origin": "http://127.0.0.1:9000"}, {"Origin": "http://localhost:9000"}, {"Origin": "http://[::1]:9000"},
    {"Host": "App.example", "Origin": "https://app.example"}, {"Host": "app.example:8000", "Origin": "http://app.example:9000"},
    {"Host": "192.168.1.5:8000", "Origin": "http://192.168.1.5:8000"},
    {"Host": "127.0.0.1:8000", "X-Forwarded-Host": "app.example", "Origin": "https://app.example"},
    {"Host": "backend", "X-Forwarded-Host": "app.example, inner", "Origin": "https://app.example"}])
async def test_the_app_itself_and_what_is_no_browser(client, way, headers):
    assert await way(client, headers) == 200


async def test_another_name_of_the_server_is_another_site(client, way):
    assert await way(client, {"Host": "app.example", "Origin": "http://localhost:8000"}) == 403
    assert await way(client, {"Host": "app.example", "Origin": "https://shop.app.example"}) == 403


@pytest.mark.parametrize("origins, refused", [
    (["https://app.example"], ["http://app.example", "https://app.example:8443", "https://evil.example", "null"]),
    (["https://App.example/", "http://other.example:81"], ["http://other.example", "https://evil.example"]),
    ("https://app.example", ["https://app", "https://evil.example"]), (None, ["https://app.example"]), (["*"], []), ("*", [])])
async def test_the_setting(client, way, monkeypatch, origins, refused):
    monkeypatch.setattr(config, "origins", origins)
    for origin in "https://app.example", "http://other.example:81", "https://evil.example", "null", *refused:
        let_in = origin not in refused and (origins in (["*"], "*") or origin in str(origins).lower())
        assert await way(client, {"Origin": origin}) == (200 if let_in else 403), origin


async def test_the_log_tells_what_to_do(client, caplog):
    with caplog.at_level(logging.ERROR):
        for _ in range(3):
            assert await by_socket(client, {"Origin": "https://app.example"}) == 403
    assert [record.message for record in caplog.records if "app.example" in record.message] == [
        f"A page of https://app.example is not let in to {client.host}:{client.port}/ws. If it is a page of this app (a proxy does not pass "
        "`Host`), config.py has to name it: origins = ['https://app.example']"]


async def test_nothing_is_done_for_a_page_that_is_refused(client):
    from pathlib import Path
    from unisi.common import Unishare
    sessions, files = dict(Unishare.sessions), set(Path("downloads").iterdir())
    for way in by_socket, by_upload:
        assert await way(client, {"Origin": "https://evil.example"}) == 403
    assert Unishare.sessions == sessions and set(Path("downloads").iterdir()) == files


async def test_pages_and_files_are_given_to_all(client):
    """A link to the app from another site opens it, and what it may read the browser decides."""
    async with client.get("/", headers={"Origin": "https://evil.example"}) as answer:
        assert answer.status == 200 and "Access-Control-Allow-Origin" not in answer.headers
