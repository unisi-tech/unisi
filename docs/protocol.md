# UNISI Wire Protocol

This is the protocol a UNISI server and its client speak over WebSocket — the
thing `config.web_client` (see README, "Custom web client") lets you replace
the bundled front end with your own implementation of. Every claim below was
checked against a live server (`unisi` 0.7.8) with a raw WebSocket client, not
just read off the source; the handful of places that are read-only (not
independently re-verified over the wire) say so explicitly.

## 1. Transport

```
GET ws://<host>:<port>/ws[?screen=<name>][&id=<session-id>][&page=admin]
```

- One WebSocket connection per browser tab/client. There is no separate
  request/response HTTP call for state changes — everything after the
  initial handshake goes over this one socket.
- `screen` (optional) — open directly on a named screen instead of the
  default (lowest `order`) one. An unknown name does not error; the server
  falls back to a generic "No screens" placeholder message (see 3.1).
- `id` (optional) — reattach to an existing session instead of starting a
  new one. Only takes effect when the server has `share = True` in
  `config.py` (see README, "Shared sessions"); this is the query-string
  equivalent of `Proxy(session=...)`.
- `page=admin` (optional) — the connection of the page `/admin` of the web
  client: it is not a session of the app. The server loads nothing of the
  app for it and sends an empty screen (`"admin": true`) and, right after
  it, the admin panel — a `dialog` message (4.5). If the server has the
  panel turned off (`admin = False` in `config.py`) the parameter is ignored
  and the connection is an ordinary session. Nothing secret ever goes in the
  query: the password of the panel, if there is one, is typed into the panel.
- `session` (optional) — the id of the session to come to; an id that is a path,
  or an unknown one with `share = True`, is answered with an `error`.
- The handshake of a page of another site is answered with 403: the host name in
  its `Origin` has to be that of `Host`, whatever the port, or to be named in
  `origins` of `config.py` (spec §24). A client that is no browser sends no
  `Origin`, or that of the server.
- The very first thing the server sends, unprompted, is a full screen
  object (3.1) — there's no explicit "hello"/handshake message to wait for
  first.

## 2. Message Envelope

Every message in both directions is JSON — no exceptions. A single
`send()` may also be a JSON **array** of message objects, processed in
order as a batch — the client can coalesce several changes (e.g. multiple
fields losing focus at once) into one WebSocket frame.

**An answer or not.** Each message of the client gets exactly one answer (a
batch is one message, `["close"]` gets none), in the order they were sent in.
Everything else the server sends carries `"push": true` at the top level: the
first screen with the `progress` windows and the `dialog` open in the session,
`progress`, a `dialog` and a message of background work (`user.dialog`,
`user.send`), what the other pages of the session have done, the `action`
messages. An answer never has it, and `null` is always an answer. So a client
that counts the answers knows what the server has not come to yet: a unit that
comes with an earlier answer or with a push may be older than what the user has
typed since. Messages come in the order in which they were made.

```json
{"push": true, "type": "info", "value": "Rendering is over", "updates": []}
```

A Python value JSON has no form for goes as the nearest one: `NaN`, an
infinity and a function are `null`; a `Decimal`, a `UUID`, a path and a date
are strings; a tuple, a set, a numpy array and a pandas column are arrays; an
enum is its value; any other object is an object of its fields. An object met
inside itself is `null` there.

## 3. Server → Client Messages

Every server→client message is a JSON object with a `"type"` field. The
types actually produced by the current server: `screen`, `update`, `get`,
`error`, `warning`, `info`, `action` (3.6), `progress`, `dialog`, and the
answers to `append` and `complete`, which are of the type of the event, with
the same shape as `get` has. (`warning`/`info` share `error`'s exact shape
below, just with `"type"` swapped — confirmed from `unisi/common.py`, not
separately fired over the wire for this document.)

### 3.1 `screen` — full screen replace

Sent as the very first message on connect (then come the `progress` windows and
the `dialog` that are open in the session, if any), and again any time the server
decides the whole screen needs replacing (navigating to a different screen,
or a handler returning `True`/`Redesign`).

```json
{
  "name": "Main", "type": "screen", "icon": null, "prepare": null,
  "header": null, "toolbar": [], "order": 0, "persist": false,
  "reload": false, "lang": "en-US", "voice": true, "image": null, "menu": [...],
  "blocks": [
    {"name": "B1", "type": "block", "value": [
      {"name": "Edit1", "value": "hello", "changed": true, "x": 0, "type": "string"},
      {"name": "Go", "value": null, "type": "command", "changed": true}
    ]}
  ]
}
```

- Every field a handler is set for (`changed`, `delete`, `append`, ...)
  serializes as the boolean `true`, never the function itself — the client
  only needs to know *that* an event is handled, not by what.
- A `Block`'s extra constructor options arrive as plain fields of the block object (`"scroll": true`,
  `"icon": "api"`, `"select": "Details"` ...); the protocol gives them no meaning,
  what a client does with them is the client's business. The bundled client folds a block into a strip or a bar
  on a click and keeps one nested block of a block with `select` open, as an accordion does (spec §6.1). Which blocks are
  collapsed, and which one is open, never leaves the browser: no message of 4 carries it. To open a block of an
  accordion the server changes `select` (a new `update` of the block, 3.2).
- A `tooltip` set on any unit or block (`"tooltip": "Your full name"`) arrives as a plain field too, and
  the protocol gives it no meaning either. The bundled client shows it as a hint when the pointer rests on the unit
  (spec §11, "Tooltips"). A handler that sets, changes or removes it (`''` or `null`) gets it to the client as any
  change of a unit goes (3.2).
- `admin` is `true` when the server has the admin panel (always, unless
  `admin = False` in `config.py`): a client then shows an **admin** button
  that sends `["admin"]` (4.3).
- `call` is there when sessions are shared (`share = True` in `config.py`): the id of the session, whose people can
  talk to each other (8).
- `reload` is `false` on the very first connect, `true` on every screen
  object sent afterward as the result of an explicit screen switch (3.5).
- A `Table` that's DB-backed (constructed with `id=`) does not inline all
  its rows here if there are more than the page size — `rows` is instead
  `{"length": <total>, "limit": <page size>, "data": [...first page...]}`.
  Fetching further pages is the client's job — see 3.3.
- A non-DB-backed `Table`'s `rows` inlines directly as the JSON of the
  Python value (section 2). The conventional `list[list]`
  row becomes a JSON array of arrays, matching 3.3's "plain arrays ...
  not objects" shape. A `list[<dataclass instance>]` row
  (`docs/unisi-programming-spec.md` §12) does not: each row becomes a
  JSON *object* (`{"field": value, ...}`) instead, as any object with
  fields does — this server
  doesn't special-case it either way. (Checked at the Python/`toJson()`
  level for this note, not independently re-verified with a live
  WebSocket client.)
- Connecting with `?screen=<unknown name>` does not error; the server sends
  a placeholder: `{"name": "", "blocks": [], "header": "No screens", "menu":
  [["You need to put at least 1 file in the 'screens' folder.",
  "exclamation"]], ...}` — the same fallback shown for a genuinely empty
  project, reused here for "can't resolve this screen name" too.

### 3.2 `update` — partial update

The normal response to a client message that changed something without
requiring a full screen replace:

```json
{"type": "update", "updates": [{"data": {...unit...}, "path": ["Edit1", "B1"]}]}
```

- `path` is the element's location from itself outward:
  `[unit_name, immediate_parent_block_name, ..., top_level_block_name]`. A unit of the open dialog: `[unit_name,
  dialog_question]` -- the dialog counts as a top-level block; the client redraws the unit in the open dialog.
- `updates` lists **side-effect** changes only — units other than the one
  the incoming message targeted that also changed as a result (UNISI's
  automatic change tracking, see the framework's own gotchas doc). The
  triggering unit itself is not echoed back: the client already has
  whatever it optimistically set locally, and the server only needs to
  correct or extend that.
- If nothing else changed, the server still sends a response — literal
  JSON `null`, not silence and not an empty object. A client waiting on
  exactly one reply per sent message can rely on this.
- If `path` can't be resolved against the *client's own current* screen
  (stale reference, or the element genuinely isn't there), that one update
  is silently dropped rather than erroring — each session only ever sees
  its own screen tree, so there's no cross-session leakage to guard
  against on the client side either.

### 3.3 `get` / lazy table paging

A DB-backed `Table`'s later pages are fetched with a `get` client message
(4.3) and answered with:

```json
{"type": "get", "updates": [], "value": {
  "update": "updates", "index": 0,
  "data": [["item0", 0, 1], ["item1", 1, 2], ...],
  "message": {"path": ["Items", "B1"], "event": "get", "value": 0}
}}
```

`value.index` is the requested chunk's start offset, `value.data` its rows
(as plain arrays, in field-declaration order, not objects). Requesting `get`
on a table that isn't DB-backed (no `id=`) — or any other unit that doesn't
declare a `get` handler — answers normally with an `error` (3.4):
`"<Name>@<Block> doesn't contain 'get' method type!"`.

> **A non-integer `get` value (`null` included) does not crash the
> connection** — `get_chunk` validates its input and rejects anything that
> isn't a real `int` (a `bool` counts as not-an-int here too) before it
> reaches the chunk-lookup math. The rejection is delivered a level deeper
> than a normal `error` message, though — nested under the `get`
> envelope's own `value`, not as a top-level `{"type": "error", ...}`:
> ```json
> {"type": "get", "updates": [], "value": {
>   "type": "error", "updates": [...], "value": "get requires an integer row index, got None"
> }, "message": {"path": [...], "event": "get", "value": null}}
> ```
> A client that only pattern-matches on a top-level `"type": "error"` will
> miss this — check `value.type` too when handling a `get` response.

### 3.4 `error` / `warning` / `info` — status messages

```json
{"type": "error", "updates": [{"data": {...rolled-back unit...}, "path": [...]}], "value": "rejected"}
```

Produced by a handler returning `Error(text, *units)` / `Warning(text,
*units)` / `Info(text, *units)`, or automatically for a message the server
can't process at all (unknown path, unknown event). `value` is always a
plain string. `updates` follows the same shape as 3.2 and, for a rejected
edit specifically, is how the client learns to roll the field back to its
pre-edit value — the unit comes back with its *old* value, since the
handler never accepted the new one.

An exception of a handler is answered with an `error` as well, and so is an
answer the server can't send: `value` is `"Save@B1 has failed: ValueError:
..."` (with `screens` set in `config.py`, only `"Save@B1 has failed"`),
`updates` — what the handler had changed by then, and the unit of the message
if the client shows what the server has not accepted: a value, an edited
cell, deleted rows. The connection stays open, the next message is processed
as usual. To a `get`, `complete` or `append` this `error` comes in place of
their own answer: a client that waits for one stops waiting.

### 3.5 Screen switch

Handled through the normal client→server envelope (4.1), not a distinct
message type — see 4.3. The server's reply, on success, is a full `screen`
message (3.1) with `"reload": true`.

### 3.6 `action` — what has changed in the rows of a DB-backed table

Whoever changes the rows of a table with an `id` — another page, a handler, a
task in the background, a thread — each page that shows them, in any session, is
told of it at once, change by change, in the order they were made. These
messages answer nothing: they carry `"push": true` (2).

```json
{"push": true, "type": "action", "update": "delete", "index": 5, "key": 6,
 "path": ["Items", "B1"], "element": "Items", "block": "B1"}
{"push": true, "type": "action", "update": "update", "index": 5, "data": ["item5", 7, 6], "path": ["Items", "B1"], ...}
{"push": true, "type": "action", "update": "add", "index": 25, "data": ["new", 1, 26], ...}
{"push": true, "type": "action", "update": "updates", "index": 20, "data": [["item20", 20, 21], ...], "length": 37, "added": 12, ...}
{"push": true, "type": "action", "update": "value", "value": 9, ...}
```

| `update` | The rows of the table at `path` |
|---|---|
| `delete` | the row `index` is not there any more, `key` was its last cell |
| `update` | the row `index` is `data` now |
| `add` | a new row, `data`, at the end: its number is `index` |
| `updates` | from `index` on they are `data`, and there are `length` of them in all: what lies beyond `data` is read with `get` (3.3). `added` of them are new, at the end; without it all of them are other rows |
| `value` | the rows of the last `changed` of the page have these numbers now, as `value` of the table has them (below) |

- `path` is as in 3.2; `element` and `block` are its two ends.
- **A page is not told of what it has done itself**, it shows that before it
  asks for it: the rows it has taken away with `delete`, the cell it has edited
  with `modify`. The row it has asked for with `append` is in the answer. What a
  handler does beyond that comes to it as to the others.
- **`index` counts the rows as this page has them** after all the messages
  before this one, and without the rows of its own `delete`. So a client applies
  the changes one after another, as they come. But while a `delete` of the page
  is not answered, the server may have not come to it, and `index` and `length`
  count the rows that the page has taken away. A client has to find the row by
  its last cell then: `key`, or the last cell of `data`. If it is one of those
  that the page has taken away, there is nothing to do. If the page has not read
  it yet, its place is between those that it has: the rows of a whole table are
  in the order of their IDs. Of `updates` only `added` is of use then.
- While an `append` of the page is not answered, what is told from the first new
  row on comes after the answer: the row in the answer always goes to the end
  of what the page has.
- The table comes whole instead, as a pushed `update` (3.2) or in the `updates`
  of the answer: when more than 100 changes wait to go to the page (it is slow,
  or a handler has gone through the whole table); when it shows a selection of
  the rows (a search, the rows linked to a selected one: they have numbers of
  their own) and not the page itself has changed it; when the numbers mean
  nothing, since a deleted row is put back among the others or the rows are read
  again after an SQL statement (`dbtable.init_list()`); when the page has deleted
  rows that it had not read (4.1); and when a row the page has taken away is not
  deleted by the handler: it has to be shown again.
- Changes that others make do not come to a page that shows a selection: it is
  as it was when it was made.
- What the user has selected (`value` of the table) is numbers too. When a row is
  deleted, the server keeps the same rows selected: the numbers after it are one
  less, and its own drops out. It sends nothing about that: a client does the same
  with its `value` when `delete` comes.
- After the answer to a `changed` with `rows` (4.1) the page is told where these
  rows are, with `value`: it may have got the table without them since, and then
  it can not know. A client that has sent another `changed` or `delete` after that
  one passes it over. It is not sent if the answer has brought the table: what is
  selected is there. Without `rows` it is never sent.

## 4. Client → Server Messages

### 4.1 General shape

```json
{"path": ["Edit1", "B1"], "event": "changed", "value": "new text", "screen": "Main"}
```

- `path` — same convention as an update's `path` (3.2): the target
  element's name, then each enclosing block's name, outward.
- `event` — the handler name to invoke: `"changed"` covers the vast
  majority of interactions (any value edit, click, selection); `Table`
  units also accept `"get"` (3.3), `"append"`, `"delete"`, and others a
  given table was constructed with hooks for.
- `value` — whatever that event expects: the new field value for
  `"changed"`, a row index for `"get"`, etc.
- `rows` (optional) — for a DB-backed `Table`: the last cells of the rows whose
  numbers stand in `value`, in the same order. The last cell is what tells a row
  from the others: its ID, or the ID of the link in linked rows. Another user may
  delete a row above while the user acts, and the number then means the next row
  by the time the message is handled. With `rows` the server puts in `value` the
  numbers that these rows have now, before the handler gets it:

  ```json
  {"path": ["Items", "B1"], "event": "changed", "value": 10, "rows": [11], "screen": "Main"}
  {"path": ["Items", "B1"], "event": "delete", "value": [31, 33], "rows": [32, 34], "screen": "Main"}
  {"path": ["Items", "B1"], "event": "modify", "value": {"delta": 10, "cell": 0, "value": "x", "id": 10}, "rows": [11], "screen": "Main"}
  {"path": ["Items", "B1"], "event": "update", "value": ["x", [10, 0]], "rows": [11], "screen": "Main"}
  {"path": ["Items", "B1"], "event": "complete", "value": ["x", [10, 0]], "rows": [11], "screen": "Main"}
  ```

  A `null` in `rows` is a row that the page has not read yet, it is selected and
  not shown (the button "Select all" selects thousands of such rows): its number
  is taken as it is. A `delete` does not rely on that, the number may be that of
  another row by now: with a `null` in `rows` it takes the rows that the page has
  selected, which the server keeps track of from its last `changed` on, and those
  that `rows` names. The page gets the table whole after the answer.

  Rows that are not there any more drop out, and a row is there once. If none is
  left, the handlers of `delete`, `modify` and `update` are not called, that of
  `changed` gets `null` or `[]` (nothing is selected), and `complete` is answered
  with an empty list. `message` in the answer is as it was sent. Without `rows` a
  number is just a number, whatever row has it, so every client SHOULD send it.
- `screen` (optional) — the `name` of the screen the client was displaying
  when it produced the event. A `path` names its target only by element and
  block names, so it means something only on that screen. The client keeps
  showing the old screen until the server's full-screen reply (3.5) arrives,
  and the server handles messages one by one: while a long handler (one that
  reports `user.progress`, say) is running, a screen switch (4.3) and the
  events the user still makes on the old screen queue up behind it. By the
  time they are processed the session is on the new screen, where the same
  `path` names another element, a block, or nothing — the value would go to
  an element the user has not touched, or fail. So **the
  server ignores an element event whose `screen` is not the session's
  current screen** and answers it like any message that changed nothing
  (3.2): `null`, or the pending updates. The same event is processed again
  once the user is back on that screen. A client that omits the field keeps
  the old behaviour (the `path` is resolved on the current screen), so every
  client SHOULD send it. Messages that are not addressed to an element of a
  screen — a screen switch (`["root"]`), `["voice"]`, `["close"]` and the
  commands of a progress window (`[<command>, "progress"]`, `value` — the
  `name` of the `progress` message, `null` without one) — are never
  filtered, and a dialog's own events are not either (a dialog is modal).
- **`event` defaults to accepting the value directly if the target unit has
  no explicit handler for it** — `unit.value = value`, no error. A handler
  only needs to exist for events you want to intercept, validate, or react
  to.
- All path resolution is against *this session's own* current screen only
  — the same isolation the rest of the framework relies on (each user gets
  their own screen module instance). There's no way to address another
  session's tree even by path.

- With `screens` set in `config.py` (spec §24) the `screen` message carries
  `session`, the id of the session, and a file is uploaded by
  `POST /?session=<that id>` (multipart, as `POST /` otherwise); the answer is
  the path to send in `changed`. Another event than `changed`, `update`,
  `modify`, `append`, `delete`, `complete`, `get`, `filter`, `search`,
  `editing` or one the app has a handler for is answered with an `error`, and so
  is a path that was not uploaded by the session.

### 4.2 Batching

Send a JSON array instead of a single object to submit several messages in
one frame; each is processed in order, same as if sent as separate frames.

### 4.3 Special paths

| `path` | Meaning |
|---|---|
| `["root"]` | Switch screens. `value` is the target screen's name. Answered with a full `screen` message, `reload: true` (3.5). |
| `["voice"]` | Talk to the voice ("Mate") subsystem instead of a screen element — see §5. |
| `["<name of the dialog>"]` | Answer the open dialog (its `name`, the question): `value` is one of its `commands`, `null` — closed without one (Esc). A command pressed with the mouse comes as the event of its button, `["Ok", "<name of the dialog>"]`. |
| `["close"]` | Close the connection. No reply. See 4.4. |
| `["admin"]` | Open the admin panel (4.5). Answered with a `dialog` message — the panel, or the password dialog first — or with an `error` if the panel is turned off. |

### 4.4 Closing the connection

```json
{"path": ["close"]}
```

Closes the socket from the server side, code 1000, no reply sent first —
there's no graceful "goodbye" message to wait for. This is one of the
reserved single-element paths (4.3).

> A bare, non-JSON `"close"` string (just those 7 characters, no quotes,
> no braces) is also still accepted, purely for compatibility with
> whatever already sends it — it predates the rest of this protocol
> settling on JSON for everything. A new client should send the JSON form
> above; there's no reason to reach for the raw string.

### 4.5 The admin panel

The panel of the administrator is made of ordinary units, so there is nothing
here that a client which handles `dialog` messages does not already do.
`["admin"]` (or the connection `?page=admin`) is answered with a `dialog`
(`name: "Administration"`, `icon: "admin_panel_settings"`) holding a switch
`Archive` (off) and a table `Sessions` — columns `Session`, `Created`,
`Last used` (`active` while a client is connected) — and the commands `Close`,
`Go to`, `New`, `Refresh`. A click on a row is the table's `changed` with the
row index (or a list of indices in the multiple mode, `null` when it is
cleared): it only selects the session. The command `Go to` moves the
connection to the selected session and the server answers with its `screen`;
if there is nothing to go to, it answers with a `warning` (or an `error`) and
the `dialog` again. The basket of the table is its `delete` event, answered
with a `dialog` that asks what to do — the commands `Cancel`, `Archive`,
`Delete`, and a line of text about the working folder of the session, if it
has one; the answer is an `info` (`Archived: …`) or an `error` and the panel.

The switch is `changed` of the unit `Archive` (`["Archive", "Administration"]`,
`true` or `false`) and is answered with the panel in the other mode. On: the
table is `Archived sessions` — columns `Session`, `Last used`, `Archived` — and
the commands are `Close`, `Restore`, `Refresh`. `Restore` restores the sessions
selected in the table (a `warning` if none) and is answered with an `info`
(`Restored: …`) and/or an `error`, then the `dialog` again, in the same mode.
The basket there is answered with a `dialog` (`Cancel`, `Delete`) that asks to
remove the archived sessions for good.

If `admin = 'password'` is set in `config.py`, the first answer is a `dialog`
with one `type: "password"` field and the commands `Enter`, `Cancel`. The
client sends what is typed as that field's `changed` (as for any field), then
the command; a wrong password is answered with a `warning` and the same
dialog. It is asked once per connection. The field has to be masked by the
client; the password is never part of the URL.

## 5. Voice / Mate Sub-Protocol

When voice control is active (`screen.voice`, on by default — see README,
"Voice interaction" — off automatically when `config.mirror` is set), every
screen carrying it gets an extra synthetic block (labelled `"Mate:"` in the
served screen tree) holding four live-updated units: **System message**,
**Recognized words**, **Elements**, **Commands**. These update the same way
any other unit does (3.2) — a voice interaction is not a special
client-visible shape, just messages addressed to `path: ["voice"]`:

```json
{"path": ["voice"], "event": "listen", "value": true}
```
Toggling `listen` on returns a full `screen` message (3.1) — the Mate block
is being added to what the client renders, which is enough of a structural
change to warrant a full replace rather than a partial `update`.

```json
{"path": ["voice"], "event": "word", "value": "root"}
```
A recognized word/command is delivered as its own event; the response is a
normal `update` (3.2) touching the four Mate units. `Commands` is populated
with the exact current global-escape vocabulary (`cancel`, `choose`,
`menu`, `ok`, `okay`, `reset`, `root`, `screen`, `select`, `set`, `stop`) —
see the framework's own voice-subsystem doc for what each mode recognizes
beyond those.

## 6. Quick Reference

| You send | You get back |
|---|---|
| `{"path":[name,...],"event":"changed","value":v}`, handler accepts | `null`, or `update` with any *other* units that changed as a side effect |
| same, handler rejects (`Error`/`Warning`/`Info`) | matching `type`, `updates` containing the rolled-back unit |
| same, handler raises an exception | `error`, `updates` as for a rejection; the connection stays open |
| `path` doesn't resolve on this session's screen | `error`, `updates: []` |
| `{"path":["root"],"event":"changed","value":"ScreenName"}` | full `screen`, `reload: true` |
| `{"path":[name,"B"],"event":"get","value":<int>}` on a DB-backed table | `get`, `value.data` = that page's rows |
| same with a non-int `value` (`null` included) | `get` envelope whose `value` is itself an `error` message — not a top-level `error` |
| `{"path":["voice"],"event":"listen","value":true}` | full `screen` (Mate block added) |
| `{"path":["voice"],"event":"word","value":"..."}` | `update` (Mate units refreshed) |
| `{"path":["close"]}` | socket closes, code 1000 (bare `"close"` string also still works, compatibility-only) |
| any handler returns `True` or `Redesign` | full `screen`, `reload: true` |
| nothing: another user has changed a row of a DB-backed table on your screen | `action` with `push`: the row and its number (3.6) |

## 7. Building a Custom Client

None of the above changes when a custom front end is swapped in via
`config.web_client` (README, "Custom web client") — `web_client` only picks
which static files answer `GET /`; whatever you serve there needs to speak
exactly this protocol against `/ws` to actually work as a UNISI client.
`/default` always keeps serving the bundled reference client regardless, so
it stays available to compare wire traffic against a known-correct
implementation.

Block fields such as `scroll`, `width`, `linked` and `select`, and the `tooltip` of a
block or of any unit, ask nothing of a
custom client: the protocol does not say what to do with them, and a client that leaves
them out (or reads them its own way) stays a correct client. The reference client's
collapsing of blocks and its accordion (`select`, spec §6.1) are such a behavior: they are
kept in the browser and nothing about them is sent to the server. So are its hints (`tooltip`,
spec §11): when and where one is shown is the client's business.

## 8. The Talk of the People in a Session (`/call`)

```
GET ws://<host>:<port>/call?session=<id>&browser=<id>
```

A connection of its own beside `/ws`, there with `share = True` only; `session` is `call` of the screen (3.1), and has
to be a live one (403 otherwise). `browser` is any id that all the pages of one browser have in common: they are one person,
who talks and hears in one of them. The sound does not go through the server: the browsers send it to each other (WebRTC).
A client without the talk just does not open this connection.

The server says who is there, at once and after each change:

```json
{"type": "people", "others": [{"id": "9f3c...", "live": true}], "active": true, "live": false,
 "ice": [{"urls": "stun:stun.l.google.com:19302"}]}
```

- `others` — the other people of the session (ten at most, together with the one of this page), `live` — whose microphone is on.
- `active` — this is the page in which its person hears; the other pages of that browser only show the number of the people.
- `live` — the microphone of this page is on, as the server knows it. It is not any more when the same person has turned it
  on in another page.
- `ice` — `ice_servers` of `config.py`, for `RTCPeerConnection`.

The page says `{"live": true}` when its microphone is on, `{"live": false}` when it is off; it becomes the `active` one with that.
Everything else is a signal: `{"to": "<id>", ...}` comes to that page as `{"type": "signal", "from": "<id>", ...}`, and the
server does not look into it. The bundled client makes a connection for each voice and each listener: who talks
offers it to every one of `others` after the server has said that he is `live`, and closes it with his microphone. Its signals are
`{"to", "out", "description"}` and `{"to", "out", "candidate"}`, `out` — whether the sender is the one who talks in this connection.
