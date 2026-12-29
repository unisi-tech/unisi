# UNISI Framework Programming Documentation and Specification

This document is a programmer-focused specification for building applications with the `unisi` framework.  

## 1. Purpose and Scope

UNISI provides:
- automatic web GUI rendering from Python objects
- synchronized client/server state
- event-driven handlers (sync and async)
- optional services: hot reload, autotest, DB-backed tables, LLM-assisted fields, API handlers, persistent unit/screen state

UNISI targets Python `3.10+`.

## 2. Minimal Project Structure

At runtime, UNISI expects:
- `config.py` in working directory (auto-created with defaults if absent)
- `screens/` folder with one or more `*.py` screen modules
- optional `blocks/` folder for shared reusable blocks

Typical startup script:

```python
import unisi
unisi.start()
```

The server listens on every interface, so any device of the network opens the app; `host = 'localhost'` leaves it to
this computer. Its start banner names `http://localhost:<port>` — open the app by it. A
browser gives the microphone (`mic`, Voice Mate) and the camera only to a secure origin: `localhost`, `127.0.0.1`
or https. At `http://0.0.0.0:<port>` and at a LAN address over http they answer `not-allowed` without asking.

## 3. Runtime Configuration (`config.py`)

Supported keys (from defaults in `unisi/utils.py`):

| Key | Type | Default | Meaning |
|---|---|---|---|
| `port` | int | `8000` | HTTP/WebSocket server port |
| `host` | str/None | `None` | The interface the server listens on: `None` — all of them, `'localhost'` — this computer only |
| `origins` | list[str] | `[]` | The sites whose pages may act in the app besides its own: `['https://app.example']`; `['*']` — any site. Needed behind a proxy that does not pass the name the app is opened by — see §24 |
| `ice_servers` | list[dict] | Google's public STUN | With `share`: the servers by which the browsers of people who talk find each other (§25), as `RTCPeerConnection` takes them: `[{'urls': 'turn:turn.example:3478', 'username': 'u', 'credential': 'p'}]`. `[]` — none, enough in one local network |
| `appname` | str | `"Unisi app"` | Default app header |
| `upload_dir` | str | `"web"` | Upload/static exposed dir. An uploaded file does not replace one that is there: the second `photo.jpg` is `photo_2.jpg`, the handler gets the path. A document in it (html, svg, xml) opens with its scripts off: a user may have uploaded it. The pages of the app itself belong in a folder of `public_dirs` |
| `hot_reload` | bool | `False` | Reload code changes: screens, blocks and any loaded app module — a changed module or block is unloaded together with everything importing it (transitively, incl. other blocks and screens: a block importing a changed block no longer keeps the old one), then the current screen reloads. In-place and atomic (temp file renamed over) saves both count. It works for the last connected page; in a shared session every view gets the new blocks together with the new screens (`reloader.show_reloaded`), every view showing that screen, or one the reload dropped as stale, opens it anew, and a closed page gives way to the view left in its session, or to the latest session that has a page. Module-level state of those modules is reset; `config.py` needs a restart |
| `autotest` | bool/str/list | `False` | Autotest mode: `True`/`'*'` runs every recorded fixture, a list restricts to named files |
| `logfile` | str/None | `None` | Optional log file |
| `mirror` | bool | `False` | New anonymous connections reflect the most recent user's session |
| `share` | bool | `False` | Session reattachment via `?session=` (with `session` set, a page without it joins that session too): every view of a session gets what a request of any of them changes — the handler's side effects included, each view those of its own screen (the screen itself, if a handler has changed its blocks, goes to the views that show it); the answer to a query (`get`, `complete`, `append`) goes only to the view that has asked. A view compiles no screen: one it opens that the session has not loaded yet is compiled by its first view and handed to it (`ensure_screen`) — a compile binds every block of the session to its compiler, and what the app keeps in the user its blocks ran with a view has not |
| `admin` | str/None/False | `None` | Password of the admin panel (§22). `None` — no password, the panel is open; `False` — no panel |
| `profile` | int/float | `0` | Log a warning if a handler runs longer than this many seconds |
| `froze_time` | int/float/None | `None` | Log a warning if a session waits longer than this many seconds (monitoring) |
| `monitor_tick` | float | `0.005` | Poll interval, in seconds, for the monitor process and `run_process` |
| `pool` | int/None | `None` | Size of the `multiprocessing.Pool` used by `user.run_process()`; `None` = `os.cpu_count()` |
| `debug` | bool | `False` | Debug flag read by the runtime |
| `llm` | tuple/list/None | `None` | LLM provider config |
| `llm_cache` | str (optional) | unset | Directory enabling a persistent disk cache for `Q()`/`Qx()` results; keyed by prompt, expected type, effective model and reasoning effort (§15.2) |
| `llm_cache_fallback` | list[str] (optional) | unset | Models whose cached answer to the same request (same prompt, type, reasoning effort) stands in for the configured model's on a cache miss — a model switch keeps what was computed (§15.2) |
| `llm_fallback` | dict[str, str] (optional) | unset | `{model: stand-in}`: while the endpoint can't serve the model (429, no connection), `Q()` hands the request to the stand-in, cached under its name; the default of `Q(..., fallback=...)`; pairs may go both ways (§15.2) |
| `llm_cache_ttl` | int/None | `None` | Cache entry lifetime in seconds; `None` = never expires (no size limit: entries are never evicted) |
| `temperature` | float | `0.0` | LLM sampling temperature |
| `strict_schema` | bool | `True` | Whether structured `Q()` calls request strict JSON-Schema enforcement |
| `reasoning` | str (optional) | unset | Default effort level (e.g. `'medium'`) forwarded as `extra_body.reasoning` for reasoning models; overridable per call via `Q(..., reasoning=...)` (§15.2) |
| `db_path` | str/None | `None` | DB file path for persistent tables (or set `UNISI_DB_PATH` env var) |
| `lang` | str | `"en-US"` | UI language |
| `public_dirs` | list[str] | `[]` | Extra static roots: files of the app itself, given as they are. A folder in `upload_dir` keeps its address: `['web/pages']` is `/web/pages/...` |
| `screens` | list[str] | `[]` | The names (or the files without `.py`) of the screens open to strangers; `[]` — all of them are open to anyone. Set, it also closes the files of the other sessions and what a client may ask for — see §24 |
| `upload_limit` | number | `100` | With `screens`: the largest file a client uploads, MB |
| `web_client` | str/None | `None` | Root dir of a custom UNISI-protocol web client to serve at `/` instead of the bundled one (still reachable at `/default`) — see §18 |
| `mcp` | bool | `False` | The agent API: `POST /mcp?session=<id>`, an MCP server for local AI agents (§23) |
| `image` | str | `"icons/favicon-32x32.png"` | App icon. The web client draws the default one in the colours of its light or dark theme; a picture of your own stays as it is |
| `session` | str/None | None | optional session/user id for debugging |
| `persist` | bool | `False` | Persist every unit on every screen, globally |

## 4. Programming Model

Core entities:
- `Screen`: top-level UI page
- `Block`: container of UI units
- `Unit`: interactive widget (`Button`, `Edit`, `Table`, etc.)
- `User`: runtime session object bound to current client

Event flow:
1. User triggers event in browser.
2. UNISI locates target element (`block`, `element`, `event`).
3. UNISI executes interception handler (if registered via `@handle`).
4. UNISI executes element handler (sync or async).
5. Return value is converted to UI updates/messages.

## 5. Screen Specification

Each file in `screens/` is loaded as a screen module.

Required globals:
- `name: str`
- `blocks: Block | list`

Optional globals:
- `order: int`
- `icon: str`
- `header: str`
- `toolbar: list[Unit]`
- `prepare: callable`

`name`, `icon` and `order` written as literals that start a line (`name = "Main"`, `order = 0`) are read by the
server without running the screen: the menu lists every screen by its name, in its order, before the screen is
loaded, and a new session starts at the screen of the lowest `order` (screens of the same order go by file name).
A computed value (`name = make_name()`) is known when the screen is loaded. The server reads only the head of a
file, up to the last line that starts with one of the three names, so keep them at the top of the screen.

Always injected by runtime in screen module:
- `user` (current `User`)
- `screen` (current `Screen`)

A `blocks/` module imported by the screen sees `user` as well, already while its top-level code runs
(`builtins.user` is that user for the duration of `load_screen`, restored afterwards; then the block's own
`module.user` takes over).

Example:

```python
from unisi import *

name = "Main"
order = 0

counter = Edit("Counter", 0)
btn = Button("Inc", lambda *_: counter.accept(counter.value + 1) or counter)
blocks = [Block("Demo", [btn], counter)]
```

## 6. Block Specification

Constructor:

```python
Block(name, *children, **options)
```

Important options:
- `width`
- `scroll`
- `scaler`
- `icon`
- `tooltip` — a hint, shown when the pointer rests on the name of the block (§11, "Tooltips")
- `linked` — `True` marks the block as what a selection in another block refers to (§11, "Cross-reference marks")
- `select` — `True` or the name of a nested block: the block keeps one of the blocks in it open and collapses the
  others, as an accordion does (§6.1)

Layout rules:
- plain sequence in `blocks` -> default orientation layout
- nested lists define sub-layout areas
- list of units inside a block row renders inline
- the screen fits the window height (no page scroll): blocks with a table, chart or
  text area take the free height and scroll inside; a row of such blocks stacked in a
  column under a tall table keeps at least 288px (client `zone.vue`), the table shrinks

Example from tests:

```python
blocks = [[block_a, block_b], config_area]
```

### 6.1 Collapsing blocks and the accordion (`select`)

Both belong to the bundled client (`uniqua`). Collapsing needs nothing from the server, and the accordion is asked for
by the block option `select` (above); what is collapsed, and which block of an accordion is open, lives in the
browser, and **no message about it is ever sent to the server** (a custom client, §18, may leave both out).

**Collapsing.** Every block has a collapse button (`unfold_less`) in its header, and there is nothing to switch on. It folds the block, with an
animation, into one of three forms, chosen by what stands around it:

- a vertical **strip**, as high as its row, when something else in the same row is open: a block (in the screen area,
  or in the block that holds it), or an element of the row of a block (a table, a field, a button, a chart ...), which
  is seen all the time and so counts as open;
- a **bar**, as wide as its icon, name and state need, when nothing is open beside it: it is alone in its row, or all
  the others of its row are collapsed blocks (the bars of a row go one after another, in the order of the blocks);
- a bar **as wide as the column** for blocks stacked one under another, and for every block in a window narrower
  than 600px.

A strip or a bar shows the icon of the block (`icon`; by default `space_dashboard` for a block that holds blocks and
`square` for any other), its name (not when the name begins with `_`) and its state: `check_circle` when some field
of the block has a value, `radio_button_unchecked` when it has fields and all of them are empty, nothing when it has
no field to fill (a table, a chart, buttons, shown text). A click on a strip or a bar, or Enter/Space on it, opens
the block. The pointer resting on one for a moment shows the block itself in a pop-up beside (or under) it, without
opening it (what is typed in its fields is kept); a click in the pop-up on the name or the icon of the block opens it
for good.

What is collapsed is stored in the browser for each screen (key `collapse:<screen name>`) and put back when the
screen is shown again, a page reload included. A `Dialog` is the one thing that is never collapsed: the server shows
it and closes it.

**Accordion.** A `Block` that holds blocks in its rows (or in its header) becomes an accordion with the `select`
option:

| `select` | the open block |
|---|---|
| `True` | the one that the user opened last (kept in the browser, for each screen); the first block while the user has opened none |
| a block name, `'Details'` | that block; the first block if no nested block has this name |
| missing, `False`, `''`, `0` | no accordion: every block can be collapsed on its own |

The blocks of the accordion are those of the rows (and of the header) of the block. Blocks deeper inside are not
looked into; a nested block that holds blocks may have a `select` of its own. All the blocks but the open one are
collapsed and drawn by the rules above: strips beside the open block (or beside an element) when they stand in one row
with it (the row goes in a line then, and the open block, or the element, takes the room that the strips leave), bars
where nothing of their row is open, bars of the width of the column in a column and in a narrow window. The open block has no collapse button, as
one block is always open. A click on a strip or a bar (or on the name or the button of the block in its pop-up) opens
that block and collapses the open one, in one animation.

The choice is the browser's. For `select = True` it is stored with the collapsed state of the screen (the entry
gets `"a": {"<path of the block that holds the blocks>": "<name of the open block>"}`); for `select = 'Name'` it is
not stored: the server's name is what is drawn each time the block is drawn, a page reload included.

The server opens a block by changing the option in a handler, as it changes any attribute (§8):

```python
def show_history(*_):
    docs.select = 'History'     # History opens (animated), whatever the user has opened before

docs = Block('Docs', [Button('Show history', show_history)],      # the header
    [Block('Overview', [], [title, owner], summary, icon = 'info'),   # a list inside: a row of blocks
     Block('Details', [], [region, year], notes, icon = 'list_alt'),
     Block('History', [], changes, icon = 'history')],
    select = True)
```

The block is sent again as usual, and the client opens the block that the new `select` names when `select` is another
value than it was and the name is that of a nested block. `True`, a name that no nested block has, and the same name
again leave the open block as it is, so, to bring a name back after the user has opened another block, give another
value first (`True`, for one). `docs.select` on the server is what the server last set, not what the user has opened:
the server is not told.

## 7. ParamBlock Specification

Constructor:

```python
ParamBlock(name, *units, changed=None, row=3, strict='recurse', persist=False, **params)
```

- `changed`: shared handler used as the `changed` callback for every field generated from `params` (same effect as passing it to each field individually).
- `row`: number of fields per visual row.
- `strict`: `'recurse'` (default) turns a nested `dict` value into an embedded `ParamBlock`; any other truthy value raises on an unsupported value type; falsy silently skips unsupported values instead of raising.
- `persist`: same contract as on any `Unit`/`Block` — `True` for positional persist, or a key-function for keyed persist (§14.2). Because `ParamBlock`'s fields are generated from `params`, keyed persist saves/restores the **whole `params` dict**, not individual fields.

Parameter mapping (value type -> generated widget):
- `bool` -> `Switch`
- `str` / `int` / `float` -> `Edit`
- `(value, options)` where `options` is a 3-item list of numbers `[min, max, step]` -> `Range`
- `(value, options)` where `options` is any other list/tuple -> `Select`
- `(value, options)` where `options` is a `dict` -> `Tree`
- `dict` (only when `strict='recurse'`) -> embedded `ParamBlock`

Read current values:

```python
params = param_block.params
```

`params` is also **writable**. Assigning a new dict fully rebuilds the block's fields to match it: fields absent from the new dict are dropped, new keys create new fields with the widget types above. This is the supported way to repoint a `ParamBlock` at a different record:

```python
param_block.params = load_settings_for(selected_row.id)
```

Reassigning `params` after the screen has already been built and displayed is fully supported — the new fields are wired up with reactivity and tree position exactly like fields created at screen-build time, so edits to them are tracked normally.

Example:

```python
block = ParamBlock(
    "System parameters",
    per_device_eval_batch_size=16,
    warmup_ratio=0.1,
    logging_steps=(10, [1, 20, 1]),
    device=("gpu", ["cpu", "gpu"]),
    load_best=True,
)
```

Example with keyed persist (remember manual overrides per selected record — see §14.2):

```python
selected = Select("Record", options=["A", "B", "C"])
settings = ParamBlock(
    "Settings",
    persist=lambda: (selected.value,),
    Threshold=5.0,
    Enabled=True,
)
```

## 8. Event and Handler Specification

Handler signatures:

```python
def handler(unit, value): ...
async def handler(unit, value): ...
```

Return contract:
- `None`: accept and sync current state
- `Unit` or list of `Unit`: explicit updates
- `Info(...)`, `Warning(...)`, `Error(...)`: show user message
- `Dialog(...)`: open dialog
- `True` or `Redesign`: screen-level update behavior

An exception of a handler does not end the session. The user sees it as an `Error` (`Save@Main has failed: ValueError: ...`;
with `config.screens`, §24, without the exception: its text may name the files of the server), the traceback goes to the log.
With the error go the units the handler had changed by then and the unit itself, if its page shows what the server has not
accepted: a value, a cell, deleted rows go back. The same for a dialog callback, a command of a progress window, and an answer
that cannot be sent (a list with something else than units, a value whose own `__getstate__` raises). An agent (§23) gets the
exception as `isError`.

Common helper methods:
- `unit.accept(value)` for standard value assignment path
- `user.set_screen("Screen Name")` for navigation
- `await user.progress("text")` for progress UI; `await user.progress(None)` closes it
- `await user.progress("text", commands=['Pause', 'Cancel'], on_command=fn)` — command buttons in the
  progress window (names, as in `Dialog`); a click calls `fn(name)` (path `[name, 'progress']` on the wire).
  A window with commands reports background work (an `asyncio` task started by a handler), so the client
  keeps it open across other responses until `progress(None)` or a progress without commands.
- `await user.progress("text", name='Montage', commands=..., on_command=fn)` — a window of its own for this work:
  works that go on at the same time have a window each, one under another, each with its text and commands;
  `progress(None, name='Montage')` closes only that one. Without `name` it is the common window. On the wire the
  message has `name`, and a click sends it back as `value`. The open ones are `user.progress_windows`
  (name -> text, commands, on_command), one dict for all the views of the session.
  Such work keeps its session after the last page of it is gone (`User.forget`): with `config.share` a page
  that comes takes the user of the work over -- the window, its commands, the dialog that is open (§10) and what the work sends itself
  (`user.send`: its result at the end, which one more view of the user would not get) --, not a new user
  that knows nothing of it (and would start it a second time); closing the window forgets the session that
  no page shows.

## 9. Event Interception (`@handle`)

Use `handle(unit, event)` to intercept/extend behavior (especially shared blocks).

```python
from unisi import handle, Warning

@handle(selector, "changed")
def reject_based(unit, value):
    if value == "Based":
        return Warning("Mode cannot be Based", unit)
    return unit.accept(value)
```

Interception is registered in global handler map and executed before/default instead of element-local event logic.

> `@handle`/`Unishare.handle` targets whichever `User` is "current"
> (`User.last_user`) at registration time — the normal case, since a
> screen's handlers register while that screen is being compiled for a
> specific session. A persistent `Table` declared at plain module level
> (outside any screen, so it's constructed once and shared — see §12)
> registers its own `search`/`filter`/`changed` handlers the same way, at
> plain `import` time, before `unisi.start()` has created anyone: there is
> no "current" `User` yet. That case is handled, not an error — the
> registration is held and every subsequently-constructed `User` starts
> with it already present, so the shared table's handlers still reach
> every real session correctly.

## 10. Dialog Specification

Constructor:

```python
Dialog(question, callback, *content, commands=["Ok", "Cancel"], icon="not_listed_location")
```

Callback receives pressed command button name:

```python
async def on_dialog(dialog, command):
    if command == "Ok":
        ...
```

Units a handler changes before returning a `Dialog` (a player paused for the window) are sent ahead of it in a
message of their own: the client shows a dialog without applying updates.

A handler in an open dialog (a Preview button, a select of the dialog) changes its units in place: it returns the
changed units -- a `Dialog` is not a block, its units are not tracked -- and the server sends them with the path
`[name, question]` (the open dialog is first among `User.blocks`); the client redraws them in the open window, what the
person typed in its other fields stays. Returning the `Dialog` itself again opens it anew.

One dialog is open at a time: a handler returning a `Dialog` while another is open (e.g. the button
that opens it clicked twice) replaces it on the server (`user.active_dialog`) and in the client, which
hides the previous one without reporting it. In a session open in several pages (`config.share`) the dialog of a
handler is open in each page on the same screen: its fields are filled and a command is given in any of them, the
callback runs once, the other pages close it. An open dialog takes only what is addressed to it: a switch of the
screen, the voice and a command of a progress window work as without it.

Background work (an `asyncio` task, not the answer to a request) opens a dialog with `await user.dialog(Dialog(...))`:
like the progress window, it is the session's -- every view of a shared session shows it, a command in any of
them runs the callback and closes it in the others, and a page that comes while it is open (F5, one more window) shows
it too. The task waits for the answer itself (e.g. on a future the callback resolves); Esc gives the callback `None`.

## 11. Unit Catalog (Practical API)

From `unisi/units.py`:

Every unit below also accepts a common `persist` kwarg (positional `True` or a key-function) to opt into state persistence — see §14.

Every unit below, and every `Block`, also accepts a `tooltip` kwarg — a hint for the user, shown by the client when the pointer rests on the unit; see "Tooltips" below.

- `Button(name, handler=None, **kwargs)`
- `Edit(name, value?, changed?, **kwargs)`
- `Text(name, ...)` (read-only label style)
- `TextArea(name, value?, changed?, **kwargs)`
  - `mic=True` (also on a text `Edit`): a microphone button in the field — dictation by the browser's speech
    recognition in the screen's `lang`. Each recognized phrase is appended to the value (after a space) and reaches
    the server as an ordinary `changed`, exactly like typing; no voice commands (unlike Voice Mate in the header),
    so it works inside a `Dialog` too. One field listens at a time; it stops on a second click, when another field
    starts, when the field goes away (its dialog closed) and on a microphone error (reported). No button where the
    browser has no speech recognition (Firefox) or the field is read-only (`edit=False`). `Microphone: not-allowed`
    — the browser refused: the page is not at a secure origin (§2) or the site's microphone is blocked. Client only: `mic` is a
    plain unit attribute. `mic='on'` is the same button with the field already listening as soon as it appears —
    for a dialog opened to dictate. A button pressed while a field listens (Enter in a dialog too) ends the dictation
    and acts once the last phrase has reached the server (at most 2 s later): what was just said is not lost.
- `Range(name, value?, changed?, options=[min,max,step])`
- `Switch(name, value=False, changed?)`
- `Select(name, value?, options=[])`
- `Tree(name, value?, options=dict|list)`
- `HTML(name, html_string, changed?, scale?, edit?)`
- `Chat(name, messages?, changed?, mic?, placeholder?, scale?)` — a conversation (a person and an agent, an LLM, other people). `value` is
  the list of its messages, each a dict: `text` — Markdown as GitHub shows it (headings, lists, tables, code; HTML in it too, so
  colours and sizes of letters; nothing in it runs a script or lies over the page), `sent` — `True` for the user's own (on the right, in the accent colour), `note` — `True` for a
  side line (small, without a bubble: what the other side is doing), `name`, `stamp`, `options` — answers the user can press,
  `reply` — a card: the message stands out among the others (the accent tint and a bar at its left), and its comment button puts
  this text (a reference to the card, «On remark 1a2b: ») into the input, a line of its own after what is typed, and focuses
  the input — the user writes on about the card; nothing is sent until he sends it. A picture of the Markdown (`![](/web/a.jpg)`) is shown as a picture that opens itself in a new tab, a link opens in a new tab.
  `chat.post(text, **fields)` adds a message at the end and returns it. At the bottom is the input of the user: Enter sends,
  Shift+Enter is a new line, `mic=True` a microphone (as at `TextArea`), files are dropped on the chat, pasted or picked by
  the clip button — each is uploaded at once (the `POST /` of the uploaders, under a unique name: `<ms>-<n>-<name>` in
  `upload_dir`) and goes with the message. What is sent comes to `changed` as `{'text': str, 'files': [path]}` (an option
  pressed is its text, no files); with no handler it is added as the user's message (a picture shown, another file a link).
  Text dropped on the chat goes into the input. The client keeps the list at the newest message unless the user has
  scrolled up, and does not redraw the chat on an update (what is typed and the files to send stay). Beside the name,
  two buttons go to the user's own previous and next message (from what is seen at the top of the list; the one reached
  flashes), and with `scale` (a number, the starting one) a slider scales the messages 0.5–3× (CSS `zoom`, as at `HTML`):
  the user's value is kept in the browser (Quasar LocalStorage, key `chat-scale:<block>/<name>`), the server is not told. The agent API (§23)
  shows a chat by its message count; `ui_set` with `{'text': ..., 'files': []}` says something as the user.
- `Image(name_or_url, value=False, handler=None, label="", width=300, ...)` — a click toggles `value` (selection checkmark); a right click or a click on the `label` caption opens an enlarged view in the client
- `Video(name, value = { "position": float, "play": bool, "volume": Number},
     changed?, fragments=[{url: str, start: float, end: float}])` — the client reports
  `{position, play, volume}` with `changed` (about every 0.1 s while playing, and on every
  pause, seek or volume change) once the user has touched the player or playback has started
  at the server's request: `value["play"] = True` on load or later, including while the video
  is still loading (`"play": False` sent while loading cancels it). `position` is on the
  timeline of the fragments: a fragment whose `end` lies beyond its media stops at the media
  end, which counts as the fragment's `end` (the stream ends at the sum of the fragment lengths).
  Under its buttons the player shows the file name of the fragment being played (the last part of `url`, without the query).
  The next fragment is loaded beforehand and started hidden just before the cut, by the time its picture takes to move after
  `play()` (measured at each cut), so the picture does not stand still between fragments.
  New `fragments` do not interrupt what is watched if the fragment on the screen is among them (the same `url`, `start` and `end`) and
  `value` asks for nothing new: only the next one is loaded anew, if it is another. `position` is on the timeline of the new fragments.
  Otherwise the player begins anew at `value`. Any update of the player comes with the place that the server knows, that of a moment
  ago: a place that the player has reported itself does not move a film that goes on.
  While the mouse is over the timeline, a box above it tells what is under the pointer — the place a click goes to: the time
  in the stream, the number of the fragment, the seconds into it and its length, its file name.
  `keys = {key: button name}` (optional, e.g. `{'Enter': 'Add remark', '-': '_Ignore'}`; key —
  `KeyboardEvent.key`): on full screen the player shows these buttons of its block (their icon and
  tooltip, with the key) and the key presses the button — the same `changed` message as its click, so
  the button must be in the same block. Space plays and pauses; keys belong to an open dialog or a
  text field. Server dialogs and notifications appear over the full-screen player (Quasar
  AppFullscreen); Esc closes the dialog, not the full screen (Chrome Keyboard Lock; a long Esc exits).
  `captions = [{id, start, end, box: [x, y, w, h], plate, lines: [{text, size}], text?, font, bold,
  caps, color, justify, picture?}]` (optional): windows with text over the frame, seen from `start` to
  `end` (seconds of the stream). `box` is in % of the frame (the picture inside the element, without
  the bars of `object-fit: contain`), so it holds for any player size and on full screen; `plate` —
  opacity of the black window (0 — none); `size` of a line — % of the box height; `text` — where the
  lines are, % of the box (default the whole box); `justify` — `left` | `center` | `right`; `picture` —
  `{url, box}`, box in % of the box. On pause a window is moved by its body (within the frame),
  resized by its corners (in proportion, the opposite corner stays; while the button is down the
  resize or move arrow holds on the whole page) and by the wheel over it (round its middle, 5 % a
  notch); on release, or when the wheel has rested 0.4 s, the client sends `modify` with `{id, box}`
  to the unit's `modify` handler (`Video(..., modify = handler)`) and keeps the window there until
  the server sends `captions` again. As with any `modify`, the server does not echo
  changes of the unit itself: the handler returns the player to send its new `captions`. While playing,
  captions take no mouse (a click pauses as before).
  A caption with `fixed: true` never takes the mouse, on pause either: a mark in a corner of the frame (e.g. what is done to the
  sound), not a window to move.
  Colors follow the theme tokens of the client
- `Sound(name, value = {'url': str, "position": float, "play": bool, "volume": Number}, handler?)` — `volume` 0–100 (0–1 is
  read as a share); above 100, up to 400, the sound plays louder than its file: the client puts a Web Audio gain on top of the
  element (made once, on the first such volume); the volume slider of the element goes to 100
- `Graph(name, value?, changed?, nodes=[], edges=[])`
- `Net(name, ...)` (graph of screen/block/unit topology)

**Cross-reference marks — `linked`.** `unit.linked = True` marks a unit (any element, or a
`Block`) as what the current selection in *another* block refers to — say, the text field a
selected log message points at. `table.linked = [row indexes]` (a single index is accepted
too) does the same for rows of a `Table`. It is a mark only: the unit's `value`, a table's
selection and the focus stay as they are, and the client sends nothing back. Like any other
property it is set in a handler and reaches the client by the usual change tracking (§8):

```python
def message_selected(messages, value):
    messages.accept(value)
    refs = REFS[value] if value is not None else None   # what the message refers to
    data_table.linked = refs.rows if refs else []       # [] clears the mark
    remark.linked = bool(refs and refs.remark)
```

The bundled client (`uniqua`) tints a marked element, block or table row and scrolls it into
view if it is out of sight: an element or a block when its mark turns on; a table whenever it
is (re)sent with linked rows — instead of jumping back to the top, as a resent table otherwise
does. A table that has just appeared (its screen is opened) is shown at its linked row, or, with none,
at its selected one (`value`): a row out of sight is put in the middle; only the table scrolls, not the page.
Unlike `active` (§14.2) the mark means nothing to the server. Not to be confused with
tables linked by `link=` (§12): those show the related rows through `value` (the selection)
or by filtering.

**Tooltips — `tooltip`.** Any unit (a `Button` too) and any `Block` accepts `tooltip = 'text'`: a short hint for the
user, shown by the client when the pointer rests on the unit. It is a plain attribute, so it is given in the
constructor or set in a handler like any other (§8), and it reaches the client by the usual change tracking; `''` or
`None` takes the hint away:

```python
Edit('Name', 'Alice', tooltip = 'Your full name')
Block('Settings', host, port, tooltip = 'Connection settings')

def check_name(unit, value):
    unit.accept(value)
    unit.tooltip = 'Your full name' if value.isalpha() else 'Letters only'
```

The text is shown as it is: its line breaks are kept (one point a line), a number is shown as text, blanks at its ends are dropped, any other kind of value gives no
hint. The server does nothing with the attribute and is never told about the hint. The bundled client (`uniqua`)
shows it so:

| Unit | The pointer rests on | The hint comes | And it is |
|---|---|---|---|
| `Button` | the button | at once | by the button |
| `Block` | its name, or its icon | after 0.5 s | above the name |
| `Table`, `Tree`, `Select(type='list')`, `TextArea` | the name | after 0.5 s | above the name |
| `Edit`, `Text`, `Select` (a drop-down, radio buttons), `Switch`, `Range`, `Image`, `Video`, `Sound`, `Chart`, `Graph`, `HTML`, `UploadButton`, `CameraButton` | the element | after 0.5 s | below the element, above it where there is no room below |
| `Chat` | — | — | no hint: the pointer is on messages that are read |

A collapsed block (§6.1) has no name to rest on, only a strip or a bar: its `tooltip` is the first line of the "Expand"
hint of the strip or the bar, which comes after 0.4 s, as it always did.

A hint of an element never lies over what the element holds: where a unit has a name over its data (a table, a tree,
a list, a text area) the hint is for the name and above it, and any other element has it outside its box. (The name of
a block stands beside the first row of what the block holds, so there the hint, above the name, can lie over a corner of
what stands next to the name while the pointer rests on the name.) Where the name is not shown (it begins with `_`; for
a table: it is `'_'`) a tree, a list, a text area and a table show the hint for the element as a whole, below it; a
block whose name is not shown has the hint on its icon, if it has one.

The hint of an element as a whole is not shown while the user presses the element, types in it or has it focused (it
comes again when the pointer has left the element and come back), nor while the pointer is on a part that has a hint
of its own (the badge of a `Range`, which tells its limits and step; the controls of a `Video`; a microphone button),
nor on a touch screen. A `Button` keeps the hint that it always had: Quasar's own, shown at once.

It is all done in the browser. A custom client (§18) may show hints its own way, or leave them out.

`Table` and `Chart` are not in the list above — each takes enough
constructor options to warrant its own section: §12 (Table) and §13
(Chart).

Name convention:
- prefix `_` in unit name hides visible label in UI (the `tooltip` of such a unit, if any, is then shown for the unit as a whole).

## 12. Table Specification

Constructor pattern:

```python
Table(name, value?, changed?, **kwargs)
```

Common table options:
- `headers`
- `rows`
- `type="table"` or `type="chart"`
- `view="i-1,2"` for chart projection
- `multimode=True` for multi-row select. The toolbar of the table has a button that switches between one row and several,
  and **Select all**: it selects all the rows of the table, or, with a search, those that it shows, and `changed` gets the
  list of their numbers (thousands, in a big table of a database: the rows do not have to be on the page for that). With
  `multimode=False` one row at most is selected, and there are no such buttons
- `max_column_length=40` (default `40`) — display-only: how many characters a column of longer texts shows at least
- `linked=[row indexes]` — rows that a selection in another block refers to, marked and
  scrolled into view by the client without touching the selection (§11, "Cross-reference marks")
- `toggles=True` — boolean cells are checkboxes clickable right in the row, without
  editing mode (other cells stay read-only); a click sends `modify` with
  `{value, delta, cell}` and does not select the row. For flag columns:
  `Table("Chapters", headers=["id", "Ignored"], rows=[["2.1", False]], toggles=True)`
  plus a `modify` handler (or `@handle(table, 'modify')`) that applies the flag.
- `editing=True` — edit mode (the edit button of the table switches it; `edit=False` hides the
  button, the mode stays as the server sets it): a click on a cell puts its editor into the cell — a
  text field, or the list of the `complete` handler, open at once — and selects the row; in an editable
  table a click on a selected row keeps it selected. The edited row is the one clicked last while it is
  selected: with several rows selected a change goes with the clicked row (`modify` gets `{value,
  delta, cell}` of it; `table.value` already holds it), the handler applies it to the other selected
  rows if it wants to. Escape leaves edit mode.
- `edit=False` with `editing=True` and `complete` — cells that pick from a list, nothing else is
  edited: a click asks `complete(table, ['', [row, col]])`; a cell with options opens the list (its
  row is selected and stays so, in multi-select mode it joins the selection), a cell without them is a
  plain click on the row (toggles its selection, no editor). A pick sends `modify` even when it equals
  the value of the cell — the rows selected with it may hold others; the list closes with its editor, the
  next click on the cell opens it anew; Escape closes the editor and edit mode stays. For a choice
  column: `Table("Clips", headers=["Scene", "Active"], editing=True, edit=False, complete=choices,
  modify=set_active)` with `def choices(table, value): _, (row, col) = value; return GENERATORS if
  table.headers[col] == "Active" else []`.
- `append`, `modify`, `delete`, `complete`, `update` handlers

`max_column_length` is a plain attribute like `dense`/`editing` — the
server never truncates anything itself, it just ships the number over the
wire like any other kwarg (`unisi/units.py`, `Unit.add`/`__getstate__`).
Interpreting it is the **client's** job: in the bundled Quasar client
(`uniqua`) a column with a text longer than this is at least this many
characters wide and takes the room of the table that the other columns
do not need; its texts are cut with `"..."` where the column ends, so a
table stretched by the user shows more of them, and the whole value is in
a hover pop-up. An array-valued cell that would render longer than this
collapses to `"array[N]..."` (`N` = its element count), again with the
full value on hover. A shorter value has the pop-up as well while a part of
it is out of sight (the table is wider than its block and scrolls, or the
column cuts the text). A custom `config.web_client` (§15 of `UNISI
skill.md`) is free to ignore `max_column_length` entirely or interpret it
differently — nothing about the wire protocol depends on it.

```python
Table("Logs", headers=["Time", "Message"], rows=[...], max_column_length=80)
```

What is typed in a cell comes to `modify` as text. A table without `id` declares
no types, so the default handler (`accept_cell_value`, the same for a panda table)
looks at what the column holds when its first cell is edited: in a column of
texts the text stays as it was typed (`007`, `+79161234567`), in a column of
numbers a number is made of it, if it is one (`12` is an `int`, `12.5` a
`float`, in a column of floats only everything is a `float`). A field of a
dataclass row declared `str`, `int` or `float` tells that itself. Where nothing
tells — the column is empty or holds both — only what reads the same as a number
becomes one: `12` and `-3.5`, not `007`, `+5` or `1e3`. A table with an `id` has
its `fields` for that (`docs/persistent_tables.md` §3.2).

Row representation — list or dataclass (non-persistent tables only):

`rows` for a non-persistent table (no `id=`) may be the classic
`list[list]` — one list of cell values per row — or a
`list[<dataclass instance>]`:

```python
from dataclasses import dataclass

@dataclass
class VideoRow:
    video: str
    duration: str
    owner: str

table = Table("Videos", headers=["Video", "Duration", "Owner"], rows=[
    VideoRow("clip.mp4", "30 seconds", "Admin"),
])
```

- A dataclass row's field order (`dataclasses.fields()` declaration order)
  must line up with `headers`, exactly like a list row's cell order
  already has to.
- Nothing is silently converted: `table.rows[i]` always returns the exact
  object you put there, whether it was set via the `rows=` kwarg or by
  reassigning `table.rows = [...]` afterward — a dataclass row stays a
  dataclass row.
- Editing a cell (the default `modify` handler, `accept_cell_value`) reads
  the edited column's position and writes it with `setattr` onto the
  matching field. A **frozen** dataclass row therefore raises
  `dataclasses.FrozenInstanceError` on edit, same as it would anywhere
  else in Python — pick a frozen row type only for a table you don't mean
  to be user-editable.
- The default `append` handler (`append_table_row`) creates a new row
  matching the *existing* rows' shape: a fresh instance of the same
  dataclass (every field `None`, built by bypassing `__init__` so this
  works even for a frozen class or one with required fields) when `rows`
  already holds dataclass rows, or the classic `[None, ...]` list
  otherwise.
- Also accepted for a **persistent** (`id=`) table, both to seed
  `rows=[...]` at creation and via `Dbtable.append_row`/`append_rows`
  directly (`docs/persistent_tables.md` §3.3) — but matched by field
  *name* against the table's columns there, not by position: a DB table's
  columns are already named (`fields={...}`), so there's no `headers`
  list to line positions up against in the first place, unlike this
  section's non-persistent case. `append_row`/`append_rows` only ever
  read the dataclass instance's attributes, never construct one, so a
  frozen class needs no special handling there either.
- Surviving `persist=True`/keyed persist (§14) is a *different* mechanism
  from the `id=` DB-backed case above — it restores this table's own
  attributes (including `rows`) as plain JSON (`docs/persistent_tables.md`
  §3.3's note explains why: security, human-readable storage, resilience
  to schema drift across deploys), and that JSON round trip alone degrades
  a dataclass row to a plain per-field dict — persist.py's restore only
  ever reconstructs *Unit* instances, matched by a saved id, never an
  arbitrary dataclass. `Table` closes that gap itself via an optional
  `row_type`: pass it explicitly (`Table(..., row_type=VideoRow)`), or let
  it infer automatically from an example row already present at
  construction, as in the snippet above (inference needs a row to infer
  from — a table that starts empty and is filled in purely by
  restored/appended data over time needs the explicit form). With a
  `row_type` known, every restored row comes back as a real `VideoRow`
  instance — `table.rows[i].video`, not `table.rows[i]['video']` — exactly
  as if the process had never restarted. With none available (never given,
  and no example row to infer one from), rows stay plain dicts — still
  safely editable by field name (row_values()/set_cell() treat a dict the
  same "named row" way as a dataclass instance, never the silent
  wrong-key corruption a bare dict would otherwise accept from a
  positional edit), just permanently dicts instead of the original class.
- Wire format: a dataclass row serializes (`unisi/tojson.py`) as a JSON
  *object* (`{"field": value, ...}`), not the array shape
  `docs/protocol.md` describes for row data — the bundled default web
  client expects arrays and will not render a dataclass row correctly.
  Prefer list rows, or convert to one before assigning to `rows`, when the
  bundled client needs to display the table.

Pandas mode:

```python
Table("Zoo Table", panda=df)
```

Persistent DB mode (requires `config.db_path` or `UNISI_DB_PATH` env var):
- provide `id` and `fields` or compatible DB schema
- supports `ids`, `filter`, `search`, linking
- what is changed through its `rows`, or by the ID of a row through
  `dbtable`, by anyone and anywhere (a handler, a web hook, a background
  task, a thread), is at once on every page that shows them —
  `docs/persistent_tables.md` §3.8
- safe to declare at plain module level (e.g. a `data_model.py` imported
  by both a screen and plain backend code such as an HTTP handler), not
  only inside a screen's own compilation — construction does not depend
  on a `User` already existing (see §9)
- restart-safe: redeclaring the same `fields`/`link=` against an existing
  database does not re-trigger Schema Evolution just because the FK
  column (`link_id`) isn't spelled out in `fields` — see
  `docs/persistent_tables.md` §8 for the underlying reason
- single-row access from backend code (webhook handlers, jobs, …) that
  only knows a row's ID or an exact field value: `dbtable.get(row_id)`,
  `dbtable.find_one(**field_equals)`, `dbtable.update(row_id, fields)` —
  see `docs/persistent_tables.md` §3.4/§10 for the full reference; reads
  always go straight to SQLite, never through `dbt.list`'s page cache

Linked tables — `link=` takes one of two shapes, and the *shape* alone
decides many-to-one vs many-to-many (an empty relation-fields dict does
**not** make it many-to-one — see `docs/persistent_tables.md` §4–§5):

```python
# many-to-one: link = <parent table>, bare, no list/tuple around it
# -> FK column `link_id` added to this table, no junction table
otable = Table(
    "Orders",
    id="Orders",
    fields={"name": str, "sum": float},
    link=utable,
)

# many-to-many: link = [<parent table>, <relation fields dict>] (list or
# tuple; an optional 3rd element names the junction table explicitly —
# omitted, it defaults to "<this id>2<parent id>")
# -> junction table, even when the dict is {}
otable = Table(
    "Orders",
    id="Orders",
    rows=orders,
    headers=["name", "sum"],
    link=(utable, {"type": "string", "weight": "double"}),
)
```

See `docs/persistent_tables.md` §4 (many-to-one) and §5 (many-to-many) for
the full read/write API each shape gets: `set_fk`/`clear_fk`/`calc_linked_rows_fk`
vs `add_link`/`delete_link`/`calc_linked_rows`.

> Table's persistent DB mode manages application data rows and is a separate system from Unit/Screen state persistence (`persist=...`, §14).

## 13. Chart Specification

UNISI renders a chart two different ways, chosen by which constructor is used:

- **`Table(..., view=...)`** — projects existing row/column data into a
  line chart. Covered in §12; the `view` format is detailed in §13.1.
- **`Chart(name, option, changed?)`** — a plain `Unit` (not a `Table`
  subclass) that takes a native
  [Apache ECharts](https://echarts.apache.org/en/option.html) `option`
  object as its value. Any ECharts chart type works, at the cost of
  writing the option yourself.

Both produce a unit with `type == "chart"` on the wire. A `type="chart"`
unit with neither `view` nor `option` set fails block autotest validation
(see `docs/UNISI skill.md` §16).

### 13.1 `view` format

`"{x column index}-{y column index}[,{y column index}...]"`. `"0-1,2,3"`
takes x-axis values from column 0 and plots columns 1, 2, and 3 as
separate line series; `"i-1,2"` uses each row's own index as the x value
(`i` in the x slot) instead of a column. `type="chart"` renders as a chart
immediately; leaving the default `type="table"` (with `view` still set)
instead adds a toggle icon to the table header that switches to chart mode
and back. `view` is parsed entirely client-side — UNISI only checks that
it is present, not that it is well-formed. Clicking a point selects it the
same way selecting a table row does (`value` = row index/indices,
`changed` fires the same as any `Table` — see `docs/UNISI skill.md` §6
for the exact contract).

### 13.2 `Chart(name, option, changed?)`

```python
Chart(
    "Sales",
    {
        "xAxis": {"type": "category", "data": ["Mon", "Tue", "Wed", "Thu", "Fri"]},
        "yAxis": {"type": "value"},
        "series": [{"type": "bar", "data": [120, 200, 150, 80, 70]}],
    },
    changed=lambda chart, value: print("clicked:", value),
)
```

- `option` — any valid ECharts `option` dict, passed to ECharts'
  `setOption()` unmodified. UNISI does not validate or interpret its
  contents; ECharts' own
  [option reference](https://echarts.apache.org/en/option.html) is
  authoritative, not this document.
- `value` — **not** the chart definition. Starts `None`; holds whatever
  the user last clicked, specifically ECharts' click-event `params.value`
  (shape follows your own `series[].data` — a number for a simple line/bar
  point, a `{name, value}` pair for a pie slice, and so on).
- `changed` — fires with that clicked value; `None`/absent falls back to
  the standard accept-into-`value` behavior of any handler (§8). Only
  clicks are reported to the server — zoom, pan, hover, and legend toggles
  stay entirely client-side.
- Each `option` push — the initial one or a later `chart.option = {...}`
  from a handler — fully replaces what the chart displays; a series or
  field dropped from one push to the next disappears rather than
  lingering from before.
- `persist=True` (or a key-function, §14) persists the last-clicked
  `value`, not `option` — resupply `option` on every load, the same way
  you resupply `rows`/`headers` for a `Table`.

### 13.3 Choosing between them

`Table(..., view=...)` is the fast path when data is already
row/column-shaped and a line chart is enough. Reach for `Chart` as soon as
a different chart type, custom styling, or non-tabular data is needed.
`docs/charts.md` has a worked, multi-type walkthrough.

## 14. State Persistence Specification

Any `Screen`, `Block`, or `Unit` can opt into having its state survive across requests — and, for screens, be restored when the screen is next loaded — by setting `persist`. There are two distinct modes depending on what you pass.

### 14.1 Positional persist (`persist=True`)

The default mode. Set `persist=True` on:
- a screen module (module-level `persist = True`, or `screen.persist` in `prepare()`) — persists every unit on that screen;
- an individual `Block` or `Unit` — persists just that subtree.

Storage is **keyed by the unit's position** in the screen tree, scoped to the current user session. The position is a name chain read leaf first — the unit's own name, then each containing block going outward, ending with the screen — `'@'`-joined the same way `user.find_path(unit)` returns it (see `persist_location`, §14.4). Whenever a persisted unit changes, its current state is saved — precisely once, at the true end of the request that changed it, never at an intermediate `await user.progress(...)` tick or a dialog's own close notice along the way (those are out-of-band pushes to the client mid-request, not save points, however many of them a single handler triggers); when the screen is next loaded, the saved state is restored onto the unit at the same tree position. This is the default, screen-relative case; a block imported from `blocks/` and reused across screens anchors position and identity differently — see §14.6.

This is the right tool for "remember what this widget was last set to for this user" — a settings toggle, a filter's last value, a panel's last-expanded state.

It does **not** distinguish between different records shown through the same widget: if one `Edit` is reused to display different rows as the user navigates, positional persist only knows "this widget, this screen," not "this row." Use keyed persist for that case.

```python
volume = Range("Volume", 50, persist=True)   # remembered for this user on this screen
```

### 14.2 Keyed persist (`persist=<function>`)

Pass a zero-argument function instead of `True`. It must return a tuple (or list) of plain, JSON-serializable values — typically read from other units on the same screen — that together identify which record/context the unit currently reflects:

```python
selected_row = Select("Product", options=["Widget", "Gadget", "Gizmo"])
price = Edit("Price", 0.0, persist=lambda: (selected_row.value,))
```

The tuple becomes a `context_key` string — plain and readable, not JSON: one value is used as its own `str()`, several are joined with `,` — e.g. `("Widget",)` → `'Widget'`, `('London', 123)` → `'London,123'`. This is exactly what `get_objects`/`get_contexts`/`persist_location` show you and what a template (§14.4) is written against, so `'London,..'` finds every record for London without knowing any encoding scheme. A literal `,` or `\` *inside* one value is backslash-escaped so two different tuples can never collide onto the same string (`('a,b', 'c')` and `('a', 'b,c')` would otherwise both read `'a,b,c'`) — invisible in the common case where key values don't themselves contain a comma.

On every request, UNISI recomputes the key for each such unit:
- If the key **changed** since last checked, it looks up a saved value for the new key:
  - **found** — the unit's value (or, for a `ParamBlock`, its whole `params` dict — see §7) is replaced with the saved one, and `unit.active` is set to `True`.
  - **not found** — the unit is left as-is (whatever a `changed` handler or `llm` computation already put there), and `unit.active` is set to `False`.
  This holds even when the request that changed the key also set the unit (typically the selector's `changed` handler putting the new record's default there): the saved value wins, and a default is never saved under the new key. Only the unit's very first key evaluation treats such a touch as an edit and saves it.
- If the key is **unchanged** but the unit — or, for a block, anything inside it — was edited this request, its current value is saved under that key and `unit.active` is set to `True`.

`active` is an ordinary reactive property, readable and stylable on the client like any other — a natural way to indicate "this field holds a manual override for the current record" versus "showing the computed default."

Keyed persist is per-unit and independent of screen position, so it correctly handles a widget reused across many different records — exactly the case positional persist can't.

### 14.3 Simple key-value storage

For state not tied to any particular unit or screen, `User` exposes a flat get/set pair backed by the same storage:

```python
user.set_key("last_export_format", "pdf")
fmt = user.get_key("last_export_format")   # None if never set
```

`get_keys(template)` searches that same store by key prefix/suffix instead of an exact key, and returns every match as a `{key: value}` dict:

```python
user.set_key("export_2024", "pdf")
user.set_key("export_2025", "csv")
user.set_key("theme_dark", True)

user.get_keys("export_..")     # prefix  -> {"export_2024": "pdf", "export_2025": "csv"}
user.get_keys("..2025")        # suffix  -> {"export_2025": "csv"}
user.get_keys("export_..2025") # both    -> {"export_2025": "csv"}
```

`template` must contain the literal `..`, marking where arbitrary text may appear; the text before/after it (`ab`/`ba`) is matched verbatim at the start/end of the key. Returns `{}` if nothing matches (or nothing was ever stored yet). Raises `ValueError` if `template` doesn't contain `..`.

`remove_key`/`remove_keys` delete from the same store, mirroring `get_key`/`get_keys` exactly — same template rules, and each returns what it just deleted:

```python
old = user.remove_key("theme_dark")        # deletes it, returns True (the old value); None if it didn't exist
gone = user.remove_keys("export_..")       # deletes every match, returns {"export_2024": "pdf", "export_2025": "csv"}
```

### 14.4 General object search (`get_objects`)

`get_key`/`get_keys` only reach the simple store (`namespace=''`, `path=''`). `get_objects(namespace, path, context_template)` is the same kind of search generalized to any `(namespace, path)` — in particular the keyed-persist rows from §14.2, letting you list saved records for a unit's key function instead of looking up one key at a time:

```python
# unit "price" nested in block "form" on screen "orders" -- path is '@'-joined,
# leaf first (same order as User.find_path), so "price@form", persist=lambda: (selected_row.value,)
user.get_objects("orders", "price@form", "..")
# -> {'Widget': {...saved fields...}, 'Gadget': {...saved fields...}}
```

`context_template` behaves like `get_keys`'s template when it contains `..` (prefix/suffix match). Unlike `get_keys`, a template with no `..` is not an error — it's an exact `context_key` match instead, so `get_objects` also covers a single positional-persist lookup (`context_key=""`, §14.1):

```python
user.get_objects("orders", "price@form", 'Widget')      # exact match -> that one record, or {}
user.get_objects("settings_screen", "state@panel", "")  # exact "" -> the persist=True save, if any
```

Returns `{context_key: fields_dict}`, empty if nothing matches or the session has no DB yet. Read-only.

`get_contexts(namespace, path, context_template)` — same parameters, same exact-vs-template rule, but returns just the matching context_keys as a `list[str]` instead of a `{context_key: fields}` dict, without reading or decoding the stored fields at all. Cheaper than `get_objects` when you only need to know which records exist:

```python
user.get_contexts("orders", "price@form", "..")   # -> ['Widget', 'Gadget']
```

`set_object(namespace, path, context_key, fields)` is the write counterpart: it stores `fields` as the record at exactly that `(namespace, path, context_key)`, replacing what was there. For a keyed-persist unit this prepares a record for a key the unit is not showing right now — without touching the live unit; it is restored onto the unit when its key next takes that value. `fields` may be partial (e.g. `{"value": ...}`): restore applies only the fields present.

```python
ns, path = user.persist_location(price)
user.set_object(ns, path, "Gadget", {"value": 42})   # shown when the selector reaches 'Gadget'
```

### 14.5 Storage and Scope

All of the above share the same storage: a local SQLite file per user session (`users/<session-id>.db`), created on first write. State is never shared between users or sessions. Persistence is automatically disabled during autotest runs.

Working files of a session (renders, generated images, uploads it owns) go to `user.dir` — `<upload_dir>/<session-id>`, created on first access and served statically like the rest of `upload_dir`, so a path under it is already a url (`web/<session-id>/refs/a.png`). The scripts of a page there do not run (`Content-Security-Policy: sandbox`): it comes from the address of the app, and with its scripts it would act as whoever has opened it. A report with a script of its own goes to a folder named in `public_dirs` (`web/reports`), where no user uploads anything. A session is then exactly two things: `users/<session-id>.db` and `user.dir`; removing both removes it.

Save and restore both stay plain JSON in and out — deliberately, not an implementation detail: it can't execute code on load the way a binary format like `pickle` could from a file that's ultimately per-user, it stays inspectable as text for debugging, and stale data from a since-changed class tolerates being loaded as a plain dict instead of hard-failing the whole restore. Restore only ever reconstructs *Unit* instances this way, matched against the live tree by a saved id — never an arbitrary Python object, which is what keeps the "never executes code from storage" guarantee simple. A unit that needs to fix up something more than that after restore (e.g. `Table` turning a dataclass row that degraded to a plain dict back into a real instance — see §12's `row_type`) can define a zero-argument `_after_persist_restore()` method; the restore path calls it, generically, on any unit that has one, right after that unit's saved fields are applied.

### 14.6 Persistence and shared blocks

A unit living inside a block imported from `blocks/` (the same object embedded, by reference, in every screen that imports it — see §17) is not scoped to whichever screen currently displays it. Its storage identity is anchored to the block's own Python module instead: namespace is `'@' + <module's dotted path>` (e.g. `'@blocks.header'`) rather than a screen name, and its tree path is measured from the block's own root, not the screen. Its persisted state — single fields, whole-block state, keyed records — is therefore the same no matter which screen the user is currently on, and survives a restart even if the user's first screen this session isn't the one that originally saved it.

This applies automatically wherever `persist=True` / `persist=<function>` is set directly on the shared block or its fields. It does NOT automatically apply to a unit that is merely cascaded into persistence by an unrelated screen's module-level `persist = True` (§14.1): that cascade only takes effect once that screen has actually been loaded at least once in the current session. For a widget meant to be shared and persisted, prefer setting `persist=True` (or a key-function) directly on it or its containing block in `blocks/`, rather than relying on a hosting screen's blanket `persist = True`.

```python
# blocks/header.py
theme = Select("Theme", "light", options=["light", "dark"], persist=True)
header_block = Block("Header", theme)
```

`theme` persists under `('@blocks.header', 'Theme')` regardless of which screen imports `header_block`, including a screen that has never declared its own `persist = True` and is the very first one loaded this session. (A field that is *not* separately named at module level — created inline as one of `header_block`'s children instead — gets a path measured leaf first, from it up to `header_block`, e.g. `'Theme@Header'`; either way the anchor is the block's module, never the hosting screen.)

To look a specific unit's saved record up directly (e.g. via `get_objects`/`get_contexts`, §14.4) without hardcoding which namespacing scheme applies, use `user.persist_location(unit)`, which returns the `(namespace, path)` currently in effect for it.

Because that identity never depends on a screen, `persist_location`, `persist_units` and `restore_units` (§14.7) resolve a unit of a `blocks/` module even when the current screen does not show it (the module only has to be imported by some loaded screen) — e.g. a batch job started from one screen can read or prepare records of fields that live on another.

### 14.7 On-demand save/restore (`persist_units` / `restore_units`)

For a unit you only want to snapshot or revert at one specific moment — e.g. a "Save"/"Revert" button — rather than on every change (positional, §14.1) or per selected record (keyed, §14.2), `User` exposes an explicit imperative pair:

```python
user.persist_units(*units, context_key=None)    # save each unit's current state right now
user.restore_units(*units, context_key=None)    # load each unit's last saved state and apply it
```

Both work on **any** `Unit`, or `Block`/`ParamBlock` (whole subtree at once), whether or not it carries `persist=...` at all — that is the point: a way to persist something that is otherwise not automatically persistent. With `context_key` left at its default `None` (treated exactly like `""`), they read/write the same `(namespace, path, context_key="")` row a positional `persist=True` on that unit would use (see `persist_location`, §14.4), so this is an eager, explicit trigger for that slot rather than a separate mechanism — a unit force-saved this way is exactly what a later screen load would restore automatically if `persist=True` were added to it, and calling `persist_units` on a unit that already has `persist=True` is simply an extra, redundant-but-harmless save of the same slot the automatic mechanism already maintains. A `Block`/`ParamBlock` passed in saves/restores its **whole subtree at once**, however deep — `persist_units` walks every nested `Unit` inside it into one JSON blob under the block's own path, and `restore_units` resolves every nested reference in that blob back onto its live counterpart by tree path — a grandchild three levels down is included exactly like a direct child.

```python
draft = TextArea("Draft", "")
toolbar = [
    Button("Save",   lambda *_: user.persist_units(draft)),
    Button("Revert", lambda *_: user.restore_units(draft)),
]
```

Passing a non-`None` `context_key` targets a different, explicitly-named row instead — `(namespace, path, context_key)` — so the same unit (leaf or whole `Block` subtree) can hold any number of independent on-demand snapshots side by side, without disturbing the default `""` slot or each other. It's a plain caller-chosen string, not template-matched the way a keyed-persist context_key can be (§14.2); pass the same string back to `restore_units` to load that particular snapshot, or use `get_objects`/`get_contexts` (§14.4) to enumerate what's been saved for a unit across all of its context_keys:

```python
# stash the current form as a named checkpoint before a risky bulk edit,
# independently of the form's own default persist_units()/persist=True slot
user.persist_units(form_block, context_key="before_bulk_edit")
...
user.restore_units(form_block, context_key="before_bulk_edit")
```

Behavior notes:
- `persist_units` skips (silently) a unit whose current state already matches what's stored under that same `context_key` — no redundant write — and returns only the units it actually wrote, in call order.
- `restore_units` skips (silently) a unit with nothing saved under that `context_key` yet, and returns only the units it actually found and applied, in call order.
- Either one skips a unit that isn't reachable from the current screen — the same condition under which `persist_location` returns `None` — and logs a warning for it, since (unlike the automatic mechanisms, which routinely skip units every request as a matter of course) an explicit call naming a specific unit is more likely a mistake worth surfacing.
- A unit already governed by keyed persist (`persist=<function>`, §14.2) has its own current-record slot maintained automatically every request by the keyed-persist mechanism; `persist_units`/`restore_units` target the unrelated positional slot on such a unit (default or explicitly-keyed via `context_key`), not that keyed slot — the two don't substitute for one another.
- Restoring a `Block` re-renders it wholesale on the client, same as any other direct mutation of a container (§14.2's rationale for why keyed persist avoids container targets applies here too) — prefer restoring individual leaf units if part of the block may be mid-edit on the client.

## 15. LLM Integration Specification

Two levels:
1. Unit/Table `llm` dependency auto-fill
2. Explicit async queries via `Q` and `Qx`

### 15.1 Unit and Table `llm`

Examples:

```python
ebirth = Edit("Date of birth", llm=True)              # infer from block context
occupation = Edit("Occupation", llm=ename)            # infer from one dependency
table = Table("Persons", llm={"Date of birth": "Name", "Occupation": True}, ...)
```

### 15.2 Explicit queries

`Q(prompt, type_value=..., images=None, *, model=None, reasoning=None, system=None, fallback=None, fallback_reasoning=None, **format_vars)` returns an awaitable with typed JSON validation.
The answer is checked against `type_value` before it is returned or cached; a field typed `float` (JSON "number") also takes a whole number, which `json.loads` gives as `int` (`{"shift": 0}`), while a field typed `int` takes neither a float nor a bool.

```python
country_info = await Q(
    "Provide information about {country}.",
    dict(capital=str, population=int, currency=str),
)
```

`Qx(prompt, type_value=str, images=None, *, model=None, reasoning=None, system=None, fallback=None, fallback_reasoning=None)` is raw/non-extended prompt mode.

`images` (optional, on both `Q` and `Qx`) attaches one or more images to the query for vision-capable models — a single value or a `list`; `None` by default, which sends no image and leaves the request/cache key identical to a call made without this parameter at all. Each image is one of:
- `'http://...'` / `'https://...'` — passed straight through as a remote URL
- `'data:image/...;base64,...'` — passed straight through as-is
- any other `str` — a local file path, read and base64-encoded automatically
- `bytes` / `bytearray` — base64-encoded automatically, MIME type sniffed from content
- a `dict` for manual control — `{'url': ...}`, `{'path': ...}`, or `{'data': b'...', 'mime': '...'}`, optionally with `'detail': 'low'|'high'|'auto'` — or an already-built `{'type': 'image_url', 'image_url': {...}}` part, passed through unchanged

```python
caption = await Q("Describe this photo.", str, images="photo.jpg")
diff = await Q("What changed between these?", list[str], images=[url_before, url_after])
```

Not to be confused with the `Image` unit (§11), which displays a picture in the UI — `images` here sends a picture *to* the LLM as input. Whether the request succeeds still depends on the configured `config.llm` provider/model actually supporting image input; `Q`/`Qx` don't check that in advance, the provider's own error surfaces normally if it doesn't.

**Per-call model / reasoning overrides** (optional, keyword-only, on both `Q` and `Qx`):

| Parameter | Value | Effect |
|---|---|---|
| `model` | `None` (default) | model from `config.llm` |
| | `str` | this model id, sent to the **same** endpoint/client as `config.llm` — must be a model that endpoint serves |
| `reasoning` | `None` (default) | `config.reasoning` (if set) |
| | `str` (`'low'`, `'medium'`, `'high'`, `'none'`, ...) | sent as `extra_body.reasoning = {'effort': value}` (OpenRouter and OpenAI Responses-style gateways) |
| | `False` or `''` | no reasoning parameter is sent, even if `config.reasoning` is set; other `extra_body` keys are kept |

```python
tags  = await Qx(prompt, reasoning='low')
facts = await Q(prompt, dict(name=str), model='openai/gpt-6-luna-mini', reasoning='high')
```

**System message** (optional, keyword-only, on both `Q` and `Qx`): `system=str` is sent as a `system` message before the prompt — long rules shared by many calls go there, and providers with prompt caching (Claude) read them from their cache on every later call. `None` (default) sends no system message and leaves the request and the cache key exactly as before; given, it is part of the cache key.

```python
block = await Qx(scene_data, system=rules)
```

`model`, `reasoning` and `system` are parameters, so they are not available as `{model}` / `{reasoning}` / `{system}` prompt placeholders. Per-model incompatibility learning (a model rejecting `temperature` or strict JSON-Schema mode is remembered and retried without it) applies to the overridden model just as to the configured one.

**Cache key.** With `config.llm_cache` set, an entry is keyed by the expected type, the final prompt, the *effective* model and the *effective* reasoning effort (plus the images and the system message, when passed). A different model or effort — whether from a per-call override or from editing `config.py` — is therefore a cache miss and never replays another configuration's answer. Entries written by unisi < 0.7.13 (whose key had no model/reasoning) are not hit any more: a one-time re-query. The model is keyed without its provider prefix: `openai/gpt-x` through OpenRouter and `gpt-x` through a direct endpoint share entries, so switching the endpoint in `config.py` keeps the cache. **Switching models** keeps it too with `config.llm_cache_fallback = ['old-model', ...]`: on a miss for the effective model, the same request (prompt, type, reasoning effort, images, system) answered by one of these models is returned, in list order, without a call; it is not copied under the new model's key. An app that repeats checks on every run (and relies on the cache for stable answers) thus gets the old answers for old requests, and only new requests reach the new model.

**Endpoint check.** `await llm_unavailable(timeout=10) -> str | None` (exported by `unisi`): None when the endpoint of `config.llm` answers `GET <base_url>/models` on the same client `Q` uses — one request, no retries; otherwise the reason for a user message (refused connection, timeout, HTTP error such as a wrong key, `'LLM is not configured (config.llm)'` before `setup_llmrag`). Opt-in: UNISI never calls it; an app calls it before a long job.

**Rate / usage limits, unreachable endpoint.** A 429 from the endpoint propagates as `openai.RateLimitError`, a refused/broken connection as `openai.APIConnectionError` (timeouts: its subclass `APITimeoutError`; both after the openai client's own retries) unless the app sets a hook: `Unishare.llm_limit = async (exc, retry) -> what retry() returned` — it gets both. `retry()` resends the same request; the hook may wait the limit out (e.g. a subscription's 5-hour window: sleep, then `retry()` as the probe) and return what `retry()` returned (opaque to the hook), or raise — that becomes the call's error. Nothing extra goes to the cache: the answer is cached by `Q` as usual. **A stand-in** — `Q(..., fallback='stand-in')`, by default `config.llm_fallback = {'model': 'stand-in'}` (pairs may go both ways: a stand-in is never replaced in turn) — takes the model's place instead of the hook: the same request (prompt, type, images, system) goes to the stand-in with its effort `fallback_reasoning` (`None` — the model's: effort scales of providers differ), and its answer is cached under the stand-in's name and effort. That answer stays the answer to the request: the lookup is the model's key, then the stand-in's, then `llm_cache_fallback` — the model, back again, is not asked it anew, so a check repeated on every run keeps its verdict. Both out (their limits, no connection) — the hook, with `retry()` asking the model first, then the stand-in: whichever is back first answers, cached under its own name.

LLM provider is configured through `config.llm`.

## 16. HTTP Route Integration

You can add custom aiohttp routes while keeping UNISI runtime:

```python
from aiohttp import web
import unisi

async def handle_get(request):
    return web.Response(text=request.query_string)

unisi.start(http_handlers=[web.get("/get", handle_get)])
```

## 17. Shared Blocks and Reuse Pattern

Place reusable block modules in `blocks/` and import into screens:

```python
from blocks.tblock import config_area
blocks = [config_area]
```

Use interception (`@handle`) in screen module when you need screen-specific behavior overrides for shared units.

For how `persist` behaves on a unit living in a shared block — storage anchored to the block's own module rather than to whichever screen displays it — see §14.6.

## 18. Custom Web Client (`config.web_client`)

UNISI's HTTP layer (`static_serve` in `server.py`) can serve a separate front end in place of its own bundled Quasar-based client, as long as that front end speaks the UNISI protocol (opens a WebSocket to `/ws` and exchanges the same JSON messages `handle`/`websocket_handler` produce and consume — `config.web_client` only changes which static files answer `GET /`, never the protocol itself).

Activation:

```python
# config.py
web_client = 'custom_client/dist'  # relative (to cwd) or absolute path
```

Resolution order for any request path, inside `static_serve`:

1. `/default` or `/default/<anything>` — always the bundled client (`unisi/web`, exposed as `webpath`), regardless of `config.web_client`. This path segment is reserved; a custom client cannot serve its own content there.
2. Otherwise, the active root: `config.web_client` if set, else the bundled client (`active_webpath()`).
3. If a custom client is active and step 2 missed, the bundled client again, as a fallback (see below for why).
4. `config.public_dirs`, unchanged from the no-`web_client` case.
5. 404.

Steps 1–3 all apply the same traversal protection as the original webpath lookup (`resolve_in_root`): the resolved path must stay inside whichever root is being checked.

**Why the step-3 fallback exists.** The bundled client's production build hardcodes its webpack `publicPath` as `"/"` and references its own entry scripts with root-relative paths (`/js/<hash>.js`), not paths relative to wherever its HTML was actually served from. A `<base>` tag doesn't change that — it only affects relative URLs, not ones that already start with `/`. So even while the bundled client's `index.html` is being viewed through `/default`, the browser still requests its JS/CSS/icons from unprefixed root paths like `/js/<hash>.js`. Without step 3, those requests would 404 against a custom client's own root instead of resolving, and `/default` would render as an unstyled, non-functional shell whenever a different `web_client` is active. Step 3 is what keeps `/default` genuinely usable in that case; as a side effect it also lets a custom client omit files (favicon, fonts, ...) it's happy to inherit from the bundled one.

**A restarted server with a new client build.** The client's `index.html` goes out with `Cache-Control: no-cache`, its
scripts by hashed names. A page left open while the server was restarted connects again by itself: it tries in a second,
then more and more seldom, up to half a minute. If the user has entered something in it, it shows **Reconnect** and waits:
the server has forgotten the session, and its values would take the place of what is on the page. The bundled client asks
the server for `index.html` first and, when it names other scripts than the page runs, reloads the page instead of
reconnecting it — otherwise the old code would go on (a unit of a type it does not know, a new `Chat` say, drawn as a
button). While the server does not answer, each click at the button ends in the red notification «Connection attempt failed!».

**Startup validation.** `start()` calls `warn_if_web_client_misconfigured()`, which prints a warning (not a hard failure) if `config.web_client` is set but has no `index.html` at its root. A misconfigured `web_client` degrades gracefully rather than breaking the app: every lookup against it simply misses, so `/` ends up served entirely by the bundled client via the step-3 fallback until the path is fixed.

Relevant names, all in `unisi/server.py` next to `static_serve()`: `DEFAULT_CLIENT_ROUTE`, `active_webpath()`, `resolve_in_root()`, `warn_if_web_client_misconfigured()`. Tests: `tests/core/test_web_client.py`.

## 19. End-to-End Example (Runnable Pattern)

```python
# run.py
import unisi
unisi.start()
```

```python
# screens/main.py
from unisi import *

name = "Main"

def validate_ratio(unit, value):
    if not (0.0 <= value <= 1.0):
        return Error("Ratio must be between 0 and 1", unit)
    return unit.accept(value)

ratio = Range("Ratio", 0.5, validate_ratio, options=[0.0, 1.0, 0.1])
log = TextArea("Log", "Ready")

async def run_task(*_):
    await user.progress("Working...")
    log.value = f"Ratio: {ratio.value}"
    return [log]

controls = Block("Controls", [Button("Run", run_task)], ratio, log, icon="api")
blocks = [controls]
```

## 20. Behavior Notes and Constraints

- Screen and block names should be unique in their active context.
- For DB-backed `Table`, `config.db_path` (or `UNISI_DB_PATH`) must be set; otherwise creation fails.
- If a handler is missing, `changed` events assign incoming value directly.
- Dialog remains active if callback returns message/update that keeps it open.
- `prepare()` runs when screen is displayed and is appropriate for sync/rebuild logic. If it raises on a switch, the screen is shown and the error over it.
-  A standout feature of HTML component is its interactive zoom capability: by including a scale property (e.g., "scale": 1) in your data configuration, a slider control will automatically render above the content. This allows end-users to dynamically scale the entire HTML block—including text, images, and layout—from 0.5x to 3.0x. 
- An `HTML` unit's content keeps off its edges (8px above and below, 12px at the sides), and its scroll bars — as a `Tree`'s and a
  list's — show whenever the content does not fit, without a hover, each thumb in the middle of its track. Its name and the
  `scale` slider above it keep off the edges too: the name as a `Chat`'s (8px), the slider 16px (its thumb overhangs the
  ends of the track by 10px).
- An `HTML` unit with a `changed` handler receives its DOM events (`click`, `mouseover`, `mouseout`, `focus`, ...) as `{type, target: {tagName, id, classList, attributes, value}}` — filter by `type` in the handler. After a handler switched the screen (`return user.set_screen(...)`), late non-click events of the previous screen's HTML unit are dropped silently instead of the "does not exist" error.
- A keyed-persist key function (§14.2) should return plain, JSON-serializable values and read *other* units, not the persisted unit's own value — a key derived from the unit's own state is self-referential and won't behave usefully.
- If a keyed-persist key function raises, the error is logged and that unit's persistence is skipped for the request; it does not fail the request.
- A `Table`'s `rows` may be dataclass instances instead of lists (§12) — matched positionally against `headers` for a non-persistent table, or by field name for a persistent (`id=`) table's `append_row`/`append_rows`/seeding. The bundled web client still expects list rows for display. Surviving a `persist=True` restore needs `row_type` (explicit or inferred) — see §12.

## 21. Example Sources in This Repository

- `test_apps/blocks/screens/main.py` (blocks, graph/net, toolbar, interception)
- `test_apps/blocks/screens/zoo.py` (ParamBlock, HTML, pandas table)
- `test_apps/blocks/blocks/tblock.py` (dialogs, table hooks, autocomplete, tree)
- `test_apps/db/screens/single.py` (persistent table basics)
- `test_apps/db/screens/linked.py` (linked persistent tables)
- `test_apps/llm/screens/main.py` (LLM unit/table workflows, `Q` usage)
- `test_apps/persistence/screens/animals.py`, `notes.py` (positional and keyed `persist`)
- `test_apps/proxy/run_blocks.py`, `run_vision.py` (Remote API / `Proxy`)
- `tests/core/test_web_client.py` (`config.web_client` switching, `/default`, and the bundled-client fallback — see §18)

## 22. Administrator Panel (`config.admin`)

The panel lists every session of the app and lets the administrator load, create, archive and delete them. It is built of the framework's own units — a `Dialog` (`AdminDialog`, in `unisi/admin.py`) with a `Switch` `Archive` and a `Table` of `Session | Created | Last used` (`active` instead of a date while a client is connected) — so it speaks the ordinary protocol and needs no HTTP API of its own. The names of the units of the dialog are distinct (a message names its unit; the first of two with one name would get it): the table is `Sessions`, and `Archived sessions` in the archive view.

- **Doors.** The page `/admin` of the web client connects with `/ws?page=admin`: the server makes an `AdminUser` for it, a user that serves no session (no screen of the app is loaded, nothing is saved for it, it is not in `Unishare.sessions`), and sends its empty screen and the panel at once. The toolbar of every screen has an **admin** button (the screen object carries `admin: true`, see `Screen.defaults`), which sends `{"path": ["admin"]}`; the server answers with the panel, or with the password dialog first. A custom client does the same two things (protocol §1, §4.3).
- **Password.** `admin = 'secret'` is asked once per connection, in a masked field (`Edit(type='password')`), compared with `hmac.compare_digest`; a wrong password is answered after 0.5 s with a warning and the question again. It is never read from the URL. `admin = None` (or absent, or `''`) asks nothing; `admin = False` removes the panel: no button, `/ws?page=admin` is an ordinary session, `{"path": ["admin"]}` an error.
- **Go to.** A click on a row only selects it (the table is built without a `changed` handler, so the server stores the selection as it does for any table); the command `Go to` moves the websocket of the administrator to the selected session. A session with a live user is joined as a reflection (`config.share` semantics, whatever the setting), any other is resumed from `users/<id>.db`. The window closes; `Go to` on the session the administrator is already in just closes it. Nothing selected, or several rows marked, is answered with a warning and the panel again (a command closes the window, so the panel is sent anew); so is a session that cannot be loaded, with the error, the session still selected.
- **New / Refresh / Close** — `New` makes a session, saves it at once, unused until somebody loads it, and goes to it; Refresh rebuilds the list and keeps the selection; Close closes the window.
- **Delete or archive.** The basket of the table asks `Delete the session <id> completely or archive it?` — the commands are `Cancel` (the primary button, the one Enter presses), `Archive` and `Delete`. The question checks `<upload_dir>/<id>` (`folder_info()`: at most `FOLDER_SCAN_LIMIT` files are counted, a link is not followed) and tells what is in the folder, if there is one: `Folder web/<id>: 3 files, 12.0 KB` (for several sessions: how many of them have a folder, and the sum). `Delete`: the session's clients are sent an error and disconnected, its `users/<id>.db` (with `-wal`, `-shm`, `-journal`) and `<upload_dir>/<id>` are removed, it is forgotten. `Archive`: the same, but the files are moved (see **Archive**). The administrator who deletes or archives the session he works in is left on a console (`AdminUser`) showing the panel. The mode button of the table switches to the multiple selection, where rows are marked — for dealing with several at once.
- **Archive.** `archive_session()` moves `users/<id>.db` (and what SQLite keeps beside it) to `archive/<id>/users/`, `<upload_dir>/<id>` to `archive/<id>/upload_dir/` (a link is moved as a link, not followed), and writes `archive/<id>/session.json` — `{"session", "created", "used", "archived"}` (a session somebody works in is used now) — last: it is what makes the folder an archived session, and it is what `archived_rows()` lists. The directory is `archive/` of the app dir (`ARCHIVE_DIR`, next to `users/`). The clients are disconnected as for a deletion, then the files are moved in a worker thread (a folder that goes to another disk is copied: the event loop is not held); if anything fails, whatever was moved is moved back, the folders made for the archive are removed, and the session stays where it was. A session whose id is in the archive already is not archived over it (checked before anybody is disconnected).
- **Archive view and Restore.** The switch `Archive` (`changed` of the unit, `true` / `false`) is answered with the panel in the other mode: the table `Archived sessions` of `Session | Last used | Archived`, the commands `Close`, `Restore`, `Refresh`, the most recently archived first. `Restore` (one or several marked rows; none: a warning) calls `restore_session()`: the files go back to `users/` and `<upload_dir>/<id>` (the `upload_dir` of the config as it is now), the session is listed again with the dates it had, `archive/<id>` is removed. It never replaces: a session of that id in the app — a saved state, a folder, a record of the registry, a live user — is an error (`... exists already`), and nothing is moved. A failure puts everything back into the archive. The result is told (`Restored: <ids>`, `info`; what failed, `error`) and the archive view stays. The basket of the archive asks `Delete <the archived session|N archived sessions> for good?` (`Cancel`, `Delete`) and removes `archive/<id>` (`delete_archived()`).
- **Registry.** `unisi/sessions.py`: `session_registry` tracks the live sessions in memory and records a session in `users/sessions.json` (`created`, `used`) when its last client leaves — only if it has a footprint (saved state or working folder) or was made in the panel, so anonymous visits do not pile up. Sessions saved before the registry existed are listed from `users/*.db` with the dates of the file (the creation date is `None` where the file system keeps none). `open_session()`, `delete_session()`, `archive_session()` and `restore_session()` are what the panel does with it.
- **What the panel does not touch.** Its messages are private to the administrator: not reflected to the other users of a shared session, not recorded by the autotest recorder, and a password typed into a `type='password'` field is kept out of `user.last_message`.

Without a password the panel is open to anyone who can reach the server; set `admin` in production, and serve the app over HTTPS. With `config.screens` (§24) there is no panel without a password: `admin = None` is `False` there.

## 23. Agent API (MCP)

`config.mcp = True` adds `/mcp` (`unisi/mcp.py`): an MCP server for AI agents on the same machine (local
connections only) — the Unified Remote API for agents. Transport: MCP Streamable HTTP, one JSON-RPC message per
`POST` with a JSON answer (no SSE stream: `GET` answers 405); `initialize`, `ping`, `tools/list`, `tools/call`,
notifications (202); any other method (e.g. `server/discover`, which Claude Code asks first) is "Method not found".

```
claude mcp add --transport http app 'http://localhost:8000/mcp?session=<id>'
```

- **Session.** `?session=<id>` (or `config.session`). An agent works in a live session as one more view of it: a
  tool runs in the context of the session's (first) user; the units it changes reach every view of the session at
  once (each view gets those of its current screen), and so does a handler's answer (a message, a dialog). What a
  person changes, the agent reads at its next call. A saved session nobody is connected to is resumed for the agent
  without a page; a page that later connects to that session takes that user over — no second user of the session.
- **General tools** (the session's user is not a parameter the agent gives):

  | Tool | What it does |
  | --- | --- |
  | `ui_screens()` | the screens: `name`, `current` (the one the person sees) |
  | `ui_view(screen='')` | the units of a screen at a glance: blocks with their units (name, type, value; a text longer than 200 characters by its size, a table by its headers, row count and selection); a dialog open in the session first. It does not switch the person's screen |
  | `ui_get(unit, screen='')` | a unit whole, as a page gets it |
  | `ui_set(unit, value, screen='')` | a value entered as a person would: the unit's `changed` handler runs. Answer: `{answer, changed}` — what the handler answered and the names of the changed units |
  | `ui_push(button, screen='')` | a button pressed as a person would (the toolbar's too); answer as `ui_set`. A dialog it opens is the session's |
  | `ui_dialog(command=None)` | the open dialog answered (`None` — closed without a command, as by Esc); the person's views close it |
  | `code_hold(on)` | the agent's hold of hot reload while it edits the app's files (below) |

  A unit is found by its name — in the open dialog first, then in the screen's blocks, then in the toolbar. A block and
  a unit in it may share a name: the tools take the unit. A block (a dialog) by its name alone — `ui_get` gives it
  whole; `ui_set` and `ui_push` refuse it: a block takes no value.

- **App tools.** `tools = [fn, ...]` in a screen module: functions of that user's module instance, like handlers
  (`user` is theirs). The input schema comes from the parameter hints — the types of `Q` (§15); no hint — any JSON
  value; a parameter with a default is optional. The description is the docstring. The result (any JSON-serializable
  value) goes to the agent as compact JSON with the letters themselves; an exception is answered `isError` with its
  type and text. A screen that declares `tools` is loaded (not shown, `prepare()` not run) when the agent lists or
  calls them, so a tool must not rely on its screen's `prepare()`.
- **Holding hot reload.** `unisi.hold_reload(on)` counts holds: while there is one, changed files wait; the last
  release replays each of them once; a deleted one waits too (git checkout or stash replaces a file by unlink + create):
  at the release a file that is back is a changed one, a file still gone a deleted one. An agent holds it (`code_hold`) while it edits several files in a row, a long
  background job while it runs — a half-edited module must not reload what the job is using.

Tests: `tests/mcp/test_mcp.py`, `tests/modules/test_reloader_deps.py` (holding).

## 24. An App for Strangers (`config.screens`)

```python
screens = ['Order', 'Gallery']      # what a stranger sees
admin = 'a long secret'             # or False: no panel
session = 'a long random id'        # optional: the session of the owner, with all the screens
share = True                        # an unknown ?session= is refused, not created
# mcp, hot_reload: leave them off
```

The sources of an app are never served: HTTP gives the files of the web client, `upload_dir` and `public_dirs`. With `screens` the rest of the ways to them, and to the files of the other sessions, are closed too. Without it nothing below is in force but the last item.

- **Screens.** A stranger has the named screens only: another one is not in the menu, is not opened by `?screen=`, `["root"]`, the voice or `user.set_screen()` of a handler, and is not loaded for his session. All the screens are open to the administrator — the connection the password of the panel was entered in (§22) — and to the session of `config.session`. The check is of the view, not of the session (`User.may_open`): the administrator who goes to the session of a stranger opens any screen there, the stranger does not follow him.
- **`config.session` is a key.** A page without `?session=` gets a session of its own, not this one, as it does without `screens`; the owner comes with `?session=<id>`.
- **Files.** `/<upload_dir>/<id>/...` is served to who knows the id of the session: it is the key to its files as to the session itself. Everything else in `upload_dir` — its own files, the folders that are no sessions — and any folder is 404. A folder for all is named in `public_dirs` (`['web/pictures']` is `/web/pictures/...`). So `user.dir` must hold nothing its user may not have: logs, reports, prompts in the metadata of a video.
- **Uploads.** `POST /?session=<id>` of a live session (else 403), up to `upload_limit` (else 413), into `user.uploads` — `<upload_dir>/<id>/upload` — instead of `upload_dir` itself. The handler gets that path, as before.
- **Messages.** A unit takes the events a client sends (`CLIENT_EVENTS` in `users.py`) and those the app has a handler for; no other method or attribute of it is called or set. The path a `changed` of `UploadButton`, `CameraButton` or `Chat` brings has to be a file of `user.uploads`: a handler that copies what it is told to would have given away `config.py`. A path typed into an `Edit` is an ordinary text: do not open it.
- **Attributes.** All the attributes of a unit whose names do not start with `_` go to the client.
- **Session ids** are always made with `secrets`, and one that is a path (`../x`) or the session of the autotests is refused, whatever the settings.

**Pages of other sites.** A site the user has open in another tab can reach an app on his computer: it could read the screens and press the buttons in his name. Chrome asks the user first, Firefox (147) does not. So `/ws`, `/mcp` and an upload (`POST /`) answer 403 when the host name in the header `Origin` is not that of `Host` (or of `X-Forwarded-Host`); `localhost`, `127.0.0.1` and `::1` are one name, the port does not matter. A program that is no browser sends no `Origin` and is let in. This works without `screens` as well. Behind a proxy that passes neither of these headers the app refuses its own pages: the page does not get its screen, and the log says what to put into `origins` of `config.py`. Better let the proxy pass the name (`proxy_set_header Host $host;` in nginx). The check does not help against DNS rebinding, when the name of a foreign site leads to the address of the app: then both headers have that name. An app that must be safe from that has a password of its own, or a proxy that serves its name only.

Outside UNISI: serve the app over HTTPS behind a reverse proxy, with the port of UNISI closed from outside, and limit the connections there (`limit_conn`, `limit_req` of nginx). `/mcp` takes local connections only, and behind a proxy on the same machine all of them are local: keep `mcp` off, or close `/mcp` in the proxy. And whoever can read the disk of the server reads the sources: the surest way is not to put there the screens strangers do not need.

## 25. Collaborative Voice: People in One Session Talk

With `config.share` the toolbar shows a button with the number of the people as soon as two or more are connected to the session
(ten at most; the pages of one browser are one person). Nothing is to be written in the app for it.

- Whoever presses it is heard by all the others at once, on any screen. Their button blinks with a red outline, and they
  press it to answer: the microphone is only ever turned on by its owner. Another press turns it off; Voice Mate, which would take
  the talk for commands, stops when the microphone of the talk is turned on.
- The sound goes from browser to browser (WebRTC), the server only introduces them, on a connection of its own (protocol §8): a slow
  handler does not hold the talk up. It goes on when the page changes the screen, and stops when it goes to another session.
- The microphone needs https or `localhost` (§2): a tunnel that gives an https address will do. A browser gives no
  sound to a page in which nothing has been pressed yet: the voice is heard from the first click, and the page says so.
- Browsers in different networks find each other by a STUN server (`ice_servers`). Behind some routers and mobile networks that is not
  enough: the one who talks and the one who should hear are told so, and the app needs a TURN server, which passes the sound on.
