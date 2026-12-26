# Copyright © 2024 UNISI Tech. All rights reserved.
"""What goes to a page as JSON: units, messages and whatever an app puts into them."""
import base64, collections, copyreg, datetime, decimal, enum, functools, json, math, os, types, uuid
try:
    import orjson       # not required: the same JSON, only faster
except ImportError:
    orjson = None

_not_for_page = types.FunctionType, types.MethodType, types.BuiltinFunctionType, functools.partial, types.ModuleType, type
_text = decimal.Decimal, uuid.UUID, datetime.timedelta, os.PathLike, complex
_no_state = getattr(object, '__getstate__', None)       # every object has one since Python 3.11

def _plain(obj):
    """What the encoder does not know. A unit, a ChangedProxy and any other object go by their state; a function, a class,
    a module and what has no state at all are null."""
    cls = type(obj)
    if hasattr(cls, 'tolist'):                          # numpy, a column of pandas
        return obj.tolist()
    if getattr(cls, '__getstate__', None) is not _no_state and cls is not uuid.UUID:
        return obj.__getstate__()
    if isinstance(obj, _not_for_page):
        return None
    if isinstance(obj, (datetime.date, datetime.time)):
        return obj.isoformat()
    if isinstance(obj, _text):
        return str(obj)
    if isinstance(obj, enum.Enum):
        return obj.value
    if isinstance(obj, (bytes, bytearray)):
        return {'py/b64': base64.b64encode(obj).decode()}
    if isinstance(obj, (tuple, set, frozenset, collections.deque)):
        return list(obj)
    for base in (str, int, float):
        if isinstance(obj, base):
            return base(obj)
    state = dict(getattr(obj, '__dict__', ()))
    state.update((name, getattr(obj, name)) for name in copyreg._slotnames(cls) if hasattr(obj, name))
    if state or hasattr(obj, '__dict__'):
        return state
    return list(obj) if hasattr(cls, '__iter__') else None

def _clean(obj):
    """A plain copy, for what the encoder refuses: NaN, an integer over 64 bits, a key of any type, objects that refer to
    one another (one that is met inside itself is null there)."""
    copies, alive = {}, []          # id -> the copy, None while it is being made; an id is good only while its object lives
    def clean(obj):
        cls = type(obj)
        if obj is None or cls in (bool, int, str):
            return obj
        if cls is float:
            return obj if math.isfinite(obj) else None
        if id(obj) not in copies:
            alive.append(obj)
            copies[id(obj)] = None
            if issubclass(cls, dict):
                copy = {k if k is None or isinstance(k, (str, int)) else str(k): clean(v) for k, v in obj.items()}
            elif issubclass(cls, (list, tuple)):
                copy = [clean(v) for v in obj]
            else:
                copy = clean(_plain(obj))
            copies[id(obj)] = copy
        return copies[id(obj)]
    return clean(obj)

_encoder = json.JSONEncoder(default = _plain, allow_nan = False)

def toJson(obj) -> str:
    try:
        if orjson:      # a dataclass as any other object: orjson itself would leave out its fields that begin with _
            return orjson.dumps(obj, _plain, orjson.OPT_NON_STR_KEYS | orjson.OPT_PASSTHROUGH_DATACLASS).decode()
        return _encoder.encode(obj)
    except (TypeError, ValueError, RecursionError):
        pass            # not here: what _clean raises would be logged with this one before it
    return _encoder.encode(_clean(obj))
