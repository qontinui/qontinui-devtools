"""Fix suggester for circular dependencies.

This module analyzes how the modules of an import cycle use each other, and suggests a
way to break the cycle that fits these uses.
"""

import ast
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .ast_utils import (
    CallSite,
    ImportStatement,
    Module,
    ProjectIndex,
    Scope,
    get_guard,
    get_last_name,
    iterate_scope,
)


@dataclass
class FixSuggestion:
    """A suggested fix for a circular dependency.

    Attributes:
        fix_type: Type of fix ('lazy_import', 'type_checking', 'restructure')
        description: Human-readable description of the fix
        code_example: The changes that apply the fix, or general advice
        affected_files: Files that would need to be modified
        break_point: Names the import at which to break the cycle
    """

    fix_type: str
    description: str
    code_example: str | None
    affected_files: list[str]
    break_point: str


@dataclass
class ImportEdge:
    """The statements with which one module of a cycle imports the next one."""

    importer: Module
    target: Module
    statements: list[ImportStatement]


@dataclass
class _Attempt:
    """How to defer an import of a cycle, and why this may not be safe."""

    edge: ImportEdge
    deferrals: list["_Deferral"] = field(default_factory=list)
    doubts: list[str] = field(default_factory=list)

    def add_doubt(self, doubt: str) -> None:
        if doubt not in self.doubts:
            self.doubts.append(doubt)


@dataclass
class _Deferral:
    """The names of one import that are not needed while the module is loaded."""

    statement: ImportStatement
    names: list[str]
    # Annotations to quote, for the names that stand in annotations
    annotations: dict[str, list[ast.expr]] = field(default_factory=dict)
    # Functions that use the names when they run
    functions: dict[Scope, list[str]] = field(default_factory=dict)


# Python calls these while it creates a class
_RUN_BY_CLASS_CREATION = {"__init_subclass__", "__set_name__", "__class_getitem__"}


# Where a string can stand for a name
_LOOKUPS = (
    ast.Call,
    ast.keyword,
    ast.Subscript,
    ast.Dict,
    ast.List,
    ast.Set,
    ast.Tuple,
)

# What reads annotations at run time
_ANNOTATION_READERS = {"get_type_hints", "get_annotations", "__annotations__"}

_LIMITS = (
    "The tool cannot see uses of a computed name, or whether something relies on what "
    "the import does besides defining names. Run your tests after the change."
)


class FixSuggester:
    """Suggests how to break import cycles of a project.

    One import that can be deferred is enough. An import can be deferred if the module
    does not need the imported names while it is loaded: they are used only in
    annotations (TYPE_CHECKING) or only in functions that run later (lazy import), and
    no other code seems to take them from the module, or to rely on the import. In doubt,
    the description of the suggestion names the import and the reason for the doubt.
    """

    def __init__(self, index: ProjectIndex) -> None:
        """Initialize the suggester.

        Args:
            index: The project that has the cycles
        """
        self.index = index
        self._taken: dict[Module, set[str]] | None = None
        self._mentioned: set[str] = set()
        # The modules that others use without an import of their own, with the users
        self._borrowed: dict[Module, set[str]] = {}

    def suggest(self, cycle: list[ImportEdge]) -> FixSuggestion:
        """Suggest how to break a cycle.

        Args:
            cycle: The imports that form the cycle

        Returns:
            A FixSuggestion with the recommended approach
        """
        running = self._find_functions_run_at_load([edge.importer for edge in cycle])
        lazy: FixSuggestion | None = None
        doubtful: _Attempt | None = None
        for edge in cycle:
            attempt = self._find_deferrals(edge, running)
            if not attempt:
                continue
            if attempt.doubts:
                if not doubtful or len(attempt.doubts) < len(doubtful.doubts):
                    doubtful = attempt
            elif not any(item.functions for item in attempt.deferrals):
                return _suggest_type_checking_fix(edge, attempt.deferrals)
            elif not lazy:
                lazy = _suggest_lazy_import_fix(edge, attempt.deferrals)
        return lazy or _suggest_restructure_fix(cycle, doubtful)

    def _find_deferrals(self, edge: ImportEdge, running: set[Scope]) -> _Attempt | None:
        """Return how to defer all imports of an edge, or None if that is impossible."""
        module = edge.importer
        attempt = _Attempt(edge)
        if module.is_package:
            attempt.add_doubt(
                f"'{module.name}' is a package, whose imports are there for its users"
            )
        if self._has_effects(edge.target):
            attempt.add_doubt(
                f"'{edge.target.name}' seems to change something else while it is loaded"
            )
        top_level = {
            statement.lineno
            for statement in module.tree.body
            if isinstance(statement, ast.Import | ast.ImportFrom)
        }
        deferred: set[str] = set()
        for statement in edge.statements:
            targets = self.index.get_import_targets(statement, module)
            names = [name for name, target in targets.items() if target is edge.target]
            # An import in a 'try' or an 'if' is there for a reason
            if statement.line_number not in top_level:
                attempt.add_doubt(
                    f"line {statement.line_number} imports it only under a condition"
                )
            deferral = _Deferral(statement, names)
            for name in names:
                if not self._add_uses(attempt, deferral, name, running):
                    return None
            attempt.deferrals.append(deferral)
            deferred.update(names)
        users = sorted(self._get_borrowers(edge, deferred))
        if users:
            others = f" and {len(users) - 1} more" if users[1:] else ""
            attempt.add_doubt(
                f"'{users[0]}'{others} can use '{edge.target.name}' without an import of "
                "its own, so this import may have to load it"
            )
        return attempt

    def _get_borrowers(self, edge: ImportEdge, deferred: set[str]) -> set[str]:
        """Return the modules that need an import of a cycle to have loaded the target.

        'import package.a' gives access to package.b as well, if 'a' imports that.
        """
        self._get_taken_names(edge.importer)
        users = set(self._borrowed.get(edge.target, ()))
        # The importer can do so beside the import that would be deferred
        for node, scope in edge.importer.code.attributes:
            found = self.index.resolve(node, scope)
            if found and found.kind == "module" and found.module is edge.target:
                root = node.value
                while isinstance(root, ast.Attribute):
                    root = root.value
                if isinstance(root, ast.Name) and root.id not in deferred:
                    users.add(edge.importer.name)
        return users

    def _add_uses(
        self, attempt: _Attempt, deferral: _Deferral, name: str, running: set[Scope]
    ) -> bool:
        """Add the uses of a name. Return False if the module needs it while loading."""
        module = attempt.edge.importer
        top = module.code.top
        if name == "*" or top.times_bound[name] != 1:
            return False
        if (
            name in (module.exports or ())
            or (module.exports is None and top.times_bound["__all__"])
            or name in self._get_taken_names(module)
        ):
            attempt.add_doubt(f"other code may take '{name}' from '{module.name}'")

        is_used = False
        reads_annotations = _reads_annotations(module)
        for use in module.code.uses:
            if use.node.id != name or use.scope.find(name) is not top:
                continue
            is_used = True
            functions = use.scope.get_functions()
            if not isinstance(use.node.ctx, ast.Load):
                return False
            if use.annotation:
                if reads_annotations:
                    attempt.add_doubt(
                        f"'{module.name}' reads annotations while it runs"
                    )
                annotations = deferral.annotations.setdefault(name, [])
                if use.annotation not in annotations:
                    annotations.append(use.annotation)
            elif functions:
                if not running.isdisjoint(functions):
                    attempt.add_doubt(
                        f"'{functions[-1].qualname}', which uses '{name}', may run while "
                        "the modules are loaded"
                    )
                names = deferral.functions.setdefault(functions[-1], [])
                if name not in names:
                    names.append(name)
            else:
                return False
        if not is_used:
            attempt.add_doubt(
                f"'{module.name}' does not use '{name}', so the import may be there for "
                "what it does"
            )
        return True

    def _get_taken_names(self, module: Module) -> set[str]:
        """Return the names that other code can take from a module.

        Strings count for every module, and so do attributes of an unknown object.
        """
        if self._taken is None:
            self._taken = {item: set() for item in self.index.modules.values()}
            for user in self.index.modules.values():
                self._mentioned |= _get_names_in_strings(user.tree)
                own = set(self.index.get_dependencies(user, at_load=True))
                for node, scope in user.code.attributes:
                    found = self.index.resolve(node, scope)
                    if (
                        found
                        and found.module
                        and found.kind == "module"
                        and found.module is not user
                        and not _is_loaded_by(found.module, own)
                    ):
                        self._borrowed.setdefault(found.module, set()).add(user.name)
                    owner = self.index.resolve(node.value, scope)
                    if owner and owner.module and owner.kind == "module":
                        self._taken[owner.module].add(node.attr)
                    elif not owner and not self._is_external(node.value, scope):
                        self._mentioned.add(node.attr)
                for statement in user.imports:
                    source = self.index.resolve_module(statement.module, user)
                    if source and source.module and statement.is_from_import:
                        names = set(statement.imported_names)
                        if "*" in names:
                            names = set(source.module.code.top.bindings)
                        self._taken[source.module] |= names
        return self._taken[module] | self._mentioned

    def _is_external(self, node: ast.expr, scope: Scope) -> bool:
        """Tell whether an expression is part of a module outside of the project."""
        while isinstance(node, ast.Attribute):
            node = node.value
        owner = scope.find(node.id) if isinstance(node, ast.Name) else None
        imported = (
            owner.bindings[node.id].imported
            if owner and isinstance(node, ast.Name)
            else None
        )
        return bool(
            imported and not self.index.resolve_module(imported[0], scope.module)
        )

    def _has_effects(self, module: Module) -> bool:
        """Tell whether a module seems to change others while it is loaded.

        It can register itself somewhere, for example. Then it matters when it is loaded.
        """
        top = module.code.top

        def is_imported(node: ast.expr, from_project: bool) -> bool:
            while isinstance(node, ast.Attribute | ast.Call | ast.Subscript):
                node = node.func if isinstance(node, ast.Call) else node.value
            binding = top.bindings.get(node.id) if isinstance(node, ast.Name) else None
            return bool(
                binding
                and binding.imported
                and not (
                    from_project
                    and not self.index.resolve_module(binding.imported[0], module)
                )
            )

        statements = [
            item
            for item in module.tree.body
            if not (isinstance(item, ast.If) and get_guard(item.test) == "main")
        ]
        for node, _ in iterate_scope(statements):
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                return True
            if isinstance(node, ast.Attribute | ast.Subscript):
                if isinstance(node.ctx, ast.Store) and is_imported(node, False):
                    return True
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                if any(is_imported(item, True) for item in node.decorator_list):
                    return True
        return False

    def _find_functions_run_at_load(self, modules: list[Module]) -> set[Scope]:
        """Return the functions that can run while one of the modules is loaded.

        Functions are compared by name only, so these can be too many, which at worst
        withholds a suggestion.
        """
        functions = [scope for module in modules for scope in module.code.functions]
        calls = [call for module in modules for call in module.code.calls]
        classes = [
            (scope.node.name, {get_last_name(base) for base in scope.node.bases})
            for module in modules
            for scope in module.code.classes.values()
            if isinstance(scope.node, ast.ClassDef)
        ]
        names = set(_RUN_BY_CLASS_CREATION)
        for call in calls:
            if not call.in_main and not call.scope.get_functions():
                names |= self._get_called_names(call)

        running: set[Scope] = set()
        while True:
            for _ in classes:  # A base can come after the classes that extend it
                known = len(names)
                for name, bases in classes:
                    if name in names:
                        names |= bases
                if len(names) == known:
                    break
            found = {
                scope
                for scope in functions
                if scope not in running and _is_called(scope, names)
            }
            if not found:
                return running
            running |= found
            for call in calls:
                if not found.isdisjoint(call.scope.get_functions()):
                    names |= self._get_called_names(call)

    def _get_called_names(self, call: CallSite) -> set[str]:
        """Return the names of the functions that a call can run."""
        names = {get_last_name(argument) for argument in call.arguments}
        root = call.function
        while isinstance(root, ast.Attribute | ast.Call | ast.Subscript):
            root = root.func if isinstance(root, ast.Call) else root.value
        scope = call.scope.find(root.id) if isinstance(root, ast.Name) else None
        imported = (
            scope.bindings[root.id].imported
            if scope and isinstance(root, ast.Name)
            else None
        )
        if not imported or self.index.resolve_module(imported[0], call.scope.module):
            names.add(get_last_name(call.function))
        return names - {"__init__"}  # super().__init__() would stand for every class


def _is_loaded_by(module: Module, imported: set[Module]) -> bool:
    """Tell whether imports load a module, or a part of it if it is a package."""
    return module in imported or (
        module.is_package
        and any(item.path.startswith(module.directory + os.sep) for item in imported)
    )


def _get_names_in_strings(tree: ast.Module) -> set[str]:
    """Return the names in strings that code could use to look something up.

    These are dotted ones, such as 'module.name', and those that are an argument, a key
    or part of a collection. The strings of __all__ and of annotations are left out.
    """
    names: set[str] = set()
    nodes: list[tuple[ast.AST, ast.AST]] = [(tree, tree)]
    while nodes:
        node, parent = nodes.pop()
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            parts = re.split(r"[.:]", node.value)
            if all(part.isidentifier() for part in parts if part) and (
                len(parts) > 1 or isinstance(parent, _LOOKUPS)
            ):
                names.update(parts)
        elif isinstance(node, ast.Assign | ast.AugAssign | ast.AnnAssign) and any(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in getattr(node, "targets", [getattr(node, "target", None)])
        ):
            continue
        for key, value in ast.iter_fields(node):
            if key not in ("annotation", "returns"):
                children = value if isinstance(value, list) else [value]
                nodes += [
                    (item, node) for item in children if isinstance(item, ast.AST)
                ]
    return names


def _reads_annotations(module: Module) -> bool:
    """Tell whether a module itself looks at annotations at run time."""
    return any(
        get_last_name(node) in _ANNOTATION_READERS
        for node in ast.walk(module.tree)
        if isinstance(node, ast.Name | ast.Attribute)
    ) or any(
        not _ANNOTATION_READERS.isdisjoint(statement.imported_names)
        for statement in module.imports
    )


def _is_called(function: Scope, names: set[str]) -> bool:
    """Tell whether one of the called names can stand for a function."""
    assert isinstance(function.node, ast.FunctionDef | ast.AsyncFunctionDef)
    name = function.node.name
    if name in names:
        return True
    # Creating an object can run __init__, and 'with' or an operator other such methods
    owner = function.parent.node if function.parent else None
    return (
        name.startswith("__")
        and isinstance(owner, ast.ClassDef)
        and owner.name in names
    )


def _format_import(statement: ImportStatement, names: list[str]) -> str:
    """Return the import statement for some of the names that it binds."""
    kept = [
        (name, bound)
        for name, bound in zip(
            statement.imported_names, statement.bound_names, strict=False
        )
        if bound in names
    ]
    return str(
        ImportStatement(
            module=statement.module,
            imported_names=[name for name, _ in kept],
            is_from_import=statement.is_from_import,
            line_number=statement.line_number,
            file_path=statement.file_path,
            bound_names=[bound for _, bound in kept] or statement.bound_names,
        )
    )


def _has_lazy_annotations(module: Module) -> bool:
    """Tell whether a module has 'from __future__ import annotations'."""
    return any(
        statement.module == "__future__" and "annotations" in statement.imported_names
        for statement in module.imports
    )


def _is_string(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def _format_changes(edge: ImportEdge, deferrals: list[_Deferral]) -> str:
    """Return the changes to the importing module, one after the other."""
    steps: list[str] = []
    guarded: list[str] = []
    quoted: list[ast.expr] = []
    for deferral in deferrals:
        statement = deferral.statement
        step = (
            f"# {Path(edge.importer.path).name}, line {statement.line_number}: remove\n"
            f"{_format_import(statement, deferral.names)}"
        )
        others = [name for name in statement.bound_names if name not in deferral.names]
        if others:
            step += f"\n# and keep\n{_format_import(statement, others)}"
        steps.append(step)
        if deferral.annotations:
            guarded.append(_format_import(statement, list(deferral.annotations)))
            for annotations in deferral.annotations.values():
                quoted += [item for item in annotations if item not in quoted]
    if guarded:
        steps.append(
            "# After the other imports: add\nfrom typing import TYPE_CHECKING\n\n"
            "if TYPE_CHECKING:\n" + "\n".join(f"    {item}" for item in guarded)
        )
    for annotation in sorted(quoted, key=lambda item: item.lineno):
        if not (_has_lazy_annotations(edge.importer) or _is_string(annotation)):
            steps.append(
                f"# Line {annotation.lineno}: quote the annotation\n{ast.unparse(annotation)!r}"
            )
    for deferral in deferrals:
        for function, names in deferral.functions.items():
            line = getattr(function.node, "lineno", 0)
            steps.append(
                f"# {function.qualname}, line {line}: add before the first statement\n"
                f"{_format_import(deferral.statement, names)}"
            )
    return "\n\n".join(steps) + "\n"


def _suggest_type_checking_fix(
    edge: ImportEdge, deferrals: list[_Deferral]
) -> FixSuggestion:
    """Suggest an import under TYPE_CHECKING, for names used only in annotations."""
    return FixSuggestion(
        fix_type="type_checking",
        description=(
            "Use TYPE_CHECKING guard for type-only imports. "
            "This defers imports to type-checking time only, "
            "breaking the runtime circular dependency. "
            "Do not use it if something reads these annotations at run time, such as a "
            f"framework that calls typing.get_type_hints(). {_LIMITS}"
        ),
        code_example=_format_changes(edge, deferrals),
        affected_files=[edge.importer.path],
        break_point=_format_break_point(edge),
    )


def _suggest_lazy_import_fix(
    edge: ImportEdge, deferrals: list[_Deferral]
) -> FixSuggestion:
    """Suggest imports in the functions that use the names."""
    return FixSuggestion(
        fix_type="lazy_import",
        description=(
            "Move imports inside functions where they're used (lazy imports). "
            "This defers the import until the function is called, "
            f"breaking the circular dependency at module load time. {_LIMITS}"
        ),
        code_example=_format_changes(edge, deferrals),
        affected_files=[edge.importer.path],
        break_point=_format_break_point(edge),
    )


def _format_break_point(edge: ImportEdge) -> str:
    return (
        f"Consider breaking the cycle at '{edge.importer.name}', "
        f"where it imports '{edge.target.name}'."
    )


def _describe_doubtful_fix(attempt: _Attempt) -> str:
    """Name a fix that is not suggested because it may break something, and why."""
    edge = attempt.edge
    if any(item.functions for item in attempt.deferrals):
        fix = "A lazy import of"
    elif any(item.annotations for item in attempt.deferrals):
        fix = "An import under TYPE_CHECKING of"
    else:
        fix = "Removing the import of"
    return (
        f"{fix} '{edge.target.name}' in '{edge.importer.name}' may be enough to break "
        f"the cycle, but check this first: {'; '.join(attempt.doubts)}. "
        "If that rules it out, restructure the modules. "
    )


def _suggest_restructure_fix(
    cycle: list[ImportEdge], doubtful: _Attempt | None
) -> FixSuggestion:
    """Suggest restructuring, for imports that the modules need while they load.

    Args:
        cycle: The imports that form the cycle
        doubtful: A simpler fix that may break something, if there is one
    """
    cycle_display = " -> ".join(
        [edge.importer.name for edge in cycle] + [cycle[0].importer.name]
    )
    fewest = min(
        cycle,
        key=lambda edge: sum(len(item.bound_names) for item in edge.statements),
    )

    code_example = f"""# Circular dependency detected: {cycle_display}

# Consider these refactoring approaches:

1. Extract Common Dependencies:
   - Create a new module (e.g., 'common.py' or 'base.py')
   - Move shared classes/functions that both modules need
   - Both modules import from the common module

2. Dependency Inversion:
   - Define interfaces/protocols in a separate module
   - Have implementations depend on abstractions
   - Break the concrete dependency cycle

3. Merge Modules:
   - If modules are tightly coupled, consider merging them
   - into a single module with clear internal organization

4. Event-Based Communication:
   - Use events/signals instead of direct imports
   - One module emits events, another subscribes
   - Breaks the direct import dependency
"""

    return FixSuggestion(
        fix_type="restructure",
        description=(
            _describe_doubtful_fix(doubtful)
            if doubtful
            else "Circular dependency requires architectural restructuring. "
        )
        + (
            "Consider extracting shared dependencies to a common module, "
            "using dependency inversion, merging tightly coupled modules, "
            "or switching to event-based communication."
        ),
        code_example=code_example,
        affected_files=sorted({edge.importer.path for edge in cycle}),
        break_point=_format_break_point(doubtful.edge if doubtful else fewest),
    )
