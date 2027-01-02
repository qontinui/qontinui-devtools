"""AST analysis for detecting shared state and threading primitives."""

import ast
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

# Constructors of the threading primitives the analysis records.
LOCK_TYPES = frozenset(
    {
        "Lock",
        "RLock",
        "Semaphore",
        "BoundedSemaphore",
        "Condition",
        "Event",
        "Barrier",
    }
)

# Methods of the built-in containers that change the container.
MUTATING_METHODS = frozenset(
    {
        "add",
        "append",
        "appendleft",
        "clear",
        "difference_update",
        "discard",
        "extend",
        "extendleft",
        "insert",
        "intersection_update",
        "move_to_end",
        "pop",
        "popitem",
        "popleft",
        "remove",
        "reverse",
        "rotate",
        "setdefault",
        "sort",
        "subtract",
        "symmetric_difference_update",
        "update",
    }
)

# A name is that of an exclusive lock if its last word is one of these and no other
# word is one of NOT_A_LOCK. Unknown names are left out: taking something else for a
# lock hides real races.
LOCK_WORDS = frozenset(
    {
        "cond",
        "condition",
        "filelock",
        "flock",
        "lock",
        "locked",
        "mutex",
        "rlock",
        "spinlock",
        "wlock",
    }
)
NOT_A_LOCK = frozenset(
    {
        "check",
        "is",
        "no",
        "not",
        "rd",
        "read",
        "reader",
        "readers",
        "release",
        "releases",
        "shared",
        "without",
    }
)

FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef
LoopNode = ast.For | ast.AsyncFor | ast.While


@dataclass
class StateAccess:
    """Record of accessing shared state."""

    name: str
    access_type: str  # "read", "write", "read_write"
    line_number: int
    col_offset: int
    in_lock_context: bool = False
    lock_name: str | None = None
    function: str | None = None  # Qualified name and line of the enclosing function
    is_global: bool = False  # The first part of the name is a module-level name
    in_condition: bool = False  # Evaluated in the test of an if, while or ternary
    is_method_call: bool = False  # A write made by calling a mutating method
    # Every lock held, or None for one that may be the same as any other
    locks: tuple[str | None, ...] = ()
    owner: str | None = None  # Class family, if the access is to its attribute


@dataclass
class LockInfo:
    """Information about a lock."""

    name: str
    type: str  # "Lock", "RLock", "Semaphore", etc.
    line_number: int
    scope: str  # "instance", "class", "module", "local"
    class_name: str | None = None


@dataclass
class AnalysisContext:
    """Context for analyzing a file."""

    file_path: str
    shared_states: list[dict[str, Any]] = field(default_factory=list)
    state_accesses: list[StateAccess] = field(default_factory=list)
    locks: list[LockInfo] = field(default_factory=list)
    # Class -> name shared by the classes that inherit from each other in the file
    families: dict[str, str] = field(default_factory=dict)
    parse_error: str | None = None  # Set when the file could not be analyzed


@dataclass(frozen=True)
class _Attempt:
    """A variable that is true if the lock was acquired, as in ``ok = l.acquire(0)``."""

    variable: str
    lock: str


@dataclass(frozen=True)
class _Alias:
    """A local variable that refers to a lock, as in ``l = self._lock``."""

    variable: str
    lock: str


# What is known at a point: the locks held, the attempts whose result is not yet
# known, and the other names of locks
Fact = str | _Attempt | _Alias
Held = tuple[Fact, ...]


@dataclass(frozen=True)
class _Release:
    """A call of release(), applied to every state that it may have changed."""

    key: str | None  # The lock as written, or the one its variable stands for
    identities: frozenset[str | None]  # What it may be, with None for any lock
    exact: bool  # The key was held, so no other lock is released


# A release, or the name of a variable that is assigned
Event = _Release | str


def _lock_type(node: ast.AST | None) -> str | None:
    """Return the primitive's type if the expression constructs one."""
    if isinstance(node, ast.Call):
        name = _last_name(node.func)
        if name in LOCK_TYPES:
            return name
    return None


def _is_exclusive_lock(call: ast.Call) -> bool:
    """Return True if holding the constructed primitive excludes other threads."""
    lock_type = _lock_type(call)
    if lock_type in ("Lock", "RLock", "Condition"):
        return True
    if lock_type in ("Semaphore", "BoundedSemaphore"):
        # A semaphore with several permits lets several threads in.
        permits = [*call.args[:1], *(k.value for k in call.keywords)]
        return all(isinstance(p, ast.Constant) and p.value == 1 for p in permits)
    return False


def _last_name(node: ast.AST) -> str | None:
    """Return the identifier an expression ends with."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_none(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _is_method(node: ast.expr, name: str) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == name
    )


def _infer_type(node: ast.AST | None) -> str:
    """Infer type from AST node."""
    if isinstance(node, ast.Dict):
        return "dict"
    elif isinstance(node, ast.List):
        return "list"
    elif isinstance(node, ast.Set):
        return "set"
    elif isinstance(node, ast.Call):
        return _last_name(node.func) or "unknown"
    elif isinstance(node, ast.Constant):
        return type(node.value).__name__

    return "unknown"


def _get_annotation_type(node: ast.AST) -> str:
    """Extract type from type annotation."""
    if isinstance(node, ast.Subscript):
        node = node.value
    return _last_name(node) or "unknown"


def _is_constant(name: str) -> bool:
    return name.isupper() and "_" in name


def _shared_lock(node: ast.AST | None) -> ast.expr | None:
    """Return the lock that ``Condition(lock)`` uses instead of one of its own."""
    if _lock_type(node) != "Condition" or not isinstance(node, ast.Call):
        return None
    arguments = [*node.args[:1], *(k.value for k in node.keywords)]
    return next((a for a in arguments if not _is_none(a)), None)


def _looks_like_lock(name: str) -> bool:
    """Return True if the name says that the object is a lock.

    The last word decides: "cache_lock" is a lock, "lock_file" is a file. A
    semaphore is not included, because its name does not tell how many threads it
    lets in, and a read lock is not, because it does not exclude other readers.
    """
    words = [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)]
    while len(words) > 1 and (len(words[-1]) == 1 or words[-1].isdigit()):
        words.pop()  # lock_a, lock2
    return bool(words) and words[-1] in LOCK_WORDS and NOT_A_LOCK.isdisjoint(words)


def _common(*states: Held) -> Held:
    """Return the locks that are held in every one of the states."""
    common = list(states[0])
    for state in states[1:]:
        rest = list(state)
        kept = []
        for lock in common:
            if lock in rest:
                rest.remove(lock)
                kept.append(lock)
        common = kept
    return tuple(common)


def _begins_with(expression: str, name: str) -> bool:
    """Return True if the expression is the variable or reached through it."""
    return re.match(rf"{re.escape(name)}(?!\w)", expression) is not None


def _depends_on(fact: Fact, variable: str) -> bool:
    """Return True if the fact is no longer known once the variable is assigned."""
    if isinstance(fact, str):
        return _begins_with(fact, variable)
    return fact.variable == variable or _begins_with(fact.lock, variable)


def _without(state: Held, facts: Iterable[Fact]) -> Held:
    """Return the state with each of the facts taken out once."""
    remaining = list(state)
    for fact in facts:
        if fact in remaining:
            remaining.remove(fact)
    return tuple(remaining)


def _after(
    state: Held, events: Iterable[Event], identities: dict[str, str | None]
) -> Held:
    """Return what is left of a state after the events."""
    for event in events:
        if isinstance(event, str):
            state = tuple(f for f in state if not _depends_on(f, event))
            continue
        if event.key in state:
            state = _without(state, [event.key])
        else:
            state = tuple(
                f
                for f in state
                if not (
                    isinstance(f, str) and _may_release(event, f, identities.get(f))
                )
            )
        # The result of an earlier attempt says nothing about a released lock
        state = tuple(
            f
            for f in state
            if not (
                isinstance(f, _Attempt)
                and _may_release(event, f.lock, identities.get(f.lock))
            )
        )
    return state


def _may_release(event: _Release, lock: str, identity: str | None) -> bool:
    """Return True if the event may release the lock, as far as is known."""
    if event.key == lock or event.exact:
        return event.key == lock
    return not event.identities.isdisjoint({identity, None}) or identity is None


@dataclass
class _Scope:
    """Names bound in one scope, and which of them hold a lock made there."""

    kind: str  # "module", "class", "function", "comprehension"
    bound: set[str] = field(default_factory=set)
    global_names: set[str] = field(default_factory=set)
    locks: dict[str, bool] = field(default_factory=dict)  # name -> exclusive


class _BindingCollector(ast.NodeVisitor):
    """Collect the names a module, class or function body binds itself."""

    def __init__(self, kind: str) -> None:
        self.scope = _Scope(kind)
        self._comprehension_depth = 0
        self._nonlocal_names: set[str] = set()

    def collect(self, nodes: Iterable[ast.AST]) -> _Scope:
        for node in nodes:
            self.visit(node)
        self.scope.bound -= self.scope.global_names | self._nonlocal_names
        return self.scope

    def visit_Name(self, node: ast.Name) -> None:
        if not isinstance(node.ctx, ast.Load) and not self._comprehension_depth:
            self.scope.bound.add(node.id)

    def visit_NamedExpr(self, node: ast.NamedExpr) -> None:
        # A walrus inside a comprehension binds in the surrounding scope.
        self.scope.bound.add(node.target.id)
        self.visit(node.value)

    def _visit_comprehension(self, node: ast.AST) -> None:
        self._comprehension_depth += 1
        self.generic_visit(node)
        self._comprehension_depth -= 1

    visit_ListComp = visit_SetComp = _visit_comprehension
    visit_DictComp = visit_GeneratorExp = _visit_comprehension

    def _visit_definition(self, node: FunctionNode | ast.ClassDef) -> None:
        self.scope.bound.add(node.name)

    visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _visit_definition

    def visit_Lambda(self, node: ast.Lambda) -> None:
        pass

    def visit_Global(self, node: ast.Global) -> None:
        self.scope.global_names.update(node.names)

    def visit_Nonlocal(self, node: ast.Nonlocal) -> None:
        self._nonlocal_names.update(node.names)

    def _visit_import(self, node: ast.Import | ast.ImportFrom) -> None:
        for alias in node.names:
            self.scope.bound.add(alias.asname or alias.name.split(".")[0])

    visit_Import = visit_ImportFrom = _visit_import

    def visit_arg(self, node: ast.arg) -> None:
        self.scope.bound.add(node.arg)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.scope.bound.add(node.name)
        self.generic_visit(node)

    def _visit_capture(self, node: ast.MatchAs | ast.MatchStar) -> None:
        if node.name:
            self.scope.bound.add(node.name)
        self.generic_visit(node)

    visit_MatchAs = visit_MatchStar = _visit_capture

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        if node.rest:
            self.scope.bound.add(node.rest)
        self.generic_visit(node)

    def _record_lock(self, targets: Sequence[ast.AST], value: ast.AST | None) -> None:
        if isinstance(value, ast.Call) and _lock_type(value):
            for target in targets:
                if isinstance(target, ast.Name):
                    exclusive = _is_exclusive_lock(value)
                    self.scope.locks[target.id] = (
                        self.scope.locks.get(target.id, True) and exclusive
                    )

    def visit_Assign(self, node: ast.Assign) -> None:
        self._record_lock(node.targets, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._record_lock([node.target], node.value)
        self.generic_visit(node)


class _LockCollector(ast.NodeVisitor):
    """Collect the locks a file creates, before any use of one is judged."""

    def __init__(self) -> None:
        self.locks: list[LockInfo] = []
        # (class, attribute) -> for each assigned value, whether it is an
        # exclusive lock, or None if it is not a lock constructor
        self.attributes: dict[tuple[str, str], list[bool | None]] = {}
        # (class or other object, "" for the module, and name) -> the values it is
        # assigned, with None for one that is not known
        self.values: dict[tuple[str, str], list[ast.AST | None]] = {}
        self.families: dict[str, str] = {}
        self._class_stack: list[str] = []
        self._in_function = False
        self._global_names: set[str] = set()
        self._named_calls: set[int] = set()

    def _join_families(self, node: ast.ClassDef) -> None:
        self.families.setdefault(node.name, node.name)
        joined = {self.families[node.name]}
        for base in node.bases:
            name = base.value if isinstance(base, ast.Subscript) else base
            if isinstance(name, ast.Name) and name.id in self.families:
                joined.add(self.families[name.id])
        for class_name, family in self.families.items():
            if family in joined:
                self.families[class_name] = min(joined)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._join_families(node)
        in_function, self._in_function = self._in_function, False
        self._class_stack.append(node.name)
        self.generic_visit(node)
        self._class_stack.pop()
        self._in_function = in_function

    def _visit_function(self, node: FunctionNode) -> None:
        saved = self._in_function, self._global_names
        declared = (n for n in ast.walk(node) if isinstance(n, ast.Global))
        self._in_function = True
        self._global_names = {name for n in declared for name in n.names}
        self.generic_visit(node)
        self._in_function, self._global_names = saved

    visit_FunctionDef = visit_AsyncFunctionDef = _visit_function

    def _visit_assignment(
        self, targets: Sequence[ast.AST], value: ast.expr | None
    ) -> None:
        lock_type = _lock_type(value)
        exclusive = None
        if lock_type and isinstance(value, ast.Call):
            self._named_calls.add(id(value))
            exclusive = _is_exclusive_lock(value)

        for target in targets:
            if isinstance(target, ast.Tuple | ast.List):
                self._visit_assignment(target.elts, None)
            name = _last_name(target)
            if name is None:
                continue
            owner = self._class_stack[-1] if self._class_stack else None
            if isinstance(target, ast.Attribute):
                scope = "instance"
                if isinstance(target.value, ast.Name):
                    if target.value.id not in ("self", "cls"):
                        owner = target.value.id
            elif self._in_function:
                scope = "module" if name in self._global_names else "local"
                owner = None
            else:
                scope = "class" if owner else "module"

            if scope != "local":
                # Two names for one object cannot be told apart
                known = value if len(targets) == 1 else None
                object_name = owner or ("?" if scope == "instance" else "")
                self.values.setdefault((object_name, name), []).append(known)
            if owner:
                self.attributes.setdefault((owner, name), []).append(exclusive)
            if lock_type and value is not None:
                self.locks.append(LockInfo(name, lock_type, value.lineno, scope, owner))

    def visit_Assign(self, node: ast.Assign) -> None:
        self._visit_assignment(node.targets, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self._visit_assignment([node.target], node.value)
        self.generic_visit(node)

    def _visit_import(self, node: ast.Import | ast.ImportFrom) -> None:
        for alias in node.names:
            name = alias.asname or alias.name
            self.values.setdefault(("", name), []).append(None)

    visit_Import = visit_ImportFrom = _visit_import

    def visit_Call(self, node: ast.Call) -> None:
        lock_type = _lock_type(node)
        if lock_type and id(node) not in self._named_calls:
            self.locks.append(LockInfo("_anonymous", lock_type, node.lineno, "local"))
        self.generic_visit(node)


class ConcurrencyVisitor(ast.NodeVisitor):
    """Find shared mutable state, and the locks held at each access to it.

    A lock that is released by a helper function, through a bound method or by
    calling ``__exit__`` still counts as held. A release() of something else that
    may be a held lock ends the protection by that lock.

    The visitor follows the order of execution. ``_held`` has the locks that are
    held on every path to the current statement, so where paths meet, a lock counts
    as held only if it is held on all of them.
    """

    def __init__(self, file_path: str) -> None:
        self.context = AnalysisContext(file_path=file_path)
        self._class_stack: list[str] = []
        self._function_stack: list[str] = []
        self._scopes: list[_Scope] = []
        self._lock_attributes: dict[tuple[str, str], list[bool | None]] = {}
        self._in_condition = False

        self._held: Held = ()
        self._terminated = False  # The current path has left the block
        # Every release and every assignment to a variable so far, in order
        self._events: list[Event] = []
        # For each enclosing loop, the state at each break (True) or continue
        self._loop_exits: list[list[tuple[bool, Held]]] = []
        # Local variable -> the reads of shared state its value was computed from
        self._derived: dict[str, list[StateAccess]] = {}
        # Variable of this function -> the lock that each assignment so far gives it,
        # or None for any other value
        self._bindings: dict[str, set[str | None]] = {}
        # Locals of this function that a nested one may assign at any time
        self._shared_locals: set[str] = set()
        self._values: dict[tuple[str, str], list[ast.AST | None]] = {}
        # Lock, as written in this function -> which lock it is, if that is known
        self._identities: dict[str, str | None] = {}

    def analyze(self, tree: ast.Module) -> AnalysisContext:
        """Analyze AST and return context."""
        collector = _LockCollector()
        collector.visit(tree)
        self.context.locks = collector.locks
        self._lock_attributes = collector.attributes
        self._values = collector.values
        self.context.families = collector.families

        self._scopes.append(_BindingCollector("module").collect(tree.body))
        self._visit_all(tree.body)
        return self.context

    # Definitions

    @staticmethod
    def _is_dataclass(node: ast.ClassDef) -> bool:
        """Return True if the class has a @dataclass decorator."""
        for decorator in node.decorator_list:
            func = decorator.func if isinstance(decorator, ast.Call) else decorator
            if _last_name(func) == "dataclass":
                return True
        return False

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """Visit class definition to find class variables."""
        self._forget_value(node.name)
        for expr in (*node.decorator_list, *node.bases, *node.keywords):
            self.visit(expr)

        # Dataclass annotations are instance fields, not shared class-level state — skip them.
        if not self._is_dataclass(node):
            self._record_class_variables(node)

        self._class_stack.append(node.name)
        self._scopes.append(_BindingCollector("class").collect(node.body))
        self._visit_all(node.body)
        self._scopes.pop()
        self._class_stack.pop()

    def _record_class_variables(self, node: ast.ClassDef) -> None:
        """Record the assignments at class level."""
        for item in node.body:
            if isinstance(item, ast.Assign):
                targets = item.targets
                inferred_type = _infer_type(item.value)
            elif isinstance(item, ast.AnnAssign):
                targets = [item.target]
                inferred_type = _get_annotation_type(item.annotation)
            else:
                continue

            for target in targets:
                # Track all class variables except constants (all uppercase)
                # Even if initial value is immutable, the variable can be reassigned
                if isinstance(target, ast.Name) and not _is_constant(target.id):
                    self.context.shared_states.append(
                        {
                            "name": target.id,
                            "type": "class_variable",
                            "class_name": node.name,
                            "line_number": item.lineno,
                            "col_offset": item.col_offset,
                            "inferred_type": inferred_type,
                            "value_ast": item.value,
                        }
                    )

    def _visit_function(self, node: FunctionNode) -> None:
        """Visit function definition."""
        self._forget_value(node.name)
        # Decorators and defaults are evaluated here, the body when it is called.
        self._visit_all(node.decorator_list)
        self._visit_defaults(node.args)
        name = ".".join([*self._class_stack, *self._function_stack, node.name])
        self._visit_deferred(
            f"{name}:{node.lineno}",
            [node.args, *node.body],
            lambda: self._visit_all(node.body),
        )

    visit_FunctionDef = visit_AsyncFunctionDef = _visit_function

    def visit_Lambda(self, node: ast.Lambda) -> None:
        """Visit a lambda, whose body runs when it is called."""
        self._visit_defaults(node.args)
        self._visit_deferred(
            f"<lambda>:{node.lineno}",
            [node.args, node.body],
            lambda: self.visit(node.body),
        )

    def _visit_defaults(self, args: ast.arguments) -> None:
        self._visit_all(args.defaults)
        self._visit_all(d for d in args.kw_defaults if d is not None)

    def _visit_deferred(
        self, name: str, nodes: Iterable[ast.AST], visit_body: Callable[[], None]
    ) -> None:
        """Visit a function body, which does not run under the current locks."""
        saved = (self._held, self._terminated, self._events, self._loop_exits)
        outer = (self._in_condition, self._derived, self._shared_locals)
        known = (self._identities, self._bindings)
        nodes = list(nodes)
        arguments = (n for n in nodes if isinstance(n, ast.arguments))
        self._identities = {}
        self._bindings = {
            n.arg: {None} for a in arguments for n in ast.walk(a) if isinstance(n, ast.arg)
        }
        declared = (n for node in nodes for n in ast.walk(node))
        self._shared_locals = {
            name for n in declared if isinstance(n, ast.Nonlocal) for name in n.names
        }
        self._derived = {}
        self._held, self._terminated, self._events, self._loop_exits = (), False, [], []
        self._in_condition = False
        self._function_stack.append(name)
        self._scopes.append(_BindingCollector("function").collect(nodes))
        visit_body()
        self._scopes.pop()
        self._function_stack.pop()
        self._in_condition, self._derived, self._shared_locals = outer
        self._identities, self._bindings = known
        self._held, self._terminated, self._events, self._loop_exits = saved

    def _visit_comprehension(
        self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp
    ) -> None:
        """Visit a comprehension, whose targets are its own names."""
        targets = (n for g in node.generators for n in ast.walk(g.target))
        names = {n.id for n in targets if isinstance(n, ast.Name)}
        self.visit(node.generators[0].iter)
        self._scopes.append(_Scope("comprehension", bound=names))
        for index, generator in enumerate(node.generators):
            if index:
                self.visit(generator.iter)
            self.visit(generator.target)
            self._visit_all(generator.ifs)
        if isinstance(node, ast.DictComp):
            self.visit(node.key)
            self.visit(node.value)
        else:
            self.visit(node.elt)
        self._scopes.pop()

    visit_ListComp = visit_SetComp = _visit_comprehension
    visit_DictComp = visit_GeneratorExp = _visit_comprehension

    # Control flow

    def _visit_all(self, nodes: Iterable[ast.AST]) -> None:
        for node in nodes:
            self.visit(node)

    def _branch(self, held: Held, visit: Callable[[], None]) -> Held | None:
        """Visit one path. Return the locks held at its end, or None if it leaves."""
        self._held, self._terminated = held, False
        visit()
        return None if self._terminated else self._held

    def _join(self, exits: Iterable[Held | None], otherwise: Held) -> None:
        """Continue after the paths that reach the end."""
        reached = [held for held in exits if held is not None]
        self._terminated = not reached
        self._held = _common(*reached) if reached else otherwise

    def _visit_exit(self, node: ast.Return | ast.Raise) -> None:
        self.generic_visit(node)
        self._terminated = True

    visit_Return = visit_Raise = _visit_exit

    def _visit_loop_exit(self, node: ast.Break | ast.Continue) -> None:
        if self._loop_exits:
            self._loop_exits[-1].append((isinstance(node, ast.Break), self._held))
        self._terminated = True

    visit_Break = visit_Continue = _visit_loop_exit

    def _visit_test(self, test: ast.expr) -> None:
        in_condition, self._in_condition = self._in_condition, True
        self.visit(test)
        self._in_condition = in_condition

    def visit_If(self, node: ast.If) -> None:
        """Visit both branches, including ``if lock.acquire(...)``."""
        self._visit_test(node.test)
        start = self._held
        if_true = (*start, *self._acquired_if(node.test, True))
        if_false = (*start, *self._acquired_if(node.test, False))
        self._join(
            [
                self._branch(if_true, lambda: self._visit_all(node.body)),
                self._branch(if_false, lambda: self._visit_all(node.orelse)),
            ],
            otherwise=start,
        )

    def visit_IfExp(self, node: ast.IfExp) -> None:
        """Visit a ternary."""
        self._visit_test(node.test)
        self.visit(node.body)
        self.visit(node.orelse)

    def _visit_loop(self, node: LoopNode) -> None:
        """Visit a loop, whose later rounds start with what earlier ones left."""
        if not isinstance(node, ast.While):
            self.visit(node.iter)

        def visit_body() -> None:
            if isinstance(node, ast.While):
                self._visit_test(node.test)
                self._held = (*self._held, *self._acquired_if(node.test, True))
            else:
                self.visit(node.target)
            self._visit_all(node.body)

        start = self._held
        while True:
            accesses = len(self.context.state_accesses)
            states = len(self.context.shared_states)
            bindings = {name: set(keys) for name, keys in self._bindings.items()}
            self._loop_exits.append([])
            end = self._branch(start, visit_body)
            exits = self._loop_exits.pop()
            if end is not None:
                exits.append((False, end))
            entry = _common(start, *(held for _, held in exits))
            if entry == start and bindings == self._bindings:
                break
            # A later round begins without a lock that the body releases, or with a
            # variable that it assigns: visit it again.
            del self.context.state_accesses[accesses:]
            del self.context.shared_states[states:]
            start = entry

        # A break leaves the loop without running the else block.
        ends: list[Held | None] = [held for is_break, held in exits if is_break]
        self._held = start
        if not isinstance(node, ast.While):
            ends.append(self._branch(start, lambda: self._visit_all(node.orelse)))
        elif not (isinstance(node.test, ast.Constant) and node.test.value):
            finished = (*start, *self._acquired_if(node.test, False))
            ends.append(self._branch(finished, lambda: self._visit_all(node.orelse)))
        self._join(ends, otherwise=start)

    visit_For = visit_AsyncFor = visit_While = _visit_loop

    def _visit_with(self, node: ast.With | ast.AsyncWith) -> None:
        """Visit ``with``. Each item is entered with the earlier ones held."""
        before = self._held
        own: list[_Release] = []
        may_suppress = False
        mark = len(self._events)
        loop_exits = self._loop_exits[-1] if self._loop_exits else []
        first_exit = len(loop_exits)
        for item in node.items:
            self.visit(item.context_expr)
            lock = self._lock_key(item.context_expr)
            if lock:
                self._held = (*self._held, lock)
                own.append(
                    _Release(lock, frozenset({self._identities.get(lock)}), False)
                )
            else:
                may_suppress = True  # A lock never does, anything else might
            if item.optional_vars:
                self.visit(item.optional_vars)
        self._visit_all(node.body)
        loop_exits[first_exit:] = [
            (is_break, _after(held, own, self._identities))
            for is_break, held in loop_exits[first_exit:]
        ]
        # If the body released the lock, this releases whatever took its place
        self._held = _after(self._held, own, self._identities)
        if may_suppress:
            # The body may have raised at any point, also before it would return
            after_error = _after(before, self._events[mark:], self._identities)
            ended = after_error if self._terminated else self._held
            self._held, self._terminated = _common(ended, after_error), False

    visit_With = visit_AsyncWith = _visit_with

    def _visit_try(self, node: ast.Try | ast.TryStar) -> None:
        """Visit ``try``, including ``finally: lock.release()``."""
        body = list(node.body)
        # Nothing between a leading acquire() and the next statement can raise, so
        # it holds in the handlers just as if it stood before the try.
        while body and self._acquired_by_statement(body[0]):
            self.visit(body.pop(0))

        start = self._held
        mark = len(self._events)
        loop_exits = self._loop_exits[-1] if self._loop_exits else []
        first_exit = len(loop_exits)
        end = self._branch(start, lambda: self._visit_all(body))
        # The body may raise at any point, so a lock it releases may be gone. The
        # else block is not covered by the handlers.
        on_error = _after(start, self._events[mark:], self._identities)
        if end is not None:
            end = self._branch(end, lambda: self._visit_all(node.orelse))
        ends = [end]

        for handler in node.handlers:
            ends.append(self._branch(on_error, partial(self.visit, handler)))

        if node.finalbody:
            reached = [held for held in ends if held is not None]
            on_exit = _common(_after(start, self._events[mark:], self._identities), *reached)
            mark = len(self._events)
            last_exit = len(loop_exits)
            final = self._branch(on_exit, lambda: self._visit_all(node.finalbody))
            if final is None:
                # Leaving from finally replaces every other way out
                ends = []
                del loop_exits[first_exit:last_exit]
            else:
                events = self._events[mark:]
                gained = _without(final, on_exit)
                ends = [
                    None if held is None else (*_after(held, events, self._identities), *gained)
                    for held in ends
                ]
                loop_exits[first_exit:last_exit] = [
                    (is_break, (*_after(held, events, self._identities), *gained))
                    for is_break, held in loop_exits[first_exit:last_exit]
                ]
        self._join(ends, otherwise=start)

    visit_Try = visit_TryStar = _visit_try

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        """Visit a handler, which binds its name first."""
        if node.type:
            self.visit(node.type)
        if node.name:
            self._forget_value(node.name)
        self._visit_all(node.body)

    def visit_Match(self, node: ast.Match) -> None:
        """Visit the cases as alternatives."""
        self.visit(node.subject)
        for case in node.cases:
            # A pattern may bind its names even if the case is not taken
            for pattern in ast.walk(case.pattern):
                if isinstance(pattern, ast.MatchAs | ast.MatchStar) and pattern.name:
                    self._forget_value(pattern.name)
                elif isinstance(pattern, ast.MatchMapping) and pattern.rest:
                    self._forget_value(pattern.rest)
        start = self._held
        ends: list[Held | None] = []
        last = node.cases[-1]
        if last.guard or not (
            isinstance(last.pattern, ast.MatchAs) and last.pattern.pattern is None
        ):
            ends.append(start)  # No case may match
        for case in node.cases:

            def visit_case(case: ast.match_case = case) -> None:
                if case.guard:
                    self._visit_test(case.guard)
                self._visit_all(case.body)

            ends.append(self._branch(start, visit_case))
        self._join(ends, otherwise=start)

    # Locks

    def _find_scope(self, name: str) -> _Scope | None:
        """Return the scope a bare name belongs to, or None if nothing binds it."""
        for depth, scope in enumerate(reversed(self._scopes)):
            if scope.kind == "class" and depth:
                continue  # Functions do not see the names of the class body
            if name in scope.global_names:
                return self._scopes[0]
            if name in scope.bound:
                return scope
        return None

    def _is_global(self, name: str) -> bool:
        scope = self._find_scope(name)
        return scope is None or scope.kind == "module"

    def _lock_key(self, node: ast.expr) -> str | None:
        """Return a key for the lock an expression denotes, or None if it is none.

        The key is the expression itself, or the one that its variable stands for.
        When in doubt the answer is None: taking something else for a lock hides
        real races.
        """
        if isinstance(node, ast.Await):
            return self._lock_key(node.value)
        if isinstance(node, ast.Call):
            if _is_method(node, "acquire"):
                return self._lock_key(node.func.value)  # type: ignore[attr-defined]
            name = _last_name(node.func)
            # A lock constructed in the with statement is shared with nobody.
            if name is None or name in LOCK_TYPES or not _looks_like_lock(name):
                return None
            # A method called rlock gives a new RLock or the reader side of a lock.
            if name.lower().endswith("rlock"):
                return None
        elif isinstance(node, ast.Name):
            for fact in self._held:
                if isinstance(fact, _Alias) and fact.variable == node.id:
                    return fact.lock
            bindings = self._bindings.get(node.id, set())
            if len(bindings) == 1 and (only := next(iter(bindings))):
                return only  # Whatever path led here, unless it is not yet assigned
            if not self._is_lock_name(node.id):
                return None
        elif not (isinstance(node, ast.Attribute) and self._is_lock_attribute(node)):
            return None
        key = ast.unparse(node)
        self._identities[key] = self._lock_identity(node)
        return key

    def _lock_identity(self, node: ast.AST | None, depth: int = 0) -> str | None:
        """Return which lock an expression denotes, or None if that is not known.

        It is known for a variable of the module, and for an attribute reached
        through self, cls or the class, if the file assigns it nothing but new locks.
        """
        if isinstance(node, ast.Name) and self._is_global(node.id):
            owner, name = "", node.id
            values = self._values.get(("", name), [])
        elif isinstance(node, ast.Attribute):
            family = self._family(node.value)
            if family is None:
                return None
            owner, name = f"{family}.", node.attr
            values = [
                value
                for (owner_class, attribute), assigned in self._values.items()
                if owner_class  # Not a variable of the module
                and attribute == name
                # An object of any other name may be one of this class
                and self.context.families.get(owner_class, family) == family
                for value in assigned
            ]
        else:
            return None

        created = [v for v in values if not _is_none(v)]
        if not created or not all(map(_lock_type, created)):
            return None
        shared = [lock for v in created if (lock := _shared_lock(v)) is not None]
        if shared:
            # Condition(lock) is another name of the lock
            same = len(created) == 1 and depth < 5
            return self._lock_identity(shared[0], depth + 1) if same else None
        return owner + name

    def _family(self, node: ast.AST) -> str | None:
        """Return the family if the expression is a class, self or cls."""
        if not isinstance(node, ast.Name):
            return None
        if node.id in ("self", "cls"):
            name = self._class_stack[-1] if self._class_stack else None
        else:
            name = node.id if self._is_global(node.id) else None
        return self.context.families.get(name) if name else None

    def _is_lock_name(self, name: str) -> bool:
        scope = self._find_scope(name)
        if scope is not None and name in scope.locks:
            own = next(s for s in reversed(self._scopes) if s.kind != "comprehension")
            if scope is own and scope.kind == "function":
                return False  # Every call makes its own lock
            return scope.locks[name]
        return _looks_like_lock(name)

    def _is_lock_attribute(self, node: ast.Attribute) -> bool:
        owner = None
        if isinstance(node.value, ast.Name):
            owner = node.value.id
            if owner in ("self", "cls"):
                owner = self._class_stack[-1] if self._class_stack else None
        assigned = self._lock_attributes.get((owner, node.attr)) if owner else None
        if assigned is None:
            # Created by another class, such as a base class or the object's own
            assigned = [
                value
                for (_, name), values in self._lock_attributes.items()
                if name == node.attr
                for value in values
            ]
        created = [exclusive for exclusive in assigned if exclusive is not None]
        return all(created) if created else _looks_like_lock(node.attr)

    def _acquired_by_statement(self, node: ast.stmt) -> str | None:
        """Return the lock if the statement is an acquire() that cannot fail.

        ``assert lock.acquire()`` is not one, because ``python -O`` removes it.
        """
        if not isinstance(node, ast.Expr | ast.Assign | ast.AnnAssign):
            return None
        call = node.value.value if isinstance(node.value, ast.Await) else node.value
        if not isinstance(call, ast.Call) or not _is_method(call, "acquire"):
            return None
        # With a timeout, or without blocking, the ignored result may be False. That
        # includes timeout=-1, which is no limit to the locks of threading, but makes
        # those of multiprocessing return at once.
        blocking = [*call.args, *(k.value for k in call.keywords)]
        if len(blocking) > 1 or any(k.arg != "blocking" for k in call.keywords):
            return None
        if any(not (isinstance(b, ast.Constant) and b.value == 1) for b in blocking):
            return None
        return self._lock_key(call)

    def _acquired_if(self, test: ast.expr, outcome: bool) -> Held:
        """Return the locks that are held when the condition has the outcome."""
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return self._acquired_if(test.operand, not outcome)
        if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And) is outcome:
            # Every operand of a true "and", or of a false "or", has the outcome
            locks = [k for v in test.values for k in self._acquired_if(v, outcome)]
            return tuple(dict.fromkeys(locks))
        if not outcome:
            return ()
        if isinstance(test, ast.Name):
            return tuple(
                entry.lock
                for entry in self._held
                if isinstance(entry, _Attempt)
                and entry.variable == test.id
                and entry.lock not in self._held
            )
        call = test.value if isinstance(test, ast.Await | ast.NamedExpr) else test
        if isinstance(call, ast.Call) and _is_method(call, "acquire"):
            lock = self._lock_key(call)
            return (lock,) if lock else ()
        return ()

    def _record_acquire(self, node: ast.Expr | ast.Assign | ast.AnnAssign) -> None:
        """Update the state if the statement is ``[x =] lock.acquire(...)``."""
        lock = self._acquired_by_statement(node)
        if lock:
            self._held = (*self._held, lock)
            return
        call = node.value.value if isinstance(node.value, ast.Await) else node.value
        variable = self._assigned_local(node)
        if variable and isinstance(call, ast.Call) and _is_method(call, "acquire"):
            lock = self._lock_key(call)
            if lock:
                self._held = (*self._held, _Attempt(variable, lock))

    def _assigned_local(self, node: ast.stmt, shared: bool = False) -> str | None:
        """Return the local variable if the statement assigns to one and no more.

        One that a nested function may assign is returned only if shared is set.
        """
        target: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign):
            target = node.target
        if (
            isinstance(target, ast.Name)
            and not self._is_global(target.id)
            and (shared or target.id not in self._shared_locals)
        ):
            return target.id
        return None

    def _forget_value(self, variable: str) -> None:
        """Drop what is known about the old value of a variable.

        That includes the locks it referred to: a later release of one cannot be
        recognized, because the variable no longer leads to it.
        """
        if self._scopes[-1].kind == "comprehension":
            if variable in self._scopes[-1].bound:
                return  # A name of its own
        self._derived.pop(variable, None)
        self._bindings.setdefault(variable, set()).add(None)
        self._apply(variable)

    def _apply(self, event: Event) -> None:
        self._events.append(event)
        self._held = _after(self._held, [event], self._identities)

    def _release(self, node: ast.expr) -> _Release:
        """Return the event for ``node.release()``."""
        key = self._lock_key(node)
        identities = {self._lock_identity(node)}
        if isinstance(node, ast.Name):
            if key and key != node.id:
                identities = {self._identities.get(key)}
            elif bindings := self._bindings.get(node.id):
                identities = {self._identities.get(b) if b else None for b in bindings}
        return _Release(key, frozenset(identities), key in self._held)

    def _visit_import(self, node: ast.Import | ast.ImportFrom) -> None:
        for alias in node.names:
            self._forget_value(alias.asname or alias.name.split(".")[0])

    visit_Import = visit_ImportFrom = _visit_import

    def visit_Expr(self, node: ast.Expr) -> None:
        """Visit an expression statement, which may be ``lock.acquire()``."""
        self.generic_visit(node)
        self._record_acquire(node)

    # State accesses

    def visit_Assign(self, node: ast.Assign) -> None:
        """Find module-level assignments and track state access."""
        self._record_module_globals(node, node.targets, _infer_type(node.value))
        self._visit_assignment(node, node.value, node.targets)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        """Visit an annotated assignment. Without a value it assigns nothing."""
        if node.value is not None:
            self._record_module_globals(
                node, [node.target], _get_annotation_type(node.annotation)
            )
            self._visit_assignment(node, node.value, [node.target])

    def _visit_assignment(
        self,
        node: ast.Assign | ast.AnnAssign,
        value: ast.expr,
        targets: Sequence[ast.expr],
    ) -> None:
        """Visit the value and then the targets, and note what a variable holds."""
        recorded = len(self.context.state_accesses)
        self.visit(value)
        accesses = self.context.state_accesses[recorded:]
        refers = isinstance(value, ast.Name | ast.Attribute)
        lock = self._lock_key(value) if refers else None
        variable = self._assigned_local(node)
        bindings = set(self._bindings.get(variable, ())) if variable else set()
        self._visit_all(targets)
        self._record_acquire(node)
        if variable and lock and not _begins_with(lock, variable):
            self._held = (*self._held, _Alias(variable, lock))
            self._bindings[variable] = {*bindings, lock}
        variable = self._assigned_local(node, shared=True)
        if variable:
            self._derived[variable] = [a for a in accesses if a.access_type == "read"]

    def _record_module_globals(
        self,
        node: ast.Assign | ast.AnnAssign,
        targets: Sequence[ast.expr],
        inferred_type: str,
    ) -> None:
        """Record module-level mutable state (not in any class or function)."""
        if self._class_stack or self._function_stack:
            return
        for target in targets:
            # Track module globals except constants and private names
            if (
                isinstance(target, ast.Name)
                and not target.id.startswith("__")
                and not _is_constant(target.id)
            ):
                self.context.shared_states.append(
                    {
                        "name": target.id,
                        "type": "module_global",
                        "line_number": node.lineno,
                        "col_offset": node.col_offset,
                        "inferred_type": inferred_type,
                        "value_ast": node.value,
                    }
                )

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        """Track augmented assignments (+=, -=, etc.)."""
        self.visit(node.value)
        if isinstance(node.target, ast.Name):
            self._forget_value(node.target.id)
        self._record_state_access(node.target, "read_write")
        self._visit_operands(node.target)

    def _visit_reference(
        self, node: ast.Name | ast.Attribute | ast.Subscript
    ) -> None:
        """Track a read, or an assignment or deletion."""
        if isinstance(node, ast.Name):
            if not isinstance(node.ctx, ast.Load):
                self._forget_value(node.id)
            elif self._in_condition:
                # Testing a copy of the state is a check of the state
                for access in self._derived.get(node.id, ()):
                    access.in_condition = True
        if not isinstance(node.ctx, ast.Load):
            self._record_state_access(node, "write")
            self._visit_operands(node)
        elif isinstance(node, ast.Subscript):
            self.generic_visit(node)
        else:
            self._record_state_access(node, "read")
            self._visit_operands(node)

    visit_Name = visit_Attribute = visit_Subscript = _visit_reference

    def visit_Call(self, node: ast.Call) -> None:
        """Track calls that change a container, and releases of a lock."""
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in MUTATING_METHODS:
            self._visit_operands(func)
            self._visit_all([*node.args, *node.keywords])
            self._record_state_access(func.value, "write", is_method_call=True)
            return

        self.generic_visit(node)
        if isinstance(func, ast.Attribute) and func.attr == "release":
            release = self._release(func.value)
            # A release of a lock has no arguments, one of something in a pool has
            if release.exact or not (node.args or node.keywords):
                self._apply(release)

    def _visit_operands(self, node: ast.expr) -> None:
        """Visit what a reference evaluates on the way, such as its subscripts."""
        while isinstance(node, ast.Attribute | ast.Subscript):
            if isinstance(node, ast.Subscript):
                self.visit(node.slice)
            node = node.value
        if not isinstance(node, ast.Name):
            self.visit(node)

    def _record_state_access(
        self, node: ast.expr, access_type: str, is_method_call: bool = False
    ) -> None:
        """Record an access to potentially shared state."""
        if not self._function_stack:
            return  # Importing a module is single-threaded

        name = self._extract_name(node)
        if name is None or name.startswith("__"):
            return
        root = name.partition(".")[0]
        is_global = bool(root) and self._is_global(root)
        if "." not in name and not is_global:
            return  # A local variable

        held = [lock for lock in self._held if isinstance(lock, str)]
        receiver: ast.expr | None = node
        while isinstance(receiver, ast.Subscript):
            receiver = receiver.value
        # Only the attribute itself, not what is reached through it
        receiver = receiver.value if isinstance(receiver, ast.Attribute) else None
        self.context.state_accesses.append(
            StateAccess(
                name=name,
                access_type=access_type,
                line_number=node.lineno,
                col_offset=node.col_offset,
                in_lock_context=bool(held),
                lock_name=held[-1] if held else None,
                function=self._function_stack[-1],
                is_global=is_global,
                in_condition=self._in_condition,
                is_method_call=is_method_call,
                locks=tuple(self._identities[lock] for lock in held),
                owner=self._family(receiver) if receiver else None,
            )
        )

    def _extract_name(self, node: ast.expr) -> str | None:
        """Extract the dotted name from AST node, ignoring subscripts.

        The name starts with a dot if the first part is not a variable.
        """
        attributes: list[str] = []
        while isinstance(node, ast.Attribute | ast.Subscript):
            if isinstance(node, ast.Attribute):
                attributes.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            attributes.append(node.id)
        elif attributes:
            attributes.append("")
        return ".".join(reversed(attributes)) or None


def analyze_file(file_path: str | Path) -> AnalysisContext:
    """Analyze a Python file for race conditions.

    A file that cannot be read or parsed yields a context with ``parse_error`` set.
    """
    file_path = Path(file_path)
    try:
        tree = ast.parse(file_path.read_bytes(), filename=str(file_path))
        return ConcurrencyVisitor(str(file_path)).analyze(tree)
    except (OSError, SyntaxError, ValueError, RecursionError, MemoryError) as e:
        return AnalysisContext(
            file_path=str(file_path), parse_error=f"{type(e).__name__}: {e}"
        )
