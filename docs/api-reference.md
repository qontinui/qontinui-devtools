# API Reference

Complete API documentation for Qontinui DevTools Python library.

## Table of Contents

1. [Import Analysis](#import-analysis)
2. [Concurrency Analysis](#concurrency-analysis)
3. [Performance Profiling](#performance-profiling)
4. [Core Types](#core-types)

---

## Import Analysis

### CircularDependencyDetector

Detects circular dependencies in Python codebases through static analysis.

```python
from qontinui_devtools.import_analysis import CircularDependencyDetector

detector = CircularDependencyDetector(path: str, exclude_patterns: list[str] = None)
cycles = detector.analyze() -> list[CircularDependency]
```

**Parameters:**
- `path` (str): Path to directory or file to analyze
- `exclude_patterns` (list[str], optional): Glob patterns to exclude from analysis

**Returns:**
- `list[CircularDependency]`: List of detected circular dependencies

**Example:**

```python
detector = CircularDependencyDetector(
    "./src",
    exclude_patterns=["test_*.py", "*_test.py"]
)

cycles = detector.analyze()
for cycle in cycles:
    print(f"Cycle: {' → '.join(cycle.cycle)}")
    print(f"Suggestion: {cycle.suggestion}")
```

**Methods:**

#### `analyze() -> list[CircularDependency]`

Performs the dependency analysis and returns all detected cycles.

**Returns:** List of `CircularDependency` objects

**Raises:**
- `FileNotFoundError`: If the specified path doesn't exist
- `ValueError`: If the path is not a valid Python file or directory

---

### ImportTracer

Runtime import tracer that hooks into Python's import system to track imports as they happen.

```python
from qontinui_devtools.import_analysis import ImportTracer

with ImportTracer() as tracer:
    import mymodule

events = tracer.get_events()
cycles = tracer.find_circular_dependencies()
```

**Context Manager Usage:**

The tracer must be used as a context manager to ensure proper cleanup:

```python
with ImportTracer() as tracer:
    # All imports here will be traced
    import module1
    from module2 import something
```

**Methods:**

#### `get_events() -> list[ImportEvent]`

Returns all import events that occurred during tracing.

**Returns:** List of `ImportEvent` objects with fields:
- `importer` (str): Module doing the import
- `imported` (str): Module being imported
- `timestamp` (float): When the import occurred
- `depth` (int): Import depth level

**Example:**

```python
events = tracer.get_events()
for event in events:
    print(f"{event.importer} → {event.imported} ({event.depth})")
```

#### `find_circular_dependencies() -> list[list[str]]`

Analyzes traced imports to find circular dependencies.

**Returns:** List of cycles, where each cycle is a list of module names

**Example:**

```python
cycles = tracer.find_circular_dependencies()
for cycle in cycles:
    print(f"Circular: {' → '.join(cycle)}")
```

---

## Concurrency Analysis

### RaceConditionDetector

Static analyzer for detecting potential race conditions in multi-threaded code.

```python
from qontinui_devtools.concurrency import RaceConditionDetector

detector = RaceConditionDetector(path: str)
races = detector.analyze() -> list[RaceCondition]
```

**Parameters:**
- `path` (str): Path to analyze

**Returns:**
- `list[RaceCondition]`: Detected race conditions

**Example:**

```python
detector = RaceConditionDetector("./src")
races = detector.analyze()

for race in races:
    print(f"Severity: {race.severity}")
    print(f"State: {race.shared_state.name}")
    print(f"Location: {race.shared_state.file_path}:{race.shared_state.line_number}")
    print(f"Fix: {race.suggestion}")
```

**Methods:**

#### `analyze() -> list[RaceCondition]`

Performs static analysis to detect race conditions.

**Returns:** List of `RaceCondition` objects

**Detection Strategies:**
1. Shared state without synchronization
2. Lock-free modifications to shared data
3. Inconsistent lock usage
4. Read-modify-write sequences

---

### RaceConditionTester

Dynamic testing tool for detecting race conditions at runtime.

```python
from qontinui_devtools.concurrency import RaceConditionTester

tester = RaceConditionTester(
    threads: int = 10,
    iterations: int = 100,
    timeout: float = 30.0
)

result = tester.test_function(func: Callable) -> TestResult
```

**Parameters:**
- `threads` (int): Number of concurrent threads
- `iterations` (int): Iterations per thread
- `timeout` (float): Maximum test duration in seconds

**Example:**

```python
def increment_counter(counter_dict):
    counter_dict['value'] += 1

tester = RaceConditionTester(threads=50, iterations=1000)
result = tester.test_function(
    lambda: increment_counter(shared_dict)
)

if result.race_detected:
    print(f"Race detected! Failed: {result.failed}")
elif result.timed_out:
    print("Timed out: the function may be deadlocked")
else:
    print("No race detected")
```

**Methods:**

#### `test_function(func: Callable, *args, **kwargs) -> TestResult`

Tests a function for race conditions by executing it concurrently.

**Parameters:**
- `func` (Callable): Function to test
- `*args`: Positional arguments to pass to function
- `**kwargs`: Keyword arguments to pass to function

**Returns:** `TestResult` object with fields:
- `total_iterations` (int): Total test iterations
- `successful` (int): Successful executions
- `failed` (int): Failed executions
- `race_detected` (bool): Whether race was detected
- `failure_details` (list[str]): Details of failures
- `duration` (float): Test duration in seconds

#### `stress_test(func: Callable, duration: float) -> TestResult`

Runs a sustained stress test for a specified duration.

**Parameters:**
- `func` (Callable): Function to test
- `duration` (float): Test duration in seconds

**Returns:** `TestResult` with additional metrics:
- `operations_per_second` (float): Throughput
- `peak_memory_mb` (float): Peak memory usage

---

## Performance Profiling

The runtime tools are in `qontinui_devtools.runtime`. The `profile` and `trace` commands
that use them are described in the [user guide](user-guide.md#performance-profiling).

### ActionProfiler

Measures the time, CPU and memory of actions.

```python
from qontinui_devtools.runtime import ActionProfiler

profiler = ActionProfiler(enable_stack_sampling=True)
profiler.start_session()

with profiler.profile_action("click", "submit") as action:
    submit.click()
    action.phases["find"] = 0.01  # optional, in seconds

profiler.generate_flame_graph("actions.svg")  # before end_session()
session = profiler.end_session()
```

- `ActionProfiler(sample_interval=0.001, enable_memory=True, enable_cpu=True,
  enable_stack_sampling=False)`
- `generate_flame_graph(output_path, format="svg")`: `"json"` writes a file for
  speedscope. Raises `ValueError` if there is no stack sample.
- `end_session()` returns a `ProfilingSession` with the `ActionProfile` of each action.

### MemoryProfiler

Takes snapshots of the memory and of the number of objects of each type.

```python
from qontinui_devtools.runtime import MemoryProfiler

profiler = MemoryProfiler(snapshot_interval=1.0)
profiler.start()
run_the_code()
profiler.take_snapshot()
profiler.stop()

for leak in profiler.detect_leaks():
    print(f"{leak.object_type}: +{leak.count_increase} objects")
```

- `MemoryProfiler(enable_tracemalloc=True, snapshot_interval=None, track_top_n=20)`: with
  an interval, a background thread takes the snapshots.
- `detect_leaks(min_samples=3, growth_threshold=10.0, min_increase=100, snapshots=None)`
- `generate_report()` returns the result as text. `sampling_errors` lists the background
  snapshots that failed.

### EventTracer

Follows events through the stages that handle them.

```python
from qontinui_devtools.runtime import EventTracer

tracer = EventTracer()
tracer.start_trace("evt_1", "click")
tracer.checkpoint("evt_1", "executor_start")
tracer.complete_trace("evt_1")

flow = tracer.analyze_flow()
print(flow.completed_events, flow.bottleneck_stage)
```

`save_traces(tracer.get_all_traces(), path)` writes the file that `trace analyze` and
`trace report` read, and `load_traces(path)` reads it.

---

## Core Types

### CircularDependency

Represents a circular import dependency.

```python
@dataclass
class CircularDependency:
    cycle: list[str]          # Module names in cycle
    severity: str             # "high", "medium", "low"
    suggestion: str           # How to fix
    file_paths: list[str]     # Full file paths involved
```

### RaceCondition

Represents a potential race condition.

```python
@dataclass
class RaceCondition:
    shared_state: SharedState  # The shared state variable
    severity: str              # "critical", "high", "medium", "low"
    description: str           # What the issue is
    suggestion: str            # How to fix
    access_points: list[AccessPoint]  # Where state is accessed
```

### SharedState

Represents shared mutable state.

```python
@dataclass
class SharedState:
    name: str                  # Variable name
    file_path: str             # File containing variable
    line_number: int           # Line number
    access_type: str           # "read", "write", "both"
    protected: bool            # Whether protected by locks
    lock_name: str | None      # Name of protecting lock if any
```

### TestResult

Results from race condition testing.

```python
@dataclass
class TestResult:
    total_iterations: int
    successful: int
    failed: int
    race_detected: bool
    failure_details: list[str]
    timed_out: bool
    duration: float
    operations_per_second: float
```

## Type Hints

DevTools is fully typed and includes type stubs for all public APIs.

```python
from qontinui_devtools import CircularDependencyDetector
from typing import reveal_type

detector = CircularDependencyDetector("./src")
cycles = detector.analyze()

# Type checkers will understand:
reveal_type(cycles)  # list[CircularDependency]
```

**Type Checking:**

```bash
# Run mypy on your code using DevTools
mypy --strict your_code.py
```

---

## Best Practices

### Cleanup

```python
# Use context managers for cleanup
with ImportTracer() as tracer:
    import mymodule

```

### Performance

```python
# For large codebases, use exclusion patterns
detector = CircularDependencyDetector(
    "./src",
    exclude_patterns=[
        "test_*",
        "*/tests/*",
        "*/migrations/*",
        "*/vendor/*"
    ]
)
```

---

## Examples

### Complete Analysis Pipeline

```python
from qontinui_devtools import (
    CircularDependencyDetector,
    RaceConditionDetector
)

def analyze_project(path: str) -> dict:
    """Run comprehensive project analysis."""
    results = {}

    # Check imports
    import_detector = CircularDependencyDetector(path)
    cycles = import_detector.analyze()
    results['circular_dependencies'] = len(cycles)

    # Check concurrency
    race_detector = RaceConditionDetector(path)
    races = race_detector.analyze()
    results['race_conditions'] = len(races)

    return results

# Use it
results = analyze_project("./src")
print(f"Found {results['circular_dependencies']} import cycles")
print(f"Found {results['race_conditions']} race conditions")
```

---

**Version:** 0.1.0
**Last Updated:** 2025-10-28
**License:** AGPL-3.0-or-later
