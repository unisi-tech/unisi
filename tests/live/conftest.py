"""
Pages of a running app: the handlers of server.py, sockets, a database in memory. The screen of the app is given by the test.

    app = await run('''... blocks = [Block('B', [], t)]''')
    a, b = await app.pages(2)
    await a.delete(5)
    assert a.shows == (await b.sync()).shows == app.names()

A page (Page) does what the web client does: it shows its own changes at once, those of the others come from the server.
"""
import os
import sys
from pathlib import Path

import pytest
import pytest_asyncio

UNISI_ROOT = Path(__file__).parent.parent.parent
if str(UNISI_ROOT) not in sys.path:
    sys.path.insert(0, str(UNISI_ROOT))

# 25 rows n0 ... n24, 10 to a portion
TABLE = """
from unisi import *
import asyncio
name = 'X'
order = 1
t = Table('T', id='Tab', limit=10, fields={'name': 'TEXT', 'n': 'INTEGER'}, value=None)
if not t.rows:
    t.rows.extend([[f'n{i}', i] for i in range(25)])
"""


class Page:
    def __init__(self, app, ws, path):
        self.app, self.ws, self.path = app, ws, list(path)
        self.log, self.rows, self.screen = [], [], "X"
        self.value = None       # the numbers of the selected rows, as the server has given them
        self.mine = set()       # the keys of the rows that the page has taken away, and has no answer yet

    @property
    def shows(self):
        """the first cells of the rows, None for a row that has not been read"""
        return [row and row[0] for row in self.rows]

    def number(self, name):
        return self.shows.index(name)

    # -- what comes

    async def receive(self):
        message = await self.ws.receive_json(timeout=5)
        self.log.append(message)
        if message is None or not message.get("push"):
            self.mine = set()
        if message:
            self.apply(message)
        return message

    async def until(self, fits):
        """what comes, up to the message that fits; it is returned"""
        while not fits(message := await self.receive()):
            pass
        return message

    async def answer(self):
        return await self.until(lambda message: message is None or not message.get("push"))

    async def sync(self):
        """all that the server has told the page by now has come"""
        await self.say(None, path=["Ping", "B"])
        return self

    def told(self, since=0):
        """the changes that came one by one: (update, index)"""
        return [(m["update"], m.get("index")) for m in self.log[since:] if m and m["type"] == "action" and "update" in m]

    def tables(self, value):
        if isinstance(value, list):
            return [table for item in value for table in self.tables(item)]
        if not isinstance(value, dict):
            return []
        if value.get("type") == "table":
            return [value] if value["name"] == self.path[0] else []
        return [table for key in ("blocks", "value", "updates", "data") for table in self.tables(value.get(key))]

    def apply(self, message):
        kind, value, rows = message["type"], message.get("value"), self.rows
        if kind == "get":
            if value.get("data"):
                rows[value["index"]:value["index"] + len(value["data"])] = value["data"]
        elif kind == "append":
            if value:
                rows.append(value)
        elif kind != "action":
            for table in self.tables(message):
                rows = self.rows = [*table["rows"]["data"]]
                rows += [None] * (table["rows"]["length"] - len(rows))
                self.value = table["value"]
        elif "update" in message and message["path"] == self.path:
            self.change(message["update"], message.get("index"), message)

    def change(self, update, index, message):
        """What somebody else has changed"""
        rows, data = self.rows, message.get("data")
        if update == "value":
            self.value = message["value"]
        elif update == "updates":
            if self.mine and "added" in message:        # `index` and `length` count the rows that the page has taken away
                rows += [None] * message["added"]
                return
            rows[index:index + len(data)] = data
            del rows[message["length"]:]
            rows += [None] * (message["length"] - len(rows))
        else:
            if self.mine:       # ... so the row is found by its key
                index = self.place(update, message["key"] if update == "delete" else data[-1])
            if index is None:
                return
            if update == "delete":
                del rows[index]
            else:
                rows += [None] * (index + 1 - len(rows))
                rows[index] = data

    def place(self, update, key):
        """The number of the row here, None if the page has not got it"""
        keys = [row and row[-1] for row in self.rows]
        if key in keys:
            return keys.index(key)
        if update != "delete":
            return len(keys) if update == "add" else None
        # (the rows are in the order of their keys; the one before the next that is known has not been read)
        after = next((i for i, other in enumerate(keys) if other and other > key), len(keys))
        return after - 1 if key not in self.mine and after and keys[after - 1] is None else None

    # -- what the user does

    async def send(self, value, event="changed", path=None, **more):
        await self.ws.send_json({"path": path or self.path, "event": event, "value": value, "screen": self.screen, **more})

    async def say(self, value, event="changed", path=None, **more):
        """... and wait for the answer, it is returned"""
        await self.send(value, event, path, **more)
        return await self.answer()

    async def press(self, button):
        return await self.say(None, path=[button, *self.path[1:]])

    def keys(self, *numbers):
        """`rows` of a message about these rows, null for one that has not been read"""
        return [self.rows[number] and self.rows[number][-1] for number in numbers]

    def taken(self, *numbers):
        """the page takes the rows away -> the value of the message"""
        self.mine.update(self.keys(*numbers))
        for number in sorted(numbers, reverse=True):
            del self.rows[number]
        return list(numbers) if len(numbers) > 1 else numbers[0]

    async def delete(self, *numbers, **more):
        return await self.say(self.taken(*numbers), "delete", **more)

    def typed(self, number, value, cell=0):
        row = self.rows[number] = [*self.rows[number]]
        row[cell] = value
        return {"delta": number, "cell": cell, "value": value, "id": number}

    async def edit(self, number, value, cell=0, **more):
        return await self.say(self.typed(number, value, cell), "modify", **more)

    async def load(self):
        """the portions that are missing, as they are drawn"""
        for start in range(0, len(self.rows), 10):
            if None in self.rows[start:start + 10]:
                await self.say(start, "get")
        return self


class App:
    def __init__(self, client, db):
        self.client, self.db, self.opened = client, db, []

    @property
    def table(self):
        return self.db.tables["Tab"]

    @property
    def users(self):
        """of the sessions, in the order they were opened"""
        from unisi.common import Unishare
        return list(Unishare.sessions.values())

    def names(self):
        return [row[0] for row in self.table.read_rows(limit=100_000)]

    async def open(self, path=("T", "B"), whole=True, **query):
        address = "&".join(f"{key}={value}" for key, value in {"screen": "X", **query}.items())
        page = Page(self, await self.client.ws_connect(f"/ws?{address}"), path)
        self.opened.append(page)
        await page.receive()
        return await page.load() if whole else page

    async def pages(self, count, **how):
        return [await self.open(**how) for _ in range(count)]


@pytest_asyncio.fixture
async def run(tmp_path, monkeypatch):
    """run(source of the screen X, *sources of the others, common=source of a block for them, **settings of config.py) -> App"""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    import unisi.server as server
    from unisi.common import Unishare
    from unisi.db import Database
    from unisi.sessions import session_registry as registry
    from unisi.users import User

    for name in "screens", "blocks", "downloads":
        (tmp_path / name).mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    db, config = Database(":memory:", message_logger=lambda *_: None), server.config
    settings = dict(vars(config))
    for owner, name, value in ((Unishare, "db", db), (Unishare, "sessions", {}), (Unishare, "pending_handlers", {}),
                               (User, "screen_registry", []), (User, "_screen_registry_ready", False), (User, "last_user", None),
                               (User, "count", User.count), (registry, "live", {}), (registry, "_saved", None), (registry, "_path", None)):
        monkeypatch.setattr(owner, name, value, raising=False)
    clients = []

    async def start(*screens, common="", **changed):
        vars(config).update(upload_dir=str(tmp_path / "downloads"), autotest=False, **changed)
        for name, source in zip("xyz", screens):
            (tmp_path / "screens" / f"{name}.py").write_text(source)
        (tmp_path / "blocks" / "common.py").write_text(common)
        application = web.Application()
        application.add_routes([web.get("/ws", server.websocket_handler)])
        clients.append(client := TestClient(TestServer(application)))
        await client.start_server()
        return App(client, db)

    yield start
    for client in clients:
        await client.close()
    vars(config).clear()
    vars(config).update(settings)
    db.close()
