"""The file format that ``trace events`` writes and the other trace commands read."""

import json
import math
from pathlib import Path
from typing import Any

from .event_tracer import Checkpoint, EventTrace

_FORMAT = "qontinui-devtools-trace"
_VERSION = 1


def _plain(metadata: dict[Any, Any]) -> Any:
    """Convert metadata to what JSON can hold. A script may record any object."""
    try:
        return json.loads(json.dumps(metadata, default=str))
    except (TypeError, ValueError, RecursionError):
        # A key such as a tuple, or an object that contains itself
        return {"repr": repr(metadata)}


def trace_to_dict(trace: EventTrace) -> dict[str, Any]:
    """Convert a trace to plain data."""
    return {
        "event_id": trace.event_id,
        "event_type": str(trace.event_type),
        "created_at": trace.created_at,
        "completed": trace.completed,
        "total_latency": trace.total_latency,
        "checkpoints": [
            {
                "name": str(cp.name),
                "timestamp": cp.timestamp,
                "thread_id": cp.thread_id,
                "metadata": _plain(cp.metadata),
            }
            for cp in trace.checkpoints
        ],
    }


def trace_from_dict(data: Any) -> EventTrace:
    """Convert the result of ``trace_to_dict`` back to a trace.

    Raises:
        ValueError: If a field is missing or has the wrong type
    """
    return EventTrace(
        event_id=_field(data, "event_id", str),
        event_type=_field(data, "event_type", str),
        created_at=_field(data, "created_at", float),
        completed=_field(data, "completed", bool),
        total_latency=_field(data, "total_latency", float),
        checkpoints=[
            Checkpoint(
                name=_field(cp, "name", str),
                timestamp=_field(cp, "timestamp", float),
                thread_id=_field(cp, "thread_id", int),
                metadata=_field(cp, "metadata", dict),
            )
            for cp in _field(data, "checkpoints", list)
        ],
    )


def _field(data: Any, name: str, expected: type) -> Any:
    """Get a field of an object in a trace file, which anyone may have edited."""
    value = data.get(name) if isinstance(data, dict) else None
    if expected is float and type(value) is int:
        value = float(value)
    if not isinstance(value, expected) or (
        isinstance(value, float) and not math.isfinite(value)
    ):
        raise ValueError(f"'{name}' is missing or is not a valid {expected.__name__}")
    return value


def save_traces(traces: list[EventTrace], path: str) -> None:
    """Write traces to a file that ``load_traces`` reads."""
    content = {
        "format": _FORMAT,
        "version": _VERSION,
        "events": [trace_to_dict(trace) for trace in traces],
    }
    Path(path).write_text(json.dumps(content, indent=2), encoding="utf-8")


def load_traces(path: str) -> list[EventTrace]:
    """Read the traces that ``save_traces`` wrote.

    Raises:
        OSError: If the file cannot be read
        ValueError: If it is not such a file, is damaged, or holds no event
    """
    try:
        content = json.loads(Path(path).read_bytes())
    except (ValueError, RecursionError) as e:
        raise ValueError(f"it is not valid JSON ({e})") from e
    if not isinstance(content, dict) or content.get("format") != _FORMAT:
        raise ValueError("it was not written by 'trace events --output'")
    if content.get("version") != _VERSION:
        raise ValueError(f"its format version is not {_VERSION}")

    traces: dict[str, EventTrace] = {}
    for number, event in enumerate(_field(content, "events", list), 1):
        try:
            trace = trace_from_dict(event)
        except (ValueError, OverflowError) as e:
            raise ValueError(f"event {number} is damaged: {e}") from e
        if trace.event_id in traces:
            raise ValueError(f"event {number} repeats the id '{trace.event_id}'")
        traces[trace.event_id] = trace
    if not traces:
        raise ValueError("it contains no events")
    return list(traces.values())
