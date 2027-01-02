# API Reference

Complete API documentation for Qontinui DevTools Python library.

## Table of Contents

1. [Import Analysis](#import-analysis)
2. [Concurrency Analysis](#concurrency-analysis)
3. [Performance Profiling](#performance-profiling)
4. [Core Types](#core-types)
5. [Examples](#examples)

---

## Import Analysis

### CircularDependencyDetector

Detects circular dependencies between the modules of a project. It reads the source and
does not run it.

```python
from qontinui_devtools.import_analysis import CircularDependencyDetector

detector = CircularDependencyDetector("./src")

for cycle in detector.analyze():
    print(f"Cycle: {' → '.join(cycle.cycle)}")
    print(f"Suggestion: {cycle.suggestion.description}")
```

- `CircularDependencyDetector(root_path: str, verbose: bool = False)`: `root_path` is the
  root directory of the project.
- `analyze() -> list[CircularDependency]`: See [CircularDependency](#circulardependency).

### ImportTracer

Records the imports that happen while a program runs. Modules that were imported before
are not recorded. The tracer is a context manager:

```python
from qontinui_devtools.import_analysis import ImportTracer

with ImportTracer() as tracer:
    import mymodule

for event in tracer.get_events():
    print(f"{event.importer} → {event.module_name}")
for cycle in tracer.find_circular_dependencies():
    print(f"Circular: {' → '.join(cycle)}")
```

- `get_events() -> list[ImportEvent]`: See [ImportEvent](#importevent).
- `find_circular_dependencies() -> list[list[str]]`: Each cycle is a list of module names.

---

## Concurrency Analysis

### RaceConditionDetector

Looks for race conditions in the source of multi-threaded code.

```python
from qontinui_devtools.concurrency import RaceConditionDetector

detector = RaceConditionDetector("./src")

for race in detector.analyze():
    print(f"Severity: {race.severity}")
    print(f"State: {race.shared_state.name}")
    print(f"Location: {race.shared_state.file_path}:{race.shared_state.line_number}")
    print(f"Fix: {race.suggestion}")
```

- `RaceConditionDetector(root_path: str | Path | None = None, exclude_patterns: list[str] | None = None)`:
  `root_path` is a directory or a file, by default the current directory. Files whose path
  below it contains one of the `exclude_patterns` are left out. These are plain texts, not
  glob patterns. By default they are `test_`, `__pycache__`, `.git`, `venv` and `.venv`.
- `analyze() -> list[RaceCondition]`: The most severe ones come first. See
  [RaceCondition](#racecondition).

It looks at one file at a time and does not follow calls. The docstring of the class lists
what it cannot see.

### RaceConditionTester

Runs a function in many threads at once. A race is detected if the function raises an
exception, so let it check its result:

```python
import threading
import time

from qontinui_devtools.concurrency import RaceConditionTester

current = {}

def handle_request():
    current["user"] = threading.get_ident()
    time.sleep(0.001)
    assert current["user"] == threading.get_ident()

tester = RaceConditionTester(threads=10, iterations=20)
result = tester.test_function(handle_request)

if result.race_detected:
    print(f"Race detected! Failed: {result.failed}")
elif result.timed_out:
    print("Timed out: the function may be deadlocked")
else:
    print("No race detected")
```

- `RaceConditionTester(threads: int = 10, iterations: int = 100, timeout: float = 30.0, track_state: bool = False)`:
  Each thread calls the function `iterations` times. `timeout` is in seconds.
- `test_function(func: Callable, *args: Any, **kwargs: Any) -> RaceTestResult`: The
  arguments are passed to the function. See [RaceTestResult](#racetestresult).
- `stress_test(target: Callable, scenarios: list[dict[str, Any]]) -> list[RaceTestResult]`:
  Tests the function once for each scenario. A scenario may have the keys `name`, `args`,
  `kwargs`, `threads` and `iterations`.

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

profiler = MemoryProfiler()
profiler.start()
for task in tasks:
    task()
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
- `stop()` leaves `tracemalloc` on if the program or another profiler uses it.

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

- `EventTracer(max_traces=10000, enable_metadata=True)`: The oldest events are dropped.
- `get_trace(event_id)` and `get_all_traces()` return [EventTrace](#eventtrace) objects.

`save_traces(traces, path)` writes the file that `trace analyze` and `trace report` read,
and `load_traces(path)` reads it.


### DashboardServer and MetricsCollector

Show the figures of your application on a web page while it runs. The system figures are
those of the process that the collector runs in.

```python
import threading

from qontinui_devtools.runtime import DashboardServer, MetricsCollector

collector = MetricsCollector()
server = DashboardServer(port=8765, metrics_collector=collector)
threading.Thread(target=server.start, daemon=True).start()

collector.record_action("click", 0.05, success=True)
collector.record_event(0.01, success=False)
collector.set_action_queue_depth(3)
```

`DashboardServer`:

- `DashboardServer(host="localhost", port=8765, metrics_collector=None)`
- `start(on_started=None)` runs until `stop()` or Ctrl+C. It calls `on_started` once the
  server accepts connections, and raises `OSError` if the port is in use.
- `stop()` can be called from any thread.

`MetricsCollector`:

- `MetricsCollector(sample_interval=1.0, history_size=300)`: The average processing time
  covers the last `history_size` events. The rate, average duration and success rate of
  actions cover the last minute.
- `record_action(name, duration, success=True)` and
  `record_event(processing_time, success=True)`: The times are in seconds.
- `set_current_action(name)`, `set_action_queue_depth(depth)` and
  `set_event_queue_depth(depth)`
- `get_latest_metrics()` returns what the page shows.

---

## Core Types

### CircularDependency

```python
@dataclass
class CircularDependency:
    cycle: list[str]                     # Module names, the first one again at the end
    import_chain: list[ImportStatement]  # The imports that form the cycle
    suggestion: FixSuggestion            # How to fix it
    severity: str                        # "high", "medium", "low"
```

### FixSuggestion

```python
@dataclass
class FixSuggestion:
    fix_type: str              # "lazy_import", "type_checking", "restructure"
    description: str
    code_example: str | None
    affected_files: list[str]
    break_point: str           # Names the import at which to break the cycle
```

### ImportEvent

```python
@dataclass
class ImportEvent:
    module_name: str       # The module that is imported
    importer: str | None   # The module that imports it
    timestamp: float
    thread_id: int
    stack_trace: list[str]
```

### RaceCondition

```python
@dataclass
class RaceCondition:
    shared_state: SharedState
    access_locations: list[tuple[str, int, str]]  # File, line, and kind of access
    severity: str                                 # "critical", "high", "medium", "low"
    description: str                              # What the issue is
    suggestion: str                               # How to fix it
    patterns_detected: list[str]                  # Such as "check-then-act"
    false_positive_indicators: list[str]          # Why it may be no race
```

### SharedState

```python
@dataclass
class SharedState:
    name: str
    type: str                  # "class_variable", "module_global", "closure_variable"
    file_path: str
    line_number: int
    col_offset: int
    is_protected: bool         # Whether it has a lock
    inferred_type: str
    class_name: str | None
```

### RaceTestResult

```python
@dataclass
class RaceTestResult:
    test_name: str
    total_iterations: int
    successful: int
    failed: int
    race_detected: bool
    failure_details: list[str]    # One message for each failed iteration
    timing_variance: float
    execution_times: list[float]  # In seconds
    exceptions: list[str]         # The types of the exceptions
    conflicts: list[Any]          # With track_state=True
    timed_out: bool
```

### EventTrace

```python
@dataclass
class EventTrace:
    event_id: str
    event_type: str
    created_at: float
    checkpoints: list[Checkpoint]
    completed: bool
    total_latency: float
```

- `get_stage_latencies() -> dict[str, list[float]]`: A stage is named after its two
  checkpoints, such as `"start -> executor_start"`. It has one latency, in seconds, for
  each time that the event went through it.
- `get_latency(from_checkpoint: str, to_checkpoint: str) -> float`: From the first start
  to the first end after it. Raises `ValueError` if there is none.

---

## Examples

### Complete Analysis Pipeline

```python
from qontinui_devtools import (
    CircularDependencyDetector,
    RaceConditionDetector
)

def analyze_project(path: str) -> dict[str, int]:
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
