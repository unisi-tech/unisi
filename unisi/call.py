# Copyright © 2024 UNISI Tech. All rights reserved.
"""The people of one session (`config.share`) talk to each other. The sound goes from browser to browser (WebRTC); here is only what
the browsers need for it: who is in the session, whose microphone is on, and the signals by which two of them connect -- the server
passes these on and does not read them. The pages have a connection of their own for it, /call: the messages of /ws are taken one by
one, and a slow handler would keep the talk waiting. docs/protocol.md, 8."""
import asyncio, json, secrets
from aiohttp import web, WSMsgType
from .common import Unishare
from .origin import refuse_foreign
import config

MOST = 10       # people in a talk: a browser sends the voice to each of the others by itself
rooms = {}      # session -> the Callers of it, whoever has turned the microphone on last goes first


class Caller:
    """A page of the session."""
    def __init__(self, ws, browser):
        self.ws, self.browser = ws, browser
        self.id, self.live = secrets.token_hex(8), False

    async def send(self, message):
        try:
            await self.ws.send_json(message)
        except ConnectionError:
            pass                # the page is gone


def people(room):
    """browser -> its page. The pages of one browser are one person, who talks and hears in one of them: in two the voices would double"""
    pages = {}
    for caller in room:
        pages.setdefault(caller.browser, caller)
    return dict(list(pages.items())[:MOST])


async def tell(room):
    """Each page learns who else is there. What it is told is made here, at once for all: what is newer can not come before it."""
    persons = people(room)

    def roster(caller):
        mine = persons.get(caller.browser)
        others = [dict(id = other.id, live = other.live) for other in persons.values() if other is not mine] if mine else []
        return dict(type = 'people', others = others, active = mine is caller, live = caller.live, ice = config.ice_servers)

    # shield: the handler of a page that has gone is cancelled, the others are told of it all the same
    await asyncio.shield(asyncio.gather(*(caller.send(roster(caller)) for caller in room)))


async def call_handler(request):
    refuse_foreign(request)
    session, browser = request.query.get('session'), request.query.get('browser')
    if not browser or session not in Unishare.sessions:
        raise web.HTTPForbidden(text='A talk is of a live session: ?session=<id>&browser=<id>')
    # heartbeat: a page whose computer has fallen asleep is not in the talk any more. No compression: a long message would be
    # compressed in a thread, and a short one would go ahead of it
    ws = web.WebSocketResponse(heartbeat=20, compress=False, max_msg_size=2 ** 16)
    await ws.prepare(request)
    room, caller = rooms.setdefault(session, []), Caller(ws, browser)
    room.append(caller)
    try:
        await tell(room)
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            message = json.loads(msg.data)
            if 'live' in message:       # the microphone is turned on or off
                if browser in people(room):
                    if message['live']:
                        for page in room:
                            page.live = page.live and page.browser != browser
                        room.remove(caller)
                        room.insert(0, caller)
                    caller.live = bool(message['live'])
                    await tell(room)
            elif to := next((other for other in room if other.id == message.get('to')), None):
                await to.send({**message, 'type': 'signal', 'from': caller.id})
    finally:
        room.remove(caller)
        if room:
            await tell(room)
        else:
            del rooms[session]
    return ws
