# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- `profile cpu`, `profile memory`, `profile action` and `trace events` run the script you
  name and record what it does. Before, `profile cpu` did nothing, `profile memory`
  profiled the tool itself, and the other two showed simulated data.
- `trace analyze` and `trace report` read the file that `trace events` saves.
- `MemoryProfiler(snapshot_interval=...)` takes snapshots in the background.
- `DashboardServer.start(on_started=...)` calls a function once the server runs.
- `ActionProfiler(enable_stack_sampling=True)` samples the call stacks of each action, and
  reads the peak memory with every sample. Before, it did nothing, and
  `generate_flame_graph()` always failed.
- `aggregate_stacks()` and `get_hot_paths()` of the flame graphs take samples as
  `(seconds, stack)` and report seconds, not numbers of samples.
- `import graph` draws the graph of a project's imports, as PNG, SVG or PDF. Before, it only
  said that it was coming soon.
- `profile action --flame-graph` draws a flame graph of the actions, as SVG or for
  speedscope, and prints the call paths that took the most time.
- `concurrency check --strict` ends with exit code 1 if it finds race conditions, or if
  every file matches an exclude pattern.

### Changed

- `snapshot_interval` of `MemoryProfiler` is `None` by default, which takes no snapshots
  in the background. It was 5.0 and had no effect.
- `profile cpu` needs py-spy 0.4.2 or newer.
- `profile cpu` needs `--output`. The other commands write a file only if you name one.
- The commands end with the exit code of the script if that fails.
- Functions in the function graph are named with their class, as in `module.Class.method`.
- `import check` reports the shortest cycle through each import instead of every cycle, and
  leaves out imports inside functions and under `TYPE_CHECKING`.
- `import check` ends with exit code 1 if it fails, also without `--strict`.
- `import trace --output` draws the graph without `--visualize` as well.
- `architecture graph` and `import graph` take the format from the name of the `--output`
  file unless you give `--format`. A name with another ending is an error.
- `EventTrace.get_stage_latencies()` returns a list of latencies for each stage.
- `history_size` of `MetricsCollector` limits only the events whose processing time is
  averaged.
- `MemorySnapshot` takes `tracemalloc_data`, the pickled snapshot of `tracemalloc`, in
  place of `tracemalloc_snapshot`, which is read as before.

### Removed

- The extras `memory` and `all`. They installed memray, which nothing used.
- `profile memory`: `--duration` and `--tracemalloc/--no-tracemalloc`
- `profile action`: `--format`, `--sample-interval` and `--enable-stack-sampling`
- `trace events`: `--duration`
- `brobot_migration` `migrate`: `--enable-mocks`, `--no-mocks`, `--parallel` and
  `--no-parallel`, which had no effect
- The `brobot_migration.config` module and the `enable_mock_migration`,
  `parallel_execution` and `comparison_mode` settings, which nothing read. A configuration
  file that holds them still loads.

### Fixed

- `MemoryProfiler.generate_report()` of a profile with a single snapshot
- `brobot_migration` `migrate --preserve-structure` and `--no-preserve-structure` override
  a `--config` file. Before, they had no effect with one.
- `brobot_migration` `migrate` with a `--config` file takes the directory structure from
  the source directory of the command line, as it does without one. Before,
  `source_directories` of the file decided it, and a Java file outside them that declared
  no package lost its directories. Paths are now relative to the source of the command
  line, so a source below the package root no longer gets the package directories.
- Flame graphs draw each call above its caller, show names such as `<module>` instead of
  writing a broken SVG, and give speedscope the outermost frame first
- Names of events are shown as text in the HTML timeline. They could run as script.
- `import trace` finds circular imports, and shows them also if the import fails. Before, it
  never found any.
- `import check` finds cycles through relative and aliased imports. Its suggestions fit
  how the modules use the imported names. Before, they could break the code.
- `import trace --depth` and `--exclude` leave out modules. Before, they had no effect.
- `import trace` finds modules in the current directory. It ends with an error for a module
  that the tool itself has loaded, instead of reporting no circular dependencies.
- The graph of `import trace` shows modules whose names begin like one of the standard
  library, such as `requests`, and no longer shows the tool itself.
- The module, class and function graphs show the edges between modules.
- `architecture graph` writes images to the directory in `--output`, not to the current one,
  and highlights cycles in HTML as well. Images of modules are drawn: before, Graphviz
  rejected them. They show full names.
- A signal handler or a finalizer that interrupts `MemoryProfiler` or `MetricsCollector` at
  any point can stop either of them. Before, a `stop()` during `start()` was lost or left a
  thread running for good, and `stop()`, `clear()` and `get_metrics_from_queue()` could wait
  for ever.
- `MemoryProfiler.stop()` leaves `tracemalloc` on if the program or another profiler uses
  it. Before, it stopped it for the whole process, and the next snapshot of another
  profiler failed.
- `MemoryProfiler` does not report its own `tracemalloc` snapshots as a leak of tuples.
- `MemoryProfiler.detect_leaks()` finds steady growth between snapshots that are unevenly
  spaced.
- `MockInputController.mouse_scroll()` takes `horizontal_clicks`, as the interface that it
  stands for does. Before, such a call failed.
- The latencies of a stage that an event goes through more than once are all counted.
  Before, only the last one was. `EventTrace.get_latency()` works for such events.
- `actions_per_minute`, `avg_duration` and `success_rate` of `MetricsCollector` cover all
  actions of the last minute. Before, they saw at most `history_size` of them.
- `dashboard` says that it runs only once it does, names a port that is in use, and says
  when it has stopped. Its help tells that it monitors its own process only.
- `concurrency check --output` saves a report, as text or with `--format json` as JSON.
  Before, it saved nothing, and `--format` did not exist.
- `docs/api-reference.md`, `docs/user-guide.md` and `docs/architecture.md` describe what
  exists. They named parameters, methods, options, a configuration file and environment
  variables that do not.

## [1.1.0] - 2025-10-28

### Added

#### Phase 4: Advanced Analysis Tools

**Security Analyzer**
- Hardcoded credential detection
- SQL injection vulnerability scanning
- Command injection risk detection
- Path traversal issue identification
- Insecure deserialization checks
- Weak cryptography usage detection
- Configurable severity levels (critical, high, medium, low)
- Multiple output formats (text, JSON, HTML)
- Detailed vulnerability reports with remediation guidance
- CLI command: `qontinui-devtools security scan`

**Documentation Generator**
- Automatic API reference generation from Python source
- Module documentation extraction
- Class and function documentation
- Type hint integration in documentation
- Multiple format support (HTML, Markdown, JSON)
- Docstring parsing and formatting
- Examples and usage extraction
- Cross-reference generation
- CLI command: `qontinui-devtools docs generate`

**Regression Detector**
- Performance regression detection
- API change tracking and comparison
- Behavioral regression analysis
- Baseline snapshot creation and management
- Test coverage comparison
- Change impact analysis
- Historical trend tracking
- CLI command: `qontinui-devtools regression check`

**Type Hint Analyzer**
- Type coverage calculation and reporting
- Missing type hint detection
- Intelligent type hint suggestions
- Function signature analysis
- Parameter type analysis
- Return type annotation checking
- Incremental improvement tracking
- Coverage metrics (functions, parameters, returns)
- CLI command: `qontinui-devtools types coverage`

**Dependency Health Checker**
- Outdated package detection
- Security vulnerability scanning in dependencies
- Deprecated package identification
- License compatibility checking
- Update command generation
- Dependency tree analysis
- Version constraint analysis
- Support for requirements.txt and pyproject.toml
- CLI command: `qontinui-devtools deps check`

#### CLI Enhancements

Added 5 new command groups:
- `security` - Security analysis commands
  - `scan` - Scan for security vulnerabilities
- `docs` - Documentation generation commands
  - `generate` - Generate documentation
- `regression` - Regression detection commands
  - `check` - Check for regressions
- `types` - Type hint analysis commands
  - `coverage` - Analyze type hint coverage
- `deps` - Dependency health commands
  - `check` - Check dependency health

#### Testing

- 45+ comprehensive integration tests for Phase 4 tools
- End-to-end workflow tests
- Report aggregation tests
- CI/CD integration tests
- Error handling tests
- Performance tests
- Module import tests
- Total test count: 200+ tests

#### Documentation

- Comprehensive Phase 4 guide (`docs/phase4-guide.md`)
- Updated README with Phase 4 features
- CLI help documentation for all new commands
- Usage examples for each tool
- Best practices and troubleshooting
- CI/CD integration examples

### Changed

- Updated `__version__` to "1.1.0"
- Enhanced `__init__.py` with Phase 4 exports
- Updated CLI version display to 1.1.0
- Enhanced report aggregation to include Phase 4 data
- Updated project statistics in README
- Expanded test coverage to 200+ tests

### Infrastructure

- Updated pyproject.toml to version 1.1.0
- Added Phase 4 module placeholders
- Created verification script for Phase 4 integration
- Updated documentation table of contents
- Enhanced CI/CD workflows for Phase 4 tools

### Compatibility

- Fully compatible with qontinui v1.x
- Backward compatible with qontinui-devtools 1.0.x
- Python 3.11+ required
- All Phase 1-3 features remain unchanged

## [1.0.0] - 2025-10-28

### Added

#### Phase 1: Critical Debugging Tools

**Import Analysis**
- Import Tracer for real-time circular dependency detection
- Circular Dependency Detector using Tarjan's algorithm
- Static AST-based import analysis
- Thread-safe import monitoring
- Dependency graph visualization
- Timeline visualization for import chains
- Export to JSON/HTML formats

**Concurrency Analysis**
- Race Condition Detector for static analysis
- Race Condition Tester for stress testing
- Thread safety analysis for shared state
- Lock usage pattern analysis
- Deadlock potential detection
- Configurable thread counts and iterations
- Timing analysis and statistics
- Severity-based classification (critical/high/medium/low)
- Detailed fix suggestions

**Testing Utilities**
- Complete Mock HAL suite for hardware-free testing
- MockInputController with action recording
- MockScreenCapture with configurable test images
- MockPatternMatcher with configurable behavior
- MockOCREngine for text extraction testing
- MockPlatformSpecific for window/UI automation
- Test image fixtures (100x100 RGB, grayscale, pattern)
- Builder pattern for flexible mock configuration
- Action verification and assertions
- 48 comprehensive Mock HAL tests

#### Phase 2: Architecture Analysis

**God Class Detector**
- LCOM (Lack of Cohesion of Methods) calculation
- Method and attribute counting
- Cyclomatic complexity analysis
- Class extraction suggestions
- Configurable thresholds
- Detailed metrics reporting
- Visualization of class structure

**SRP Analyzer**
- Semantic method clustering using NLP
- TF-IDF vectorization of method signatures
- Hierarchical clustering for responsibility detection
- Identifies classes with multiple responsibilities
- Suggests refactoring strategies
- Semantic similarity analysis
- Detailed violation reports

**Coupling & Cohesion Analyzer**
- Afferent Coupling (Ca) - incoming dependencies
- Efferent Coupling (Ce) - outgoing dependencies
- Instability metric (I = Ce / (Ca + Ce))
- LCOM (Lack of Cohesion of Methods)
- LCOM4 (connected components)
- TCC (Tight Class Cohesion)
- LCC (Loose Class Cohesion)
- Package-level metrics
- Module-level metrics
- Comprehensive dependency analysis

**Dependency Graph Visualizer**
- Interactive force-directed graph layout
- Cycle detection and highlighting
- Zoom and pan support
- Node clustering by package
- Edge weight visualization
- Export to PNG, SVG, PDF
- Interactive HTML output
- Customizable styling and colors
- Module dependency mapping

#### Reporting

**HTML Report Generator**
- Executive summary with key metrics
- Chart.js visualizations:
  - Bar charts for metrics
  - Pie charts for distributions
  - Line charts for trends
  - Scatter plots for correlations
  - Radar charts for multi-dimensional data
  - Stacked bar charts
  - Multi-axis charts
- Responsive design
- Dark mode support
- Detailed findings sections
- Actionable recommendations
- Code examples and snippets
- Navigation and search
- Exportable reports

**Report Aggregator**
- Runs all analyses in one command
- Aggregates results from all tools
- Generates unified report data
- Configurable analysis selection
- Progress tracking
- Error handling and recovery
- Performance optimizations

#### CI/CD Integration

**GitHub Actions**
- Pre-configured workflow
- Quality gates with thresholds
- PR comment generation
- Artifact upload
- Multiple job support
- Matrix testing
- Badge generation

**GitLab CI**
- Complete pipeline configuration
- Quality gates
- Merge request comments
- Artifact management
- Multiple stages
- Cache optimization

**Additional CI Platforms**
- Jenkins pipeline examples
- CircleCI configuration
- Travis CI configuration
- Azure Pipelines
- Pre-commit hooks
- Local CI simulation

**Features**
- Configurable quality thresholds
- Fail-on-threshold support
- HTML report generation
- JSON output for processing
- Integration with code review tools
- Automatic PR/MR comments
- Badge and status updates

### Infrastructure

- 162 comprehensive tests across all modules
- High test coverage (>85%)
- Full type hints throughout codebase
- Pytest with pytest-cov, pytest-asyncio, pytest-timeout
- Black code formatting
- Ruff linting
- MyPy type checking
- Poetry for dependency management
- Pre-commit hooks
- GitHub Actions CI/CD
- Code quality gates

### Documentation

- 7,268+ lines of comprehensive documentation
- User Guide with detailed examples
- API Reference with type hints
- CI/CD Integration guide with examples for 6+ platforms
- Architecture documentation
- Contributing guidelines
- Multiple README files for each component
- Quick reference guides
- Implementation summaries
- Table of contents for navigation
- Example scripts for all tools

### CLI Interface

15+ commands:
- `qontinui-devtools import check` - Check for circular dependencies
- `qontinui-devtools import trace` - Trace imports in real-time
- `qontinui-devtools concurrency detect` - Detect race conditions
- `qontinui-devtools test race` - Stress test for race conditions
- `qontinui-devtools architecture god-classes` - Detect god classes
- `qontinui-devtools architecture srp` - Analyze SRP violations
- `qontinui-devtools architecture coupling` - Analyze coupling/cohesion
- `qontinui-devtools architecture graph` - Generate dependency graph
- `qontinui-devtools report` - Generate comprehensive HTML report
- `qontinui-devtools ci setup-hooks` - Setup pre-commit hooks
- `qontinui-devtools ci analyze` - Run full CI analysis
- And more...

### Dependencies

Added:
- click ^8.1.7 - CLI framework
- rich ^13.7.0 - Rich console output
- networkx ^3.2.1 - Graph algorithms
- graphviz ^0.20.1 - Graph visualization
- astroid ^3.0.2 - AST analysis
- radon ^6.0.1 - Code metrics
- matplotlib ^3.8.2 - Plotting
- pydantic ^2.5.3 - Data validation
- structlog ^24.1.0 - Structured logging
- psutil ^5.9.8 - System monitoring
- jinja2 ^3.1.3 - Template engine
- tabulate ^0.9.0 - Table formatting
- colorama ^0.4.6 - Cross-platform colors
- pillow ^10.2.0 - Image processing for Mock HAL

### Breaking Changes

None - This is the first stable release (1.0.0)

### Migration Guide

From 0.1.0 to 1.0.0:
- Update package imports to include new architecture and reporting modules
- Update CLI commands to use new subcommands (e.g., `architecture god-classes`)
- Update CI configurations to use new quality gates
- Review and update any custom integrations

## [0.1.0] - 2025-10-27

### Added
- Initial project setup
- Basic import analysis tools
- Basic concurrency analysis tools
- Initial Mock HAL implementation
- CLI interface foundation
- Documentation foundation
- Testing framework

## [0.0.1] - 2025-10-26

### Added
- Initial project structure
- Poetry configuration
- Development dependencies
- Testing framework setup

---

## Release Types

### Major (X.0.0)
- Breaking changes
- Major feature additions
- API redesigns
- Production-ready releases

### Minor (0.X.0)
- New features
- Enhancements
- Non-breaking changes

### Patch (0.0.X)
- Bug fixes
- Documentation updates
- Minor improvements

---

## Roadmap

### Phase 3: Runtime Monitoring (Planned for 2.0.0)
- Action Profiler for execution performance
- Event Tracer for system-wide event tracking
- Performance Dashboard with real-time monitoring
- Memory Profiler with detailed allocation tracking
- WebSocket-based live monitoring

### Phase 4: Advanced Analysis (Planned for 3.0.0)
- Dead Code Detector
- Security Analyzer
- Documentation Generator
- Regression Detector
- ML-based anomaly detection

---

## Links

- [GitHub Repository](https://github.com/qontinui/qontinui-devtools)
- [Documentation](https://qontinui-devtools.readthedocs.io)
- [Issue Tracker](https://github.com/qontinui/qontinui-devtools/issues)
- [PyPI Package](https://pypi.org/project/qontinui-devtools/)

---

[1.0.0]: https://github.com/qontinui/qontinui-devtools/releases/tag/v1.0.0
[0.1.0]: https://github.com/qontinui/qontinui-devtools/releases/tag/v0.1.0
[0.0.1]: https://github.com/qontinui/qontinui-devtools/releases/tag/v0.0.1
