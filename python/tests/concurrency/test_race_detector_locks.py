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
}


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
        (CHECKED_INSIDE_ONLY, []),
    ],
    ids=["double-checked", "checked outside only", "no check"],
)
def test_patterns_with_every_write_locked(
    tmp_path: Path, body: str, patterns: list[list[str]]
) -> None:
    """A check without the lock is at fault even if the write holds it."""
    races = analyze_body(tmp_path, body)
    assert [race.patterns_detected for race in races] == patterns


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
