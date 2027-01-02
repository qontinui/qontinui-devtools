"""AST utilities for reading and resolving the imports of Python source files.

This module parses Python files with the AST module, without executing them. It extracts
import statements and, in ProjectIndex, finds out which module, class or function of the
analyzed files a name refers to.
"""

import ast
import os
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path


@dataclass
class ImportStatement:
    """A single import statement extracted from Python source code.

    Attributes:
        module: The module as written, with the dots of a relative import
            (e.g., 'os.path', 'typing', '.sibling', '..')
        imported_names: List of specific names imported (empty for 'import X')
        is_from_import: True for 'from X import Y', False for 'import X'
        line_number: Line number where import appears
        file_path: Absolute path to the file containing the import
        bound_names: The names that the statement creates, one for each imported name,
            or one for 'import X'
        runs_at_load: False if loading the module does not run the statement: it is in a
            function, under TYPE_CHECKING, or under __name__ == "__main__"
    """

    module: str
    imported_names: list[str]
    is_from_import: bool
    line_number: int
    file_path: str
    bound_names: list[str] = field(default_factory=list)
    runs_at_load: bool = True

    def __str__(self) -> str:
        """Human-readable representation of the import."""
        if self.is_from_import:
            names = ", ".join(
                name if name in (bound, "*") else f"{name} as {bound}"
                for name, bound in zip(
                    self.imported_names, self.bound_names, strict=True
                )
            )
            return f"from {self.module} import {names}"
        bound = self.bound_names[0]
        if bound == self.module.partition(".")[0]:
            return f"import {self.module}"
        return f"import {self.module} as {bound}"


def get_guard(test: ast.expr) -> str | None:
    """Return what an 'if' tests for: 'type_checking', 'main', or None."""
    if isinstance(test, ast.Name | ast.Attribute):
        name = test.id if isinstance(test, ast.Name) else test.attr
        return "type_checking" if name == "TYPE_CHECKING" else None
    if (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and isinstance(test.ops[0], ast.Eq)
    ):
        return "main"
    return None


class ImportExtractor(ast.NodeVisitor):
    """Extract all import statements from an AST.

    This visitor walks through the AST and collects all import and
    from-import statements, storing them as ImportStatement objects.
    """

    def __init__(self, file_path: str) -> None:
        """Initialize the extractor.

        Args:
            file_path: Path to the file being analyzed
        """
        self.file_path = file_path
        self.imports: list[ImportStatement] = []
        self._runs_at_load = True

    def _visit_deferred(self, nodes: list[ast.stmt]) -> None:
        """Visit statements that do not run when the module is loaded."""
        outer, self._runs_at_load = self._runs_at_load, False
        for node in nodes:
            self.visit(node)
        self._runs_at_load = outer

    def generic_visit(self, node: ast.AST) -> None:
        """Visit the parts of a node that can hold statements."""
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, ast.expr):
                self.visit(child)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        """Visit a function, whose body runs later."""
        self._visit_deferred(node.body)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_If(self, node: ast.If) -> None:
        """Visit a condition, which can keep its body from running at load time."""
        while True:  # An 'elif' is nested in the one before, too deeply for recursion
            test, body, other = node.test, node.body, node.orelse
            if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
                if get_guard(test.operand):
                    test, body, other = test.operand, other, body
            if get_guard(test):
                self._visit_deferred(body)
            else:
                for statement in body:
                    self.visit(statement)
            if len(other) != 1 or not isinstance(other[0], ast.If):
                break
            node = other[0]
        for statement in other:
            self.visit(statement)

    def visit_Import(self, node: ast.Import) -> None:
        """Visit an 'import X' statement.

        Args:
            node: The Import AST node
        """
        for alias in node.names:
            self.imports.append(
                ImportStatement(
                    module=alias.name,
                    imported_names=[],
                    is_from_import=False,
                    line_number=node.lineno,
                    file_path=self.file_path,
                    bound_names=[alias.asname or alias.name.partition(".")[0]],
                    runs_at_load=self._runs_at_load,
                )
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        """Visit a 'from X import Y' statement.

        Args:
            node: The ImportFrom AST node
        """
        self.imports.append(
            ImportStatement(
                module="." * node.level + (node.module or ""),
                imported_names=[alias.name for alias in node.names],
                is_from_import=True,
                line_number=node.lineno,
                file_path=self.file_path,
                bound_names=[alias.asname or alias.name for alias in node.names],
                runs_at_load=self._runs_at_load,
            )
        )


def parse_file(file_path: str) -> ast.Module:
    """Parse a Python file.

    Args:
        file_path: Path to the Python file

    Returns:
        The AST of the file

    Raises:
        SyntaxError: If the file contains invalid Python syntax
        FileNotFoundError: If the file doesn't exist
    """
    path = Path(file_path)

    if not path.exists():
        raise FileNotFoundError(f"File not found: {file_path}")

    try:
        source = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        source = path.read_text(encoding="latin-1")

    try:
        return ast.parse(source, filename=str(path))
    except (SyntaxError, ValueError) as e:
        raise SyntaxError(f"Syntax error in {file_path}: {e}") from e


def extract_imports(file_path: str) -> list[ImportStatement]:
    """Parse a Python file and extract all import statements.

    Args:
        file_path: Path to the Python file to analyze

    Returns:
        List of ImportStatement objects found in the file

    Raises:
        SyntaxError: If the file contains invalid Python syntax
        FileNotFoundError: If the file doesn't exist
    """
    extractor = ImportExtractor(str(Path(file_path).resolve()))
    extractor.visit(parse_file(file_path))

    return extractor.imports


def module_path_from_file(file_path: str, root_path: str) -> str:
    """Convert a file path to a Python module path.

    Args:
        file_path: Absolute path to a Python file
        root_path: Root directory of the project

    Returns:
        Module path (e.g., 'foo.bar.baz' for 'src/foo/bar/baz.py')

    Example:
        >>> module_path_from_file('/project/src/foo/bar.py', '/project/src')
        'foo.bar'
    """
    file_path_obj = Path(file_path).resolve()
    root_path_obj = Path(root_path).resolve()

    try:
        relative = file_path_obj.relative_to(root_path_obj)
    except ValueError:
        # File is not under root_path
        return str(file_path_obj.stem)

    # Remove .py extension and convert path separators to dots
    parts = list(relative.parts)
    if parts[-1].endswith(".py"):
        parts[-1] = parts[-1][:-3]

    # Remove __init__ from the end
    if parts[-1] == "__init__":
        parts = parts[:-1]

    # Return empty string if no parts remain
    if not parts:
        return ""

    return ".".join(parts)


def find_python_files(root_path: str) -> list[str]:
    """Find all Python files in a directory tree.

    Args:
        root_path: Root directory to search

    Returns:
        Sorted list of absolute paths to Python files
    """
    root = Path(root_path).resolve()
    python_files: list[str] = []

    for path in root.rglob("*.py"):
        # Skip common directories that shouldn't be analyzed
        skip_dirs = {
            ".git",
            ".venv",
            "venv",
            "__pycache__",
            ".pytest_cache",
            "build",
            "dist",
        }

        # Only what is below the root counts, not the directory it lives in
        if any(skip_dir in path.relative_to(root).parts for skip_dir in skip_dirs):
            continue

        python_files.append(str(path))

    return sorted(python_files)


@dataclass(frozen=True)
class Symbol:
    """A module, class or function of the analyzed files.

    Attributes:
        kind: 'module', 'namespace' (a directory without __init__.py), 'class',
            'instance' (of the named class) or 'function'
        module: The module itself or the one that holds the definition. None for a
            namespace.
        qualname: The dotted name inside the module, empty for a module
        directory: The directory of a namespace
    """

    kind: str
    module: "Module | None" = None
    qualname: str = ""
    directory: str = ""


@dataclass(frozen=True)
class Binding:
    """What a scope binds a name to. All fields are None if that cannot be told."""

    symbol: Symbol | None = None
    imported: tuple[str, str | None] | None = None  # Module as written, name in it
    alias: ast.expr | None = None


UNKNOWN = Binding()


@dataclass(eq=False)
class Scope:
    """A region of a module with names of its own.

    The kind is 'module', 'class', 'function', or 'expression' for a lambda or a
    comprehension.
    """

    kind: str
    module: "Module"
    node: ast.AST
    parent: "Scope | None" = None
    qualname: str = ""
    bindings: dict[str, Binding] = field(default_factory=dict)
    replaced: dict[str, Binding] = field(default_factory=dict)  # By a class or function
    times_bound: Counter[str] = field(default_factory=Counter)
    stars: list[str] = field(default_factory=list)  # Modules of 'import *'
    stars_before: dict[str, int] = field(default_factory=dict)  # When a name was bound
    assigned: set[str] = field(default_factory=set)  # For a class: as self.name = ...

    def find(self, name: str) -> "Scope | None":
        """Return the scope that binds a name used in this scope."""
        scope: Scope | None = self
        while scope and not (
            name in scope.bindings and (scope.kind != "class" or scope is self)
        ):
            scope = scope.parent
        return scope

    def get_functions(self) -> list["Scope"]:
        """Return the functions around this scope, with the innermost first."""
        functions: list[Scope] = []
        scope: Scope | None = self
        while scope:
            if scope.kind == "function":
                functions.append(scope)
            scope = scope.parent
        return functions


@dataclass
class NameUse:
    """A name in the source, outside of definitions and imports.

    The annotation that contains it is set if nothing evaluates it once it is quoted.
    """

    node: ast.Name
    scope: Scope
    annotation: ast.expr | None


@dataclass
class CallSite:
    """A call, or the use of a decorator."""

    function: ast.expr
    arguments: list[ast.expr]
    scope: Scope
    in_main: bool  # Under __name__ == "__main__"


@dataclass(eq=False)
class Module:
    """A parsed file of the project.

    Attributes:
        name: The dotted path below the analyzed root, '__init__' for the root's own
        path: Absolute path of the file
        tree: The AST of the file
        base: The directory that must be in sys.path to import the module
    """

    name: str
    path: str
    tree: ast.Module
    base: str

    @property
    def is_package(self) -> bool:
        """Tell whether the file is the __init__.py of a package."""
        return os.path.basename(self.path) == "__init__.py"

    @property
    def directory(self) -> str:
        """Return the directory of the file."""
        return os.path.dirname(self.path)

    @cached_property
    def imports(self) -> list[ImportStatement]:
        """Return the import statements of the module."""
        extractor = ImportExtractor(self.path)
        extractor.visit(self.tree)
        return extractor.imports

    @cached_property
    def code(self) -> "_ScopeBuilder":
        """Return the scopes, calls and names of the module."""
        return _ScopeBuilder(self)

    @cached_property
    def exports(self) -> set[str] | None:
        """Return the names in __all__, or None if there is none or it is computed."""
        names: set[str] | None = None
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Name) and node.id == "__all__":
                if names is not None or not isinstance(node.ctx, ast.Store):
                    return None
                names = set()
        for statement in self.tree.body if names is not None else []:
            if isinstance(statement, ast.Assign | ast.AnnAssign) and isinstance(
                statement.value, ast.List | ast.Tuple
            ):
                targets = (
                    statement.targets
                    if isinstance(statement, ast.Assign)
                    else [statement.target]
                )
                if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
                    values = {getattr(e, "value", None) for e in statement.value.elts}
                    names = {value for value in values if isinstance(value, str)}
                    return names if len(names) == len(values) else None
        return None


# Decorators that leave the annotations of a function alone. Others, such as those of
# web and command line frameworks, can evaluate them.
_PLAIN_DECORATORS = {
    "abstractmethod",
    "asynccontextmanager",
    "cache",
    "cached_property",
    "classmethod",
    "contextmanager",
    "deleter",
    "final",
    "lru_cache",
    "overload",
    "override",
    "property",
    "setter",
    "staticmethod",
    "wraps",
}
# The same for the annotations in a class
_PLAIN_CLASS_DECORATORS = {"dataclass", "final", "runtime_checkable"}
_PLAIN_BASES = {"ABC", "Generic", "Protocol", "object"}


def get_last_name(node: ast.expr) -> str:
    """Return the last part of a dotted name, without call or subscript."""
    while isinstance(node, ast.Call | ast.Subscript):
        node = node.func if isinstance(node, ast.Call) else node.value
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


# How certain it is that a statement runs when its scope does
_ALWAYS, _SOMETIMES, _OTHERWISE = range(3)


def iterate_scope(body: list[ast.stmt]) -> Iterator[tuple[ast.AST, int]]:
    """Yield the nodes of a scope in order, without those of the scopes inside it.

    The second value is _SOMETIMES for the body of an 'if', and _OTHERWISE for its
    'else', for exception handlers, and under TYPE_CHECKING.
    """
    stack: list[tuple[ast.AST, int]] = [(node, _ALWAYS) for node in reversed(body)]
    while stack:
        node, certainty = stack.pop()
        yield node, certainty
        children: list[tuple[ast.AST, int]]
        if isinstance(
            node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda
        ):
            continue
        if isinstance(
            node, ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp
        ):
            # Only := binds a name outside of a comprehension
            children = [
                (child.target, certainty)
                for child in ast.walk(node)
                if isinstance(child, ast.NamedExpr)
            ]
        elif _get_alias(node):
            continue
        elif isinstance(node, ast.If):
            first, second = max(certainty, _SOMETIMES), _OTHERWISE
            if get_guard(node.test) == "type_checking":
                first, second = _OTHERWISE, certainty  # Only the 'else' ever runs
            children = [
                (node.test, certainty),
                *((child, first) for child in node.body),
                *((child, second) for child in node.orelse),
            ]
        else:
            children = [
                (
                    child,
                    _OTHERWISE if isinstance(child, ast.ExceptHandler) else certainty,
                )
                for child in ast.iter_child_nodes(node)
            ]
        stack.extend(reversed(children))


def _get_alias(node: ast.AST) -> tuple[str, ast.expr] | None:
    """Return the name and the value of an assignment like 'name = module.other'."""
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
    elif isinstance(node, ast.AnnAssign):
        target = node.target
    else:
        return None
    if isinstance(target, ast.Name) and isinstance(
        node.value, ast.Name | ast.Attribute
    ):
        return target.id, node.value
    return None


def _get_arguments(arguments: ast.arguments) -> list[ast.arg]:
    """Return all parameters of a function, with the positional ones first."""
    optional = [arguments.vararg, arguments.kwarg]
    return [
        *arguments.posonlyargs,
        *arguments.args,
        *arguments.kwonlyargs,
        *(argument for argument in optional if argument),
    ]


class _ScopeBuilder(ast.NodeVisitor):
    """Finds the scopes of a module with their names, and where names are used."""

    def __init__(self, module: Module) -> None:
        self.module = module
        self.classes: dict[str, Scope] = {}
        self.functions: list[Scope] = []
        self.calls: list[CallSite] = []
        self.uses: list[NameUse] = []
        self.attributes: list[tuple[ast.Attribute, Scope]] = []

        self.scope = Scope("module", module, module.tree)
        self.top = self.scope
        self._in_annotation = False
        self._plain_annotation: ast.expr | None = None
        self._in_main = False
        self._visit_body(self.scope, module.tree.body)

    def _visit_body(self, scope: Scope, body: list[ast.stmt]) -> None:
        self._bind_names(scope, body)
        outer, self.scope = self.scope, scope
        for statement in body:
            self.visit(statement)
        self.scope = outer

    def _bind_names(self, scope: Scope, body: list[ast.stmt]) -> None:
        outer_names: set[str] = set()
        global_names: set[str] = set()
        for node, certainty in iterate_scope(body):
            if isinstance(node, ast.Global | ast.Nonlocal):
                outer_names.update(node.names)
            if isinstance(node, ast.Global):
                global_names.update(node.names)
            for name, binding in self._get_bindings(scope, node):
                scope.times_bound[name] += 1
                scope.stars_before[name] = len(scope.stars)
                known = scope.bindings.get(name)
                if known and binding.symbol:
                    scope.replaced[name] = known
                if (
                    known is None
                    or known == binding
                    or (scope.kind != "function" and certainty == _ALWAYS)
                ):
                    scope.bindings[name] = binding
                elif scope.kind == "function" or (known.alias and binding.alias):
                    scope.bindings[name] = UNKNOWN  # It depends on what ran before
                elif certainty == _SOMETIMES and known is UNKNOWN:
                    scope.bindings[name] = binding  # Instead of a default like None
        for name in outer_names:
            binding = scope.bindings.pop(name, UNKNOWN)
            if name in global_names and scope.times_bound[name]:
                self.top.times_bound[name] += 1
                if self.top.bindings.get(name, binding) != binding:
                    self.top.bindings[name] = UNKNOWN  # It depends on what ran before

    def _get_bindings(
        self, scope: Scope, node: ast.AST
    ) -> Iterator[tuple[str, Binding]]:
        alias = _get_alias(node)
        if alias:
            yield alias[0], Binding(alias=alias[1])
        elif isinstance(node, ast.Import):
            for item in node.names:
                top = item.name.partition(".")[0]
                module = item.name if item.asname else top
                yield item.asname or top, Binding(imported=(module, None))
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            for item in node.names:
                if item.name == "*":
                    scope.stars.append(module)
                else:
                    yield (
                        item.asname or item.name,
                        Binding(imported=(module, item.name)),
                    )
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            kind = "class" if isinstance(node, ast.ClassDef) else "function"
            qualname = self._get_qualname(scope, node.name)
            yield node.name, Binding(Symbol(kind, self.module, qualname))
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            yield node.id, UNKNOWN
        elif isinstance(node, ast.ExceptHandler | ast.MatchAs | ast.MatchStar):
            if node.name:
                yield node.name, UNKNOWN
        elif isinstance(node, ast.MatchMapping) and node.rest:
            yield node.rest, UNKNOWN

    @staticmethod
    def _get_qualname(scope: Scope, name: str) -> str:
        return f"{scope.qualname}.{name}" if scope.qualname else name

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        decorators = {get_last_name(item) for item in node.decorator_list}
        self._visit_decorators(node.decorator_list)
        for default in [*node.args.defaults, *node.args.kw_defaults, *node.type_params]:
            if default:
                self.visit(default)
        arguments = _get_arguments(node.args)
        for annotation in [*(item.annotation for item in arguments), node.returns]:
            self._visit_annotation(annotation, decorators <= _PLAIN_DECORATORS)

        scope = Scope(
            "function",
            self.module,
            node,
            self.scope,
            self._get_qualname(self.scope, node.name),
        )
        self.functions.append(scope)
        for argument in arguments:
            scope.bindings[argument.arg] = UNKNOWN
        positional = [*node.args.posonlyargs, *node.args.args]
        if self.scope.kind == "class" and "staticmethod" not in decorators:
            kind = "class" if "classmethod" in decorators else "instance"
            owner = Symbol(kind, self.module, self.scope.qualname)
            for argument in positional[:1]:
                scope.bindings[argument.arg] = Binding(owner)
        self._visit_body(scope, node.body)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._visit_decorators(node.decorator_list)
        for child in [*node.bases, *node.keywords, *node.type_params]:
            self.visit(child)
        scope = Scope(
            "class",
            self.module,
            node,
            self.scope,
            self._get_qualname(self.scope, node.name),
        )
        self.classes[scope.qualname] = scope
        self._visit_body(scope, node.body)

    def _visit_decorators(self, decorators: list[ast.expr]) -> None:
        for decorator in decorators:
            self.calls.append(CallSite(decorator, [], self.scope, self._in_main))
            self.visit(decorator)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for default in [*node.args.defaults, *node.args.kw_defaults]:
            if default:
                self.visit(default)
        names = [argument.arg for argument in _get_arguments(node.args)]
        self._visit_expression_scope(node, names, [node.body])

    def _visit_expression_scope(
        self, node: ast.AST, names: list[str], parts: list[ast.AST]
    ) -> None:
        outer = self.scope
        self.scope = Scope(
            "expression",
            self.module,
            node,
            outer,
            outer.qualname,
            dict.fromkeys(names, UNKNOWN),
        )
        for part in parts:
            self.visit(part)
        self.scope = outer

    def visit_ListComp(
        self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp
    ) -> None:
        first = node.generators[0].iter
        self.visit(first)  # Evaluated outside of the comprehension
        names = [
            child.id
            for generator in node.generators
            for child in ast.walk(generator.target)
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store)
        ]
        parts = [
            part
            for child in ast.iter_child_nodes(node)
            for part in (
                ast.iter_child_nodes(child)
                if isinstance(child, ast.comprehension)
                else [child]
            )
            if part is not first
        ]
        self._visit_expression_scope(node, names, parts)

    visit_SetComp = visit_DictComp = visit_GeneratorExp = visit_ListComp

    def visit_BinOp(self, node: ast.BinOp) -> None:
        # A long sum is nested too deeply for recursion
        left: ast.expr = node
        while isinstance(left, ast.BinOp):
            self.visit(left.right)
            left = left.left
        self.visit(left)

    def visit_If(self, node: ast.If) -> None:
        outer = self._in_main
        while True:  # An 'elif' is nested in the one before, too deeply for recursion
            self.visit(node.test)
            self._in_main = outer or get_guard(node.test) == "main"
            for statement in node.body:
                self.visit(statement)
            self._in_main = outer
            if len(node.orelse) != 1 or not isinstance(node.orelse[0], ast.If):
                break
            node = node.orelse[0]
        for statement in node.orelse:
            self.visit(statement)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.visit(node.target)
        if node.value:
            self.visit(node.value)
        owner = self.scope.node
        is_plain = not isinstance(owner, ast.ClassDef) or (
            {get_last_name(base) for base in owner.bases} <= _PLAIN_BASES
            and {get_last_name(item) for item in owner.decorator_list}
            <= _PLAIN_CLASS_DECORATORS
            and not owner.keywords
        )
        self._visit_annotation(node.annotation, is_plain)

    def _visit_annotation(self, node: ast.expr | None, is_plain: bool) -> None:
        if node:
            outer = self._in_annotation, self._plain_annotation
            self._in_annotation = True
            self._plain_annotation = node if is_plain else None
            self.visit(node)
            self._in_annotation, self._plain_annotation = outer

    def visit_Subscript(self, node: ast.Subscript) -> None:
        self.visit(node.value)
        if not (self._in_annotation and get_last_name(node.value) == "Literal"):
            self.visit(node.slice)

    def visit_Constant(self, node: ast.Constant) -> None:
        if self._in_annotation and isinstance(node.value, str):
            try:
                self.visit(ast.parse(node.value.strip(), mode="eval").body)
            except SyntaxError:
                pass  # Text, such as the metadata of Annotated

    def visit_Call(self, node: ast.Call) -> None:
        arguments = [*node.args, *(keyword.value for keyword in node.keywords)]
        self.calls.append(CallSite(node.func, arguments, self.scope, self._in_main))
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        self.attributes.append((node, self.scope))
        if isinstance(node.ctx, ast.Store) and isinstance(node.value, ast.Name):
            scope = self.scope.find(node.value.id)
            owner = scope.bindings[node.value.id].symbol if scope else None
            if owner and owner.kind == "instance":
                self.classes[owner.qualname].assigned.add(node.attr)
        self.visit(node.value)

    def visit_Name(self, node: ast.Name) -> None:
        self.uses.append(NameUse(node, self.scope, self._plain_annotation))


# Directories whose content is imported without their name
_SOURCE_ROOTS = ("src", "lib", "python")

# Files that make a directory a project of its own
_PROJECT_FILES = ("pyproject.toml", "setup.py", "setup.cfg")

# Projects below these are samples, which only the files beside them can import
_SAMPLE_DIRECTORIES = {"tests", "fixtures", "data"}


class ProjectIndex:
    """Finds the definitions of a set of Python files that names refer to.

    Names are followed through absolute, relative, aliased and star imports, dotted
    names, re-exports and simple assignments. What lies outside the files, or is
    computed, is not resolved.

    Attributes:
        root: The analyzed directory
        modules: The parsed modules by file path
        errors: The reason for each file that is left out
    """

    def __init__(self, root_path: str) -> None:
        """Parse the files below a directory, or a single file.

        Args:
            root_path: Directory or Python file to analyze
        """
        root = Path(root_path).resolve()
        files = [str(root)] if root.is_file() else find_python_files(str(root))
        self.root = str(root.parent if root.is_file() else root)
        self.modules: dict[str, Module] = {}
        self.errors: dict[str, str] = {}

        # Packages are imported by their own name even if the root lies inside one
        self._anchor = self.root
        while self._is_package(self._anchor):
            self._anchor = os.path.dirname(self._anchor)
        self._directories = {self.root}
        self._packages: dict[str, set[str]] = {}  # Top-level package -> its bases
        self._orders: dict[Symbol, list[Symbol | str]] = {}
        self._imported: dict[tuple[Module, str], Symbol | None] = {}
        self._members: dict[tuple[Module, str], tuple[bool, Symbol | None]] = {}

        known = set(files)
        for path in files:
            if os.path.join(path.removesuffix(".py"), "__init__.py") in known:
                self.errors[path] = f"{path} is hidden by the package of the same name"
                continue
            directory = os.path.dirname(path)
            try:
                module = Module(
                    self.get_module_name(path),
                    path,
                    parse_file(path),
                    self._find_base(directory),
                )
                # Now, so that code which is nested too deeply only leaves out its file
                _ = module.imports, module.code
            except (SyntaxError, OSError) as error:
                self.errors[path] = str(error)
                continue
            except RecursionError:
                self.errors[path] = f"{path} is nested too deeply"
                continue
            self.modules[path] = module
            while directory not in self._directories:
                self._directories.add(directory)
                directory = os.path.dirname(directory)

        # Packages without __init__.py are only known to be packages below 'src'
        self._sources = {
            directory
            for directory in self._directories
            if os.path.basename(directory) == "src" and not self._is_package(directory)
        }
        self._projects = {  # By the directory from which their modules are imported
            base: project
            for base in self._sources.union(*self._packages.values())
            if (project := self._find_project(base))
        }

    def get_module_name(self, path: str) -> str:
        """Return the dotted path of a file below the root."""
        return module_path_from_file(path, self.root) or "__init__"

    @staticmethod
    def _is_package(directory: str) -> bool:
        return os.path.isfile(os.path.join(directory, "__init__.py"))

    @staticmethod
    def _find_project(base: str) -> str | None:
        """Return the directory, or the one that has it as 'src', if it is a project."""
        places = [base]
        if os.path.basename(base) in _SOURCE_ROOTS:
            places.append(os.path.dirname(base))
        for place in places:
            if any(os.path.isfile(os.path.join(place, name)) for name in _PROJECT_FILES):
                return place
        return None

    def _can_import(self, importer: Module, project: str) -> bool:
        """Tell whether a module is in all directories for samples that have a project."""
        return all(
            place.name not in _SAMPLE_DIRECTORIES or place in Path(importer.path).parents
            for place in Path(project).parents
            if place.is_relative_to(self._anchor)
        )

    def _find_base(self, directory: str) -> str:
        """Return the directory from which the modules of a directory are imported."""
        base = self._anchor
        for part in Path(directory).relative_to(self._anchor).parts:
            if self._is_package(os.path.join(base, part)):
                self._packages.setdefault(part, set()).add(base)
                return base
            base = os.path.join(base, part)
        return directory

    def _locate(self, directory: str, parts: list[str]) -> Symbol | None:
        """Return the module or namespace at a place below a directory."""
        path = os.path.join(directory, *parts)
        module = self.modules.get(os.path.join(path, "__init__.py"))
        if not module and parts:
            module = self.modules.get(f"{path}.py")
        if module:
            return Symbol("module", module)
        if path in self._directories:
            return Symbol("namespace", directory=path)
        return None

    def resolve_module(self, name: str, importer: Module) -> Symbol | None:
        """Find the module that an import statement names.

        Args:
            name: The module as written, with leading dots if the import is relative
            importer: The module with the import

        Returns:
            A module or a namespace, or None if it is not among the files
        """
        key = (importer, name)
        if key not in self._imported:
            self._imported[key] = self._find_module(name, importer)
        return self._imported[key]

    def _find_module(self, name: str, importer: Module) -> Symbol | None:
        stem = name.lstrip(".")
        parts = stem.split(".") if stem else []
        level = len(name) - len(stem)
        if level:
            directory = importer.directory
            for _ in range(level - 1):
                directory = os.path.dirname(directory)
            return self._locate(directory, parts)

        own = os.path.relpath(importer.path, importer.base).split(os.sep)[0]
        if parts[0] in sys.stdlib_module_names and parts[0] != own:
            return None
        namespace: Symbol | None = None
        for base in (importer.base, self._anchor):
            top = self._locate(base, parts[:1])
            found = self._locate(base, parts)
            # Python looks no further after it found a regular package or module, which
            # has precedence over any directory without __init__.py
            if (found and found.module) or (top and top.kind == "module"):
                return found
            namespace = namespace or found
        # Tests and examples import a package that lies next to them, or in src
        bases = self._packages.get(parts[0], set())
        for parent in Path(importer.path).parents:
            for place in (parent, *(parent / name for name in _SOURCE_ROOTS)):
                if str(place) in bases | self._sources:
                    found = self._locate(str(place), parts)
                    if (found and found.module) or str(place) in bases:
                        return found
                    namespace = namespace or found
        # Or they belong to another project of the repository, if only one has the name
        matches = [
            found
            for base, project in self._projects.items()
            if base in bases | self._sources
            and (found := self._locate(base, parts))
            and self._can_import(importer, project)
        ]
        return matches[0] if len(matches) == 1 else namespace

    def resolve(
        self, expression: ast.expr, scope: Scope, seen: set[object] | None = None
    ) -> Symbol | None:
        """Find what a name or a dotted name refers to.

        Args:
            expression: The expression. Only names and attributes are resolved.
            scope: The scope it is evaluated in
            seen: The bindings that are being followed
        """
        if isinstance(expression, ast.Name):
            owner = scope.find(expression.id)
            if owner:
                return self._follow(owner, expression.id, seen or set())
            if not scope.module.code.top.stars:
                return None
            module = Symbol("module", scope.module)
            return self._get_member(module, expression.id, seen or set())[1]
        if isinstance(expression, ast.Attribute):
            value = self.resolve(expression.value, scope, seen)
            if value:
                return self._get_member(value, expression.attr, seen or set())[1]
        return None

    def _follow(self, scope: Scope, name: str, seen: set[object]) -> Symbol | None:
        """Resolve a name that a scope binds."""
        if (scope, name) in seen:
            return None
        seen.add((scope, name))
        # A star import replaces what was bound before
        start = scope.stars_before.get(name, 0)
        if scope.stars[start:]:
            is_found, found = self._find_in_stars(scope.module, name, seen, start)
            if is_found:
                return found
        return self._resolve_binding(scope.bindings[name], scope, seen)

    def _resolve_binding(
        self, binding: Binding, scope: Scope, seen: set[object]
    ) -> Symbol | None:
        if binding.alias:
            return self.resolve(binding.alias, scope, seen)
        if binding.imported:
            module_name, member = binding.imported
            module = self.resolve_module(module_name, scope.module)
            if module and member:
                return self._get_member(module, member, seen)[1]
            return module
        return binding.symbol

    def _get_member(
        self, owner: Symbol, name: str, seen: set[object]
    ) -> tuple[bool, Symbol | None]:
        """Return whether a module or class has a name, and what it refers to."""
        if owner.kind in ("class", "instance"):
            order = self._get_resolution_order(owner)
            if owner.kind == "instance" and any(
                name in self._get_class_scope(item).assigned
                for item in order
                if isinstance(item, Symbol)
            ):
                return True, None  # The object has a value of its own
            for item in order:
                if isinstance(item, str):  # It can have the name as well
                    break
                scope = self._get_class_scope(item)
                if name in scope.bindings:
                    return True, self._follow(scope, name, seen)
        elif owner.kind == "namespace":
            found = self._locate(owner.directory, [name])
            return found is not None, found
        elif owner.module and owner.kind == "module":
            key = (owner.module, name)
            if key in self._members:
                return self._members[key]
            is_complete = not seen  # Otherwise a binding being followed is left out
            result = self._get_module_member(owner.module, name, seen)
            if is_complete or result[1]:
                self._members[key] = result
            return result
        return False, None

    def _get_module_member(
        self, module: Module, name: str, seen: set[object]
    ) -> tuple[bool, Symbol | None]:
        scope = module.code.top
        if name in scope.bindings and (scope, name) not in seen:
            return True, self._follow(scope, name, seen)
        is_found, found = self._find_in_stars(module, name, seen)
        if not is_found and module.is_package:
            found = self._locate(module.directory, [name])
        return is_found or found is not None, found

    def _find_in_stars(
        self, module: Module, name: str, seen: set[object], start: int = 0
    ) -> tuple[bool, Symbol | None]:
        """Look for a name in the modules that a module imports with a star.

        The star imports before the one with the number 'start' are left out.
        """
        if (module, name) not in seen:
            seen.add((module, name))
            for star in reversed(module.code.top.stars[start:]):
                source = self.resolve_module(star, module)
                if not (source and source.module):
                    continue
                exports = source.module.exports
                if name in exports if exports is not None else name[0] != "_":
                    is_found, found = self._get_member(source, name, seen)
                    if is_found:
                        return True, found
        return False, None

    @staticmethod
    def _get_class_scope(symbol: Symbol) -> Scope:
        assert symbol.module
        return symbol.module.code.classes[symbol.qualname]

    def get_base_classes(self, symbol: Symbol) -> list[Symbol | str]:
        """Return the base classes of a class.

        Args:
            symbol: The class

        Returns:
            A Symbol for each class of the analyzed files, the source for each other
        """
        scope = self._get_class_scope(symbol)
        assert isinstance(scope.node, ast.ClassDef) and scope.parent
        bases: list[Symbol | str] = []
        for base in scope.node.bases:
            name = base.value if isinstance(base, ast.Subscript) else base
            found = self.resolve(name, scope.parent)
            if found == symbol and isinstance(name, ast.Name):
                # "class A(A)" extends what was called A before
                earlier = scope.parent.replaced.get(name.id, UNKNOWN)
                found = self._resolve_binding(earlier, scope.parent, set())
            is_known = found and found.kind == "class" and found != symbol
            bases.append(found if found and is_known else ast.unparse(name))
        return bases

    def _get_resolution_order(
        self, symbol: Symbol, active: tuple[Symbol, ...] = ()
    ) -> list[Symbol | str]:
        """Return a class and its bases in the order in which they are searched."""
        symbol = Symbol("class", symbol.module, symbol.qualname)
        if symbol not in self._orders:
            order: list[Symbol | str] = [symbol]
            for base in self.get_base_classes(symbol):
                if isinstance(base, str):
                    if base.rpartition(".")[2] not in _PLAIN_BASES:
                        order.append(base)
                elif base not in active:
                    order += self._get_resolution_order(base, (*active, symbol))
            # A common base comes after all classes that extend it
            last = {item: position for position, item in enumerate(order)}
            order = sorted(last, key=lambda item: last[item])
            if active:
                return order
            self._orders[symbol] = order
        return self._orders[symbol]

    def resolve_call(self, call: CallSite) -> Symbol | None:
        """Find the function that a call runs. For a class, that is __init__."""
        function = call.function
        is_generic = isinstance(function, ast.Subscript)
        found = self.resolve(
            function.value if isinstance(function, ast.Subscript) else function,
            call.scope,
        )
        if found and found.kind == "class":
            found = self._get_member(found, "__init__", set())[1]
        elif is_generic:
            return None
        return found if found and found.kind == "function" else None

    def get_import_targets(
        self, statement: ImportStatement, importer: Module
    ) -> dict[str, Module]:
        """Return the module that each name of an import statement comes from.

        'from package import name' depends on the submodule if the name is one, and
        otherwise on the package. The package of an imported submodule is left out.

        Args:
            statement: The import statement
            importer: The module that has it

        Returns:
            Modules other than the importer, by the name that the statement binds
        """
        source = self.resolve_module(statement.module, importer)
        targets: dict[str, Module] = {}
        if source:
            names = statement.imported_names or ["*"]  # 'import X' takes all of X
            for bound, name in zip(statement.bound_names, names, strict=True):
                target = self._get_import_target(source, name)
                if target and target is not importer:
                    targets[bound] = target
        return targets

    def _get_import_target(self, source: Symbol, name: str) -> Module | None:
        module = source.module
        if name == "*" or (module and not module.is_package):
            return module
        directory = module.directory if module else source.directory
        submodule = self._locate(directory, [name])
        is_found, found = self._get_member(source, name, set())
        if submodule and (found == submodule or not is_found):
            return submodule.module
        if not is_found and any(Path(directory).glob(f"{name}.*")):
            return None  # An extension module
        return module

    def get_dependencies(
        self, module: Module, at_load: bool = False
    ) -> dict[Module, list[ImportStatement]]:
        """Return the modules that a module imports, with the statements.

        Args:
            module: The importing module
            at_load: Leave out the imports that do not run when the module is loaded
        """
        dependencies: dict[Module, list[ImportStatement]] = {}
        for statement in module.imports:
            if statement.runs_at_load or not at_load:
                targets = self.get_import_targets(statement, module).values()
                for target in dict.fromkeys(targets):
                    dependencies.setdefault(target, []).append(statement)
        return dependencies
