# Copyright © 2024 UNISI Tech. All rights reserved.
"""What goes to a page: the answers to its messages and what the server sends it by itself."""
import asyncio, concurrent.futures
from collections import deque
from .tojson import toJson


def pushed(text):
    """A message with the mark that it answers none of the page (docs/protocol.md, 2)"""
    return '{"push":true' + (',' if text != '{}' else '') + text[1:] if text[:1] == '{' else text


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

    def send(self, res, persist=True, answer=False):
        """Awaited, it waits for the message to go, and gives what has been formed: the recorder of autotest takes it.
        `answer`: it is one to a message of the page -- each has one, `null` if nothing has changed (then nothing else is sent)."""
        prepared, text = self.form(res, persist)
        gone = None
        if answer or prepared is not None:
            gone = concurrent.futures.Future()
            self.line.append((text if answer else pushed(text), gone))
            self.call()
        return self.sent(prepared, gone)

    async def sent(self, prepared, gone):
        if gone:
            await asyncio.wrap_future(gone)     # in the loop of who waits: it is not that of the page in User.sync_send
        return prepared

    def form(self, res, persist):
        user, prepared = self.user, res
        try:
            if not isinstance(res, str):
                prepared = user.prepare_result(res, persist=persist)
                res = toJson(prepared)
        except Exception as e:  # an answer that can not be made is an error too: the page waits for one
            if res is user.active_dialog:
                user.close_dialog(res)          # it is not open: the page has not got it
            prepared = user.failure('The answer can not be sent', e)
            res = toJson(prepared)
        return prepared, res

    def call(self):
        if not self.called:
            self.called = True
            self.loop.call_soon_threadsafe(self.write)

    def write(self):
        self.called = False
        if not self.writer or self.writer.done():
            self.writer = self.loop.create_task(self.write_line())

    async def write_line(self):
        while self.line:
            text, gone = self.line.popleft()
            try:
                await self.ws.send_str(text)
            except Exception:
                pass                    # the page is gone
            if not gone.done():         # (who waited may have been cancelled)
                gone.set_result(None)
