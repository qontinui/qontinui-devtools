"""Tests that the race detector knows which locks are held at an access.

Each case is the body of ``update(key)``, which writes to the module's ``_data``.
"""

import textwrap
from pathlib import Path

import pytest
from qontinui_devtools.concurrency import RaceCondition, RaceConditionDetector

MODULE = """
import threading
from contextlib import nullcontext, suppress

_data = {}
_lock = threading.Lock()
_other_lock = threading.Lock()
_guard = threading.Lock()
_pool = threading.Semaphore(5)
_permit = threading.Semaphore(1)
_lock_event = threading.Event()
"""


def analyze(tmp_path: Path, source: str) -> list[RaceCondition]:
    """Analyze a module and return the races on its ``_data``."""
    package = tmp_path / "package"
    package.mkdir()
    (package / "module.py").write_text(source)
    detector = RaceConditionDetector(package)
    races = detector.analyze()
    assert detector.get_statistics()["files_analyzed"] == 1, detector.parse_errors
    return [race for race in races if race.shared_state.name == "_data"]


def analyze_body(tmp_path: Path, body: str, define: str = "def") -> list[RaceCondition]:
    """Analyze ``MODULE`` with a function that has the given body."""
    function = textwrap.indent(textwrap.dedent(body).strip(), "    ")
    return analyze(tmp_path, f"{MODULE}\n{define} update(key, session):\n{function}\n")


PROTECTED = {
    "with": """
        with _lock:
            _data[key] = 1
    """,
    "lock without a telling name, created in the file": """
        with _guard:
            _data[key] = 1
    """,
    "semaphore with one permit": """
        with _permit:
            _data[key] = 1
    """,
    "second of two items": """
        with session, _lock:
            _data[key] = 1
    """,
    "expression of a later item": """
        with _lock, session(_data.pop(key)):
            pass
    """,
    "after a nested with, still inside the outer one": """
        with _lock:
            with _other_lock:
                pass
            _data[key] = 1
    """,
    "inside another context manager": """
        with _lock:
            with session:
                _data[key] = 1
    """,
    "early return in the locked block": """
        with _lock:
            if key in _data:
                return
            _data[key] = 1
    """,
    "comprehension": """
        with _lock:
            return [_data.pop(k) for k in key]
    """,
    "nested function that takes the lock itself": """
        def write():
            with _lock:
                _data[key] = 1
        return write
    """,
    "lock of the enclosing function": """
        mutex = threading.Lock()
        def write():
            with mutex:
                _data[key] = 1
        return write
    """,
    "multiprocessing get_lock()": """
        with session.get_lock():
            _data[key] = 1
    """,
    "acquire before try": """
        _lock.acquire()
        try:
            _data[key] = 1
        finally:
            _lock.release()
    """,
    "acquire as the first statement of try": """
        try:
            _lock.acquire()
            _data[key] = 1
        except KeyError:
            _data.clear()
        finally:
            _data.pop(key)
            _lock.release()
    """,
    "straight acquire and release": """
        _lock.acquire()
        _data[key] = 1
        _lock.release()
    """,
    "release on an early return only": """
        _lock.acquire()
        if not key:
            _lock.release()
            return
        _data[key] = 1
        _lock.release()
    """,
    "if acquire": """
        if _lock.acquire(timeout=1):
            try:
                _data[key] = 1
            finally:
                _lock.release()
    """,
    "return unless acquired": """
        if not _lock.acquire(blocking=False):
            return
        try:
            _data[key] = 1
        finally:
            _lock.release()
    """,
    "lock kept over a loop": """
        _lock.acquire()
        for k in key:
            if k is None:
                continue
            _data[k] = 1
        _lock.release()
    """,
    "release and acquire again in a loop": """
        with _lock:
            while key:
                _lock.release()
                session.wait()
                _lock.acquire()
                _data[key] = 1
    """,
    "write lock": """
        with session.write_lock():
            _data[key] = 1
    """,
    "result kept in a variable": """
        ok = _lock.acquire(timeout=1)
        if ok:
            _data[key] = 1
            _lock.release()
    """,
    "return unless the kept result is true": """
        ok = _lock.acquire(timeout=1)
        if not ok:
            return
        _data[key] = 1
        _lock.release()
    """,
    "return unless acquired and something else": """
        if not _lock.acquire(False) or not key:
            return
        _data[key] = 1
    """,
    "loop until acquired": """
        while not _lock.acquire(timeout=1):
            session.wait()
        _data[key] = 1
        _lock.release()
    """,
    "loop left once acquired": """
        while True:
            if _lock.acquire(False):
                break
        _data[key] = 1
        _lock.release()
    """,
    "blocking acquire whose result is kept": """
        ok = _lock.acquire()
        _data[key] = 1
        _lock.release()
    """,
    "acquire(1)": """
        _lock.acquire(1)
        _data[key] = 1
        _lock.release()
    """,
    "another name of the lock": """
        mine = _guard
        with mine:
            _data[key] = 1
    """,
    "another name of the lock, no longer used": """
        mine = _guard
        mine.acquire()
        mine = None
        _data[key] = 1
        _guard.release()
    """,
    "release of another lock that a handler knows by name": """
        with _lock:
            try:
                mine = _guard
                mine.acquire()
                session.send()
            except OSError:
                mine.release()
            _data[key] = 1
    """,
    "release in finally, inside another lock": """
        with session.lock:
            try:
                mine = _guard
                mine.acquire()
                session.send()
            finally:
                mine.release()
            _data[key] = 1
    """,
    "error after a balanced acquire, inside another lock": """
        with session.lock:
            try:
                session.send()
                _guard.acquire()
                _guard.release()
                session.send()
            except OSError:
                _data[key] = 1
    """,
    "name that had another lock before": """
        mine = _other_lock
        mine = _guard
        with mine:
            _data[key] = 1
    """,
    "release of one of two other locks": """
        if key:
            mine = _guard
        else:
            mine = _other_lock
        with _lock:
            mine.release()
            _data[key] = 1
    """,
    "release of a semaphore": """
        with _lock:
            _pool.release()
            _data[key] = 1
    """,
    "release of something in a pool": """
        with _lock:
            session.release(key)
            _data[key] = 1
    """,
    "comprehension with a name of its own": """
        lock = session
        with lock:
            _data[key] = [lock for lock in key]
    """,
    "acquired in every case": """
        match key:
            case 1:
                _lock.acquire()
            case _:
                _lock.acquire()
        _data[key] = 1
    """,
    "handler, when only else releases": """
        _lock.acquire()
        try:
            session.send()
        except OSError:
            _data[key] = 1
            _lock.release()
        else:
            _lock.release()
    """,
    "return out of an inner lock after a release": """
        _lock.acquire()
        with _other_lock:
            if not key:
                _lock.release()
                return
        _data[key] = 1
        _lock.release()
    """,
    "continue out of an inner lock": """
        with _lock:
            for k in key:
                with _other_lock:
                    continue
            _data[key] = 1
    """,
}


@pytest.mark.parametrize("body", PROTECTED.values(), ids=PROTECTED.keys())
def test_write_under_lock_is_not_reported(tmp_path: Path, body: str) -> None:
    """Every access holds the lock, so there is no race."""
    assert analyze_body(tmp_path, body) == []


UNPROTECTED = {
    "no lock": """
        _data[key] = 1
    """,
    "after with": """
        with _lock:
            pass
        _data[key] = 1
    """,
    "after a nested with": """
        with _lock:
            with _other_lock:
                pass
        _data[key] = 1
    """,
    "after with a, b": """
        with _lock, _other_lock:
            pass
        _data[key] = 1
    """,
    "expression of an earlier item": """
        with session(_data.pop(key)), _lock:
            pass
    """,
    "session is not a lock": """
        with session:
            _data[key] = 1
    """,
    "session.begin() is not a lock": """
        with session.begin():
            _data[key] = 1
    """,
    "nullcontext": """
        with nullcontext():
            _data[key] = 1
    """,
    "file whose name begins with lock": """
        with session.lock_file:
            _data[key] = 1
    """,
    "block is not a lock": """
        with session.code_block:
            _data[key] = 1
    """,
    "read lock": """
        with session.read_lock():
            _data[key] = 1
    """,
    "semaphore with several permits": """
        with _pool:
            _data[key] = 1
    """,
    "event whose name says lock": """
        with _lock_event:
            _data[key] = 1
    """,
    "lock made for this call": """
        with threading.Lock():
            _data[key] = 1
    """,
    "local lock made for this call": """
        lock = threading.Lock()
        with lock:
            _data[key] = 1
    """,
    "one lock per key": """
        with session.locks[key]:
            _data[key] = 1
    """,
    "nested function defined under the lock": """
        with _lock:
            def write():
                _data[key] = 1
        return write
    """,
    "lambda defined under the lock": """
        with _lock:
            return lambda: _data.pop(key)
    """,
    "method of a class defined under the lock": """
        with _lock:
            class Writer:
                def write(self):
                    _data[key] = 1
        return Writer
    """,
    "released inside with": """
        with _lock:
            _lock.release()
            _data[key] = 1
            _lock.acquire()
    """,
    "after try/finally release": """
        _lock.acquire()
        try:
            pass
        finally:
            _lock.release()
        _data[key] = 1
    """,
    "after the release in finally": """
        _lock.acquire()
        try:
            pass
        finally:
            _lock.release()
            _data[key] = 1
    """,
    "after a release in one branch": """
        _lock.acquire()
        if key:
            _lock.release()
        _data[key] = 1
    """,
    "acquired in one branch": """
        if key:
            _lock.acquire()
        _data[key] = 1
    """,
    "handler after a release in the body": """
        _lock.acquire()
        try:
            _lock.release()
            session.send()
            _lock.acquire()
        except OSError:
            _data[key] = 1
    """,
    "handler, when the body acquires late": """
        try:
            session.send()
            _lock.acquire()
        except OSError:
            _data[key] = 1
    """,
    "second round of a loop that releases": """
        _lock.acquire()
        for k in key:
            _data[k] = 1
            _lock.release()
    """,
    "second round after continue": """
        _lock.acquire()
        for k in key:
            _data[k] = 1
            if k:
                _lock.release()
                continue
    """,
    "after break with the lock released": """
        _lock.acquire()
        while True:
            if session.ready():
                _lock.release()
                break
        _data[key] = 1
    """,
    "released in one case": """
        _lock.acquire()
        match key:
            case 1:
                _lock.release()
            case _:
                pass
        _data[key] = 1
    """,
    "acquire that may time out": """
        _lock.acquire(timeout=1)
        _data[key] = 1
    """,
    "acquire that does not block": """
        _lock.acquire(False)
        _data[key] = 1
    """,
    "branch without the lock": """
        if _lock.acquire(timeout=1):
            _lock.release()
        else:
            _data[key] = 1
    """,
    "release of another lock does not count as one of this": """
        _lock.acquire()
        _other_lock.release()
        _lock.release()
        _data[key] = 1
    """,
    "after break through a finally that releases": """
        _lock.acquire()
        while True:
            try:
                break
            finally:
                _lock.release()
        _data[key] = 1
    """,
    "next round after continue through a finally that releases": """
        _lock.acquire()
        for k in key:
            _data[k] = 1
            try:
                continue
            finally:
                _lock.release()
    """,
    "after a break out of with": """
        while True:
            with _lock:
                break
        _data[key] = 1
    """,
    "after an error suppressed past a release": """
        _lock.acquire()
        with suppress(OSError):
            _lock.release()
            session.send()
            _lock.acquire()
        _data[key] = 1
    """,
    "after a suppressed raise": """
        _lock.acquire()
        with suppress(OSError):
            _lock.release()
            raise OSError
        _data[key] = 1
    """,
    "kept result is false": """
        ok = _lock.acquire(timeout=1)
        if ok:
            _lock.release()
        else:
            _data[key] = 1
    """,
    "kept result is not tested": """
        ok = _lock.acquire(timeout=1)
        _data[key] = 1
    """,
    "variable assigned again": """
        ok = _lock.acquire(timeout=1)
        ok = True
        if ok:
            _data[key] = 1
    """,
    "variable changed in place": """
        ok = _lock.acquire(timeout=1)
        ok |= True
        if ok:
            _data[key] = 1
    """,
    "variable assigned by except": """
        ok = _lock.acquire(timeout=1)
        try:
            session.send()
        except OSError as ok:
            if ok:
                _data[key] = 1
    """,
    "variable assigned by a case": """
        ok = _lock.acquire(timeout=1)
        match key:
            case ok:
                pass
        if ok:
            _data[key] = 1
    """,
    "variable assigned by a case that is not taken": """
        ok = _lock.acquire(timeout=1)
        match key:
            case [*ok] if not ok:
                return
        if ok:
            _data[key] = 1
    """,
    "variable assigned by the rest of a mapping": """
        ok = _lock.acquire(timeout=1)
        match key:
            case {"a": 1, **ok}:
                pass
        if ok:
            _data[key] = 1
    """,
    "variable assigned by import": """
        ok = _lock.acquire(timeout=1)
        import os as ok
        if ok:
            _data[key] = 1
    """,
    "variable assigned by def": """
        ok = _lock.acquire(timeout=1)
        def ok():
            pass
        if ok:
            _data[key] = 1
    """,
    "variable assigned by class": """
        ok = _lock.acquire(timeout=1)
        class ok:
            pass
        if ok:
            _data[key] = 1
    """,
    "variable assigned by a nested function": """
        def reset():
            nonlocal ok
            ok = True
        ok = _lock.acquire(timeout=1)
        reset()
        if ok:
            _data[key] = 1
    """,
    "released by another name": """
        mine = _guard
        _guard.acquire()
        mine.release()
        _data[key] = 1
    """,
    "released by a name assigned together with another": """
        mine, other = _guard, 1
        _guard.acquire()
        mine.release()
        _data[key] = 1
    """,
    "released through an attribute": """
        session.mine = _guard
        _guard.acquire()
        session.mine.release()
        _data[key] = 1
    """,
    "released through a parameter": """
        _guard.acquire()
        session.release()
        _data[key] = 1
    """,
    "lock of another object, which may be the released one": """
        session.lock.acquire()
        _guard.release()
        _data[key] = 1
    """,
    "released by a name that had another lock before": """
        mine = _other_lock
        try:
            mine = _guard
            mine.acquire()
            session.send()
        finally:
            mine.release()
        _data[key] = 1
    """,
    "released by a name that the last round assigned": """
        if key:
            mine = _other_lock
        _guard.acquire()
        for k in key:
            _data[k] = 1
            mine.release()
            mine = _guard
    """,
    "released by a parameter that may have another lock": """
        if key:
            session = _guard
        _lock.acquire()
        session.release()
        _data[key] = 1
    """,
    "released by a name of two locks, the first": """
        if key:
            mine = _guard
        else:
            mine = _lock
        _guard.acquire()
        mine.release()
        _data[key] = 1
    """,
    "released by a name of two locks, the second": """
        if key:
            mine = _guard
        else:
            mine = _lock
        _lock.acquire()
        mine.release()
        _data[key] = 1
    """,
    "kept result after a release through a parameter": """
        ok = _guard.acquire(False)
        session.release()
        if ok:
            _data[key] = 1
    """,
    "lock taken in the place of the one that with releases": """
        with _lock:
            _lock.release()
            session.lock.acquire()
        _data[key] = 1
    """,
    "released by a name given in one branch": """
        mine = _guard
        if key:
            mine = session
        with mine:
            _data[key] = 1
    """,
    "lock variable assigned again": """
        lock = session
        lock.acquire()
        lock = key
        _data[key] = 1
    """,
    "owner of the lock assigned again": """
        session.lock.acquire()
        session = key
        _data[key] = 1
    """,
    "kept result after a release": """
        ok = _lock.acquire(timeout=1)
        if ok:
            _lock.release()
        if ok:
            _data[key] = 1
    """,
    "acquired or something else": """
        if _lock.acquire(False) or key:
            _data[key] = 1
    """,
    "body of a loop until acquired": """
        while not _lock.acquire(timeout=1):
            _data[key] = 1
    """,
    "acquire in an assertion, which python -O removes": """
        assert _lock.acquire()
        _data[key] = 1
    """,
    "timeout=-1, which not every lock takes for no limit": """
        _lock.acquire(timeout=-1)
        _data[key] = 1
    """,
    "reader side of a lock": """
        with session.gen_rlock():
            _data[key] = 1
    """,
}


# Each block runs its statements whenever the function continues after it
BLOCKS = {
    "try": "try:\n    BODY\nfinally:\n    session.send()",
    "except": "try:\n    raise OSError\nexcept OSError:\n    BODY",
    "else": "try:\n    session.send()\nexcept OSError:\n    return\nelse:\n    BODY",
    "with": "with session:\n    BODY",
    "with lock": "with _lock:\n    BODY",
    "for": "for _ in range(3):\n    BODY\n    break",
    "while": "while True:\n    BODY\n    break",
    "branch": "if key:\n    BODY\nelse:\n    return",
    "case": "match key:\n    case 1:\n        BODY\n    case _:\n        return",
}


@pytest.mark.parametrize("in_finally", [False, True], ids=["after", "in finally"])
@pytest.mark.parametrize("acquire", ["before", "by alias", "by name"])
@pytest.mark.parametrize("block", BLOCKS.values(), ids=BLOCKS.keys())
def test_release_by_an_alias_from_an_earlier_block(
    tmp_path: Path, block: str, acquire: str, in_finally: bool
) -> None:
    """A lock is released by any name, wherever the name was assigned."""
    statements = {
        "before": ["mine = _guard"],
        "by alias": ["mine = _guard", "mine.acquire()"],
        "by name": ["mine = _guard", "_guard.acquire()"],
    }[acquire]
    lines = []
    for line in block.splitlines():
        margin = line[: len(line) - len(line.lstrip())]
        own = statements if line.strip() == "BODY" else [line.strip()]
        lines += [margin + statement for statement in own]
    if in_finally:
        lines = ["try:", *(f"    {line}" for line in lines), "finally:"]
        lines.append("    mine.release()")
    else:
        lines.append("mine.release()")
    if acquire == "before":
        lines.insert(0, "_guard.acquire()")
    body = "\n".join([*lines, "_data[key] = 1"])
    assert len(analyze_body(tmp_path, body)) == 1, body


@pytest.mark.parametrize(
    "name",
    [
        "not_locked",
        "release_lock",
        "check_lock",
        "shared_lock",
        "rd_lock",
        "rdlock",
        "read_lock",
        "no_lock",
        "deadlock",
        "warlock",
        "unlock",
        "block",
        "clock",
    ],
)
def test_names_that_are_not_locks(tmp_path: Path, name: str) -> None:
    """Only the name of an exclusive lock counts as one."""
    (race,) = analyze_body(tmp_path, f"with session.{name}:\n    _data[key] = 1")
    assert race.severity in ("critical", "high")


@pytest.mark.parametrize("body", UNPROTECTED.values(), ids=UNPROTECTED.keys())
def test_write_without_lock_is_reported(tmp_path: Path, body: str) -> None:
    """The write can run while another thread has the lock."""
    races = analyze_body(tmp_path, body)
    assert len(races) == 1
    assert races[0].severity in ("critical", "high")


@pytest.mark.parametrize(
    ("body", "reported"),
    [
        ("async with session.lock:\n    _data[key] = 1", False),
        ("async with session:\n    _data[key] = 1", True),
        ("async with session.lock:\n    pass\n_data[key] = 1", True),
        (
            "await session.lock.acquire()\n"
            "try:\n    _data[key] = 1\nfinally:\n    session.lock.release()",
            False,
        ),
    ],
)
def test_async_locks(tmp_path: Path, body: str, reported: bool) -> None:
    """``async with`` and an awaited acquire() hold a lock like their sync forms."""
    assert bool(analyze_body(tmp_path, body, define="async def")) is reported


def test_fully_locked_module(tmp_path: Path) -> None:
    """A module that takes its lock for every access has no race at all."""
    source = """
import threading

_data: dict[str, int] = {}
_lock = threading.Lock()


class Registry:
    _data = {}
    _names = []
    _lock = threading.Lock()

    @classmethod
    def add(cls, name, value):
        with cls._lock:
            if name not in cls._data:
                cls._names.append(name)
            cls._data[name] = value

    @classmethod
    def remove(cls, name):
        with cls._lock:
            cls._names.remove(name)
            del cls._data[name]

    def get(self, name):
        with self._lock:
            return self._data.get(name)


def set_value(key, value):
    with _lock:
        _data[key] = value


def get_value(key):
    with _lock:
        return _data.get(key)
"""
    (tmp_path / "registry.py").write_text(source)
    detector = RaceConditionDetector(tmp_path / "registry.py")
    assert detector.analyze() == []
    assert detector.get_statistics()["protected_states"] == 3


def test_lock_with_a_matching_name_does_not_protect_by_itself(tmp_path: Path) -> None:
    """A lock named after the state protects it only where it is taken."""
    source = """
import threading

_data = {}
_data_lock = threading.Lock()

def set_value(key, value):
    _data[key] = value
"""
    assert len(analyze(tmp_path, source)) == 1


def test_lock_of_one_class_is_not_a_lock_in_another(tmp_path: Path) -> None:
    """An attribute is a lock where its class assigns one."""
    source = """
import threading

_data = {}

class Locked:
    def __init__(self):
        self.session = threading.Lock()

    def write(self, key):
        with self.session:
            _data[key] = 1

class Database:
    def __init__(self, session):
        self.session = session

    def write(self, key):
        with self.session:
            _data[key] = 1
"""
    (race,) = analyze(tmp_path, source)
    assert "has unprotected write operation" in race.description
    assert "Some accesses (1) are protected" in race.description


MUTATING_CALLS = [
    "_data.update(a=1)",
    "_data.setdefault(key, 1)",
    "_data.pop(key)",
    "_data[key].append(1)",
    "del _data[key]",
    "_data[key] += 1",
]


@pytest.mark.parametrize("statement", MUTATING_CALLS)
def test_mutations_are_writes(tmp_path: Path, statement: str) -> None:
    """A container is written to by its methods as well as by assignment."""
    (race,) = analyze_body(tmp_path, statement)
    assert [access for _, _, access in race.access_locations] in (
        ["write"],
        ["read_write"],
    )


@pytest.mark.parametrize(
    "body",
    [
        "return _data.get(key)",  # Reads only
        "_data = {}\n_data[key] = 1",  # A local variable of the same name
        "_lock_event.clear()",  # Thread-safe by itself
        "if _lock_event.is_set():\n    _lock_event.clear()",
        "return [_data for _data in key]",
    ],
)
def test_harmless_statements(tmp_path: Path, body: str) -> None:
    """Nothing shared is written."""
    package = tmp_path / "package"
    package.mkdir()
    (package / "module.py").write_text(
        f"{MODULE}\ndef update(key):\n{textwrap.indent(body, '    ')}\n"
    )
    assert RaceConditionDetector(package).analyze() == []


DOUBLE_CHECKED = """
if not _data:
    with _lock:
        if not _data:
            _data.update(a=1)
return _data
"""
CHECKED_OUTSIDE_ONLY = """
if not _data:
    with _lock:
        _data.update(a=1)
return _data
"""
READ_OUTSIDE = """
print(_data)
with _lock:
    value = _data[key]
    _data[key] = value + 1
"""
COPY_CHECKED_OUTSIDE = """
value = _data.get(key)
if value is None:
    with _lock:
        _data[key] = 1
"""
SHARED_COPY_CHECKED_OUTSIDE = """
def reset():
    nonlocal value
    value = None
value = _data.get(key)
if value is None:
    with _lock:
        _data[key] = 1
"""
COPY_NOT_CHECKED = """
value = _data.get(key)
value = session
if value is None:
    with _lock:
        _data[key] = 1
"""
CHECKED_INSIDE_ONLY = """
session.log(_data)
with _lock:
    _data.update(a=1)
"""


@pytest.mark.parametrize(
    ("body", "patterns"),
    [
        (DOUBLE_CHECKED, [["double-checked-locking"]]),
        (CHECKED_OUTSIDE_ONLY, [["check-then-act"]]),
        (READ_OUTSIDE, []),
        (COPY_CHECKED_OUTSIDE, [["check-then-act"]]),
        (SHARED_COPY_CHECKED_OUTSIDE, [["check-then-act"]]),
        (COPY_NOT_CHECKED, []),
        (CHECKED_INSIDE_ONLY, []),
    ],
    ids=[
        "double-checked",
        "checked outside only",
        "read outside, not checked",
        "copy checked outside",
        "shared copy checked outside",
        "copy replaced before the check",
        "no check",
    ],
)
def test_patterns_with_every_write_locked(
    tmp_path: Path, body: str, patterns: list[list[str]]
) -> None:
    """A check without the lock is at fault even if the write holds it."""
    races = analyze_body(tmp_path, body)
    assert [race.patterns_detected for race in races] == patterns
    assert all(race.severity in ("medium", "high", "critical") for race in races)


LOCK_PAIRS = """
import threading
from package.locks import imported_lock, other_imported_lock

_data = {}
_lock = threading.Lock()
_other_lock = threading.Lock()
_same_lock = _lock
_condition = threading.Condition(_lock)
_lazy_lock = None
lock = threading.Lock()  # Not the parameter of write_too
_chained_lock = _chained_too_lock = threading.Lock()

class Base:
    _lock = threading.Lock()

    def __init__(self, lock):
        self._own_lock = threading.Lock()
        self._given_lock = lock
        self._condition = threading.Condition(self._own_lock)

class Child(Base):
    def __init__(self, session):
        self.session = session
        self._lock = threading.Lock()

    def write(self, key):
        with {first}:
            _data[key] = 1

    @classmethod
    def write_too(cls, key, self, lock):
        with {second}:
            _data[key] = 2

def init():
    global _lazy_lock
    _lazy_lock = threading.Lock()

_child = Child(None)
_child._lock = threading.Lock()
"""


STRANGER = """
class Stranger:
    def __init__(self):
        self._lock = threading.Lock()

    def write(self, key):
        with self._lock:
            _data[key] = 3
"""


@pytest.mark.parametrize(
    ("first", "second", "different"),
    [
        ("_lock", "_lock", False),
        ("_lock", "_other_lock", True),
        ("_lock, _other_lock", "_other_lock", False),
        ("self._lock", "cls._lock", False),
        ("self._lock", "Base._lock", False),
        ("Child._lock", "cls._lock", False),
        ("self._lock", "_lock", True),
        ("_lazy_lock", "_lock", True),
        # A condition made from a lock takes that lock
        ("_condition", "_lock", False),
        ("_condition", "_other_lock", True),
        ("self._condition", "self._own_lock", False),
        ("self._condition", "_lock", True),
        # Nothing tells whether these are the same
        ("_same_lock", "_lock", False),
        ("_chained_lock", "_chained_too_lock", False),
        ("self._given_lock", "_lock", False),
        ("self._inherited_lock", "_lock", False),
        ("_child._lock", "self._lock", False),
        ("self.session.lock", "_lock", False),
        ("self.session.get_lock()", "_lock", False),
        ("_lock", "lock", False),
        ("imported_lock", "_lock", False),
        ("imported_lock", "other_imported_lock", False),
    ],
)
def test_writes_under_different_locks(
    tmp_path: Path, first: str, second: str, different: bool
) -> None:
    """Locks protect only if they exclude each other, which takes the same lock."""
    source = LOCK_PAIRS.replace("{first}", first).replace("{second}", second)
    races = analyze(tmp_path, source)
    if not different:
        assert races == []
        return
    (race,) = races
    assert race.severity == "high"
    assert race.patterns_detected == ["different-locks"]
    assert "is guarded by different locks" in race.description
    assert "they share none" in race.description
    assert "the same lock for every access" in race.suggestion


def test_locks_of_unrelated_classes_are_different(tmp_path: Path) -> None:
    """Two classes may use one name for two locks."""
    source = LOCK_PAIRS.replace("{first}", "self._lock").replace("{second}", "cls._lock")
    (race,) = analyze(tmp_path, source + STRANGER)
    assert race.patterns_detected == ["different-locks"]


@pytest.mark.parametrize(
    ("first", "second", "severity"),
    [
        ("_data[key] = 1", "_data[key] = 2", "high"),
        ("_data[key] = 1", "return _data[key]", "medium"),
        ("_data[key] = 1", "return _data.get(key)", "medium"),
        ("_data.reads += 1", "_data.reads += 1", "high"),
        ("_data.reads += 1", "_data = {}", "high"),
        ("_data.reads += 1", "_data.writes += 1", None),
        ("return _data[key]", "return _data[key]", None),
    ],
)
def test_severity_of_different_locks(
    tmp_path: Path, first: str, second: str, severity: str | None
) -> None:
    """Two writes are worse than a read, and attributes are separate variables."""
    source = f"""{MODULE}
def first(key):
    with _lock:
        {first}

def second(key):
    global _data
    with _other_lock:
        {second}
"""
    found = [race.severity for race in analyze(tmp_path, source)]
    assert found == ([severity] if severity else [])


def test_read_under_another_lock_does_not_excuse_an_unlocked_write(
    tmp_path: Path,
) -> None:
    """The worst of the faults gives the severity."""
    source = f"""{MODULE}
def first(key):
    with _lock:
        _data[key] = 1

def second(key):
    with _other_lock:
        return _data[key]

def third(key):
    _data[key] = 2
"""
    (race,) = analyze(tmp_path, source)
    assert race.severity == "critical"


CLASS_STATE = """
import threading

class Registry:
    _items = {}
    _lock = threading.Lock()
    _other_lock = threading.Lock()

    def add(self, key):
        with self._lock:
            self._items[key] = 1

    def remove(self, key):
        with self.LOCK:
            del self._items[key]

class Unrelated:
    def __init__(self):
        self._items = {}
        self._lock = threading.Lock()

    def add(self, key):
        with self._lock:
            self._items[key] = 1
"""


@pytest.mark.parametrize(("lock", "races"), [("_lock", 0), ("_other_lock", 1)])
def test_class_state_under_different_locks(
    tmp_path: Path, lock: str, races: int
) -> None:
    """An attribute of the same name in another class is another variable."""
    source = CLASS_STATE.replace("LOCK", lock)
    # Without the assignment in __init__, which is a write without a lock
    source = source.replace("        self._items = {}\n", "")
    (tmp_path / "registry.py").write_text(source)
    found = RaceConditionDetector(tmp_path / "registry.py").analyze()
    assert [race.patterns_detected for race in found] == [["different-locks"]] * races


HOLDERS = {
    "module": """
import threading
_guard = None

def init():
    global _guard
    _guard = threading.Lock()
""",
    "class": """
import threading

class Store:
    _guard = None

    def init(self):
        Store._guard = threading.Lock()
""",
}


@pytest.mark.parametrize("source", HOLDERS.values(), ids=HOLDERS.keys())
def test_name_that_holds_a_lock_is_not_reported(tmp_path: Path, source: str) -> None:
    """The lock itself is not the state that it protects."""
    (tmp_path / "holder.py").write_text(source)
    assert RaceConditionDetector(tmp_path / "holder.py").analyze() == []
    # The same code is a race if the value is no lock
    (tmp_path / "other.py").write_text(source.replace("threading.Lock()", "object()"))
    assert len(RaceConditionDetector(tmp_path / "other.py").analyze()) == 1


def test_local_lock_does_not_hide_a_global_of_the_same_name(tmp_path: Path) -> None:
    """A lock in a local variable says nothing about the module's variable."""
    source = """
import threading
_data = None

def init():
    global _data
    _data = object()

def other():
    _data = threading.Lock()
    return _data
"""
    assert len(analyze(tmp_path, source)) == 1


def test_state_created_in_a_loop_is_reported_once(tmp_path: Path) -> None:
    """A loop that is analyzed twice defines its variables once."""
    source = """
import threading
_lock = threading.Lock()
_lock.acquire()
for _ in range(2):
    _data = {}
    _lock.release()

def update(key):
    _data[key] = 1
"""
    assert len(analyze(tmp_path, source)) == 1


def test_exclude_pattern_matches_a_directory_at_the_root(tmp_path: Path) -> None:
    """A pattern with slashes matches at every level, the first included."""
    source = "_data = {}\n\ndef update(key):\n    _data[key] = 1\n"
    for directory in ("tests", "app/tests", "contests"):
        (tmp_path / directory).mkdir(parents=True)
        (tmp_path / directory / "module.py").write_text(source)

    detector = RaceConditionDetector(tmp_path, exclude_patterns=["/tests/"])
    (race,) = detector.analyze()
    assert race.shared_state.file_path == str(tmp_path / "contests" / "module.py")


def test_pattern_does_not_span_functions(tmp_path: Path) -> None:
    """An unlocked read in one function is no first check for the next one."""
    source = f"""{MODULE}
def peek():
    return len(_data)

def update(key):
    with _lock:
        if key not in _data:
            _data[key] = 1
"""
    assert analyze(tmp_path, source) == []


def test_project_below_an_excluded_name_is_analyzed(tmp_path: Path) -> None:
    """Exclude patterns apply below the analyzed root, not to where it lives."""
    project = tmp_path / "venv" / "test_projects" / "app"
    (project / "venv").mkdir(parents=True)
    source = "_data = {}\n\ndef update(key):\n    _data[key] = 1\n"
    (project / "main.py").write_text(source)
    (project / "venv" / "dependency.py").write_text(source)

    detector = RaceConditionDetector(project)
    (race,) = detector.analyze()
    assert race.shared_state.file_path == str(project / "main.py")
    assert detector.get_statistics()["files_analyzed"] == 1


def test_file_with_a_syntax_error_is_listed(tmp_path: Path) -> None:
    """A file that cannot be parsed is not counted as analyzed."""
    broken = tmp_path / "broken.py"
    broken.write_text("def f(self, key)) -> None:\n    pass\n")
    (tmp_path / "fine.py").write_text("x = 1\n")

    detector = RaceConditionDetector(tmp_path, exclude_patterns=["venv"])
    assert detector.analyze() == []
    stats = detector.get_statistics()
    assert stats["files_analyzed"] == 1
    assert list(stats["parse_errors"]) == [str(broken)]
    assert stats["parse_errors"][str(broken)].startswith("SyntaxError: unmatched ')'")
    assert str(broken) in detector.generate_report()

    # Repairing the file clears the error
    broken.write_text("def f(self, key) -> None:\n    pass\n")
    assert detector.analyze_file(broken) == []
    assert detector.get_statistics()["parse_errors"] == {}
