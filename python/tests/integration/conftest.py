"""Shared fixtures for integration tests."""

import gc
import importlib.util
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest


@pytest.fixture
def temp_test_dir(tmp_path: Path) -> Path:
    """Create a temporary test directory."""
    return tmp_path


@pytest.fixture
def sample_qontinui_action(temp_test_dir: Path) -> Path:
    """Create a sample qontinui action for testing.

    This simulates a real qontinui action with HAL interactions.
    """
    action_file = temp_test_dir / "sample_action.py"
    action_file.write_text("""
import asyncio
import threading
import time
from typing import Any, Dict, Optional


class SampleAction:
    '''Sample action for testing runtime monitoring.

    With sleeps=False it does the same operations without taking time.
    '''

    def __init__(self, sleeps: bool = True):
        self._sleep = time.sleep if sleeps else lambda seconds: None
        self.hal = None
        self.state = {}
        self.counter = 0

    def execute(self, iterations: int = 10) -> Dict[str, Any]:
        '''Execute the action.'''
        results = []

        for i in range(iterations):
            # Simulate HAL operations
            result = self._process_iteration(i)
            results.append(result)
            self._sleep(0.01)  # Simulate work

        return {
            'iterations': iterations,
            'results': results,
            'counter': self.counter
        }

    def _process_iteration(self, iteration: int) -> Dict[str, Any]:
        '''Process a single iteration.'''
        self.counter += 1

        # Simulate different types of operations
        if iteration % 3 == 0:
            return self._screen_capture()
        elif iteration % 3 == 1:
            return self._pattern_match()
        else:
            return self._input_action()

    def _screen_capture(self) -> Dict[str, Any]:
        '''Simulate screen capture.'''
        self._sleep(0.005)
        return {'type': 'screen_capture', 'size': (1920, 1080)}

    def _pattern_match(self) -> Dict[str, Any]:
        '''Simulate pattern matching.'''
        self._sleep(0.008)
        return {'type': 'pattern_match', 'confidence': 0.95}

    def _input_action(self) -> Dict[str, Any]:
        '''Simulate input action.'''
        self._sleep(0.003)
        return {'type': 'input', 'action': 'click'}

    def execute_with_error(self) -> None:
        '''Execute action that will raise an error.'''
        self._process_iteration(0)
        raise RuntimeError("Simulated action error")

    async def execute_async(self, iterations: int = 5) -> Dict[str, Any]:
        '''Execute action asynchronously.'''
        results = []

        for i in range(iterations):
            result = await self._process_iteration_async(i)
            results.append(result)
            await asyncio.sleep(0.01)

        return {
            'iterations': iterations,
            'results': results
        }

    async def _process_iteration_async(self, iteration: int) -> Dict[str, Any]:
        '''Process iteration asynchronously.'''
        await asyncio.sleep(0.005)
        return {'type': 'async_operation', 'iteration': iteration}


class MemoryIntensiveAction:
    '''Action that allocates memory for testing memory profiler.'''

    def __init__(self):
        self.data = []

    def execute(self, size_mb: int = 10) -> int:
        '''Allocate memory.'''
        # Allocate roughly size_mb of memory
        elements = (size_mb * 1024 * 1024) // 8  # 8 bytes per element
        self.data = [i for i in range(elements)]
        return len(self.data)

    def cleanup(self) -> None:
        '''Clean up allocated memory.'''
        self.data.clear()


class ConcurrentAction:
    '''Action for testing concurrent execution.'''

    def __init__(self):
        self.lock = threading.Lock()
        self.shared_counter = 0
        self.thread_results = []

    def execute_threaded(self, thread_id: int, iterations: int = 10) -> Dict[str, Any]:
        '''Execute action in a thread.'''
        results = []

        for i in range(iterations):
            with self.lock:
                self.shared_counter += 1
                local_count = self.shared_counter

            time.sleep(0.001)
            results.append({'thread': thread_id, 'iteration': i, 'count': local_count})

        return {
            'thread_id': thread_id,
            'iterations': iterations,
            'results': results
        }
""")
    return action_file


@pytest.fixture
def sample_qontinui_project(temp_test_dir: Path) -> Path:
    """Create a sample qontinui project structure for testing.

    This creates a realistic project structure with multiple modules.
    """
    project_dir = temp_test_dir / "sample_project"
    project_dir.mkdir()

    # Create main module
    main_file = project_dir / "main.py"
    main_file.write_text("""
from actions import action_a, action_b
from utils import helper


def main():
    '''Main entry point.'''
    helper.setup()
    result_a = action_a.execute()
    result_b = action_b.execute()
    return result_a, result_b


if __name__ == '__main__':
    main()
""")

    # Create actions module
    actions_dir = project_dir / "actions"
    actions_dir.mkdir()
    (actions_dir / "__init__.py").write_text("")

    (actions_dir / "action_a.py").write_text("""
import time


def execute():
    '''Execute action A.'''
    time.sleep(0.01)
    return {'status': 'success', 'action': 'A'}
""")

    (actions_dir / "action_b.py").write_text("""
import time


def execute():
    '''Execute action B.'''
    time.sleep(0.02)
    return {'status': 'success', 'action': 'B'}
""")

    # Create utils module
    utils_dir = project_dir / "utils"
    utils_dir.mkdir()
    (utils_dir / "__init__.py").write_text("")

    (utils_dir / "helper.py").write_text("""
def setup():
    '''Setup helper.'''
    print("Setup complete")
""")

    return project_dir


# Runs under the commands "profile action" and "trace events". The durations are given,
# so that the reports do not depend on the machine.
WORKFLOW = """
import sys

from qontinui_devtools.runtime import get_profiler, get_tracer
from sample_action import SampleAction

SECONDS = {"screen_capture": 0.5, "pattern_match": 1.5, "input": 0.25}

action = SampleAction(sleeps=False)
for number in range(int(sys.argv[1])):
    name = f"operation_{number}"
    trace = get_tracer().start_trace(name, "operation")
    with get_profiler().profile_action("operation", name) as profile:
        kind = action._process_iteration(number)["type"]
        profile.phases[kind] = SECONDS[kind]
    trace.add_checkpoint(kind, trace.checkpoints[0].timestamp + SECONDS[kind])
    get_tracer().complete_trace(name)
"""


@pytest.fixture
def sample_workflow(sample_qontinui_action: Path) -> Path:
    """Create a script that records the operations of the sample action.

    Its argument is the number of operations.
    """
    script = sample_qontinui_action.with_name("workflow.py")
    script.write_text(WORKFLOW)
    return script


@pytest.fixture
def sample_module(sample_qontinui_action: Path) -> ModuleType:
    """Import the module of the sample actions."""
    spec = importlib.util.spec_from_file_location(
        "sample_action", sample_qontinui_action
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def sample_action_instance(sample_module: ModuleType) -> Any:
    """Create an instance of the sample action, which sleeps to simulate work."""
    return sample_module.SampleAction()


@pytest.fixture
def quick_action(sample_module: ModuleType) -> Any:
    """Create an instance of the sample action that does not sleep."""
    return sample_module.SampleAction(sleeps=False)


@pytest.fixture
def memory_intensive_action(sample_module: ModuleType) -> Any:
    """Create an instance of the memory intensive action."""
    return sample_module.MemoryIntensiveAction()


@pytest.fixture
def concurrent_action(sample_module: ModuleType) -> Any:
    """Create an instance of the concurrent action."""
    return sample_module.ConcurrentAction()


@pytest.fixture
def light_heap() -> Iterator[None]:
    """Hide the objects that exist before the test from the memory profiler.

    A snapshot walks over every object. In a process that ran many tests these are
    millions, and a snapshot takes seconds. The objects of the test are all counted.
    """
    gc.collect()
    gc.freeze()
    yield
    gc.unfreeze()


@pytest.fixture
def profiler_config() -> dict[str, Any]:
    """Default configuration for profiler."""
    return {
        "enabled": True,
        "sampling_interval": 0.001,
        "include_stdlib": False,
        "max_stack_depth": 10,
        "output_format": "json",
    }


@pytest.fixture
def event_tracer_config() -> dict[str, Any]:
    """Default configuration for event tracer."""
    return {
        "enabled": True,
        "trace_hal_calls": True,
        "trace_actions": True,
        "trace_state_changes": True,
        "buffer_size": 1000,
        "output_format": "json",
    }


@pytest.fixture
def memory_profiler_config() -> dict[str, Any]:
    """Default configuration for memory profiler."""
    return {
        "enabled": True,
        "sampling_interval": 0.01,
        "track_allocations": True,
        "track_deallocations": True,
        "threshold_mb": 100,
        "output_format": "json",
    }


@pytest.fixture
def dashboard_config() -> dict[str, Any]:
    """Default configuration for performance dashboard."""
    return {
        "enabled": True,
        "port": 8050,
        "host": "127.0.0.1",
        "update_interval": 0.1,
        "retention_seconds": 60,
    }


@pytest.fixture
def performance_thresholds() -> dict[str, float]:
    """Performance thresholds for integration tests."""
    return {
        "max_overhead_percent": 5.0,  # Maximum 5% overhead
        "max_memory_mb": 100,  # Maximum 100MB memory usage
        "max_startup_time_ms": 100,  # Maximum 100ms startup time
        "max_event_latency_ms": 1,  # Maximum 1ms event latency
    }


@pytest.fixture
def stress_test_config() -> dict[str, int]:
    """Configuration for stress testing."""
    return {
        "num_threads": 10,
        "iterations_per_thread": 100,
        "num_actions": 50,
        "duration_seconds": 10,
    }
