# Qontinui DevTools User Guide

> **Not on PyPI yet:** `pip install qontinui-devtools` on this page will work only once the
> package is published. Until then, [install from source](../README.md#installation).

A comprehensive guide to using Qontinui DevTools for analyzing, debugging, and testing your Qontinui applications.

## Table of Contents

1. [Installation](#installation)
2. [Quick Start](#quick-start)
3. [Import Analysis](#import-analysis)
4. [Concurrency Analysis](#concurrency-analysis)
5. [Testing Tools](#testing-tools)
6. [Performance Profiling](#performance-profiling)
7. [Mock HAL](#mock-hal)
8. [Comprehensive Analysis](#comprehensive-analysis)
9. [Common Workflows](#common-workflows)
10. [Troubleshooting](#troubleshooting)

---

## Installation

### Prerequisites

- Python 3.12 or higher
- pip or Poetry package manager
- (Optional) Graphviz for visualization features

### Install from PyPI

```bash
pip install qontinui-devtools
```

### Install from Source

```bash
# This repository needs its sibling repositories beside it; see "Installation" in README.md.
for repo in qontinui-devtools qontinui qontinui-schemas multistate; do
  git clone https://github.com/qontinui/$repo.git
done
cd qontinui-devtools
poetry install
poetry run python ../qontinui/scripts/enforce_package_owners.py --lock poetry.lock
eval $(poetry env activate)
```

### Verify Installation

```bash
qontinui-devtools --version
qontinui-devtools --help
```

---

## Quick Start

### Basic Usage

```bash
# Check for circular dependencies
qontinui-devtools import check ./src

# Analyze race conditions
qontinui-devtools concurrency check ./src

# Run comprehensive analysis
qontinui-devtools analyze ./src
```

### Common Options

Settings are given on the command line. There is no configuration file.

- `--help` - Show the options of the command
- `--output PATH` - Save the result to a file, in most commands
- `--format FORMAT` - Choose the format of that file, in some commands

### Example Session

```bash
# Navigate to your project
cd /path/to/your/qontinui/project

# Run a quick health check
qontinui-devtools analyze ./src --format text

# If issues are found, investigate further
qontinui-devtools import check ./src
qontinui-devtools concurrency check ./src --severity high

# Generate a comprehensive report
qontinui-devtools analyze ./src --report analysis_report.html
```

---

## Import Analysis

The import analysis tools help you detect and resolve circular dependencies, understand import chains, and visualize your project's module structure.

### Check for Circular Dependencies

The most common use case - detect circular imports that can cause import errors:

```bash
# Basic check
qontinui-devtools import check ./src

# Strict mode (exit with error code 1 if issues found)
qontinui-devtools import check ./src --strict

# Save results to file
qontinui-devtools import check ./src --output report.json --format json
```

**Example Output**, shortened:

```
Analyzing project: /home/me/shop/src

Analysis complete in 0.02s
Files scanned: 4
Dependencies: 2
Cycles found: 1

✗ Found 1 circular dependencies

Cycle #1 [HIGH SEVERITY]
  shop.cart → shop.order → shop.cart

  Import chain:
    shop/cart.py:1: from shop.order import Order
    shop/order.py:1: from shop.cart import Cart

  Fix type: type_checking
  Description: Use TYPE_CHECKING guard for type-only imports. [...]

  Example fix:
    # order.py, line 1: remove
    from shop.cart import Cart
    [...]

  Consider breaking the cycle at 'shop.order', where it imports 'shop.cart'.
```

Only imports that run when a module is loaded count: not those inside functions or under
`TYPE_CHECKING`. For each import, the shortest cycle through it is reported.

### Trace Runtime Imports

Trace all imports that occur when loading a module:

```bash
# Basic trace
qontinui-devtools import trace mypackage.mymodule

# Trace and generate visual graph
qontinui-devtools import trace mypackage.mymodule --visualize

# Leave out modules that are more than 3 imports away from mypackage
qontinui-devtools import trace mypackage --depth 3

# Leave out test modules
qontinui-devtools import trace mypackage --exclude "test_*" --exclude "*_test"
```

**Use Cases:**
- Understanding complex import chains
- Debugging import errors: circular imports are shown also if the import fails
- Documenting module dependencies

Modules in the current directory are found. The graph goes to `import_graph.png`, or to the
file that `--output` names. It leaves out the standard library.

### Generate Dependency Graphs

Create visual representations of your project's import structure. This, and the graph of
`import trace`, need Graphviz:

```bash
# Generate PNG graph
qontinui-devtools import graph ./src

# Generate SVG with custom output path
qontinui-devtools import graph ./src --output deps.svg --format svg

# Generate PDF without package clustering
qontinui-devtools import graph ./src --output deps.pdf --format pdf --no-clusters
```

**Graph Features:**
- Colored by coupling: modules with many imports, in either direction, are red
- Shows import direction with arrows
- Highlights circular dependencies in red
- Draws a box around the modules of each package, unless you give `--no-clusters`
- Counts imports inside functions as well, unlike `import check`

---

## Concurrency Analysis

Detect race conditions in your multi-threaded code.

### Check for Race Conditions

Static analysis to detect potential race conditions:

```bash
# Basic check (shows medium+ severity)
qontinui-devtools concurrency check ./src

# Only show critical issues
qontinui-devtools concurrency check ./src --severity critical

# Show all severity levels
qontinui-devtools concurrency check ./src --severity low

# Detailed output with fix suggestions
qontinui-devtools concurrency check ./src --detailed

# Save report
qontinui-devtools concurrency check ./src --output races.json --format json
```

**Severity Levels:**
- **Critical**: Two writes without a lock, or one whose value something reads
- **High**: A single write without a lock
- **Medium**: Several reads without a lock beside writes with one (default threshold)
- **Low**: Everything else

With `--strict`, the exit code is 1 if there are findings of that severity, or if every file
matches an exclude pattern. If no file can be read or parsed, it is always 1.

**Example Output** with `--detailed`:

```
Analyzing concurrency in: ./src

[WARN]  Found 1 potential race conditions:

╭───────────────────────── Race Condition in count ──────────────────────────╮
│ Severity: CRITICAL                                                         │
│ Description: Module-level int 'count'. has 2 unprotected write operations  │
│ (write-write race). No locking mechanism found.                            │
│ State: count                                                               │
│ Location: src/shop/counter.py:3                                            │
│                                                                            │
│ Suggestion:                                                                │
│ Protect check-then-act pattern on 'count' with a lock. The check and act   │
│ operations must be atomic. Add a lock: self._lock = threading.Lock() in    │
│ __init__, then use 'with self._lock:' around state access.                 │
╰────────────────────────────────────────────────────────────────────────────╯
```

---

## Testing Tools

Dynamic testing tools to stress test your code and detect runtime issues.

### Race Condition Stress Testing

Execute functions concurrently to detect race conditions:

```bash
# Test a specific function
qontinui-devtools test race --target mymodule:my_function

# Heavy stress test with many threads
qontinui-devtools test race \
  --target mymodule:my_function \
  --threads 50 \
  --iterations 1000

# Quick smoke test
qontinui-devtools test race \
  --target mymodule:my_function \
  --threads 5 \
  --iterations 10 \
  --timeout 10
```

**Parameters:**
- `--threads`: Number of concurrent threads (default: 10)
- `--iterations`: Iterations per thread (default: 100)
- `--timeout`: Maximum test duration in seconds (default: 30)
- `--target`: Function to test in format `module:function`

**Example Output** for `--threads 5 --iterations 10`, shortened:

```
╭──────────────────── Race Condition Test Configuration ─────────────────────╮
│ Threads: 5                                                                 │
│ Iterations: 10                                                             │
│ Target: mymodule:increment                                                 │
│ Timeout: 30s                                                               │
╰────────────────────────────────────────────────────────────────────────────╯

        Test Results
┏━━━━━━━━━━━━━━━━━━┳━━━━━━━┓
┃ Metric           ┃ Value ┃
┡━━━━━━━━━━━━━━━━━━╇━━━━━━━┩
│ Total Iterations │    50 │
│ Successful       │    29 │
│ Failed           │    21 │
│ Success Rate     │ 58.0% │
└──────────────────┴───────┘

╭────────────────────────────── Race Condition ──────────────────────────────╮
│ [FAIL] Race condition detected!                                            │
│                                                                            │
│ • AssertionError: another thread changed the counter                       │
│ [...]                                                                      │
╰────────────────────────────────────────────────────────────────────────────╯
```

A call counts as failed if it raises an exception. So the function must check its own result,
for example with `assert`: a lost update alone is not noticed.

---

## Performance Profiling

The `profile` and `trace` commands run a Python script to its end, in a process of its
own, and record what it does. They work on the script you name, and not on simulated
data.

- Put the script's own options after `--`:
  `qontinui-devtools profile action script.py -- --fast`.
- Press Ctrl+C once to stop the script and keep what was recorded, twice to discard it.
- A command writes only the files you name. Without `--output` it only prints, except
  `profile cpu`, which needs `--output`.
- The script must be source code. Zip applications and `.pyc` files are refused.
- What happens in other processes that the script starts is not recorded.
- A command that is terminated (SIGTERM) ends the script and removes its temporary files.
- The script can import its neighbours, as with `python script.py`. The modules that the
  tool itself uses are loaded before, so a neighbour with the same name as one of them,
  such as `psutil.py`, is not imported. `profile cpu` loads only standard modules.

**Exit codes**

| Code | Meaning |
|---|---|
| 0 | The script succeeded and something was recorded |
| The script's own code | The script failed, or its exit handlers did. What it recorded before is still shown and saved. 128 + N after signal N, and 130 after Ctrl+C. As with `python script.py`, Ctrl+C has no effect on the code if only threads were still running |
| 1 | The tool failed. Examples: the script recorded nothing, a file cannot be read or written, py-spy failed |
| 2 | The command line is wrong, or the script does not exist (1 in `profile cpu`) |

### CPU Profiling

Draw an interactive SVG flame graph with [py-spy](https://github.com/benfred/py-spy):

```bash
# Profile a Python script, for at most 30 seconds
qontinui-devtools profile cpu script.py --duration 30 --output profile.svg

# Profile a running process for 10 seconds
qontinui-devtools profile cpu pid:1234 --output profile.svg
```

This package installs a py-spy that can read the supported versions of Python. If another
one is found on `PATH` instead, it must be version 0.4.2 or newer.

py-spy needs the permission to trace the process:

| | A script | A running process |
|---|---|---|
| Linux | Given by default. A container may forbid it, and so does `kernel.yama.ptrace_scope` 2 or 3 | Run the command as root, or set `kernel.yama.ptrace_scope` to 0 for your own processes |
| macOS | Run the command as root | Run the command as root |

py-spy does not tell how the process of the script ended. The exit code is therefore the
one the script asked for, or 1 after an uncaught error or if the process ended early. A
later failure, such as a crash while Python shuts down, is not seen.

A script that ends within a few milliseconds, or only waits, gives no samples. There is no
flame graph then, and the exit code is 1, or the script's own if that failed.

### Memory Profiling

Find the types whose number of objects keeps growing while a script runs:

```bash
qontinui-devtools profile memory script.py --interval 1 --output memory.html
```

The command takes a snapshot before the script, one at every interval, and one after it.
A snapshot stops the script while it counts every object, for up to a few seconds if
there are millions. The pause after a snapshot is at least as long as the snapshot took,
so a short interval cannot stop the script for more than about half of the time.

Only the snapshots that were taken while the script ran are judged. So a growing list is
found even if it is a variable of a function such as `main()`, which is gone when the last
snapshot is taken. A script that collects a large list for its whole run and frees it at
the end is reported too, because the tool cannot tell it from a leak.

A detected leak does not change the exit code. The code is 1 if a snapshot failed, or if
no leak was found and there were too few snapshots while the script ran to rule one out
(`--min-samples`, 3 by default).

In your own code, `MemoryProfiler(snapshot_interval=1.0)` does the same between `start()`
and `stop()`.

### Action Profiling

Measure the time, CPU and memory of each action. The script marks its actions with the
profiler that the command reads:

```python
from qontinui_devtools.runtime import get_profiler

with get_profiler().profile_action("click", "submit") as action:
    submit.click()
    action.phases["find"] = 0.01  # optional, in seconds
```

```bash
qontinui-devtools profile action script.py --output profile.json

# Also draw where the time within the actions goes
qontinui-devtools profile action script.py --flame-graph actions.svg
```

`--flame-graph` samples the thread of each action while the action runs. Each stack
starts with the type of the action, followed by the function that holds the `with`
statement and what it calls. A name that ends in `.json` gives a file for
[speedscope](https://www.speedscope.app/) instead of an SVG. The command also prints the
five call paths that took the most time: the type of the action and the innermost three
calls.

- The width of a box is time, not a number of samples. An action within another action is
  drawn once, as part of the outer one.
- A thread that computes is sampled about every 5 ms. An action shorter than that may get
  no sample. The command fails if no action got one.
- Code that the action hands to another thread or process is not sampled. Neither is a
  call into C code that keeps the interpreter to itself.
- The peak memory is the larger of the memory before and after each action. With
  `--flame-graph` it is also read with every sample, so a rise within the action is seen.

In your own code, `ActionProfiler(enable_stack_sampling=True)` does the same, and
`generate_flame_graph()` writes the file before `end_session()`.

### Event Tracing

Follow events through the stages that handle them. The script reports its events to the
tracer that the command reads:

```python
from qontinui_devtools.runtime import get_tracer

tracer = get_tracer()
tracer.start_trace("evt_1", "click")
tracer.checkpoint("evt_1", "executor_start")
tracer.checkpoint("evt_1", "hal_call")
tracer.complete_trace("evt_1")
```

```bash
# Run the script and save its events
qontinui-devtools trace events script.py --output events.json

# Totals, slowest stages, and events slower than 3 times the average
qontinui-devtools trace analyze events.json --threshold 3

# Latency percentiles of every stage
qontinui-devtools trace report events.json --output report.txt
```

`trace events` also writes a Chrome trace (`--timeline`) and an HTML page (`--html`).
`trace analyze` and `trace report` read only the file of `--output`.

A script that uses `get_profiler()` or `get_tracer()` also works without these commands.

### Performance Dashboard

`qontinui-devtools dashboard` serves a web page, by default at http://localhost:8765, with the CPU and memory usage and the number
of threads and processes. It monitors only its own process, so the figures for actions,
events, queues and errors stay zero.

To see those of your application, run the server in it and record what it does:

```python
import threading

from qontinui_devtools.runtime import DashboardServer, MetricsCollector

collector = MetricsCollector()
server = DashboardServer(port=8765, metrics_collector=collector)
threading.Thread(target=server.start, daemon=True).start()

collector.record_action("click", 0.05, success=True)
```

The page at http://localhost:8765 is updated every second. The
[API reference](api-reference.md#dashboardserver-and-metricscollector) lists what the
collector can record.

---

## Mock HAL

The Mock Hardware Abstraction Layer allows testing without physical hardware.

`MockHAL` is used from Python, for example in a test:

```python
from qontinui_devtools.testing import MockHAL

hal = MockHAL.create(input_latency=0.01)
hal.input_controller.type_text("hello")
assert hal.input_controller.get_typed_text() == ["hello"]
```

- `MockHAL.create()` takes the latency and the success or failure rate of each part. So does
  `MockHALBuilder`, which can also set an image as the screen.
- `reset_all()` forgets what was recorded.

---

## Comprehensive Analysis

Run multiple checks in a single command.

### Basic Analysis

```bash
# Analyze entire codebase
qontinui-devtools analyze ./src

# Generate HTML report
qontinui-devtools analyze ./src \
  --report analysis_report.html

# Generate JSON for CI integration
qontinui-devtools analyze ./src \
  --output analysis.json \
  --format json
```

It checks circular imports, god classes, the single responsibility principle and race
conditions, and counts files and lines. The exit code is 0 even if there are findings.

---

## Common Workflows

### Pre-Commit Workflow

Check code before committing:

```bash
#!/bin/bash
# .git/hooks/pre-commit

echo "Running Qontinui DevTools checks..."

# Check for circular dependencies
qontinui-devtools import check ./src --strict
if [ $? -ne 0 ]; then
    echo "❌ Import check failed"
    exit 1
fi

# Check for race conditions
qontinui-devtools concurrency check ./src --severity high --strict
if [ $? -ne 0 ]; then
    echo "❌ Concurrency check failed"
    exit 1
fi

echo "✅ All checks passed"
```

### CI/CD Integration

Add to your CI pipeline:

```yaml
# .github/workflows/analysis.yml
name: Static Analysis

on: [push, pull_request]

jobs:
  analyze:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.12'

      - name: Install dependencies
        run: |
          pip install qontinui-devtools

      - name: Run analysis
        run: |
          qontinui-devtools analyze ./src \
            --output analysis.json \
            --format json

      - name: Upload results
        uses: actions/upload-artifact@v4
        with:
          name: analysis-results
          path: analysis.json
```

### Development Workflow

Daily development routine:

```bash
# Morning: Quick health check
qontinui-devtools analyze ./src

# During development: Check one package
qontinui-devtools concurrency check ./src/mypackage --detailed

# Before going home: Generate report
qontinui-devtools analyze ./src \
  --report daily_report_$(date +%Y%m%d).html
```

### Debugging Workflow

When investigating issues:

```bash
# Step 1: Get overview
qontinui-devtools analyze ./src

# Step 2: Trace specific module
qontinui-devtools import trace problematic.module --visualize

# Step 3: Check concurrency in detail
qontinui-devtools concurrency check ./src/problematic --detailed

# Step 4: Stress test suspicious function
qontinui-devtools test race \
  --target problematic.module:suspicious_function \
  --threads 50 \
  --iterations 1000

# Step 5: Profile if needed
qontinui-devtools profile cpu problematic/script.py --output profile.svg
```

---

## Troubleshooting

### Common Issues

#### "Module not found" error

```bash
# Ensure your package is installed or PYTHONPATH is set
export PYTHONPATH=/path/to/your/project:$PYTHONPATH
qontinui-devtools import trace mymodule
```

#### No output or silent failure

```bash
# Enable verbose mode
qontinui-devtools analyze ./src --verbose

# Check logs
qontinui-devtools analyze ./src 2>&1 | tee analysis.log
```

#### Visualization not working

```bash
# Install Graphviz
sudo apt-get install graphviz  # Ubuntu/Debian
brew install graphviz          # macOS

# Verify installation
dot -V
```

### Getting Help

```bash
# General help
qontinui-devtools --help

# Command-specific help
qontinui-devtools import --help
qontinui-devtools import check --help

# Show version
qontinui-devtools --version
```

### Reporting Bugs

When reporting bugs, include:

1. **Version information:**
   ```bash
   qontinui-devtools --version
   python --version
   ```

2. **Full command:**
   ```bash
   qontinui-devtools analyze ./src --verbose
   ```

3. **Error output:**
   ```bash
   qontinui-devtools analyze ./src 2>&1 | tee error.log
   ```

4. **System information:**
   ```bash
   uname -a  # Linux/macOS
   ver       # Windows
   ```

---

## Advanced Topics

### Custom Analyzers

There is no plugin mechanism. [Adding an Analyzer](architecture.md#adding-an-analyzer) tells
how to add one to this package.

### Integration with IDEs

Configure your IDE to run DevTools:

**VS Code:**
```json
{
    "tasks": [
        {
            "label": "Analyze Code",
            "type": "shell",
            "command": "qontinui-devtools analyze ${workspaceFolder}/src"
        }
    ]
}
```

**PyCharm:**
- External Tools > Add
- Program: `qontinui-devtools`
- Arguments: `analyze $ProjectFileDir$/src`

### API Usage

Use DevTools programmatically:

```python
from qontinui_devtools import CircularDependencyDetector

detector = CircularDependencyDetector("./src")
cycles = detector.analyze()

for cycle in cycles:
    print(f"Found cycle: {' → '.join(cycle.cycle)}")
```

---

## Additional Resources

- **API Reference:** See [api-reference.md](api-reference.md)
- **Integration Guide:** See [integration.md](integration.md)
- **Architecture:** See [architecture.md](architecture.md)
- **Contributing:** See [../CONTRIBUTING.md](../CONTRIBUTING.md)
- **GitHub:** https://github.com/qontinui/qontinui-devtools
- **Documentation:** https://qontinui-devtools.readthedocs.io

---

**Version:** 1.1.0
**Last Updated:** 2027-01-02
**License:** AGPL-3.0-or-later
