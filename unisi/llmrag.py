# Copyright © 2024 UNISI Tech. All rights reserved.
from __future__ import annotations

from typing import get_type_hints, is_typeddict

import base64, hashlib, json, mimetypes, os, re, types
from typing import Any, Literal, Union, get_args, get_origin

import diskcache
from openai import (AsyncOpenAI as _AsyncOpenAI, BadRequestError as _BadRequestError, RateLimitError as _RateLimitError,
                    APIConnectionError as _APIConnectionError)

from .common import Unishare

# Populated by setup_llmrag(). None until initialised.
_acompletion = None
_client = None          # AsyncOpenAI of config.llm (setup_llmrag): llm_unavailable probes the same endpoint


def _log(message: str, type: str = 'error') -> None:
    """
    Routes through UNISI's own Unishare.message_logger instead of an
    independent, module-local logging.Logger — the same defensive pattern
    already used in db.py's `_logger` closure — so LLM-related messages get
    the same treatment as the rest of the system: routed through the active
    user's session/screen context (via User.log) when one exists, or through
    logging.error/warning/info (per config.logfile) during startup, before
    any user is connected — see server.py's message_logger.

    `type` follows that same convention: 'error' (default), 'warning', or
    anything else treated as 'info'. Note that the *startup* fallback path
    (no user connected yet — true for every call made from setup_llmrag())
    always logs at error level regardless of `type`, by UNISI's own design;
    that's what keeps early messages visible under the default WARNING log
    threshold; it's not something specific to this module.

    Falls back to print() only if Unishare.message_logger isn't callable
    yet, e.g. llmrag used standalone/under test without server.py having
    run — the same fallback-of-a-fallback db.py uses.
    """
    if callable(Unishare.message_logger):
        Unishare.message_logger(message, type)
    else:
        print(f'[{type}] {message}')


# ---------------------------------------------------------------------------
# Query cache
# ---------------------------------------------------------------------------

class QueryCache:
    """
    Persistent LLM response cache backed by diskcache.
    diskcache uses SQLite under the hood: safe for concurrent access,
    supports TTL, and never breaks on special characters in LLM responses.
    """

    def __init__(self, directory: str, ttl: int | None = None) -> None:
        """
        Args:
            directory: path to the cache directory (created automatically).
            ttl: entry lifetime in seconds; None means no expiry.
        """         
        # No size-based eviction: diskcache's default 1 GiB limit silently
        # drops the oldest answers, which callers rely on to reproduce runs.
        self._cache = diskcache.Cache(directory, eviction_policy='none')
        self._ttl = ttl

    def get(self, key: str) -> str | None:
        return self._cache.get(key)

    def set(self, key: str, value: str) -> None:
        self._cache.set(key, value, expire=self._ttl)

    def close(self) -> None:
        self._cache.close()


# ---------------------------------------------------------------------------
# Type helper functions
# ---------------------------------------------------------------------------

_BUILTIN_TYPE_NAMES: dict[type, str] = {
    int: 'integer',
    float: 'number',
    bool: 'boolean',
    str: 'string',
    dict: 'object',
    list: 'array',
}


def python_type_to_json_schema(type_value: Any) -> str:
    """
    Converts a Python type or typing hint to a textual JSON schema description
    for use in system prompts.

    Examples:
        int              → 'integer'
        dict[str, int]   → 'object of string to integer structure.'
        list[str]        → 'array of string '
        {'name': str}    → 'object with {"name": "[Type: string]"} structure'
    """
    if isinstance(type_value, type) and type_value in _BUILTIN_TYPE_NAMES:
        return _BUILTIN_TYPE_NAMES[type_value]

    # Generic aliases (list[str], dict[str, int], ...) are instances of
    # types.GenericAlias, NOT of `type` itself — isinstance(list[str], type)
    # is False. This check used to live inside `if isinstance(type_value,
    # type):`, which made it unreachable for every one of the inputs it was
    # meant to handle (a real, confirmed bug: this function's own examples
    # above didn't match its actual output). get_origin()/get_args() are
    # safe to call on anything, including plain value instances like 42 or
    # 'hello' (they just return None/() for those), so checking origin
    # first, unconditionally, fixes this without disturbing any other case.
    origin = get_origin(type_value)
    if origin is list:
        args = get_args(type_value)
        return f'array of {python_type_to_json_schema(args[0])} ' if args else 'array of string '
    if origin is dict:
        args = get_args(type_value)
        if len(args) == 2:
            return (
                f'object of {python_type_to_json_schema(args[0])}'
                f' to {python_type_to_json_schema(args[1])} structure.'
            )
        return 'object'

    if isinstance(type_value, type):
        return 'string'  # some other type object (a class), not a container we describe specially

    # Value instance, not a type. bool MUST be checked before int: bool is
    # a subclass of int in Python, and isinstance-based `case` patterns
    # match subclasses — so with int checked first, `case bool():` below
    # would never be reached for True/False (another confirmed, now-fixed
    # bug: this branch used to be dead code).
    match type_value:
        case str():
            return 'string'
        case bool():
            return 'boolean'
        case int():
            return 'integer'
        case float():
            return 'number'
        case dict():
            if type_value:
                pairs = ', '.join(
                    f'"{k}": "[Type: {python_type_to_json_schema(v)}]"'
                    for k, v in type_value.items()
                )
                return f'object with {{{pairs}}} structure'
            return 'object'
        case list():
            return 'array'
        case _:
            return 'string'


# Kept as a backward-compatible alias for code that imports jstype directly.
jstype = python_type_to_json_schema


def _is_union_origin(origin: Any) -> bool:
    """
    True for the origin of BOTH union spellings: the legacy typing.Union
    (Union[X, Y], and Optional[X] which is sugar for Union[X, None]), and
    the modern PEP 604 X | Y syntax.

    These are not the same object: get_origin(Union[int, None]) is
    typing.Union, but get_origin(int | None) is types.UnionType — a
    genuinely different object. Code that only checks `origin is Union`
    (as this module's callers used to) silently fails to recognise every
    `X | None` it's given: a confirmed bug, since this project requires
    Python >=3.10 and this very file's own type hints use `X | None`
    throughout. Checking both origins here, once, means every caller gets
    both spellings for free.
    """
    return origin is Union or origin is types.UnionType


def _type_to_schema_dict(type_value: Any) -> dict:
    """
    Internal recursive converter. Unlike python_type_to_json_schema_dict,
    str here ALWAYS becomes {'type': 'string'} — the "free text, no schema"
    sentinel only makes sense at the top-level call (see below).
    """
    if isinstance(type_value, type) and type_value in _BUILTIN_TYPE_NAMES:
        return {'type': _BUILTIN_TYPE_NAMES[type_value]}

    # TypedDict class — top-level or nested (list[SomeTypedDict], a field
    # of another TypedDict). get_type_hints was already imported for this
    # purpose but never wired up: TypedDict classes weren't recognised at
    # all and silently turned into None → {'type': 'string'} in the parent.
    if isinstance(type_value, type) and is_typeddict(type_value):
        hints = get_type_hints(type_value)
        required_keys = getattr(type_value, '__required_keys__', frozenset(hints.keys()))
        properties = {k: _type_to_schema_dict(v) for k, v in hints.items()}
        return {
            'type': 'object',
            'properties': properties,
            'required': sorted(required_keys),
            'additionalProperties': False,
        }

    origin = get_origin(type_value)
    args   = get_args(type_value)

    if origin is list:
        schema: dict = {'type': 'array'}
        if args:
            schema['items'] = _type_to_schema_dict(args[0])
        return schema

    if origin is dict:
        if args and len(args) == 2:
            return {'type': 'object', 'additionalProperties': _type_to_schema_dict(args[1])}
        return {'type': 'object'}

    if _is_union_origin(origin):
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1:
            return _type_to_schema_dict(non_none[0])
        return {'type': 'string'}  # complex union — can't express precisely, but not None either

    # A single-item list literal used AS an example schema:
    # [str] means "array of strings", [{...}] means "array of objects of this shape".
    # This used to fall through every branch above (it's a list INSTANCE, not
    # a list[X] generic alias, and not a dict) all the way to return None,
    # after which the parent set properties[key] = {'type': 'string'} — i.e.
    # a key meant to be an array was requested from the API as a string.
    if isinstance(type_value, list):
        if not type_value:
            return {'type': 'array'}
        return {'type': 'array', 'items': _type_to_schema_dict(type_value[0])}

    if isinstance(type_value, dict) and type_value:
        properties = {k: _type_to_schema_dict(v) for k, v in type_value.items()}
        return {
            'type': 'object',
            'properties': properties,
            'required': sorted(type_value.keys()),
            'additionalProperties': False,
        }

    return {'type': 'string'}  # unknown nested type — conservative fallback


def python_type_to_json_schema_dict(type_value: Any) -> dict | None:
    """
    Converts a Python type / typing hint / dict-schema to a real JSON Schema dict
    suitable for passing as response_format to the OpenAI-compatible API.

    Returns None for plain str (no schema needed — model returns free text).
    Top-level str/'date' -> None: means "free text, no JSON Schema" — which
    is exactly right for simple text questions via Q(prompt) with no second
    argument. Everything else is delegated to _type_to_schema_dict, where str
    inside a container (list[str], a TypedDict field, a dict-literal schema)
    correctly becomes {'type': 'string'} rather than the same None sentinel.

    Examples:
        int                    → {"type": "integer"}
        list[str]              → {"type": "array", "items": {"type": "string"}}
        [str]                  → {"type": "array", "items": {"type": "string"}}
        [{'a': str}]            → {"type": "array", "items": {"type": "object", ...}}
        dict(age=int, city=str)→ {"type": "object",
                                   "properties": {"age": {"type": "integer"},
                                                  "city": {"type": "string"}}}
        SomeTypedDict           → {"type": "object", "properties": {...}, ...}
    """
    if type_value is str or type_value == 'date':
        return None  # free-text answer — no schema
    return _type_to_schema_dict(type_value)


def _type_key(type_value: Any) -> str:
    """
    Stable, deterministic cache-key component for type_value.

    Using repr(type_value) directly is unreliable for dict-literal schemas:
    repr({'a': str, 'b': int}) and repr({'b': int, 'a': str}) differ even
    though the two describe the exact same type, which would cause spurious
    cache misses whenever a schema happens to be rebuilt with fields in a
    different order. It is also blind to TypedDict schema evolution: the
    repr of a TypedDict class is just its qualified name (e.g.
    "<class 'bible_core._SCHEMA'>"), unaffected by adding/removing fields —
    so an old cache entry from before a schema change would keep matching
    the new schema's cache key and be served as if still valid.

    _type_key sidesteps both problems by hashing the canonical JSON Schema
    (via _type_to_schema_dict, keys sorted) instead of the raw type object:
    field order stops mattering, and any actual change to the schema's
    shape changes the resulting string.
    """
    return json.dumps(_type_to_schema_dict(type_value), sort_keys=True, default=str)


def _validate_against_type(value: Any, type_value: Any) -> None:
    """
    Recursively checks that value matches the shape of type_value (the same
    representation accepted by python_type_to_json_schema_dict: builtin types,
    list[X], dict[K,V], Union/Optional, TypedDict, dict-literal {'field': type},
    list-literal [X] "array of this shape"). Raises ValueError with the exact
    path to the first mismatch found.

    Why this is needed on top of response_format: a provider without strict
    schema enforcement (strict=False — true for everyone except gpt-/o1/o3/o4,
    see _call_llm) can return syntactically valid JSON of the wrong shape, e.g.
    {"scenes": "some text describing the scenes"} instead of {"scenes": [...]}.
    json.loads() lets that through without a single error — the JSON parser
    doesn't care about the type, but the calling code does. Q() only caches
    content AFTER this check passes (see below), so a malformed response never
    sits in the cache forever under the same (type_value, prompt) key — which
    would otherwise make a retry from the caller's own retry loop just read
    the same cache entry and never reach the LLM again.
    """
    def _check(v: Any, t: Any, path: str) -> None:
        if t is str or t == 'date':
            if not isinstance(v, str):
                raise ValueError(f"{path}: expected string, got {type(v).__name__}")
            return
        if isinstance(t, type) and t in (int, float, bool):
            # isinstance(True, int) is True in Python — bool is a subclass
            # of int — which would otherwise let a JSON true/false value
            # silently satisfy a field typed as plain `int`. JSON itself
            # treats booleans and numbers as distinct types, so an exact
            # (non-bool) int is required when t is specifically `int`;
            # t is bool / t is float are unaffected (isinstance(True,
            # float) is already False, so that direction was never broken).
            # A `float` field is JSON "number" in the schema, and json.loads
            # gives a whole number (`0`, `5`) as int: an int (not a bool)
            # satisfies it — vidcreator's sound remark failed on `"shift": 0`.
            valid = (isinstance(v, t) or t is float and type(v) is int) and (t is not int or type(v) is not bool)
            if not valid:
                raise ValueError(f"{path}: expected {t.__name__}, got {type(v).__name__}")
            return
        if isinstance(t, type) and is_typeddict(t):
            if not isinstance(v, dict):
                raise ValueError(f"{path}: expected object (TypedDict {t.__name__}), got {type(v).__name__}")
            hints = get_type_hints(t)
            required_keys = getattr(t, '__required_keys__', frozenset(hints.keys()))
            for k in required_keys:
                if k not in v:
                    raise ValueError(f"{path}: missing required field {k!r}")
            for k, sub_t in hints.items():
                if k in v:
                    _check(v[k], sub_t, f"{path}.{k}")
            return

        origin = get_origin(t)
        args   = get_args(t)

        if origin is list:
            if not isinstance(v, list):
                raise ValueError(f"{path}: expected list, got {type(v).__name__}")
            if args:
                for i, item in enumerate(v):
                    _check(item, args[0], f"{path}[{i}]")
            return

        if origin is dict:
            if not isinstance(v, dict):
                raise ValueError(f"{path}: expected dict, got {type(v).__name__}")
            if args and len(args) == 2:
                for k, val in v.items():
                    _check(val, args[1], f"{path}.{k}")
            return

        if _is_union_origin(origin):
            non_none = [a for a in args if a is not type(None)]
            if v is None and type(None) in args:
                return
            if len(non_none) == 1:
                _check(v, non_none[0], path)
                return
            return  # complex union — not strictly checked

        if isinstance(t, list):
            if not isinstance(v, list):
                raise ValueError(f"{path}: expected list (array), got {type(v).__name__}")
            if t:
                for i, item in enumerate(v):
                    _check(item, t[0], f"{path}[{i}]")
            return

        if isinstance(t, dict) and t:
            if not isinstance(v, dict):
                raise ValueError(f"{path}: expected object, got {type(v).__name__}")
            for k, sub_t in t.items():
                if k not in v:
                    raise ValueError(f"{path}: missing required field {k!r}")
                _check(v[k], sub_t, f"{path}.{k}")
            return
        # unknown type descriptor — not strictly checked

    _check(value, type_value, "$")


# ---------------------------------------------------------------------------
# Strip non-standard comments from JSON
# ---------------------------------------------------------------------------

def remove_json_comments(json_str: str) -> str:
    """
    Removes // and /* */ comments from a JSON string returned by the LLM.

    This is a string-aware scanner, not a plain regex substitution: a naive
    r'//.*' regex would also strip everything after // found INSIDE a string
    value, e.g. {"website": "https://example.com/page"} would be mangled
    into {"website": "https: — breaking otherwise perfectly valid JSON that
    simply happens to contain a URL. This scanner tracks whether it is
    currently inside a string literal (respecting \\" escapes) and only
    treats // or /* as a comment start when outside of one.
    """
    result: list[str] = []
    i = 0
    n = len(json_str)
    in_string = False
    while i < n:
        c = json_str[i]
        if in_string:
            result.append(c)
            if c == '\\' and i + 1 < n:
                # Escaped character — copy the next char verbatim too, so an
                # escaped quote \" does not end the string early.
                result.append(json_str[i + 1])
                i += 2
                continue
            if c == '"':
                in_string = False
            i += 1
            continue

        if c == '"':
            in_string = True
            result.append(c)
            i += 1
            continue

        if c == '/' and i + 1 < n and json_str[i + 1] == '/':
            j = json_str.find('\n', i)
            i = j if j != -1 else n
            continue

        if c == '/' and i + 1 < n and json_str[i + 1] == '*':
            j = json_str.find('*/', i + 2)
            i = j + 2 if j != -1 else n
            continue

        result.append(c)
        i += 1
    return ''.join(result)


# Kept as a backward-compatible alias.
remove_comments = remove_json_comments


# ---------------------------------------------------------------------------
# Core: prompt building and LLM invocation
# ---------------------------------------------------------------------------

def _safe_format(prompt: str, format_vars: dict) -> str:
    """
    Substitutes only {key} placeholders whose name is a known key in
    format_vars, leaving any other brace content untouched.

    Unlike str.format_map(), which raises KeyError on ANY unmatched {...}
    and aborts the whole substitution — including otherwise-valid
    placeholders — if the prompt happens to contain literal JSON braces,
    e.g. 'Answer as {"key": "value"}. Name: {name}' would previously fail
    to substitute {name} at all, silently, because format_map choked on
    {"key": "value"} first.
    """
    if not format_vars:
        return prompt
    pattern = re.compile(r'\{(' + '|'.join(re.escape(k) for k in format_vars) + r')\}')
    return pattern.sub(lambda m: str(format_vars[m.group(1)]), prompt)


def _build_prompt(
    prompt: str,
    type_value: Any,
    *,
    extend: bool,
    identity: str,
    format_vars: dict,
) -> str:
    """
    Formats the prompt string and optionally prepends a system prefix.

    Args:
        prompt:      raw prompt string with optional {placeholders}.
        type_value:  expected response type; affects the format instruction.
        extend:      if True, prepend a system prefix with a format instruction.
        identity:    assistant role/persona used in the system prefix.
        format_vars: variables substituted for {key} placeholders whose key
                      name is present in format_vars.

    Returns:
        The fully-built prompt string.

    Note:
        Unlike the original, does NOT read the caller frame via inspect.
        All variables are passed explicitly through **kwargs in Q().
    """
    if format_vars:
        prompt = _safe_format(prompt, format_vars)

    if extend and type_value is not None:
        if type_value == 'date':
            # date has no JSON Schema equivalent — keep the text hint
            prompt = f' Output STRONGLY in format dd/mm/yyyy string. DO NOT OUTPUT ANY COMMENTARY.' + prompt
        elif type_value is not str:
            # Schema is enforced via response_format at the API level.
            # Only tell the model NOT to add commentary; no need to describe the schema.
            prompt = ' DO NOT OUTPUT ANY COMMENTARY. Output only the requested data.' + prompt
        prompt = identity + prompt

    return prompt


# Learned, process-lifetime memory of request parameters a given model has
# rejected with a 400: {model_id: {'temperature', 'strict'}}. Populated the
# first time a model rejects a parameter _call_llm adds on its own — every
# later call for that model skips straight past the doomed first attempt
# instead of re-discovering the same rejection every time.
#
# Two real, observed causes this recovers from:
#   - Reasoning models (OpenAI's o1/o3/o4 line, the GPT-5.x line, and
#     presumably whatever follows them) fix `temperature` at their own
#     default and reject any other value with a 400.
#   - Some non-OpenAI providers reject `strict: true` in response_format
#     outright instead of silently ignoring it.
# Neither is reliably predictable from the model *name* alone — that's what
# the old `model.startswith(('gpt-', 'o1', 'o3', 'o4'))` check tried to do,
# and it silently stopped working the moment a model was routed through a
# prefixing gateway such as OpenRouter (e.g. 'openai/gpt-5.6-luna' doesn't
# start with 'gpt-', so the intended OpenAI model was treated as if it
# weren't one). Learning directly from the API's own rejection generalises
# correctly to any current or future model/provider instead of requiring a
# maintained name list that's always one release behind.
_incompatible_params: dict[str, set[str]] = {}


def _rejected_param(exc: _BadRequestError) -> str | None:
    """
    Given a 400 raised by the OpenAI client, returns the request parameter
    the API rejected (e.g. 'temperature'), or None if this doesn't look
    like a recoverable "this parameter/value isn't supported by this
    model" error.

    The openai SDK already unwraps the provider's {"error": {...}} response
    body and exposes the inner fields as exc.param / exc.code / exc.message
    (see openai._client._make_status_error) — this works whether the 400
    came from OpenAI directly or from an OpenAI-compatible gateway like
    OpenRouter, as long as the gateway echoes the same error shape, which
    is the de facto standard for "OpenAI-compatible" APIs.

    `param` alone isn't a safe enough signal to act on: a malformed schema
    can also produce a param-bearing 400, for a completely unrelated reason
    that we want surfaced, not silently retried away. `code`/`message` must
    additionally confirm this is really an "unsupported" class error before
    the caller treats it as something it knows how to fix.
    """
    code = (getattr(exc, 'code', None) or '').lower()
    message = (getattr(exc, 'message', None) or str(exc)).lower()
    # Some gateways (openai-api-server-via-codex) leave param empty and name it
    # only in the message: "Unsupported parameter: temperature".
    param = getattr(exc, 'param', None)
    if not param and (m := re.search(r"unsupported parameter: '?([\w.]+)", message)):
        param = m.group(1)
    if not param:
        return None
    if code in ('unsupported_value', 'unsupported_parameter') or 'support' in message:
        return param
    return None


# ---------------------------------------------------------------------------
# Image input normalisation
# ---------------------------------------------------------------------------

# One image, in any of the forms Q()/Qx() accept via their `images` param.
ImageInput = Union[str, bytes, bytearray, dict]
# What Q()/Qx()'s `images` parameter itself accepts: one image, several, or
# none — None is the default, so existing calls are completely unaffected.
ImagesInput = Union[ImageInput, list[ImageInput], None]
ImageDetail = Literal['low', 'high', 'auto']

# Signature bytes -> MIME type, checked in order against the start of the
# data. WEBP needs a second check (bytes 8:12 == b'WEBP') since its container
# is the generic RIFF format also used by e.g. WAV, so the 4-byte RIFF magic
# alone is not a safe-enough signature on its own.
_IMAGE_SIGNATURES: list[tuple[bytes, str]] = [
    (b'\x89PNG\r\n\x1a\n', 'image/png'),
    (b'\xff\xd8\xff', 'image/jpeg'),
    (b'GIF87a', 'image/gif'),
    (b'GIF89a', 'image/gif'),
    (b'BM', 'image/bmp'),
]


def _sniff_image_mime(data: bytes, fallback: str = 'image/png') -> str:
    """
    Best-effort MIME type detection from the first bytes of raw image data —
    used when a caller hands Q()/Qx() bytes directly, with no filename to
    infer a type from. Falls back to image/png (a real MIME type every
    provider accepts) rather than raising: guessing wrong only costs a
    little decode accuracy on the provider side, while refusing to guess
    would block every raw-bytes image outright.
    """
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'image/webp'
    for signature, mime in _IMAGE_SIGNATURES:
        if data.startswith(signature):
            return mime
    return fallback


def _bytes_to_data_uri(data: bytes | bytearray, mime: str | None = None) -> str:
    data = bytes(data)
    mime = mime or _sniff_image_mime(data)
    encoded = base64.b64encode(data).decode('ascii')
    return f'data:{mime};base64,{encoded}'


def _file_to_data_uri(path: str) -> str:
    """
    Reads a local image file and encodes it as a base64 data: URI. Raises
    rather than silently skipping a missing file: the caller explicitly
    asked for this image to be sent, so a silent no-op would just make the
    model answer a question it was never actually shown the picture for.
    """
    if not os.path.isfile(path):
        raise FileNotFoundError(f'Q()/Qx() images: file not found: {path!r}')
    mime, _ = mimetypes.guess_type(path)
    with open(path, 'rb') as file:
        data = file.read()
    return _bytes_to_data_uri(data, mime)


def _image_content_part(image: ImageInput) -> dict:
    """
    Normalises one image (any form accepted by Q()/Qx()'s `images` param)
    into an OpenAI-compatible `image_url` content part — the format
    understood by every provider _call_llm talks to, since all of them
    (openai, groq, google/gemini, mistral, xai, and any 'host' endpoint)
    are reached through the same OpenAI-compatible AsyncOpenAI client; see
    setup_llmrag.

    Accepted forms:
        'http://...' / 'https://...' — passed straight through as a remote
            URL; the provider fetches it, nothing is downloaded locally.
        'data:image/...;base64,...'  — passed straight through as-is.
        any other str                — treated as a local file path, read
                                        and base64-encoded automatically.
        bytes / bytearray            — base64-encoded automatically, with
                                        the MIME type sniffed from content.
        dict                         — full manual control. Either a
                                        ready-made content part,
                                        {'type': 'image_url', 'image_url': {...}},
                                        passed through unchanged; or one of
                                        {'url': '...'}, {'path': '...'},
                                        {'data': b'...', 'mime': 'image/png'},
                                        each optionally with a
                                        'detail': 'low' | 'high' | 'auto' key.
    """
    if isinstance(image, dict):
        if image.get('type') == 'image_url':
            return image  # already a fully-formed content part — pass through

        if 'url' in image:
            url = image['url']
        elif 'path' in image:
            url = _file_to_data_uri(image['path'])
        elif 'data' in image:
            url = _bytes_to_data_uri(image['data'], image.get('mime'))
        else:
            raise ValueError(
                "Q()/Qx() image dict must contain one of 'url', 'path', or 'data' "
                f'(got keys: {sorted(image.keys())}).'
            )

        image_url: dict = {'url': url}
        if detail := image.get('detail'):
            image_url['detail'] = detail
        return {'type': 'image_url', 'image_url': image_url}

    if isinstance(image, (bytes, bytearray)):
        return {'type': 'image_url', 'image_url': {'url': _bytes_to_data_uri(image)}}

    if isinstance(image, str):
        url = image if image.startswith(('http://', 'https://', 'data:')) else _file_to_data_uri(image)
        return {'type': 'image_url', 'image_url': {'url': url}}

    raise TypeError(
        f'Q()/Qx() images: unsupported image type {type(image).__name__!r} — '
        'expected str (URL, data URI, or file path), bytes, or dict.'
    )


def _build_message_content(prompt: str, images: ImagesInput) -> str | list[dict]:
    """
    Builds the `content` value of the single user message _call_llm sends.

    Returns the plain prompt string, completely unchanged, when there are
    no images — so the wire format of every existing non-image call stays
    byte-for-byte identical to before this feature existed. Only switches
    to the multi-part list form (one text part + one image_url part per
    image) once at least one image is actually supplied.
    """
    if not images:
        return prompt
    items = images if isinstance(images, list) else [images]
    parts: list[dict] = [{'type': 'text', 'text': prompt}]
    parts.extend(_image_content_part(image) for image in items if image is not None)
    return parts


def _images_cache_key(images: ImagesInput) -> str:
    """
    Stable, compact string fingerprinting `images` for Q()'s cache key.
    Raw bytes and data: URIs are hashed rather than inlined — a data: URI
    for even a small photo can be hundreds of KB of base64, and stuffing
    that verbatim into a diskcache key on every call would be wasteful.
    Short strings (plain URLs, file paths) are used as-is, which also keeps
    the cache key human-readable for debugging in the common case.
    """
    def fingerprint(image: ImageInput) -> str:
        if isinstance(image, (bytes, bytearray)):
            return hashlib.sha256(image).hexdigest()
        if isinstance(image, dict):
            data = image.get('data')
            if isinstance(data, (bytes, bytearray)):
                image = {**image, 'data': hashlib.sha256(data).hexdigest()}
            return json.dumps(image, sort_keys=True, default=str)
        text = str(image)
        return hashlib.sha256(text.encode('utf-8', 'ignore')).hexdigest() if len(text) > 200 else text

    items = images if isinstance(images, list) else [images]
    return '|'.join(fingerprint(image) for image in items if image is not None)


_REASONING_UNSET = object()


def _resolve_llm(model: str | None = None, reasoning: Any = _REASONING_UNSET) -> tuple[str, Any, dict | None]:
    """
    Effective (model, reasoning, extra_body) for one call.

    model:     None -> Unishare.llm_model (config.llm). Any other string is
               sent as-is to the SAME configured endpoint/client — it must be
               a model that endpoint serves (e.g. another OpenRouter model id).
    reasoning: not passed / None -> Unishare.llm_reasoning (config.reasoning).
               A string ('low', 'medium', 'high', 'none', ...) -> sent as the
               reasoning effort. False or '' -> the reasoning parameter is not
               sent at all (provider default), even if config sets one.
    """
    eff_model = model or Unishare.llm_model or ''
    if reasoning is _REASONING_UNSET or reasoning is None:
        eff_reasoning = getattr(Unishare, 'llm_reasoning', None)
    else:
        eff_reasoning = reasoning or None          # False / '' -> do not send
    extra = dict(getattr(Unishare, 'llm_extra_body', None) or {})
    extra.pop('reasoning', None)
    if eff_reasoning:
        # No 'enabled': OpenRouter infers it from effort, and the Codex
        # backend (Responses API) rejects it as an unknown parameter.
        extra['reasoning'] = {'effort': eff_reasoning}
    return eff_model, eff_reasoning, (extra or None)


async def _call_llm(
    prompt: str,
    type_value: Any = str,
    images: ImagesInput = None,
    *,
    model: str | None = None,
    extra_body: Any = _REASONING_UNSET,
    system: str | None = None,
    wait: bool = True,
) -> str:
    """
    Invokes the LLM via AsyncOpenAI (OpenAI-compatible endpoint).

    Passes a proper JSON Schema via response_format when type_value is
    not str, so the model is constrained at the API level — no need to
    describe the schema in the prompt text.

    No caching here — see Q(). Caching a raw response before it has been
    parsed and shape-validated would let a malformed answer (syntactically
    valid JSON of the wrong shape, or free text instead of JSON) get stuck
    in the cache under (type_value, prompt) forever, making every future
    call — including retries from the caller's own retry loop — replay the
    same bad answer instead of ever reaching the LLM again.

    Some models 400 on parameters this function adds on its own initiative
    — reasoning models fixing `temperature`, some providers rejecting
    `strict: true` in response_format. Rather than guessing which models
    these are from their name (see _incompatible_params for why that's
    fragile), a rejection is caught, the offending value is dropped, the
    model is remembered for next time, and the call is retried — up to
    twice (temperature, then strict), since a model could in principle
    reject both. Any other error — auth, a genuinely malformed request — is
    never caught here and propagates normally.

    A 429 (rate or usage limit) or an unreachable endpoint (APIConnectionError,
    timeouts included — after the openai client's own retries) goes to the app's
    hook, if it set one: `Unishare.llm_limit = async (exc, retry) -> what retry() returned`,
    where retry() resends this same request. The hook may wait it out (e.g. a
    subscription's usage window, a local proxy being restarted), calling retry()
    as its probe; what it returns is the response, what it raises is this call's
    error. No hook — the error propagates as before. wait=False skips the hook:
    Q() tries the model's stand-in first (see Q's `fallback`).

    model / extra_body: per-call overrides, normally resolved by Q() via
    _resolve_llm. Omitted -> the config-level Unishare.llm_model /
    Unishare.llm_extra_body (behaviour before per-call overrides existed).

    system: optional system message sent before the user message (see Q()).

    images: optional, see Q()'s `images` parameter for the accepted forms.
    Turned into extra `image_url` content parts on the same user message
    via _build_message_content — the message stays plain text (unchanged
    wire format) whenever images is empty. A model/provider that doesn't
    support image input will reject the request with its own 400; that is
    *not* recovered from the way the temperature/strict quirks above are,
    since "this model can't see images" is a real error the caller should
    find out about, not something to silently paper over.
    """
    if _acompletion is None:
        raise RuntimeError('LLM not initialised — call setup_llmrag() first')

    model = model or Unishare.llm_model or ''
    blocked = _incompatible_params.get(model, set())

    schema = python_type_to_json_schema_dict(type_value)
    kwargs: dict = dict(
        model=model,
        messages=([{'role': 'system', 'content': system}] if system else [])
                 + [{'role': 'user', 'content': _build_message_content(prompt, images)}],
    )
    if 'temperature' not in blocked:
        kwargs['temperature'] = getattr(Unishare, 'llm_temperature', 0.0)

    if schema is not None:
        # Native JSON Schema enforcement — much more reliable than prompt
        # hints, and gives 100% schema adherence on models that honour it.
        # Requested by default (config.strict_schema, default True) rather
        # than guessed from the model name — see the module-level note on
        # _incompatible_params for why that guess broke under OpenRouter.
        # Providers that actually reject strict=True are learned below,
        # the same way as the temperature case.
        want_strict = getattr(Unishare, 'llm_strict_schema', True) and 'strict' not in blocked
        kwargs['response_format'] = {
            'type': 'json_schema',
            'json_schema': {
                'name': 'response',
                'schema': schema,
                'strict': want_strict,
            },
        }
    # extra_body not passed -> config-level Unishare.llm_extra_body (behaviour
    # before per-call overrides existed); Q() always passes the resolved one.
    extra = getattr(Unishare, 'llm_extra_body', None) if extra_body is _REASONING_UNSET else extra_body
    if extra:
        kwargs['extra_body'] = extra

    attempts_left = 2  # at most two recoveries: temperature, then strict
    while True:
        try:
            response = await _acompletion(**kwargs)
            return response.choices[0].message.content
        except (_RateLimitError, _APIConnectionError) as exc:
            if not wait or (hook := getattr(Unishare, 'llm_limit', None)) is None:
                raise
            return (await hook(exc, lambda: _acompletion(**kwargs))).choices[0].message.content
        except _BadRequestError as exc:
            param = _rejected_param(exc)
            fix_key = None
            if attempts_left > 0:
                if param == 'temperature' and 'temperature' in kwargs:
                    fix_key = 'temperature'
                    del kwargs['temperature']
                elif (
                    param
                    and 'response_format' in kwargs
                    and kwargs['response_format']['json_schema']['strict']
                    and any(s in param for s in ('strict', 'response_format', 'json_schema'))
                ):
                    fix_key = 'strict'
                    kwargs['response_format']['json_schema']['strict'] = False

            if fix_key is None:
                raise

            attempts_left -= 1
            _incompatible_params.setdefault(model, set()).add(fix_key)
            _log(
                f'Model {model!r} rejected {param!r} — retrying without it; '
                'future calls to this model will skip it automatically.',
                'warning',
            )


def _parse_response(content: str, type_value: Any) -> Any:
    """
    Parses and validates the LLM response content.

    If type_value is str or 'date', returns the string as-is.
    Otherwise attempts JSON parsing, then validates the parsed value against
    type_value via _validate_against_type — catching not just invalid JSON
    but syntactically valid JSON of the wrong shape (e.g. a string where an
    array was expected), which json.loads() alone would not reject.
    """
    # Strip code-block markers that LLMs sometimes include
    cleaned = content.strip().strip('`')
    if cleaned.startswith('json'):
        cleaned = cleaned[4:]

    if type_value in (str, 'date'):
        return cleaned

    clean_json = remove_json_comments(cleaned)
    try:
        parsed = json.loads(clean_json)
    except json.JSONDecodeError:
        raise ValueError(f'Invalid JSON from LLM:\n{cleaned}')

    _validate_against_type(parsed, type_value)
    return parsed


# ---------------------------------------------------------------------------
# Public API: Q() and Qx()
# ---------------------------------------------------------------------------

_DEFAULT_IDENTITY = 'You are an intelligent and extremely smart assistant.'


async def Q(
    str_prompt: str,
    type_value: Any = str,
    blank: bool = True,
    extend: bool = True,
    format: bool = True,  # noqa: A002  (kept for compatibility)
    images: ImagesInput = None,
    *,
    model: str | None = None,
    reasoning: Any = None,
    system: str | None = None,
    fallback: str | None = None,
    fallback_reasoning: Any = None,
    **format_vars,
) -> Any:
    """
    Args:
        str_prompt:  query string with optional {placeholders}.
        type_value:  expected response type (str, int, list[str], dict, etc.).
                     Used to build the format instruction and validate the result.
        blank:       reserved for compatibility (unused).
        extend:      if True, prepend a system prompt with a format instruction.
        format:      if True and the string contains { }, substitute variables
                     from **format_vars.
        images:      optional image(s) for vision-capable models — a single
                     image or a list of images, or None (default) to send no
                     image at all, exactly as before this parameter existed.
                     Each image is one of:
                       - 'http://...' / 'https://...'  — passed straight
                         through as a remote URL.
                       - 'data:image/...;base64,...'   — passed straight
                         through as-is.
                       - any other str                 — treated as a local
                         file path, read and base64-encoded automatically.
                       - bytes / bytearray              — base64-encoded
                         automatically, MIME type sniffed from the content.
                       - a dict for full manual control: {'url': ...},
                         {'path': ...}, or {'data': b'...', 'mime': '...'},
                         each optionally with 'detail': 'low'|'high'|'auto';
                         or an already-built
                         {'type': 'image_url', 'image_url': {...}} part,
                         passed through unchanged.
                     Whether the request actually succeeds still depends on
                     the configured model supporting image input — Q() does
                     not check that in advance, the provider's own error
                     surfaces normally if it doesn't.
        model:       optional per-call model override (keyword-only). None
                     (default) -> the model from config.llm. Sent to the SAME
                     configured endpoint, so it must be a model that endpoint
                     serves (e.g. another OpenRouter id).
        reasoning:   optional per-call reasoning-effort override (keyword-only).
                     None (default) -> config.reasoning. A string ('low',
                     'medium', 'high', 'none', ...) is sent as the effort;
                     False or '' -> no reasoning parameter is sent at all.
                     Note: `model` and `reasoning` are therefore NOT available
                     as {model}/{reasoning} placeholders in str_prompt.
        system:      optional system message (keyword-only), sent as-is
                     before the prompt — e.g. long rules shared by many calls,
                     which providers with prompt caching (Claude) then read
                     from their cache. None (default) sends no system message
                     and keeps the request and cache key unchanged. Not a
                     {system} placeholder either.
        fallback:    optional stand-in model (keyword-only) — e.g. one of
                     another subscription — for while the endpoint can't serve
                     the model (429, no connection). None (default) ->
                     config.llm_fallback's stand-in of the model, if any. See
                     the Note. Not a {fallback} placeholder either.
        fallback_reasoning:
                     the stand-in's reasoning effort (keyword-only), as
                     `reasoning`: effort scales of different providers don't
                     match. None (default) -> the same as the model's. Not a
                     {fallback_reasoning} placeholder either.
        **format_vars:
                     named variables for substitution into str_prompt.
                     Unlike the original, ONLY explicitly passed values;
                     no reading of local variables from the calling frame.

    Example::

        # Explicit variable passing (recommended)
        result = await Q("Capital of {country}?", str, country=country)

        # No substitution
        result = await Q("What is Python?")

        # Structured response
        info = await Q("Details about {name}", dict(age=int, city=str), name=name)

        # Per-call overrides: cheaper reasoning, or another model on the same endpoint
        tags = await Q(prompt, reasoning='low')
        draft = await Q(prompt, model='openai/gpt-6-luna-mini', reasoning='high')

        # With an image — local file, URL, and raw bytes all work the same way
        caption = await Q("Describe this photo.", str, images="photo.jpg")
        diff = await Q("What changed between these?", list[str], images=[url_before, url_after])

    Note:
        format_vars['identity'] overrides the assistant role when extend=True.
        Caching (Unishare.llm_cache, if configured) happens HERE, after
        _parse_response succeeds — not inside _call_llm. A malformed answer
        (invalid JSON, or valid JSON of the wrong shape) is never cached, so
        the next call — including a retry from the caller's own retry loop —
        reaches the LLM again instead of replaying the same bad answer.
        The cache key always includes the EFFECTIVE model and reasoning
        effort (overrides or config), so a different model/effort is never
        served another one's cached answer. Entries written before this was
        added (key without model/reasoning) are therefore not hit any more —
        a one-time re-query, deliberately: they cannot be attributed to a
        model. The model is keyed WITHOUT its provider prefix ('openai/gpt-x'
        through OpenRouter and 'gpt-x' through a direct endpoint are the same
        model): switching the endpoint in config.py keeps the cache.
        `images` and `system` are folded in only when actually passed.
        A model the endpoint can't serve now (429, no connection) with a stand-in
        (`fallback`): the stand-in answers the same request, its answer is cached
        under the stand-in's name and stays the answer to that request — the model,
        back again, is not asked it anew (a check repeated on each run keeps its
        verdict). Both out — the llm_limit hook; its probe asks the model first,
        then the stand-in: whichever is back first answers.
    """
    identity = format_vars.pop('identity', _DEFAULT_IDENTITY)

    effective_format_vars = format_vars if format else {}

    final_prompt = _build_prompt(
        str_prompt,
        type_value,
        extend=extend,
        identity=identity,
        format_vars=effective_format_vars,
    )

    # (model, effort, extra_body): the model, then its stand-in — while the endpoint can't serve the model
    models = [_resolve_llm(model, reasoning)]
    if spare := fallback or (getattr(Unishare, 'llm_fallback', None) or {}).get(models[0][0]):
        models.append(_resolve_llm(spare, reasoning if fallback_reasoning is None else fallback_reasoning))

    cache: QueryCache | None = Unishare.llm_cache
    # Images and system are appended rather than always-present, so a call
    # without them keeps the exact cache key it always had — see the Note above.
    tail = (f':img:{_images_cache_key(images)}' if images else '') + (f':sys:{system}' if system else '')
    key_for = lambda m, effort: f'{_type_key(type_value)}:{final_prompt}:llm:{m.rsplit("/", 1)[-1]}:{effort or "-"}{tail}'

    if cache is not None:
        # The stand-in's answer (given while the model was out, with its effort) is the answer to this
        # request too. Then the same request answered by a model this one replaced (config.llm_cache_fallback),
        # with the model's reasoning effort: reused, not re-asked — a model switch would
        # otherwise re-ask every check an app repeats on each run and get other answers.
        # Read only: the answer is not copied under this model's key.
        keys = [key_for(m, effort) for m, effort, _ in models] + [
            key_for(m, models[0][1]) for m in getattr(Unishare, 'llm_cache_fallback', None) or ()]
        cached = next((c for key in keys if (c := cache.get(key)) is not None), None)
        if cached is not None:
            try:
                # Normal path: this content already passed _parse_response
                # when it was written (see below), so this is just re-parsing
                # the same valid JSON again.
                return _parse_response(cached, type_value)
            except ValueError:
                # The cache holds an entry that fails validation — e.g. one
                # written BEFORE this fix, back when malformed responses were
                # still cached, or any other corrupted entry. Without this
                # except, a cache reader gets stuck forever: cache.get()
                # always returns the same bad string, Q() always raises the
                # same exception, and the LLM is NEVER called again — even
                # if the caller wrapped Q() in a proper retry loop of its own.
                # Treat this as a cache miss and go to the LLM fresh.
                pass

    async def ask() -> tuple[str, str]:
        """(cache key, answer) of the first of models the endpoint serves now; all out — the last
        one's error. A lone model waits in the llm_limit hook inside _call_llm, as always."""
        for i, (m, effort, extra) in enumerate(models, 1):
            try:
                return key_for(m, effort), await _call_llm(final_prompt, type_value, images=images, model=m,
                                                           extra_body=extra, system=system, wait=len(models) == 1)
            except (_RateLimitError, _APIConnectionError):
                if i == len(models):
                    raise

    try:
        answered, content = await ask()
    except (_RateLimitError, _APIConnectionError) as exc:
        # The model and its stand-in are both out (usage limits, no connection): the hook
        # waits — its probe asks the model first, then the stand-in.
        if len(models) == 1 or (hook := getattr(Unishare, 'llm_limit', None)) is None:
            raise
        answered, content = await hook(exc, ask)
    result = _parse_response(content, type_value)  # raises on malformed — never reaches cache.set below

    if cache is not None:
        cache.set(answered, content)

    return result


async def Qx(
    str_prompt: str,
    type_value: Any = str,
    images: ImagesInput = None,
    *,
    model: str | None = None,
    reasoning: Any = None,
    system: str | None = None,
    fallback: str | None = None,
    fallback_reasoning: Any = None,
) -> Any:
    """
    Calls the LLM without any formatting or identity prefix.
    Useful for raw queries where the prompt is already fully formed.

    images: same optional image(s) Q() accepts — see its docstring for the
        full list of accepted forms (URL, data URI, local file path, raw
        bytes, or a manual dict). None (default) sends no image.
    model / reasoning / system / fallback / fallback_reasoning: optional, same as Q().
    """
    return await Q(str_prompt, type_value, format=False, extend=False, images=images, model=model,
                   reasoning=reasoning, system=system, fallback=fallback, fallback_reasoning=fallback_reasoning)


# ---------------------------------------------------------------------------
# LLM provider initialisation
# ---------------------------------------------------------------------------

# Providers that require an environment variable holding the API key.
# litellm looks them up automatically by their standard names.
_PROVIDER_ENV_KEYS: dict[str, str] = {
    'openai':   'OPENAI_API_KEY',
    'groq':     'GROQ_API_KEY',
    'google':   'GOOGLE_API_KEY',
    'gemini':   'GOOGLE_API_KEY',
    'mistral':  'MISTRAL_API_KEY',
    'xai':      'XAI_API_KEY',
}

# Google Gemini: disable all safety filters
_GEMINI_SAFETY_SETTINGS = [
    {'category': 'HARM_CATEGORY_DANGEROUS_CONTENT', 'threshold': 'BLOCK_NONE'},
    {'category': 'HARM_CATEGORY_HARASSMENT', 'threshold': 'BLOCK_NONE'},
    {'category': 'HARM_CATEGORY_HATE_SPEECH', 'threshold': 'BLOCK_NONE'},
    {'category': 'HARM_CATEGORY_SEXUALLY_EXPLICIT', 'threshold': 'BLOCK_NONE'},
]


async def llm_unavailable(timeout: float = 10) -> str | None:
    """
    Why the configured LLM endpoint (config.llm) can't be used right now, for
    a message to the user — or None when it answers. Meant for an app to call
    before a long job (optional: nothing in UNISI calls it), so a stopped
    local proxy is reported up front instead of surfacing as every Q() failing.

    The probe is GET <base_url>/models on the same client Q() uses (same
    address, key, provider): one request, no retries, `timeout` seconds. Any
    failure — refused connection, timeout, an HTTP error such as a wrong key
    — is the reason. No LLM configured (setup_llmrag not run or config.llm
    absent) — that is the reason too.
    """
    if _client is None:
        return 'LLM is not configured (config.llm)'
    try:
        await _client.with_options(max_retries=0, timeout=timeout).models.list()
    except Exception as e:
        return f'LLM service {_client.base_url} is unavailable: {e!r}'
    return None


def setup_llmrag() -> None:
    """
    Initialises the LLM provider from config.llm.

    Reads configuration from the config module (must be on PYTHONPATH or
    in the application's working directory).

    Supported config.llm formats:
        ['host', address]                      - local model, no API key
        ['host', address, api_key_env, model]  - local model with API key
        [provider, model]                      - cloud provider
        [provider, model, address]             - cloud provider with custom base URL

    Supported providers: host, openai, groq, google, gemini, mistral, xai.
    Any OpenAI-compatible endpoint (LM Studio, Ollama, OpenRouter, ...) is
    specified as 'host' — e.g. to route through OpenRouter:
        ['host', 'https://openrouter.ai/api/v1', 'OPENROUTER_API_KEY', 'openai/gpt-5.6-luna']

    Optional config.strict_schema (default True) controls whether structured
    Q() calls request strict JSON Schema enforcement; see _call_llm for how
    a provider that doesn't actually support it (or a model that rejects a
    non-default temperature) is detected and recovered from automatically.

    Optional config.reasoning sets the DEFAULT reasoning effort, stored in
    Unishare.llm_reasoning and sent as extra_body.reasoning; a single call can
    override it (or the model) with Q(..., reasoning=..., model=...).

    After initialisation, Unishare.llm_model holds the default model string
    (e.g. 'groq/llama3-8b-8192') used by every request that doesn't pass
    model=, and all calls go through the AsyncOpenAI client's
    chat.completions.create.
    """
    import config  # module is loaded before config analysis

    if not getattr(config, 'llm', None):
        return

    temperature: float = getattr(config, 'temperature', 0.0)

    # --- Parse config.llm ---
    provider = model = address = api_key_env = ''
    match config.llm:
        case ['host', address]:
            provider = 'host'
        case ['host', address, api_key_env, model]:
            provider = 'host'
        case [p, m, address]:
            provider, model = p, m
        case [p, m]:
            provider, model = p, m
            address = None
        case _:
            _log(f'Invalid config.llm format: {config.llm}')
            return

    provider = provider.lower()

    # --- Reasoning parameters (e.g. for OpenAI o1/o3 models) ---
    extra_body: dict = {}
    if reasoning := getattr(config, 'reasoning', None):
        extra_body['reasoning'] = {'effort': reasoning}

    # --- Provider → AsyncOpenAI client ---
    _PROVIDER_BASE_URL: dict[str, str] = {
        'google': 'https://generativelanguage.googleapis.com/v1beta/openai/',
        'gemini': 'https://generativelanguage.googleapis.com/v1beta/openai/',
        'openai': 'https://api.openai.com/v1/',
        'groq':   'https://api.groq.com/openai/v1/',
        'mistral':'https://api.mistral.ai/v1/',
        'xai':    'https://api.x.ai/v1/',
    }

    if provider == 'host':
        api_key = (os.environ.get(api_key_env) if api_key_env else None) or 'llm-studio'
        base_url = address
        model_id = model or 'local-model'

    elif provider in _PROVIDER_ENV_KEYS:
        api_key = os.environ.get(_PROVIDER_ENV_KEYS[provider], 'no-key')
        base_url = address or _PROVIDER_BASE_URL.get(provider, '')
        model_id = model

        # Note: safety_settings is a native Gemini API parameter and is NOT
        # accepted by the OpenAI-compatible endpoint (/v1beta/openai/).
        # To control safety filters use the native google-genai SDK instead.
    else:
        _log(f'Unknown LLM provider: {provider}')
        return

    global _acompletion, _client
    _client = _AsyncOpenAI(api_key=api_key, base_url=base_url)
    _acompletion = _client.chat.completions.create

    # Store the model identifier and parameters in Unishare
    Unishare.llm_model = model_id  # plain model name, e.g. 'gemini-2.5-pro-preview'
    Unishare.llm_temperature = temperature
    Unishare.llm_extra_body = extra_body or None
    Unishare.llm_reasoning = reasoning or None   # default for Q(reasoning=None)
    # Whether structured Q() calls ask for strict JSON Schema enforcement by
    # default. True unless the caller opts out via config.strict_schema — a
    # provider that actually rejects strict=True is detected and remembered
    # per-model at call time instead (see _call_llm / _incompatible_params).
    Unishare.llm_strict_schema = getattr(config, 'strict_schema', True)

    # --- Cache ---
    if hasattr(config, 'llm_cache'):
        ttl: int | None = getattr(config, 'llm_cache_ttl', None)
        Unishare.llm_cache = QueryCache(config.llm_cache, ttl=ttl)
    # Models whose cached answers stand in for the configured one on the same
    # request (see Q's cache lookup): switching models keeps what was computed.
    Unishare.llm_cache_fallback = list(getattr(config, 'llm_cache_fallback', None) or [])
    # {model: its stand-in} while the endpoint can't serve the model (Q's default `fallback`);
    # pairs may go both ways ({'a': 'b', 'b': 'a'}): a stand-in is never replaced in turn.
    Unishare.llm_fallback = dict(getattr(config, 'llm_fallback', None) or {})


# ---------------------------------------------------------------------------
# High-level helper: extract a property from context
# ---------------------------------------------------------------------------

async def get_property(
    name: str,
    context: str = '',
    type: Any = str,      # noqa: A002  (kept for compatibility)
    options: list[str] | None = None,
) -> Any | None:
    """
    Extracts a specific property from a text context using the LLM.

    Args:
        name:     property name (e.g. 'Date of birth').
        context:  text context to extract the value from.
        type:     expected type of the result.
        options:  list of allowed values, if applicable.

    Returns:
        The extracted value of the requested type, or None on error.
    """
    # Auto-detect date fields by property name
    effective_type = type
    if type is str and re.search(r'date', name, re.IGNORECASE):
        effective_type = 'date'

    limits = (
        f', which possible options are {",".join(options)},'
        if options
        else ''
    )
    prompt = (
        f'Output ONLY explicit value{limits} based on the context. '
        f'Example: Context: Animal: Byrd. Query: Has beak: True. '
        f'Context: {context}. Query: {name}:'
    )
    try:
        # Explicit variable passing instead of the inspect hack
        return await Q(prompt, effective_type, format=False)
    except Exception as exc:
        # _log(), not Unishare.message_logger(exc) directly: the latter
        # crashed with TypeError instead of returning None (as this
        # function's own docstring promises) whenever message_logger
        # wasn't configured yet (its default: None, before server.py wires
        # up a real one) — this file's OWN _log() helper exists specifically
        # to survive that, via a callable() guard (see its docstring), but
        # this except-block bypassed it. It also called message_logger with
        # the wrong shape of argument even when one WAS configured:
        # message_logger's real contract is (message: str, type: str) —
        # see server.py — not a bare exception object.
        _log(str(exc))
        return None