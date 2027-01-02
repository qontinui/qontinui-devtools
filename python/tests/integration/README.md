# Integration tests of the runtime tools

These tests use the runtime tools of `qontinui_devtools.runtime` together, the way a
user does: several tools on one action, the commands on a script, the dashboard as a
server with a client. What one tool does alone is tested in `python/tests/runtime`.

| File | Tests |
|------|-------|
| `test_runtime_integration.py` | `ActionProfiler`, `EventTracer`, `MemoryProfiler`, `MetricsCollector` and `DashboardServer` on the same action |
| `test_end_to_end.py` | Record, analyze and report; the commands `profile action`, `trace events`, `trace report` and `dashboard`; the pages of `HTMLReportGenerator` |
| `test_performance.py` | The cost of the tools, large volumes, and leaks |
| `test_concurrent_tools.py` | The tools used from several threads or coroutines |
| `test_no_stand_ins.py` | No class here has the name of a product class |

## Run them

From the root of the repository:

```bash
poetry run pytest python/tests/integration --no-cov
poetry run pytest python/tests/integration --no-cov -n 4              # In parallel
poetry run pytest python/tests/integration --no-cov -m "not stress"   # Without the large volumes
poetry run pytest python/tests/integration/test_end_to_end.py --no-cov
```

Without `--no-cov` the coverage is measured too, which makes the tools slower. The
markers are `integration`, `e2e`, `performance`, `stress` and `concurrent`.

## Write one

- Test the product. A class here must not have the name of a product class.
- Compare with a value that follows from the input. `operations(n)` and
  `sleep_seconds(n)` in `helpers.py` tell what the sample action does in `n`
  iterations.
- Do not depend on the speed of the machine. Wait for a condition with `wait_until`,
  make threads overlap with a barrier, and give events their timestamps. A sleep gives
  a lower limit of a duration, never an upper one. Limit a cost in CPU time, as
  `measure` in `test_performance.py` does.
- Use the `light_heap` fixture when a test takes memory snapshots. It hides the
  objects that exist before the test, so that a snapshot is fast and the counts are
  exact.

The fixtures are in `conftest.py`: `sample_action_instance` sleeps, and `quick_action`
does the same without. `sample_workflow` is a script for the commands.
`running(server)` and `Viewer(url)` in `helpers.py` run a dashboard on a free port and
read what it sends.
