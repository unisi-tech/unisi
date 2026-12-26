# Copyright © 2024 UNISI Tech. All rights reserved.
"""What goes to a page: the answers to its messages, and what the server sends it by itself -- the changes others make in the rows
of the tables that it shows, for one."""
import asyncio, concurrent.futures, traceback
from collections import deque
from copy import copy
from .common import Message
from .dbunits import Dblist, rows_lock
from .tables import Table, get_chunk
from .tojson import toJson
from .utils import iter_layout_units

MANY = 100              # so many changes of a table that have not gone to a page yet go as the table itself
WHOLE = None, None      # in the place of a change and the key of its row: the table goes whole


def pushed(text):
    """A message with the mark that it answers none of the page (docs/protocol.md, 2)"""
    return '{"push":true' + (',' if text != '{}' else '') + text[1:] if text[:1] == '{' else text


class Ready(str):
    """The text of a message that goes to several pages: it is made once."""
    def __new__(cls, message):
        text = super().__new__(cls, toJson(message))
        text.message = message
        return text


def same(stored, typed):
    """Has the DB made this of what the user has typed? A column of numbers makes a number of a text."""
    try:
        return stored == typed or stored == float(typed)
    except (TypeError, ValueError):
        return False


class Shown:
    """A table of the DB on a page: what the page is to be told of its rows. The list of the rows tells it of each change
    (Dblist.tell) -- *key* is the last cell of the row, *cell* the one that has changed -- and they go to the page in that order.
    Only what the page has done itself does not: it shows that before it asks the server to do the same."""

    move_selected = Table.move_selected     # `value`: the rows that the page has selected, by the numbers they have now (Dblist.move)

    def __init__(self, page, unit):
        self.page, self.unit, self.rows = page, unit, unit.rows
        self.append = None      # the message of the page that asks for a new row, while the server is at it
        self.chosen = None      # ... and it has selected rows: whose `value` the page is told of after the answer
        self.later = []         # what is told after the answer to a message of the page
        self.renew()

    def renew(self):
        """The table goes to the page as it is now: all that has been changed is there."""
        self.leave()
        self.rows, self.value = self.unit.rows, copy(self.unit.value)
        self.rows.viewers.add(self)
        self.rows.units.add(self)
        self.news = []
        self.lost = False       # the page has other rows than there were before the change that is told: its number means nothing
        self.gone = set()       # the keys of the rows that the page has taken away, and the list has them still
        self.typed = {}         # (key, cell) -> what the page has put there, and the server has not yet
        self.kept = {}          # ... and the server has
        self.later = [WHOLE] if self.waits else []      # the page has the new row now, and adds it once more when the answer comes

    def leave(self):
        self.rows.viewers.discard(self)
        self.rows.units.discard(self)

    @property
    def waits(self):
        """The row that the page has asked for is in the list, perhaps: the answer brings it. What is told of the rows from then
        on goes after the answer."""
        return bool(self.append and self.later)

    def asked(self, message, value):
        """The page has done this itself: has taken rows away, has put a value in a cell. A new row comes with the answer.
        *value*: that of the message, with the numbers that its rows have now."""
        rows = self.rows
        def keys(*numbers):
            return [rows.row(number)[-1] for number in numbers if type(number) is int and 0 <= number < len(rows)]
        match message.event:
            case 'append':
                self.append = message
            case 'changed':
                self.value = copy(value)
                if message.rows is not None:    # (it may not know where they are: others change the rows meanwhile, and the table that
                    self.chosen = self          # it has got may be without some)
            case 'delete':
                self.value = [] if isinstance(value, list) else None
                if None in (message.rows or ()):        # it has not read all of them, and guesses what is left: it gets the table
                    self.later = [WHOLE]
                self.gone.update(keys(*value) if isinstance(value, list) else keys(value))
                # (others have deleted some of its rows before, and what is told of that has not gone yet)
                self.gone.update(key for change, key in self.news + self.later
                                 if change and change['update'] == 'delete' and key in (message.rows or ()))
                for news in self.news, self.later:      # they have not gone yet: the page gets them when the rows are not there
                    waiting, news[:] = news[:], []
                    for change, key in waiting:
                        self.put(news, change, key)
            case 'modify' if isinstance(value, dict):
                for key in keys(value.get('delta')):
                    self.typed[key, value.get('cell')] = value.get('value')

    def tell(self, change, key, cell):
        update = change['update']
        if update == 'update':
            if (key, cell) in self.typed:       # (if it is changed there once more, that is not what the page has asked for)
                self.kept[key, cell] = self.typed.pop((key, cell))
                return
            self.kept.pop((key, cell), None)
            # the user types on in that cell: `1.` is a 1 already for the DB, and `1.5` would come out as `15`
            own = {number: value for (row, number), value in {**self.typed, **self.kept}.items() if row == key}
            change = {**change, 'data': [own[number] if number in own and (cell is not None or same(value, own[number])) else value
                                         for number, value in enumerate(change['data'])]}
        self.put(self.later if self.waits or self.append and update in ('add', 'updates') else self.news, change, key)
        self.page.call()

    def lose(self):
        """The rows are others than those that the page has, and which of them nobody can tell: it gets them all."""
        self.lost = True
        self.put(self.later if self.append else self.news, *WHOLE)
        self.page.call()

    def put(self, news, change, key):
        """The change as it is for the page, which has not the rows that it has taken away."""
        update = change and change['update']
        if update and key in self.gone:
            if update == 'delete':
                self.gone.discard(key)
            return
        if update == 'updates' and not change['length']:
            self.gone.clear()
        elif update and self.gone and self.rows.cache is None:
            # (the rows are in the order of their keys)
            change = None if update == 'updates' else {**change, 'index': change['index'] - sum(gone < key for gone in self.gone)}
        if not change or self.lost or len(news) >= MANY:
            news[:] = [WHOLE]
        elif WHOLE not in news:
            news.append((change, key))

    def answered(self, answer):
        """The page has the answer to its message: what has waited for it is told now."""
        if self.waits and getattr(answer, 'message', None) is self.append:
            change, _ = self.later[0]
            row, id_of = answer.value, self.rows.id_of
            if change and change['update'] == 'add' and row and isinstance(row, list) and id_of(row) == id_of(change['data']):
                del self.later[0]
        if self.gone:               # they are not deleted: the page has to show them
            self.later = [WHOLE]
        self.news += self.later
        if self.chosen is self or self.chosen and self.chosen.value != self.value:
            self.value = copy(self.chosen.value)
            self.news.append((dict(type='action', update='value', value=self.value), None))
        self.append, self.chosen, self.later = None, None, []
        self.gone, self.typed, self.kept = set(), {}, {}

    def messages(self):
        """What the page is to be told now."""
        news, self.news = self.news, []
        if not news:
            return []
        user = self.page.user
        if user.screen is not self.page.screen or self.unit.rows is not self.rows:      # the page has not got them yet
            self.lost = True
            return []
        if not (path := user.find_path(self.unit)):
            self.page.forget(self)      # it is there no more: a dialog is closed, a block has other units
            return []
        # (a selection has numbers of its own)
        if WHOLE in news or self.rows.cache is not None and any(change['update'] != 'value' for change, _ in news):
            self.renew()
            return [Message(self.unit, user=user)]
        return [{**change, 'path': path, 'element': path[0], 'block': path[-1]} for change, _ in news]


class Page:
    """The connection of a page. A message is formed when it is given to `send`: it has all that has been changed by then and
    nothing that is changed after. And it goes after all that were given before it, whoever has given them, in any task or thread:
    there is one that writes (aiohttp compresses a long message in a thread, and a short one went ahead of it)."""

    def __init__(self, ws, user):
        self.ws, self.user = ws, user
        self.loop = asyncio.get_running_loop()
        self.line = deque()             # the messages that have not gone yet, each with what waits for it
        self.called = False
        self.writer = None
        self.screen = None
        self.tables = {}                # the tables of the DB that the page shows: unit -> Shown
        self.closed = False

    def send(self, res, persist=True, answer=False):
        """Awaited, it waits for the message to go, and gives what has been formed: the recorder of autotest takes it.
        `answer`: it is one to a message of the page -- each has one, `null` if nothing has changed (then nothing else is sent)."""
        with rows_lock:
            prepared, text = self.form(res, persist)
            gone = None
            if answer or prepared is not None:
                self.tell()             # what comes with the message may have it, and nothing may come after what is newer
                gone = concurrent.futures.Future()
                self.line.append((text if answer else pushed(text), gone))
                if answer:
                    for shown in self.tables.values():
                        shown.answered(prepared)
                    self.tell()
                self.call()
        return self.sent(prepared, gone)

    async def sent(self, prepared, gone):
        if gone:
            await asyncio.wrap_future(gone)     # in the loop of who waits: it is not that of the page in User.sync_send
        return prepared

    def form(self, res, persist):
        user, prepared = self.user, res
        try:
            if isinstance(res, Ready):
                prepared = res.message
            elif not isinstance(res, str):
                if getattr(res, 'type', None) == 'get' and hasattr(res, 'message'):
                    self.read_again(res)
                prepared = user.prepare_result(res, persist=persist)
                res = toJson(prepared)
            self.show(prepared)
        except Exception as e:  # an answer that can not be made is an error too: the page waits for one
            if res is user.active_dialog:
                user.close_dialog(res)          # it is not open: the page has not got it
            prepared = user.failure('The answer can not be sent', e)
            res = toJson(prepared)
        return prepared, res

    def read_again(self, answer):
        """The rows that the page has asked for may have changed since they were read, and it is told of that before they come."""
        unit = None if self.user.is_stale(answer.message) else self.user.find_element(answer.message)
        if unit and getattr(unit, 'get', None) is get_chunk:
            answer.value = get_chunk(unit, answer.message.value)

    def show(self, message):
        """The message is formed: from now on the page is told of what changes in the tables that it brings."""
        match getattr(message, 'type', None):
            case 'screen':
                self.forget(*self.tables.values())
                self.screen, units = message, [message.blocks, message.toolbar]
            case 'dialog':      # (those of the dialog that was there before it are not there any more)
                self.forget(*(shown for shown in self.tables.values() if not self.user.find_path(shown.unit)))
                units = message.value
            case _:
                units = [update['data'] for update in getattr(message, 'updates', ())]
        for unit in iter_layout_units(units) if not self.closed else ():
            shown = self.tables.get(unit)
            if not isinstance(getattr(unit, 'rows', None), Dblist):
                self.forget(*filter(None, [shown]))
            elif shown:
                shown.renew()
                if shown.chosen:            # what is selected the page takes from there
                    shown.chosen = unit
            else:
                self.tables[unit] = Shown(self, unit)

    def forget(self, *tables):
        for shown in tables:
            shown.leave()
            del self.tables[shown.unit]

    def close(self):
        with rows_lock:
            self.closed = True
            self.forget(*self.tables.values())

    def selected(self, unit):
        """The rows of the table that the page has selected, by the numbers they have now; None as well if it does not show it."""
        shown = self.tables.get(unit)
        return shown.value if shown and shown.rows is unit.rows else None

    def asked(self, unit, message, value):
        """The page asks the server to do to the table what it has done itself."""
        with rows_lock:
            shown = self.tables.get(unit)
            if shown and shown.rows is unit.rows:
                shown.asked(message, value)

    def tell(self):
        """What has changed in the tables goes to the end of the line."""
        for shown in list(self.tables.values()):
            try:
                self.line.extend((pushed(toJson(message)), None) for message in shown.messages())
            except Exception:
                shown.lost = True
                self.user.log(traceback.format_exc())

    def call(self):
        if not self.called:
            self.called = True
            try:
                self.loop.call_soon_threadsafe(self.write)
            except RuntimeError:
                pass                    # the server stops

    def write(self):
        self.called = False
        if not self.writer or self.writer.done():
            self.writer = self.loop.create_task(self.write_line())

    async def write_line(self):
        while message := self.next():
            text, gone = message
            try:
                await self.ws.send_str(text)
            except Exception:
                pass                    # the page is gone
            if gone and not gone.done():        # (who waited may have been cancelled)
                gone.set_result(None)

    def next(self):
        with rows_lock:
            if not self.line:           # not before: when the page is slow, many changes go as one table
                self.tell()
            return self.line.popleft() if self.line else None
