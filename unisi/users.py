# Copyright © 2024 UNISI Tech. All rights reserved.
from .utils import *
from .units import *
from .common import *
from .voicecom import VoiceCom
from .containers import Dialog
from .multimon import notify_monitor, logging_lock, run_external_process
from .dbunits import dbshare, dbupdates
from .persist import UserPersistMixin
from .sessions import session_registry
from .modules import ModulesMixin, screen_info_from_module
from pathlib import Path
import asyncio, logging, traceback

# what a client sends to a unit (docs/protocol.md, 4.1): with `config.screens` nothing else of it can be called or set
CLIENT_EVENTS = Unit.action_list | {'get', 'close', 'filter', 'search', 'editing'}
# the units whose `changed` brings an event (a click, a remark, the place of a playback), not their value
EVENT_UNITS = 'html', 'chat', 'video', 'sound'

class User(ModulesMixin, UserPersistMixin):
    last_user = None
    screen_registry = []
    _screen_registry_ready = False
    toolbar = []
    count = 0
    admin_ok = False    # the password of the admin panel is entered (see admin.py); it stays with the connection

    def __init__(self, session: str, share = None, screen: str | None = None):
        self.session = session
        self._init_persist()
        self.active_dialog = None
        self.progress_windows = {}      # name -> (text, commands, on_command) of the progress windows open on the clients
        self.session_dialog = []        # the dialog that is open in the session, not in a page: of background work, of an agent
        self.last_message = None
        self.changed_units = set()
        self.touched_units = set()
        self.voice = None
        self.screen_module = None
        self.modules = dict(getattr(share, 'modules', {})) if share else {}
        self._init_screen_registry()

        if share:
            self.screens = share.screens
            if share.screens:
                self.screen_module = share.screens[0] if config.mirror else share.screen_module

            self.handlers = share.handlers
            # the progress windows and the dialog are the session's: one dict and one list for all its views (see progress_messages)
            self.progress_windows = share.progress_windows
            self.session_dialog = share.session_dialog
            self.active_dialog = next(iter(self.session_dialog), None)

            if share.reflections:
                share.reflections.append(self)
            else:
                share.reflections = [share, self]
            self.reflections = share.reflections
        else:
            self.screens = []
            self.reflections = []
            # Seed with whatever was registered before any User existed
            # (e.g. a shared, persistent Table() declared at plain module
            # level -- see Unishare.pending_handlers / handle() in
            # server.py for why this exists and what it fixes). A copy,
            # not the same dict, so each independent session can still
            # accumulate its own additional per-screen handlers without
            # them leaking into every other session.
            self.handlers = dict(Unishare.pending_handlers)

        User.last_user = self
        if share and screen:
            if selected := self.ensure_screen(screen):
                self.screen_module = selected
        elif not share:
            self.load_lazy(screen)
        self.leave_closed_screen()
        self.monitor(session, share)
        if self.screen_module and not self.testing:
            self._screen_has_persist = self._screen_has_persist_targets(self.screen_module)

    def leave_closed_screen(self):
        """The screen a view takes from another one of its session may be closed to it (`config.screens`)."""
        if self.screen_module and not self.may_open(screen_info_from_module(self.screen_module)):
            self.screen_module = None
            if info := self.first_screen():
                self.set_screen(info.name or info.file)

    def taken_over(self):
        """A page comes to a user left without one (server.make_user): it is not the administrator who left it. The dialog that
        was open is open in it: it may be the same page, connected again, with the dialog on its screen."""
        self.admin_ok = False
        if self.session_dialog:
            self.active_dialog = self.session_dialog[0]
        elif getattr(self.active_dialog, 'private', False):
            self.active_dialog = None
        self.leave_closed_screen()

    @property
    def _global_persist(self):
        """Expose config.persist to UserPersistMixin without importing config there."""
        return bool(getattr(config, 'persist', False))

    @property
    def sorted_changed_units(self):
        """sort changed units by type, 'block' types have priority"""
        if len(self.changed_units) > 1:
            not_block = lambda u: u.type != 'block'
            if any(not not_block(x) for x in self.changed_units):
                return sorted(self.changed_units, key=not_block)
        return self.changed_units

    def compile_screen(self, file):
        module = super().compile_screen(file)
        if self.testing:
            from .autotest import check_module
            errors = check_module(module)
            if errors:
                print('\n'.join(errors), '\n')
                return module  # не вызываем set_reactivity при ошибках
        module.screen.set_reactivity(self)
        self._upsert_screen_info(screen_info_from_module(module))
        return module

    async def run_process(self, long_running_task, *args, progress_callback = None, **kwargs):
        if progress_callback and notify_monitor and progress_callback != self.progress: #progress notifies the monitor
            # original_callback, not a direct reference to progress_callback inside
            # new_callback: new_callback is a closure over this function's local
            # variables, looked up BY NAME at call time, not by value at definition
            # time -- and the very next line reassigns the local `progress_callback`
            # to `new_callback` itself. Without this separate binding, calling the
            # wrapped callback later would look up `progress_callback` and find
            # new_callback again, calling itself forever (a real, confirmed bug:
            # this only stayed invisible before because the `asyncio.gather(...)`
            # right below used to be fired-and-forgotten without an `await`, so the
            # self-referential call was scheduled but never actually run).
            original_callback = progress_callback
            async def new_callback(value):
                await asyncio.gather(notify_monitor('e', self.session, self.last_message), original_callback(value))
            progress_callback = new_callback
        return await run_external_process(long_running_task, *args, progress_callback = progress_callback, **kwargs)

    async def broadcast(self, message, persist=True):
        screen = self.screen_module
        prepared = self.prepare_result(message, persist=persist) if type(message) != str else message
        same_screen_payload = prepared if type(prepared) == str else toJson(prepared)
        sent = []       # each is given to its page now: until it goes nothing that is newer may go there
        for user in self.reflections:
            if user is self:
                continue
            if user.screen_module is screen:
                if isinstance(message, Dialog):
                    user.active_dialog = message    # it is open there too: a command in any of the pages answers it
                if config.screens and getattr(prepared, 'type', None) == 'screen':     # with the menu of that view
                    sent.append(user.send(Redesign if prepared.reload else True, persist=False))
                else:
                    sent.append(user.send(same_screen_payload))
            elif isinstance(prepared, Message):
                # Different screen, but a unit can be shared (embedded) by more
                # than one screen -- re-resolve paths against THIS recipient's
                # own screen instead of reusing self's. fill_paths4 silently
                # drops any unit not actually present there, so a genuinely
                # unrelated screen still ends up with nothing sent, exactly as
                # before. The progress window is not a part of a screen: it is
                # the session's, so it is shown (updated, closed) on any screen.
                retargeted = Message(*(u['data'] for u in prepared.updates), user=user, type=prepared.type)
                for attr in ('value', 'commands', 'name'):
                    if hasattr(prepared, attr):
                        setattr(retargeted, attr, getattr(prepared, attr))
                if retargeted.updates or retargeted.type == 'progress':
                    sent.append(user.send(toJson(retargeted)))
        await asyncio.gather(*sent)

    def session_changes(self) -> list:
        """The units changed so far in the session, gathered on this view, which answers now: a unit tells the view
        that compiled its screen (the screens of a shared session are common), whichever view's request changed it."""
        for view in self.reflections:
            if view is not self and view.changed_units:
                self.changed_units |= view.changed_units
                view.changed_units.clear()
        return list(self.changed_units)

    @property
    def screen_changed(self):
        """The screen this view shows has changed (its blocks), or is another one now: it goes whole, instead of the answer."""
        return any(unit is self.screen for unit in self.changed_units)

    async def share_units(self, units, persist = False):
        """Units a request of this view changed -> the other views of the session, each those of its own screen. The screen
        itself (a handler has changed its blocks) goes whole: the page draws what is new in it."""
        for view in self.reflections:
            if view is not self and units:
                message = True if any(u is view.screen for u in units) else Message(*units, user = view)
                if message is True or message.updates:
                    await view.send(message, persist = persist)

    async def reflect(self, message, result, persist=True, units=()):
        # message is None for an out-of-band reflect not tied to an incoming
        # client message (progress()'s own call below) -- nothing to check
        # screen_type on then, so that's simply not a screen-navigation message.
        # units: what the request changed (session_changes before the answer) -- the handler's side effects,
        # which the other views would not get otherwise; those the result carries go with it.
        if self.reflections and not (message and message.screen_type):
            # an answer to a query (`get`, `complete`, `append`) is the page's that has asked: another one has no such query, and
            # the table that went with it made that one ask for its rows again, and so the pages asked each other on and on
            query = isinstance(result, Message) and hasattr(result, 'message')
            if result and not query:
                await self.broadcast(result, persist=persist)
            if isinstance(result, Message) and not query:
                carried = result.contains
            else:       # True, Redesign: the screen has gone to the views that show it
                carried = lambda unit: unit is self.screen and (result is True or result == Redesign)
            await self.share_units([u for u in units if not carried(u)], persist)
            if message and not (query and message.event != 'append') and not self.is_stale(message):
                # (a stale message's path means nothing on the current screen, so it
                # cannot be resolved to the element it was addressed to -- see is_stale)
                msg_object = self.find_element(message)
                if not carried(msg_object) and not any(u is msg_object for u in units):
                    await self.broadcast(msg_object, persist=persist)

    async def progress(self, value, *updates, commands = None, on_command = None, name = None):
        """Open or update the progress window if value is not None, else close it.
        name -- whose window it is: works that go on at the same time have a window each, one
        under another, each with its own text and commands; without a name it is the common one.
        commands -- button names shown in the window (e.g. ['Pause', 'Cancel']), like
        Dialog's; a click calls on_command(name). A window with commands reports
        background work rather than the current request, so the client keeps it
        open until progress(None) (or a progress without commands)."""
        commands = list(commands) if commands and value is not None else None
        # the window is the session's: every view of it shows the window and its buttons
        # work in each of them (a click comes to the user of that view)
        if value is None:
            self.progress_windows.pop(name, None)
        else:
            self.progress_windows[name] = str(value), commands, on_command
        if not commands:
            self.forget()
        if not self.testing:
            msg = self.progress_message(name, value, commands, *updates)
            # persist=False: this is a mid-request status push, not the request's
            # real response -- see prepare_result's docstring for why a genuine
            # persist pass has to wait for that instead.
            await asyncio.gather(self.send(msg, persist=False), self.reflect(None, msg, persist=False))
            if notify_monitor:
                await notify_monitor('e', self.session, self.last_message)

    async def dialog(self, dialog):
        """Open dialog from background work, not as the answer to a request: in every view of the session, like the
        progress window -- a command in any of them runs its callback and closes it in the others (result4message)."""
        await asyncio.gather(*(view.send(dialog, persist = False) for view in self.open_dialog(dialog)))

    def open_dialog(self, dialog) -> list:
        """dialog is the session's: open in all its views (returned, to send it to), and in a page that comes before it is answered."""
        self.session_dialog[:] = [dialog]
        views = self.reflections or [self]
        for view in views:
            view.active_dialog = dialog
        return views

    def close_dialog(self, dialog) -> list:
        """dialog is answered: at once, before a message goes out, it is open nowhere, so its callback runs once -> the views that show it"""
        if dialog in self.session_dialog:
            self.session_dialog.clear()
        views = [view for view in self.reflections or [self] if view.active_dialog is dialog]
        for view in views:
            view.active_dialog = None
        return views

    def progress_message(self, name, value, commands, *updates):
        msg = TypeMessage('progress', None if value is None else str(value), *updates, user = self)
        if commands:
            msg.commands = commands
        if name is not None:
            msg.name = name
        return msg

    def progress_messages(self) -> list:
        """The messages that show the progress windows open on the clients of the session, in the
        order they were opened: for a client that comes to the session while they are open (one more
        view of a shared session) -- they are shown by messages that client never got."""
        return [self.progress_message(name, text, commands) for name, (text, commands, _) in self.progress_windows.items()]

    def request_answered(self):
        """The response to a client message is about to go out. A progress window without
        commands reports the request, the clients close it on any other message (see the
        client's closeProgress), so from now on it is not open -- a window with commands
        stays until progress(None)."""
        for name in [name for name, (_, commands, _) in self.progress_windows.items() if not commands]:
            del self.progress_windows[name]

    async def delete(self):
        if self.voice:
            self.voice.stop()                
        if self.reflections: #reflections is common array
            self.reflections.remove(self) #not optimized for len == 1 -> clear(), because weird bug occurs
            if not self.reflections and (root := Unishare.sessions.get(self.session)):
                root.active_dialog = self.active_dialog     # the page that comes takes over the first user of the session, gone before
        self.gone = True
        self.forget()
        session_registry.closed(self.session, self)
        if notify_monitor:
            await notify_monitor('-', self.session, self.last_message)
        if config.share:
            self.log(f'User is disconnected, session: {self.session}', type = 'info')

    def forget(self):
        """Forget the session (`Unishare.sessions`) once no page shows it -- but not while background
        work goes on in it (a progress window with commands): the work holds its user, and a page that
        comes joins that user as one more view (make_user) with the window and its commands, instead of
        a new user that knows nothing of the work and starts it a second time. The work closing its
        window (progress) forgets the session nobody shows any more."""
        root = Unishare.sessions.get(self.session)
        if root and all(getattr(view, 'gone', False) for view in root.reflections or [root]) \
                and not any(commands for _, commands, _ in root.progress_windows.values()):
            del Unishare.sessions[self.session]

    def update_menu(self):
        menu = self.open_menu()
        for s in self.screens:
            if vars(s.screen).setdefault('menu', menu) != menu:     # the first one and the same one are not a change
                s.screen.menu = menu

    def open_menu(self):
        return [[info.name, info.icon] for info in self.screen_registry if self.may_open(info)]

    @property
    def testing(self):
        return self.session == testdir

    @property
    def id(self):
        return self.session

    @property
    def dir(self):
        """Session's own folder for working files, `<upload_dir>/<session>` (created on
        first access): served statically like the rest of upload_dir, so its relative
        paths are ready-made urls. Removing a session = its users/<session>.db + this folder."""
        path = os.path.join(config.upload_dir, self.session)
        os.makedirs(path, exist_ok=True)
        return path

    @property
    def uploads(self):
        """Where the files of the session's clients come with `config.screens`: apart from what the app keeps in `dir`."""
        path = os.path.join(self.dir, 'upload')
        os.makedirs(path, exist_ok=True)
        return path

    @property
    def screen(self):
        return self.screen_module.screen if self.screen_module else empty_app

    def set_screen(self, name):
        return self.screen_process(ArgObject(path = ['root'], value = name, screen_type = True))

    def activate_session(self, session):
        was_testing = self.testing
        self.session = session
        self.db = None
        if was_testing and session != testdir:
            for screen_module in self.screens:
                self._restore_persist_screen(screen_module)
        self._screen_has_persist = self._screen_has_persist_targets(self.screen_module)

    def handling(self, message):
        """The message the session handles now -- on all its views: a unit tells the view that compiled its screen
        (register_changed_unit), whose echo check must see the message of the view that acts, not its own last one
        (or none: a page that has sent nothing yet registers no change at all)."""
        for view in self.reflections or [self]:
            view.last_message = message

    def failure(self, what, e):
        """The error a page gets for the exception `e` that is being handled; the traceback goes to the log. With `config.screens`
        the page may be a stranger's: it is not told what the exception was -- its text may name the files of the server."""
        self.log(traceback.format_exc())
        return Error(what if config.screens else f'{what}: {type(e).__name__}: {e}')

    async def answer4message(self, message):
        """The answer to a message of a page: `result4message`, or an error if a handler has raised -- the session goes on.
        What the handler had changed by then goes with the error, as with any answer."""
        try:
            return await self.result4message(message)
        except Exception as e:
            error = self.failure(f'{message.value if message.screen_type else strpath(message.path)} has failed', e)
            if unit := self.rejected(message):
                self.changed_units.add(unit)
            if self.screen_changed:
                await self.send_changes()       # the screen the handler has opened would go instead of the error
            return error

    def rejected(self, message):
        """The unit of a message whose handler has raised, if its page shows what the server has not accepted: the page
        puts a value and a cell in, and takes deleted rows away, before the answer comes."""
        try:
            unit = None if self.is_stale(message) else self.find_element(message)
            if unit and (message.event in ('modify', 'delete') or message.event == 'changed'
                    and unit.type not in EVENT_UNITS and unit.value != message.value):
                return unit
        except Exception:
            pass        # a path or a value no page sends: the error itself is the answer

    async def send_changes(self):
        """What has changed so far goes to the pages in a message of its own, ahead of an answer that does not carry it."""
        if (units := self.session_changes()) and (send := getattr(self, 'send', None)):
            await send(None, persist = False)
            await self.share_units(units)

    async def result4message(self, message):
        result = None
        self.handling(message)
        dialog = self.active_dialog
        if dialog and message.path == [dialog.name]:    # its command; the name: not the one another page has just answered
            for view in self.close_dialog(dialog):
                if view is not self:                    # the page that answers has closed it
                    await view.send(close_message, persist=False)
            result = await self.eval_handler(dialog.changed, dialog, message.value)
        elif dialog and message.path[1:] not in ([], ['progress']):
            el = self.find_element(message)
            if el:
                result = await self.process_element(el, message)
        else:       # an open dialog does not take a switch of the screen, the voice or a command of a progress window
            result = await self.process(message)
        if result and isinstance(result, Dialog):
            self.active_dialog = result
            # the client shows a dialog without applying updates: what the handler changed before opening
            # it (a player paused for a remark window) goes ahead of it in its own message
            await self.send_changes()
        return result

    async def eval_handler(self, handler, *params):
        if notify_monitor:
            await notify_monitor('+', self.session, self.last_message)
        try:
            return await call_anysync(handler, *params)
        finally:
            if notify_monitor:
                await notify_monitor('-', self.session, None)

    def register_changed_unit(self, unit, property = None, value = None):
        """add unit to changed_units if it is changed outside of message"""
        is_value_change = property == 'value'
        if is_value_change:
            property = 'changed'
        if m := self.last_message:
            if m.event == 'modify' and (epath := self.find_path(unit)) and m.path == epath:
                return False
            mtarget = m.path[0] if m.path else None
            if mtarget != unit.name or property != m.event or value != m.value:
                self.changed_units.add(unit)
        if is_value_change and getattr(unit, 'type', None) == 'block':
            self._refresh_parents_for_block(unit, value)

    @property
    def blocks(self):
        return [self.active_dialog, *self.screen.blocks] if self.active_dialog and \
            self.active_dialog.value else self.screen.blocks

    def is_stale(self, message) -> bool:
        """True for an element event that was produced on another screen than the current one.

        A message path names its target only by element and block names, so it means something
        only on the screen the client displayed when it sent the message. The client keeps
        showing the old screen until the server's full-screen reply arrives, while the server
        handles the messages one by one: when a long handler (one that reports progress(), say)
        is running, a screen switch and the events the user still makes on the old screen queue
        up behind it. By the time they are processed the server is on the new screen, where the
        same path names another element -- or a block, and then `block.value = True` raises in
        Block.set_reactivity -- or nothing at all.

        So a client sends, in the optional `screen` field, the name of the screen it displayed
        when it produced the event (docs/protocol.md, 4.1). A message without the field (an
        older client) is never stale. Screen switches and the other messages that are not
        addressed to an element of a screen carry no such field, or it is not checked for them.
        """
        screen = message.screen
        return bool(screen) and screen != self.screen.name

    def find_element(self, message):
        elname, *blnames = message.path or [None]
        if blnames == ['toolbar']:
            for e in self.screen.toolbar:
                if e.name == elname:
                    return e
        elif not blnames:   # a block of the top level, by its cross; other paths of one name are no unit's: ["voice"], an answer to a dialog
            if message.event == 'close':
                return next((bl for bl in flatten(self.screen.blocks) if bl.name == elname), None)
        else:
            root_block_name = blnames[-1]
            for bl in flatten(self.blocks):
                if bl.name == root_block_name:
                    for blname in blnames[-2::-1]: #reverse for searching nested blocks
                        for c in flatten(bl.value):
                            if c.name == blname and c.type == 'block':
                                bl = c
                                break
                        else:
                            return None
                    else:
                        if elname:
                            for c in flatten(bl.value):
                                if c.name == elname:
                                    return c
                        else:
                            return bl

    def find_path(self, elem) -> list:
        """by the parent links, each step checked against the tree; a unit they do not lead to is searched for"""
        def within(items, target):
            return any(e is target for e in flatten(items))
        if isinstance(elem, ChangedProxy):
            elem = elem._obj
        screen, path, e = self.screen, [], elem
        parents = getattr(screen, '_parents', None)
        if parents and isinstance(elem, Unit) and not getattr(self, 'active_dialog', None):
            while (parent := parents.get(e)) is not None:
                path.append(e.name)
                if parent is screen:
                    if within(screen.blocks, e):
                        return path
                    break
                if not within(parent.value, e):
                    break
                e = parent
        return User._search_path(self, elem)

    def _search_path(self, elem) -> list:
        def find_in_block(block, elem, path):
            # No `if block == elem: ...` check here on purpose: every call
            # site below (the loop right under this closure, and the
            # recursive call a few lines down) already confirms via its own
            # `== elem` check that whatever it's about to pass in as
            # `block` is NOT `elem` before making the call -- so a check
            # for that right here could never fire.
            for c in flatten(block.value):
                if c == elem:
                    return [c.name, block.name, *path]
                elif c.type == 'block' and (sub_path := find_in_block(c, elem, [block.name, *path])):
                    return sub_path
            return None

        for bl in flatten(self.blocks):
            if bl == elem:
                return [bl.name]
            if sub_path := find_in_block(bl, elem, []):
                return sub_path

        if elem in self.screen.toolbar:
            return [elem.name, 'toolbar']

    def _iter_units(self, screen_module=None):
        screen = getattr(screen_module, 'screen', screen_module) if screen_module else self.screen
        yield from iter_layout_units(screen.blocks)
        yield from iter_layout_units(screen.toolbar)

    def assign_parent_links(self, screen_module=None):
        screen = getattr(screen_module, 'screen', screen_module) if screen_module else self.screen
        parents = {screen: None}
        fill_parents(screen.blocks, screen, parents)
        fill_parents(screen.toolbar, screen, parents)
        object.__setattr__(screen, '_parents', parents)

    def _refresh_parents_for_block(self, block, new_value=None):
        """
        Incrementally update _parents for a block whose value has changed.

        new_value: the value the block's own .value is ABOUT to become,
        when known -- pass it explicitly rather than relying on this
        method reading block.value itself. Unit.__setattr__ calls
        _mark_changed(name, value) (which is what leads here, via
        register_changed_unit) BEFORE its own super().__setattr__(name,
        value) actually stores the new value, so block.value is still the
        OLD value at the point this normally runs; reading it directly
        here would silently miss every newly-added child. Falls back to
        block.value for direct callers that already have an up-to-date
        block (e.g. tests, or any future caller invoking this after the
        real assignment has already landed).
        """
        screen = self.screen
        parents = getattr(screen, '_parents', None)
        if parents is None:
            self.assign_parent_links()
            return
        if getattr(block, 'type', None) == 'block':
            children = new_value if new_value is not None else getattr(block, 'value', None)
            if children is not None:
                fill_parents(children, block, parents)
        # a block's children just changed (e.g. ParamBlock.params rebuilt them) — any
        # cached keyed-persist unit list/unit_map for this screen may now be stale
        self._invalidate_keyed_persist_cache()

    def prepare_result(self, raw, persist=True):
        """Turn `raw` (True/Redesign/None/a Unit/a Message/a list of units/...)
        into the Message (or screen, for a full reload) that should actually go
        out over the wire, folding in whatever's accumulated in changed_units/
        touched_units since the last call.

        `persist=False` skips sync_keyed_persist() and the _save_persist_if_needed
        write pass — for an out-of-band push in the *middle* of handling one
        client message, where a real persist pass would be premature: a
        progress() tick, a dialog's own "close" notice sent before its callback
        has run, or a redundant re-serialize of a response already sent once
        (the autotest recorder, or reflect() broadcasting to other reflected
        sessions after the real send already ran). The one call that should
        keep the default (persist=True) is the actual end-of-request response —
        server.py's send(result) after result4message() returns, or a test
        harness's own equivalent.

        Nothing changed before a persist=False call is lost: changed_units/
        touched_units still get cleared unconditionally below (so the next
        outgoing message — another progress tick, or the final response — only
        carries new deltas, not a re-send of what this one already flushed to
        the client), but first they're folded into _pending_persist_units,
        which keeps accumulating across any number of persist=False calls and
        is only handed to _save_persist_if_needed (and reset) the next time
        persist=True actually runs.
        """
        if getattr(raw, 'type', None) == 'action':
            return raw      # a page closes its dialog without applying updates: what has changed so far goes with the answer
        if persist:
            self.sync_keyed_persist()
        carries = True
        persist_units = self._pending_persist_units | self.changed_units | self.touched_units
        reload_screen = self.screen_changed
        if raw is True or raw == Redesign or reload_screen:
            reload = reload_screen or raw == Redesign
            raw = self.screen
            # vars, here and below: it is not a change of the screen. As one it was registered in the first view of the session,
            # and the screen went there instead of the next answer (or of a progress window) whenever another page opened one
            vars(raw)['reload'] = reload
            if config.screens and self.screens:
                # the views of a session share the screen, not the menu; the id is what the client uploads files with.
                vars(raw).update(menu=self.open_menu(), session=self.session)
        else:
            match raw:
                case None:
                    if self.changed_units:
                        raw = Message(*self.sorted_changed_units, user = self)
                        if not raw.updates:
                            raw = None
                case Message():
                    if self.changed_units:
                        message_units = [x['data'] for x in raw.updates]
                        self.changed_units.update(message_units)
                        raw.set_updates(self.sorted_changed_units)
                    raw.fill_paths4(self)
                case Unit():
                    self.changed_units.add(raw)
                    raw = Message(*self.sorted_changed_units, user = self)
                case list() | tuple(): #raw is *unit
                    if strange := [u for u in raw if not hasattr(u, 'type')]:   # among the changed units it would spoil every next answer
                        raise TypeError(f'A handler has returned {strange[0]!r} in a list of units')
                    self.changed_units.update(raw)
                    raw = Message(*self.sorted_changed_units, user = self)
                case _:     # a dialog: what has changed goes with the next message
                    carries = False
        if persist:
            try:
                self._save_persist_if_needed(persist_units)
            except Exception:       # like a key function that raises (sync_keyed_persist): it does not fail the request
                self.log(traceback.format_exc())
            self._pending_persist_units = set()
        else:
            self._pending_persist_units = persist_units
        if carries:
            self.changed_units.clear()
        self.touched_units.clear()
        return raw

    def screen_process(self, message):
        # `message.screen` is NOT a request to switch: it tells which screen an element event
        # was produced on and is checked by is_stale() in process()
        if message.screen_type:
            s = self.ensure_screen(message.value)
            if not s:
                error = f'Unknown screen name: {message.value}'
                self.log(error)
                return Error(error)
            if self.screen_module != s:
                self.changed_units.add(s.screen)
                self.screen_module = s
                self._screen_has_persist = self._screen_has_persist_targets(s)
                if self.voice:
                    self.voice.set_screen(s.screen)
                    self.voice.start()
                if getattr(s.screen, 'prepare', None):
                    s.screen.prepare()
            return True

    async def process(self, message):
        if screen_result := self.screen_process(message):
            return screen_result
        elif message.voice_type:
            if not self.voice:
                self.voice = VoiceCom(self)
            if message.event == 'listen':
                if message.value:
                    self.voice.start()
                else:
                    self.voice.stop()
            else:
                return await self.voice.process_string(message.value)
        elif message.admin_type:
            from .admin import open_panel   # not at the top: admin.py imports this module
            return await open_panel(self)
        elif message.path[1:] == ['progress'] and (window := self.progress_windows.get(message.value)) and window[2]:
            # a command button of a progress window (value is the window's name), see progress()
            return await self.eval_handler(window[2], message.path[0])
        else:
            if self.is_stale(message):
                return  # the user has already left the screen this event was produced on
            elem = self.find_element(message)
            if elem:
                return await self.process_element(elem, message)
            value = message.value
            if isinstance(value, dict) and 'target' in value and value.get('type') != 'click':
                return  # HTML event (mouseout...) of the previous screen arriving after a screen switch
            error = f'Element {strpath(message.path)} does not exist!'
            self.log(error)
            return Error(error)

    def refusal(self, elem, event, value):
        """Why a message to a unit is not a client's own one (`config.screens`), None if it is: an event no client
        sends and the app has no handler for, or a file that was not uploaded by this session -- an app reads what
        it is told here, `config.py` as well."""
        if not (event in CLIENT_EVENTS or (elem, event) in self.handlers
                or event[:1] != '_' and is_callable(vars(elem).get(event))):
            return f"'{event}' is not an event of {elem.name}"
        if event == 'changed' and elem.type in ('uploader', 'image_uploader', 'camera', 'chat'):
            files = [value] if elem.type != 'chat' else value.get('files') if isinstance(value, dict) else None
            for file in files or []:
                if file and not (isinstance(file, str) and Path(file).resolve().is_relative_to(Path(self.uploads).resolve())):
                    return f'{file} is not uploaded by this session'

    async def process_element(self, elem, message):
        event = message.event
        if config.screens and (error := self.refusal(elem, event, message.value)):
            self.log(error)
            return Error(error)
        if getattr(elem, 'type', None) == 'password':
            # what is typed in such a field must not stay in the log or the monitor, which show the last message
            self.last_message = ReceivedMessage({**vars(message), 'value': '***'})
        if elem.type != 'command' and event not in ('complete', 'get'):
            self.touched_units.add(elem)
        handler = self.handlers.get((elem, event), None)
        if handler:
            return await self.eval_handler(handler, elem, message.value)
        attr = getattr(elem, event, None)
        if is_callable(attr):
            result = await self.eval_handler(attr, elem, message.value)
            if event in ('complete', 'append', 'get'):
                result = Answer(event, message, result)
            return result
        if event == 'changed':
            # covers both a missing `changed` and one that exists but isn't callable
            # (e.g. a ParamBlock field built without a shared changed= handler) —
            # either way there's no handler to run, so accept the value directly
            if elem.type != 'command': #for command we can not set value, but we can have changed handler
                elem.value = message.value
        elif hasattr(elem, event):
            #set attribute only for declared properties
            setattr(elem, event, message.value)
        else:
            error = f"{strpath(message.path)} doesn't contain '{event}' method type!"
            self.log(error)
            return Error(error)

    def monitor(self, session, share = None):
        if config.share and session != testdir:
            self.log(f'User is connected, session: {session}, share: {share.session if share else None}', type = 'info')

    def sync_send(self, obj):
        asyncio.run(self.send(obj))

    def log(self, message, type = 'error'):
        scr = self.screen.name if self.screen_module else 'void'
        message = f"session: {self.session}, screen: {scr}, message: {self.last_message}\n  {message}"
        with logging_lock:
            if type == 'error':
                logging.error(message)
            elif type == 'warning':
                logging.warning(message)
            else:
                func = logging.getLogger().setLevel
                func(level = logging.INFO)
                logging.info(message)
                func(level = logging.WARNING)

    def init_user():
        """make initial user for autotest and evaluating dbsharing"""
        user = User.type(testdir)
        already_prepared = {id(m) for m in user.screens}
        for info in user.screen_registry:
            module = user.ensure_screen(info.name or info.file)
            if module and id(module) not in already_prepared and hasattr(module, 'prepare'):
                module.prepare()
                already_prepared.add(id(module))
        #register shared db map once
        user.calc_dbsharing()
        return user

    def calc_dbsharing(self):
        """calc connections db and units"""
        dbshare.clear()
        for module in self.screens:
            screen = module.screen
            for block in flatten(screen.blocks):
                for elem in flatten(block.value):
                    if hasattr(elem, 'id'):
                        dbshare[elem.id][screen.name].append({'element': elem.name, 'block': block.name})

    async def sync_dbupdates(self):
        sync_calls = []
        for id, updates in dbupdates.items():
            for update in updates:
                if update:
                    screen2el_bl = dbshare[id]
                    exclude = update.get('exclude', False)
                    for user in Unishare.sessions.values():
                        if not exclude or user is not self:
                            scr_name = user.screen.name
                            if scr_name in screen2el_bl:
                                for elem_block in screen2el_bl[scr_name]:
                                    update4user = {**update, **elem_block}
                                    sync_calls.append(user.send(update4user))
        dbupdates.clear()
        await asyncio.gather(*sync_calls)