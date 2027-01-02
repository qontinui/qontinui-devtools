# Architecture

How Qontinui DevTools is built, and how to add to it. What the commands do is in the
[user guide](user-guide.md), and the Python API is in the [API reference](api-reference.md).

## Table of Contents

1. [Overview](#overview)
2. [Import Analysis](#import-analysis)
3. [Concurrency Analysis](#concurrency-analysis)
4. [Runtime Tools](#runtime-tools)
5. [Mock HAL](#mock-hal)
6. [Reports](#reports)
7. [Adding an Analyzer](#adding-an-analyzer)
8. [Design Decisions](#design-decisions)

---

## Overview

The package is a command line over independent parts. There is no common base class, no
registry and no plugin mechanism. Each part is a subpackage whose classes can be used
without the command line. All paths here are below `python/qontinui_devtools/`.

| Path | Main classes | Commands |
|---|---|---|
| `import_analysis/` | `CircularDependencyDetector`, `ImportTracer` | `import check`, `import trace` |
| `concurrency/` | `RaceConditionDetector`, `RaceConditionTester` | `concurrency`, `test` |
| `architecture/` | `GodClassDetector`, `SRPAnalyzer`, `CouplingCohesionAnalyzer`, `DependencyGraphVisualizer` | `architecture`, `import graph` |
| `code_quality/` | `DeadCodeDetector` | `quality` |
| `security/` | `SecurityAnalyzer` | `security` |
| `documentation/` | `DocumentationGenerator` | `docs` |
| `regression/` | `RegressionDetector` | `regression` |
| `type_analysis/` | `TypeAnalyzer` | `types` |
| `dependencies/` | `DependencyHealthChecker` | `deps` |
| `config_validator/` | `ConfigValidator` | `validate` |
| `typescript_analysis/`, `rust_analysis/`, `cross_language/` | One class for each check | `ts`, `rust`, `cross-lang` |
| `runtime/` | `ActionProfiler`, `MemoryProfiler`, `EventTracer`, `DashboardServer` | `profile`, `trace`, `dashboard` |
| `testing/` | `MockHAL` | None |
| `reporting/` | `ReportAggregator`, `HTMLReportGenerator` | `analyze` |

The commands are [Click](https://click.palletsprojects.com) functions in `devtools_cli.py`,
and those of `profile` and `trace` in `runtime_commands.py`. They print with
[Rich](https://rich.readthedocs.io). Some commands are announced but not implemented. They
print "This feature is coming soon!".

`cli/` is another program, `qontinui`, which runs workflows.

---

## Import Analysis

`CircularDependencyDetector` parses the Python files of a project with `ast`, builds a
directed graph of their imports with NetworkX, and finds the shortest cycle through each
import. It does not run the code, and leaves out imports that do not run when a module is
loaded. Each cycle gets a suggestion from `import_analysis/fix_suggester.py`.

`ImportTracer` records imports while the code runs. An `ImportHook` in `sys.meta_path` sees
each module that is loaded, and a replacement of `builtins.__import__` sees the import
statements that close a cycle. It sees only what is imported during the run.

`import_analysis/visualizer.py` draws the graph of `import trace` with Graphviz. That of
`import graph` comes from `DependencyGraphVisualizer`, as for `architecture graph`.

---

## Concurrency Analysis

`RaceConditionDetector` analyzes one file at a time:

1. `ConcurrencyVisitor` in `concurrency/ast_analyzer.py` walks the syntax tree. It records
   each access to shared state as a `StateAccess`, with the locks that are held there.
2. `concurrency/heuristics.py` leaves out what is likely safe, such as constants and queues,
   and looks for patterns, such as a check that is followed by a write.
3. `calculate_severity()` rates what is left. Two writes without a lock are critical, and so
   is one that something reads. A single write without a lock is high. Several reads without
   a lock beside writes with one are medium. Everything else is low.

The docstring of `RaceConditionDetector` lists what it cannot see.

`RaceConditionTester` runs a function in many threads at once. An exception counts as a
race. With `track_state=True` it also reports conflicts that a `SharedStateTracker` records.

---

## Runtime Tools

`ActionProfiler`, `MemoryProfiler` and `EventTracer` record what happens in the process that
they run in.

The `profile` and `trace` commands run the script in a child process, through
`runtime/script_child.py`. There it runs as the main program, and Python ends it as usual.
What was recorded is saved by the last exit handler, and the command reads it from a
temporary file. `profile cpu` does not use these classes. It has py-spy sample the process.

- **Actions:** the profiler measures the time, CPU time and memory of each action. The
  `StackSampler` in `runtime/stack_sampler.py` samples the stacks for flame graphs.
- **Memory:** a snapshot counts the objects of each type with the garbage collector, and
  reads `tracemalloc` if that is enabled. A type leaks if its count grows steadily.
- **Events:** the tracer keeps the time of each checkpoint of an event.
  `runtime/latency_analyzer.py` finds slow stages and events.
- **Dashboard:** `DashboardServer` serves a page with aiohttp and sends it the figures of a
  `MetricsCollector` over a WebSocket.

A signal handler or a finalizer may call these tools while they work. Their locks are
therefore reentrant. A `stop()` that interrupts a call to `MemoryProfiler` or
`MetricsCollector` must not wait for their threads either, because these may need what that
call holds. `interrupts_a_tool()` in `runtime/reentrant.py` tells from the stack whether that
is so. The same file has an event that such code can use.

---

## Mock HAL

`MockHAL` holds a mock of these interfaces of `qontinui.hal.interfaces`: `MockInputController`,
`MockScreenCapture`, `MockPatternMatcher`, `MockOCREngine` and `MockPlatformSpecific`. They
neither read the screen nor move the mouse. Each can be slow, and some can fail at a given
rate. `MockHALBuilder` sets them up. `testing/fixtures.py` has fixtures for pytest.

---

## Reports

`ReportAggregator` runs the analyses of imports, architecture, code quality and concurrency
for the `analyze` command. It turns each result into a `ReportSection`, and collects them in
a `ReportData`. `HTMLReportGenerator` writes that as a page, with the template
inside `reporting/html_reporter.py`. An analysis that fails does not stop the others.

---

## Adding an Analyzer

1. Write a class that takes a path and returns its findings as dataclasses. Put it in the
   subpackage that fits, or in a new one, and export it there in `__init__.py`.

   ```python
   import ast
   from dataclasses import dataclass
   from pathlib import Path


   @dataclass
   class BareExcept:
       """An `except:` that also catches Ctrl+C."""

       file_path: str
       line_number: int


   class BareExceptDetector:
       """Finds `except:` without an exception type."""

       def __init__(self, root_path: str) -> None:
           self.root_path = Path(root_path)

       def analyze(self) -> list[BareExcept]:
           """Return the findings of all Python files below the root."""
           return [
               BareExcept(str(path), node.lineno)
               for path in sorted(self.root_path.rglob("*.py"))
               for node in ast.walk(ast.parse(path.read_bytes()))
               if isinstance(node, ast.ExceptHandler) and node.type is None
           ]
   ```

2. Add a command to `devtools_cli.py`, in the group that fits. The other commands import
   their analyzer inside the function, which keeps the command line independent of it.

   ```python
   import click

   from qontinui_devtools.devtools_cli import console, quality


   @quality.command("bare-except")
   @click.argument("path", type=click.Path(exists=True))
   def check_bare_except(path: str) -> None:
       """Find `except:` without an exception type."""
       for found in BareExceptDetector(path).analyze():
           console.print(f"{found.file_path}:{found.line_number}")
   ```

3. To include it in `analyze`, add a method to `ReportAggregator` that runs it, call that in
   `run_all_analyses()`, and add a method that creates its `ReportSection`.

4. Add tests below `python/tests/`, and describe the command in the user guide.

---

## Design Decisions

- **Analysis without running the code:** it is fast, needs no setup and covers code that a
  test does not reach. It cannot see what is decided at run time, and may report what is no
  problem. The runtime tools complement it.
- **Syntax trees, not regular expressions:** `ast` handles all of Python, and comments and
  strings cause no findings.
- **NetworkX for graphs:** it has the algorithms, and is fast enough for the size of a
  project.
