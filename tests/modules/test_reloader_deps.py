"""
reloader.drop_dependents: a changed app module outside screens/blocks unloads
itself and, transitively, everything importing it -- shared modules, the user's
private blocks, other loaded screens -- and reports whether the current screen
must be reloaded. (The rest of reloader.py starts a real watchdog Observer at
import time when hot_reload is on and stays untested -- see conftest.py.)
"""
import sys
import types

import pytest

from unisi import reloader


class FakeUser:
    def __init__(self, blocks, screens, current):
        self.modules, self.screens, self.screen_module = blocks, screens, current
        self.dropped = []

    def _drop_private_module(self, name):
        self.modules.pop(name)
        self.dropped.append(name)

    def _remove_module(self, name):
        sys.modules.pop(name, None)


def module(tmp_path, name, source):
    path = tmp_path / f"{name.replace('.', '_')}.py"
    path.write_text(source)
    m = types.ModuleType(name)
    m.__file__ = str(path)
    return m


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(reloader, "app_dir", str(tmp_path))
    names = []

    def shared(name, source):
        m = module(tmp_path, name, source)
        monkeypatch.setitem(sys.modules, name, m)
        names.append(name)
        return m
    yield tmp_path, shared
    for n in names:
        sys.modules.pop(n, None)


def test_transitive_dependents_are_unloaded(app):
    tmp, shared = app
    shared("gen_x", "import re\n")
    shared("img_x", "from gen_x import RenderError\n")
    shared("builder_x", "import os, img_x\n")
    shared("other_x", "import json\n")
    block = module(tmp, "blocks.content", "def f():\n    import builder_x as b\n")
    lone = module(tmp, "blocks.lone", "x = 1\n")
    current = module(tmp, "book", "from blocks.content import *\n")
    side = module(tmp, "side", "import blocks.content as bc\n")
    calm = module(tmp, "calm", "from blocks.lone import x\n")
    user = FakeUser({"blocks.content": block, "blocks.lone": lone}, [current, side, calm], current)

    assert reloader.drop_dependents(user, "gen_x") is True
    assert not {"gen_x", "img_x", "builder_x"} & set(sys.modules) and "other_x" in sys.modules
    assert user.dropped == ["blocks.content"]
    assert user.screens == [current, calm]          # side screen evicted, current reloaded by caller


def test_a_changed_block_unloads_the_blocks_importing_it(app):
    """The blocks importing a changed block are unloaded with it: the old block, bound by their
    `import blocks.x as x`, kept running after the code change (vidcreator: blocks.editor kept the
    old blocks.pipeline)."""
    tmp, shared = app
    pipeline = module(tmp, "blocks.pipeline", "x = 1\n")
    editor = module(tmp, "blocks.editor", "import blocks.pipeline as pl\n")
    lone = module(tmp, "blocks.lone", "x = 1\n")
    current = module(tmp, "editor", "import blocks.editor as ed\n")
    side = module(tmp, "side", "from blocks.editor import tools\n")
    calm = module(tmp, "calm", "from blocks.lone import x\n")
    user = FakeUser({"blocks.pipeline": pipeline, "blocks.editor": editor, "blocks.lone": lone}, [current, side, calm], current)

    assert reloader.drop_dependents(user, "blocks.pipeline") is True
    assert sorted(user.dropped) == ["blocks.editor", "blocks.pipeline"] and list(user.modules) == ["blocks.lone"]
    assert user.screens == [current, calm]


def test_unloaded_or_unrelated_module_changes_nothing(app):
    tmp, shared = app
    shared("lib_y", "x = 1\n")
    current = module(tmp, "book", "import json\n")
    user = FakeUser({}, [current], current)
    assert reloader.drop_dependents(user, "test_something") is False     # never imported
    assert reloader.drop_dependents(user, "lib_y") is False              # screen does not use it
    assert "lib_y" not in sys.modules                                    # but is reloaded on next import


def test_imports_matching():
    src = "from a.b import c\nimport x as y\nimport p, q.r\n    import lazy\nfrom ab import z\n"
    import tempfile, os
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(src)
    try:
        hit = lambda n: reloader.imports(f.name, [n])
        assert all(map(hit, ["a.b", "x", "p", "q.r", "lazy", "ab"]))
        assert not any(map(hit, ["a", "b", "y", "z", "q.r.s"]))
    finally:
        os.unlink(f.name)


def test_app_path_survives_a_borrowed_cwd(tmp_path, monkeypatch):
    """After server start, app paths stay in the app dir even while a library (WanGP)
    has chdir'ed the whole process; before start they are relative, as they always were."""
    from unisi import utils
    monkeypatch.setattr(utils, "_app_root", None)
    assert utils.app_path("screens", "book.py") == "screens/book.py".replace("/", utils.divpath)
    app = tmp_path / "app"
    app.mkdir()
    monkeypatch.chdir(app)
    utils.fix_app_root()
    monkeypatch.chdir(tmp_path)                      # the library's folder
    assert utils.app_path("users", "s.db") == str(app / "users" / "s.db")


# ── hold_reload: files changed while hot reload is held wait, the last release replays them once ──────────────

@pytest.fixture
def holding(monkeypatch):
    replayed = []
    monkeypatch.setattr(reloader, "held", 0)
    monkeypatch.setattr(reloader, "queued", [])
    monkeypatch.setattr(reloader, "replay", replayed.append)
    return replayed


def wait_for(replayed, n):
    import time
    for _ in range(100):
        if len(replayed) >= n:
            return
        time.sleep(0.01)


def test_nothing_waits_without_a_hold(holding):
    assert reloader.deferred("a.py") is False
    assert reloader.hold_reload(False) == 0          # a release without a hold stays at 0
    assert holding == []


def test_the_last_release_replays_each_changed_file_once_in_order(holding):
    assert reloader.hold_reload(True) == 1
    assert reloader.hold_reload(True) == 2           # a job and an agent may hold at once
    for path in ("a.py", "b.py", "a.py"):
        assert reloader.deferred(path) is True
    assert reloader.hold_reload(False) == 1
    import time
    time.sleep(0.05)
    assert holding == []                             # still held by the other one
    assert reloader.hold_reload(False) == 0
    wait_for(holding, 2)
    assert holding == ["a.py", "b.py"] and reloader.queued == []


# ── a shared session: hot reload works for a view that lives and reaches all those showing the screen ─────────

class View:
    send = True                                      # the page is connected

    def __init__(self, session = "s", file = "screens/a.py"):
        self.session, self.reflections, self.modules, self.sent, self.opened = session, [], {}, [], []
        self.screen_module = types.SimpleNamespace(__file__ = file, screen = types.SimpleNamespace(name = file[8:-3].upper()))
        self.screens = [self.screen_module]

    def set_screen(self, name):
        self.opened.append(name)

    def sync_send(self, what):
        self.sent.append(what)


def views(*them):
    for v in them:
        v.reflections = list(them) if v is them[0] else them[0].reflections
    return them


def test_a_lone_page_is_the_one_reloaded():
    page = View()
    assert reloader.live_view(page, {"s": page}) is page and reloader.live_view(None, {}) is None


def test_a_closed_last_tab_gives_way_to_the_view_left_in_its_session():
    root, tab = views(View(), View())
    assert reloader.live_view(tab, {"s": root}) is root              # both live: the root, it lives longest
    root.reflections.remove(tab)                                     # as User.delete
    assert reloader.live_view(tab, {"s": root}) is root


def test_the_tab_left_when_the_root_is_closed():
    root, tab = views(View(), View())
    root.reflections.remove(root)
    assert reloader.live_view(tab, {"s": root}) is tab


def test_a_session_with_no_page_left_gives_way_to_the_latest_one_that_has():
    gone, early, late = View("gone"), View("a"), View("b")
    sessions = {"a": early, "b": late}                               # User.delete took "gone" out
    assert reloader.live_view(gone, sessions) is late
    root, tab = views(View("b"), View("b"))
    assert reloader.live_view(gone, {"a": early, "b": tab}) is root  # and of that one -- its first view
    assert reloader.live_view(gone, {}) is gone                      # no page anywhere: as before


def test_the_reloaded_screen_reaches_the_other_views_showing_it():
    root, same, elsewhere = views(View(), View(), View(file = "screens/b.py"))
    module = types.SimpleNamespace(__file__ = "screens/a.py", screen = types.SimpleNamespace(name = "A"))
    root.modules, root.screens = {"blocks.x": "fresh"}, [module, elsewhere.screen_module]
    reloader.show_reloaded(root, module)
    assert same.opened == ["A"] and same.sent == [reloader.Redesign] and same.modules == root.modules
    assert elsewhere.opened == [] and elsewhere.sent == [] and elsewhere.modules == root.modules
    assert root.sent == [] and root.opened == []                     # reload() has told its own page itself


def test_the_other_views_get_the_new_screens_with_the_new_blocks():
    """With the blocks alone a view kept its old screen, whose blocks found their units nowhere among the new blocks
    (persist_location -> None: vidcreator's agent tools failed after a reload). It gets the new screens too; one whose
    current screen the reload dropped as stale opens it anew."""
    root, same, dropped = views(View(), View(), View(file = "screens/b.py"))
    module = types.SimpleNamespace(__file__ = "screens/a.py", screen = types.SimpleNamespace(name = "A"))
    root.modules, root.screens = {"blocks.x": "fresh"}, [module]          # b.py imported a stale block: dropped
    old = same.screen_module
    reloader.show_reloaded(root, module)
    assert same.screens == [module] and same.screens[0] is module is not old and same.modules == root.modules
    assert dropped.screens == [module] and dropped.opened == ["B"] and dropped.sent == [reloader.Redesign]


# ── the watcher's handler exists only with hot_reload on: a second copy of the module with a fake Observer ─────────

@pytest.fixture
def watcher(monkeypatch):
    import importlib.util, watchdog.observers
    from unisi.users import User

    class Observer:
        schedule = start = lambda self, *a, **k: None
    monkeypatch.setattr(watchdog.observers, "Observer", Observer)
    monkeypatch.setattr(reloader.config, "hot_reload", True)
    spec = importlib.util.find_spec("unisi.reloader")
    live = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(live)
    page = View()
    page.dropped = []
    page._drop_private_module = page.dropped.append
    monkeypatch.setattr(User, "last_user", page)
    monkeypatch.setitem(live.Unishare.sessions, "s", page)
    return live, page


def test_a_deleted_file_waits_while_hot_reload_is_held(watcher, tmp_path, monkeypatch):
    """git checkout / stash replace a file by unlink + create: its `deleted` event went past the hold, dropped that block
    alone and reloaded the screen at once -- the new block against the modules a job held (vidcreator: ImportError twice in
    a run, `git stash` and `git stash pop` of blocks/pipeline.py). A file still gone at the release is a deleted one."""
    from watchdog.events import FileDeletedEvent
    live, page = watcher
    back, gone = tmp_path / "blocks" / "back.py", tmp_path / "blocks" / "gone.py"
    back.parent.mkdir()
    back.write_text("x = 1\n")
    changed, reloads = [], []
    monkeypatch.setattr(live, "reload", lambda *a: reloads.append(a))
    monkeypatch.setattr(live.event_handler, "on_modified", lambda event: changed.append(event.src_path))
    live.hold_reload(True)
    for path in (back, gone):
        live.event_handler.on_deleted(FileDeletedEvent(str(path)))
    assert page.dropped == [] and reloads == [] and live.queued == [str(back), str(gone)]
    live.hold_reload(False)
    wait_for(page.dropped, 1)
    assert changed == [str(back)]                                              # back by the release: changed
    assert page.dropped == ["blocks.gone"] and reloads == [("a.py", True)]     # still gone: deleted
