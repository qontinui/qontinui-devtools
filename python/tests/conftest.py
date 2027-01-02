"""Shared fixtures."""

import gc
from collections.abc import Iterator

import pytest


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
