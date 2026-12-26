# Copyright © 2024 UNISI Tech. All rights reserved.
"""Which pages may act here. A site that the user has open in another tab can reach the app on his computer: it would read the
screens and press the buttons in the user's name. Chrome 158 asks the user first, Firefox 147 does not. But a browser tells in
`Origin` whose page it is, and a page can not change that. A program that is no browser sends none and is let in.

It does not help against DNS rebinding: a site whose name leads to the address of the app has the same name in both headers."""
import logging
from urllib.parse import urlsplit
from aiohttp import web
from .multimon import logging_lock
import config

LOOPBACK = 'localhost', '127.0.0.1', '::1'      # this computer, by any of its names
refused = set()                                 # of these the log has been told


def host_name(address):
    """'Example.com:8000' -> 'example.com'. The port says nothing: the page of a client in development comes from another one."""
    try:
        name = urlsplit(f'//{address.strip()}').hostname
    except ValueError:
        return None
    return LOOPBACK[0] if name in LOOPBACK else name


def is_foreign(request):
    """Is it sent by a page of another site? A proxy may tell the name the app is opened by in `X-Forwarded-Host`, a page can not."""
    origin = request.headers.get('Origin')
    if origin is None:
        return False
    allowed = [config.origins] if isinstance(config.origins, str) else config.origins or []
    if '*' in allowed or origin.lower() in (address.lower().rstrip('/') for address in allowed):
        return False
    own = [request.host, *request.headers.get('X-Forwarded-Host', '').split(',')]
    name = host_name(origin.partition('://')[2])
    return not name or name not in map(host_name, own)


def refuse_foreign(request):
    """403 to a page of another site."""
    if is_foreign(request):
        origin = request.headers['Origin'][:200]
        if origin not in refused and len(refused) < 100:
            refused.add(origin)
            with logging_lock:
                logging.error(f"A page of {origin} is not let in to {request.host}{request.path}. If it is a page of this app (a proxy "
                              f"does not pass `Host`), config.py has to name it: origins = ['{origin}']")
        raise web.HTTPForbidden(text='A page of another site, see `origins` in the documentation')
