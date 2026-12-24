"""
`config.screens`: strangers have only the screens it names, the administrator and the session of `config.session` have all.
What a stranger can reach over HTTP and the websocket is checked on the application start() builds.
"""
import os
from pathlib import Path

import pytest
import pytest_asyncio
from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer
from yarl import URL

import unisi.server as server_mod
from adminkit import connect, make_folder, sid, wire
from unisi.common import Unishare
from unisi.containers import Dialog
from unisi.sessions import open_session
from unisi.units import CameraButton, Chat, UploadButton

config = server_mod.config

pytestmark = pytest.mark.usefixtures("clean_state")


@pytest.fixture(autouse=True)
def closed(monkeypatch):
    """the fixture app has Home (the first one) and Other: only Other is open"""
    monkeypatch.setattr(config, "screens", ["Other"])
    monkeypatch.setattr(config, "admin", "s3cret")
    monkeypatch.setattr(config, "share", True)
    monkeypatch.setattr(config, "session", "the-owner")
    monkeypatch.setattr(config, "upload_dir", "downloads")


@pytest_asyncio.fixture
async def client(_app_on_path, monkeypatch):
    """a client of the application as start() builds it"""
    apps = []
    monkeypatch.setattr(server_mod.web, "run_app", lambda app, **_: apps.append(app))
    for name in ("run_tests", "setup_llmrag", "ensure_unisi_typings", "fix_app_root", "ensure_directory_exists"):
        monkeypatch.setattr(server_mod, name, lambda *_: None)
    server_mod.start()
    async with TestClient(TestServer(apps[0])) as client:
        yield client


async def page(client, query=""):
    ws = await client.ws_connect(f"/ws{query}")
    return ws, await ws.receive_json()


async def ask(ws, path, value=None, event="changed"):
    await ws.send_json({"path": path, "event": event, "value": value})
    return await ws.receive_json()


def menu(screen):
    return [name for name, _ in screen["menu"]]


async def status(client, path):
    async with client.get(URL(path, encoded=True)) as answer:
        return answer.status


class TestScreens:
    @pytest.mark.asyncio
    async def test_a_stranger_has_only_the_named_screens(self, client):
        ws, screen = await page(client)
        assert screen["name"] == "Other" and menu(screen) == ["Other"]
        answer = await ask(ws, ["root"], "Home")
        assert answer["type"] == "error" and "Unknown screen" in answer["value"]
        assert [m.screen.name for m in Unishare.sessions[screen["session"]].screens] == ["Other"]     # Home is not even loaded

    @pytest.mark.asyncio
    async def test_a_closed_screen_is_not_opened_by_the_address(self, client):
        _, screen = await page(client, "?screen=Home")
        assert not screen.get("blocks")

    @pytest.mark.asyncio
    async def test_a_screen_is_named_by_its_file_too(self, client, monkeypatch):
        monkeypatch.setattr(config, "screens", ["home"])
        assert menu((await page(client))[1]) == ["Home"]

    @pytest.mark.asyncio
    async def test_the_session_of_the_config_has_all(self, client):
        ws, screen = await page(client, "?session=the-owner")
        assert menu(screen) == ["Home", "Other"]
        assert (await ask(ws, ["root"], "Other"))["name"] == "Other"

    @pytest.mark.asyncio
    async def test_a_page_without_an_id_does_not_get_the_session_of_the_config(self, client):
        await page(client, "?session=the-owner")
        _, screen = await page(client)
        assert screen["session"] != "the-owner" and menu(screen) == ["Other"]

    @pytest.mark.asyncio
    async def test_without_the_setting_nothing_changes(self, client, monkeypatch):
        monkeypatch.setattr(config, "screens", [])
        _, screen = await page(client)
        assert menu(screen) == ["Home", "Other"] and "session" not in screen


class TestAdministrator:
    async def enter(self, ws, password):
        assert (await ask(ws, ["admin"]))["name"] == "Administrator password"
        await ask(ws, ["Password", "Administrator password"], password)
        return await ask(ws, ["Administrator password"], "Enter")

    @pytest.mark.asyncio
    async def test_the_password_opens_all_the_screens(self, client):
        ws, _ = await page(client)
        assert menu(await self.enter(ws, "s3cret")) == ["Home", "Other"]
        assert (await ws.receive_json())["name"] == "Administration"
        await ask(ws, ["Administration"], "Close")
        assert (await ask(ws, ["root"], "Home"))["name"] == "Home"

    @pytest.mark.asyncio
    async def test_a_wrong_password_opens_nothing(self, client):
        ws, _ = await page(client)
        assert (await self.enter(ws, "guess"))["type"] == "warning"
        assert (await ws.receive_json())["name"] == "Administrator password"       # asked again
        await ws.send_json([{"path": ["Administrator password"], "event": "changed", "value": "Cancel"},
            {"path": ["root"], "event": "changed", "value": "Home"}])
        assert (await ws.receive_json())["type"] == "error"

    def test_a_stranger_does_not_get_the_screen_of_the_administrator_in_his_session(self):
        session = sid("shared")
        admin = wire(open_session(session))
        admin.admin_ok = True
        admin.set_screen("Home")
        stranger = connect(session)
        assert stranger.screens is admin.screens and stranger.screen.name == "Other"
        assert stranger.ensure_screen("Home") is None and admin.ensure_screen("Home")
        assert [n for n, _ in stranger.open_menu()] == ["Other"] and len(admin.open_menu()) == 2

    @pytest.mark.asyncio
    async def test_the_views_of_a_session_get_the_screen_each_with_its_own_menu(self):
        session = sid("menus")
        admin = wire(open_session(session))
        stranger = wire(connect(session))
        admin.admin_ok = True
        await admin.broadcast(True)
        assert stranger.sent == [True]          # not the screen as the administrator got it
        assert [n for n, _ in admin.prepare_result(True).menu] == ["Home", "Other"]
        assert [n for n, _ in stranger.prepare_result(True).menu] == ["Other"]

    def test_a_page_that_takes_over_a_left_session_is_not_the_administrator(self):
        session = sid("left")
        admin = wire(open_session(session))
        admin.admin_ok = admin.gone = True
        admin.set_screen("Home")
        admin.active_dialog = Dialog("Administration", lambda *_: None)
        admin.active_dialog.private = True
        page = connect(session)
        assert page is admin and not page.admin_ok and page.active_dialog is None and page.screen.name == "Other"


class TestFiles:
    @pytest.mark.asyncio
    async def test_only_the_files_of_a_known_session_are_served(self, client):
        ws, screen = await page(client)
        own = screen["session"]
        (make_folder(own) / "sub").mkdir()
        Path("downloads/root.txt").write_text("x")
        Path("downloads/no-session").mkdir()
        Path("downloads/no-session/a.txt").write_text("x")
        assert await status(client, f"/downloads/{own}/file.txt") == 200
        for path in (f"/downloads/{own}", f"/downloads/{own}/", f"/downloads/{own}/sub/", f"/downloads/{own}/nothing.txt",
                "/downloads", "/downloads/", "/downloads/root.txt", "/downloads/no-session/", "/downloads/no-session/a.txt",
                "/downloads//etc/passwd", "/downloads/%2fetc%2fpasswd", "/downloads/autotest/a.txt",
                f"/downloads/{own}/..%2f..%2fconfig.py", f"/downloads/{own}/../../config.py", "/downloads/..%2fconfig.py",
                f"/downloads/{own}/..%2f{own}%2ffile.txt", "/config.py", "/screens/home.py", "/..%2fweb%2findex.html", "/js/"):
            assert await status(client, path) == 404, path

    @pytest.mark.asyncio
    async def test_a_public_folder_is_for_all(self, client, monkeypatch):
        Path("downloads/common").mkdir()
        Path("downloads/common/a.txt").write_text("x")
        monkeypatch.setattr(config, "public_dirs", ["downloads/common"])
        assert await status(client, "/downloads/common/a.txt") == 200
        assert await status(client, "/downloads/common/") == 404

    @pytest.mark.asyncio
    async def test_a_part_of_a_file(self, client):
        _, screen = await page(client)
        (make_folder(screen["session"]) / "v.mp4").write_text("0123456789")
        async with client.get(f"/downloads/{screen['session']}/v.mp4", headers={"Range": "bytes=2-4"}) as answer:
            assert answer.status == 206 and await answer.text() == "234"


class TestUploads:
    async def post(self, client, query, data=b"abc", name="a.txt"):
        form = FormData(quote_fields=False)
        form.add_field("file", data, filename=name)
        async with client.post(f"/{query}", data=form) as answer:
            return answer.status, await answer.text()

    @pytest.mark.asyncio
    async def test_a_file_comes_into_the_folder_of_the_live_session(self, client):
        _, screen = await page(client)
        code, path = await self.post(client, f"?session={screen['session']}", name="../../config.py")
        assert code == 200 and Path(path) == Path("downloads", screen["session"], "upload", "config.py")
        assert Path(path).read_bytes() == b"abc" and await status(client, f"/{path}") == 200

    @pytest.mark.asyncio
    async def test_nobody_uploads_without_one(self, client):
        before = set(Path("downloads").rglob("*"))
        for query in ("", "?session=unknown", "?session=../users"):
            assert (await self.post(client, query))[0] == 403
        assert set(Path("downloads").rglob("*")) == before

    @pytest.mark.asyncio
    async def test_a_file_over_the_limit_is_not_kept(self, client, monkeypatch):
        monkeypatch.setattr(config, "upload_limit", 0.001)
        _, screen = await page(client)
        assert (await self.post(client, f"?session={screen['session']}", b"x" * 5000))[0] == 413
        assert not os.listdir(Path("downloads", screen["session"], "upload"))


class TestMessages:
    @pytest.mark.asyncio
    async def test_only_the_events_of_a_client_reach_a_unit(self, client):
        ws, screen = await page(client)
        unit = Unishare.sessions[screen["session"]].screen.blocks[0].value[0]
        for event, value in (("name", "x"), ("mutate", "x"), ("__class__", "x"), ("_mark_changed", "x"), ("type", "image")):
            answer = await ask(ws, ["OtherField", "Root"], value, event)
            assert answer["type"] == "error" and event in answer["value"], event
        assert unit.name == "OtherField" and unit.type == "string"
        await ask(ws, ["OtherField", "Root"], "typed")
        assert unit.value == "typed"

    def test_an_event_the_app_has_a_handler_for_is_let_through(self):
        user = connect_new()
        unit = Chat("C", blink=lambda unit, value: None)
        assert user.refusal(unit, "blink", 1) is None and user.refusal(unit, "wink", 1)
        user.handlers[unit, "wink"] = lambda unit, value: None
        assert user.refusal(unit, "wink", 1) is None

    def test_a_file_named_by_the_client_is_one_it_uploaded(self):
        user = connect_new()
        button, chat = UploadButton("U"), Chat("C")
        assert user.refusal(CameraButton("P"), "changed", "config.py")
        own = os.path.join(user.uploads, "a.txt")
        for value in (own, None, ""):
            assert user.refusal(button, "changed", value) is None
        for value in ("config.py", "downloads/a.txt", f"{user.uploads}/../../../config.py", os.path.abspath("config.py"), [own], 1):
            assert user.refusal(button, "changed", value), value
            assert user.refusal(chat, "changed", {"text": "t", "files": [own, value]}), value
        assert user.refusal(chat, "changed", {"text": "t", "files": [own]}) is None
        assert user.refusal(chat, "changed", {"text": "t"}) is None


def connect_new():
    return open_session(sid("messages"))


class TestSessionId:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("screens", [["Other"], []])
    @pytest.mark.parametrize("query", ["session=../evil", "session=..", "session=a/b", "session=autotest", "id=/../../evil"])
    async def test_a_path_is_not_an_id(self, client, monkeypatch, query, screens):
        monkeypatch.setattr(config, "screens", screens)
        monkeypatch.setattr(config, "share", False)
        monkeypatch.setattr(config, "session", None)
        _, answer = await page(client, f"?{query}")
        assert answer["type"] == "error" and "Invalid session id" in answer["value"]
        assert not Path("evil.db").exists()


def test_with_screens_there_is_no_panel_without_a_password(tmp_path):
    import subprocess
    import sys
    (tmp_path / "config.py").write_text("screens = ['A']\nupload_dir = 'web'\n")
    code = "import config, unisi.utils as u; print(config.admin, u.Screen.defaults['admin'])"
    root = str(Path(server_mod.__file__).parent.parent)
    done = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env={**os.environ, "PYTHONPATH": f"{tmp_path}:{root}"},
        capture_output=True, text=True)
    assert done.stdout.split() == ["False", "False"], done.stderr
