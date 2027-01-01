"""AST analysis for detecting shared state and threading primitives."""

import ast
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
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
    parse_error: str | None = None  # Set when the file could not be analyzed


@dataclass(frozen=True)
class _Attempt:
    """A variable that is true if the lock was acquired, as in ``ok = l.acquire(0)``."""

    variable: str
    lock: str


# The locks held at a point, and the attempts whose result is not yet known
Held = tuple[str | _Attempt, ...]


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


def _without(state: Held, released: Iterable[str | _Attempt]) -> Held:
    """Return the state after the given releases."""
    remaining = list(state)
    for lock in released:
        if lock in remaining:
            remaining.remove(lock)
        # The result of an earlier attempt says nothing about a released lock
        remaining = [
            r for r in remaining if not (isinstance(r, _Attempt) and r.lock == lock)
        ]
    return tuple(remaining)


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
        self._class_stack: list[str] = []
        self._in_function = False
        self._global_names: set[str] = set()
        self._named_calls: set[int] = set()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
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
        self, targets: Sequence[ast.AST], value: ast.AST | None
    ) -> None:
        lock_type = _lock_type(value)
        exclusive = None
        if lock_type and isinstance(value, ast.Call):
            self._named_calls.add(id(value))
            exclusive = _is_exclusive_lock(value)

        for target in targets:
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

    def visit_Call(self, node: ast.Call) -> None:
        lock_type = _lock_type(node)
        if lock_type and id(node) not in self._named_calls:
            self.locks.append(LockInfo("_anonymous", lock_type, node.lineno, "local"))
        self.generic_visit(node)


class ConcurrencyVisitor(ast.NodeVisitor):
    """Find shared mutable state, and the locks held at each access to it.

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
        # Every explicit release so far, in order, and every attempt forgotten
        self._released: list[str | _Attempt] = []
        # For each enclosing loop, the state at each break (True) or continue
        self._loop_exits: list[list[tuple[bool, Held]]] = []
        # Local variable -> the reads of shared state its value was computed from
        self._derived: dict[str, list[StateAccess]] = {}

    def analyze(self, tree: ast.Module) -> AnalysisContext:
        """Analyze AST and return context."""
        collector = _LockCollector()
        collector.visit(tree)
        self.context.locks = collector.locks
        self._lock_attributes = collector.attributes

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
                inferred_type = self._infer_type(item.value)
            elif isinstance(item, ast.AnnAssign):
                targets = [item.target]
                inferred_type = self._get_annotation_type(item.annotation)
            else:
                continue

            for target in targets:
                # Track all class variables except constants (all uppercase)
                # Even if initial value is immutable, the variable can be reassigned
                if isinstance(target, ast.Name) and not self._is_constant(target.id):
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
        saved = (self._held, self._terminated, self._released, self._loop_exits)
        in_condition, derived = self._in_condition, self._derived
        self._derived = {}
        self._held, self._terminated, self._released, self._loop_exits = (), False, [], []
        self._in_condition = False
        self._function_stack.append(name)
        self._scopes.append(_BindingCollector("function").collect(nodes))
        visit_body()
        self._scopes.pop()
        self._function_stack.pop()
        self._in_condition, self._derived = in_condition, derived
        self._held, self._terminated, self._released, self._loop_exits = saved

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
            self._loop_exits.append([])
            end = self._branch(start, visit_body)
            exits = self._loop_exits.pop()
            if end is not None:
                exits.append((False, end))
            entry = _common(start, *(held for _, held in exits))
            if entry == start:
                break
            # The body releases a lock it began with: visit it again without it.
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
        own: list[str] = []
        may_suppress = False
        mark = len(self._released)
        loop_exits = self._loop_exits[-1] if self._loop_exits else []
        first_exit = len(loop_exits)
        for item in node.items:
            self.visit(item.context_expr)
            lock = self._lock_key(item.context_expr)
            if lock:
                self._held = (*self._held, lock)
                own.append(lock)
            else:
                may_suppress = True  # A lock never does, anything else might
            if item.optional_vars:
                self.visit(item.optional_vars)
        self._visit_all(node.body)
        loop_exits[first_exit:] = [
            (is_break, _without(held, own)) for is_break, held in loop_exits[first_exit:]
        ]
        if may_suppress:
            # The body may have raised at any point, also before it would return
            after_error = _without(before, self._released[mark:])
            ended = after_error if self._terminated else self._held
            self._held, self._terminated = _common(before, ended, after_error), False
        else:
            self._held = _common(before, self._held)

    visit_With = visit_AsyncWith = _visit_with

    def _visit_try(self, node: ast.Try | ast.TryStar) -> None:
        """Visit ``try``, including ``finally: lock.release()``."""
        body = list(node.body)
        # Nothing between a leading acquire() and the next statement can raise, so
        # it holds in the handlers just as if it stood before the try.
        while body and self._acquired_by_statement(body[0]):
            self.visit(body.pop(0))

        start = self._held
        mark = len(self._released)
        loop_exits = self._loop_exits[-1] if self._loop_exits else []
        first_exit = len(loop_exits)
        end = self._branch(start, lambda: self._visit_all(body))
        # The body may raise at any point, so a lock it releases may be gone. The
        # else block is not covered by the handlers.
        on_error = _without(start, self._released[mark:])
        if end is not None:
            end = self._branch(end, lambda: self._visit_all(node.orelse))
        ends = [end]

        for handler in node.handlers:
            ends.append(self._branch(on_error, lambda h=handler: self.visit(h)))

        if node.finalbody:
            reached = [held for held in ends if held is not None]
            on_exit = _common(_without(start, self._released[mark:]), *reached)
            mark = len(self._released)
            last_exit = len(loop_exits)
            final = self._branch(on_exit, lambda: self._visit_all(node.finalbody))
            if final is None:
                # Leaving from finally replaces every other way out
                ends = []
                del loop_exits[first_exit:last_exit]
            else:
                released = self._released[mark:]
                gained = _without(final, on_exit)
                ends = [
                    None if held is None else (*_without(held, released), *gained)
                    for held in ends
                ]
                loop_exits[first_exit:last_exit] = [
                    (is_break, (*_without(held, released), *gained))
                    for is_break, held in loop_exits[first_exit:last_exit]
                ]
        self._join(ends, otherwise=start)

    visit_Try = visit_TryStar = _visit_try

    def visit_Match(self, node: ast.Match) -> None:
        """Visit the cases as alternatives."""
        self.visit(node.subject)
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

        When in doubt the answer is None: taking something else for a lock hides
        real races.
        """
        if isinstance(node, ast.Await):
            return self._lock_key(node.value)
        if isinstance(node, ast.Call):
            if self._is_method(node, "acquire"):
                return self._lock_key(node.func.value)  # type: ignore[attr-defined]
            name = _last_name(node.func)
            # A lock constructed in the with statement is shared with nobody.
            if name is None or name in LOCK_TYPES or not _looks_like_lock(name):
                return None
            # A method called rlock gives a new RLock or the reader side of a lock.
            if name.lower().endswith("rlock"):
                return None
            return ast.unparse(node)
        if isinstance(node, ast.Name) and self._is_lock_name(node.id):
            return node.id
        if isinstance(node, ast.Attribute) and self._is_lock_attribute(node):
            return ast.unparse(node)
        return None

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

    @staticmethod
    def _is_method(node: ast.expr, name: str) -> bool:
        return (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == name
        )

    def _acquired_by_statement(self, node: ast.stmt) -> str | None:
        """Return the lock if the statement is an acquire() that cannot fail.

        ``assert lock.acquire()`` is not one, because ``python -O`` removes it.
        """
        if not isinstance(node, ast.Expr | ast.Assign | ast.AnnAssign):
            return None
        call = node.value.value if isinstance(node.value, ast.Await) else node.value
        if not isinstance(call, ast.Call) or not self._is_method(call, "acquire"):
            return None
        # With a timeout, or without blocking, the ignored result may be False. That
        # includes timeout=-1, which only threading.Lock takes for "no limit".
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
        if isinstance(call, ast.Call) and self._is_method(call, "acquire"):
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
        if variable and isinstance(call, ast.Call) and self._is_method(call, "acquire"):
            lock = self._lock_key(call)
            if lock:
                self._held = (*self._held, _Attempt(variable, lock))

    def _assigned_local(self, node: ast.stmt) -> str | None:
        """Return the local variable if the statement assigns to one and no more."""
        target: ast.expr | None = None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign):
            target = node.target
        if isinstance(target, ast.Name) and not self._is_global(target.id):
            return target.id
        return None

    def _forget_value(self, variable: str) -> None:
        """Drop what is known about the old value of a variable."""
        self._derived.pop(variable, None)
        for entry in self._held:
            if isinstance(entry, _Attempt) and entry.variable == variable:
                self._released.append(entry)
                self._held = _without(self._held, [entry])

    def visit_Expr(self, node: ast.Expr) -> None:
        """Visit an expression statement, which may be ``lock.acquire()``."""
        self.generic_visit(node)
        self._record_acquire(node)

    # State accesses

    def visit_Assign(self, node: ast.Assign) -> None:
        """Find module-level assignments and track state access."""
        self._record_module_globals(node, node.targets, self._infer_type(node.value))
        self._visit_assignment(node, node.value, node.targets)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        """Visit an annotated assignment. Without a value it assigns nothing."""
        if node.value is not None:
            self._record_module_globals(
                node, [node.target], self._get_annotation_type(node.annotation)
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
        self._visit_all(targets)
        self._record_acquire(node)
        variable = self._assigned_local(node)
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
                and not self._is_constant(target.id)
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
            lock = self._lock_key(func.value)
            if lock:
                self._released.append(lock)
                self._held = _without(self._held, [lock])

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

    @staticmethod
    def _is_constant(name: str) -> bool:
        return name.isupper() and "_" in name

    def _infer_type(self, node: ast.AST | None) -> str:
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

    def _get_annotation_type(self, node: ast.AST) -> str:
        """Extract type from type annotation."""
        if isinstance(node, ast.Subscript):
            node = node.value
        return _last_name(node) or "unknown"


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
