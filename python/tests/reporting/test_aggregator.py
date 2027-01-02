"""
Tests for report aggregator.
"""

import tempfile
from pathlib import Path

import pytest
from qontinui_devtools.concurrency import RaceConditionDetector
from qontinui_devtools.reporting import ReportAggregator


class TestReportAggregator:
    """Tests for ReportAggregator."""

    def test_initialization(self) -> None:
        """Test aggregator initialization."""
        with tempfile.TemporaryDirectory() as tmpdir:
            aggregator = ReportAggregator(tmpdir, verbose=False)
            assert aggregator.project_path == Path(tmpdir)
            assert aggregator.verbose is False
            assert aggregator.results == {}

    def test_initialization_invalid_path(self) -> None:
        """Test initialization with invalid path."""
        with pytest.raises(ValueError, match="does not exist"):
            ReportAggregator("/nonexistent/path")

    def test_run_all_analyses_empty_project(self) -> None:
        """Test running analyses on an empty project."""
        with tempfile.TemporaryDirectory() as tmpdir:
            aggregator = ReportAggregator(tmpdir, verbose=False)
            report_data = aggregator.run_all_analyses()

            assert report_data.project_name == Path(tmpdir).name
            assert len(report_data.sections) > 0
            assert "files_analyzed" in report_data.summary_metrics

    def test_run_all_analyses_with_python_files(self) -> None:
        """Test running analyses on a project with Python files."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create some Python files (NOT test files, as those are excluded)
            file1 = Path(tmpdir) / "module1.py"
            file1.write_text("""
def hello():
    pass

class MyClass:
    def method1(self):
        pass
""")

            file2 = Path(tmpdir) / "module2.py"
            file2.write_text("""
import os

def world():
    pass
""")

            aggregator = ReportAggregator(tmpdir, verbose=False)
            report_data = aggregator.run_all_analyses()

            # Should have analyzed files (quality checks exclude files with "test" in name)
            assert report_data.summary_metrics.get("files_analyzed", 0) >= 2

            # Should have sections
            assert len(report_data.sections) > 0

            # Check for specific sections
            section_ids = [s.id for s in report_data.sections]
            assert "imports" in section_ids
            assert "architecture" in section_ids
            assert "quality" in section_ids
            assert "concurrency" in section_ids
            assert "recommendations" in section_ids

    def test_count_critical_issues(self) -> None:
        """Test counting critical issues."""
        with tempfile.TemporaryDirectory() as tmpdir:
            aggregator = ReportAggregator(tmpdir, verbose=False)

            # Set up test results
            aggregator.results = {
                "imports": {"circular_dependencies": 2},
                "concurrency": {"race_conditions": 1},
                "architecture": {"god_classes": 5},
            }

            critical_count = aggregator._count_critical_issues()

            # Should count circular deps (2) + race conditions (1) + excess god classes (2)
            assert critical_count >= 3

    def test_create_import_section_no_issues(self) -> None:
        """Test creating import section with no issues."""
        with tempfile.TemporaryDirectory() as tmpdir:
            aggregator = ReportAggregator(tmpdir, verbose=False)
            aggregator.results = {"imports": {"circular_dependencies": 0, "cycles": []}}

            section = aggregator._create_import_section()

            assert section.id == "imports"
            assert section.severity == "success"
            assert "No circular dependencies" in section.content

    def test_create_import_section_with_issues(self) -> None:
        """Test creating import section with circular dependencies."""
        with tempfile.TemporaryDirectory() as tmpdir:
            aggregator = ReportAggregator(tmpdir, verbose=False)
            aggregator.results = {
                "imports": {
                    "circular_dependencies": 3,
                    "cycles": [
                        ["module_a", "module_b", "module_a"],
                        ["module_c", "module_d", "module_c"],
                        ["module_e", "module_f", "module_e"],
                    ],
                }
            }

            section = aggregator._create_import_section()

            assert section.id == "imports"
            assert section.severity == "error"
            assert "3" in section.content

    def test_create_architecture_section_clean(self) -> None:
        """Test creating architecture section with no issues."""
        with tempfile.TemporaryDirectory() as tmpdir:
            aggregator = ReportAggregator(tmpdir, verbose=False)
            aggregator.results = {
                "architecture": {
                    "god_classes": 0,
                    "srp_violations": 0,
                    "god_class_details": [],
                }
            }

            section = aggregator._create_architecture_section()

            assert section.id == "architecture"
            assert section.severity == "success"
            assert "clean" in section.content.lower()

    def test_create_architecture_section_with_issues(self) -> None:
        """Test creating architecture section with god classes."""
        with tempfile.TemporaryDirectory() as tmpdir:
            aggregator = ReportAggregator(tmpdir, verbose=False)

            # Mock god class details
            class MockGodClass:
                def __init__(self, name: str, method_count: int) -> None:
                    self.name = name
                    self.method_count = method_count

            aggregator.results = {
                "architecture": {
                    "god_classes": 2,
                    "srp_violations": 5,
                    "god_class_details": [
                        MockGodClass("BigClass", 30),
                        MockGodClass("HugeClass", 50),
                    ],
                }
            }

            section = aggregator._create_architecture_section()

            assert section.id == "architecture"
            assert section.severity == "warning"
            assert "2" in section.content
            assert "<code>BigClass</code> - 30 methods" in section.content

    def test_create_quality_section(self) -> None:
        """Test creating code quality section."""
        with tempfile.TemporaryDirectory() as tmpdir:
            aggregator = ReportAggregator(tmpdir, verbose=False)
            aggregator.results = {
                "quality": {
                    "total_files": 50,
                    "total_lines": 5000,
                    "issues": [
                        {
                            "file": "/test/file1.py",
                            "issue": "Wildcard import",
                            "severity": "warning",
                        },
                        {
                            "file": "/test/file2.py",
                            "issue": "TODO comment",
                            "severity": "info",
                        },
                    ],
                }
            }

            section = aggregator._create_quality_section()

            assert section.id == "quality"
            assert "50" in section.content
            assert "5,000" in section.content or "5000" in section.content
            assert section.metrics["total_files"] == 50

    def test_create_concurrency_section_no_issues(self) -> None:
        """Test creating concurrency section with no race conditions."""
        with tempfile.TemporaryDirectory() as tmpdir:
            aggregator = ReportAggregator(tmpdir, verbose=False)
            aggregator.results = {
                "concurrency": {"race_conditions": 0, "race_details": []}
            }

            section = aggregator._create_concurrency_section()

            assert section.id == "concurrency"
            assert section.severity == "success"
            assert "No race conditions" in section.content

    def test_unparsed_file_is_not_reported_as_clean(self) -> None:
        """A file that cannot be parsed must not produce an all-clear."""
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "broken.py").write_text("def broken(:\n")
            aggregator = ReportAggregator(tmpdir, verbose=False)
            aggregator.results = {"concurrency": aggregator._run_concurrency_analysis()}

            section = aggregator._create_concurrency_section()

            assert section.severity == "warning"
            assert "Not analyzed: 1 file(s)" in section.content
            assert "broken.py" in section.content
            assert "in concurrent code" not in section.content
            assert section.metrics["files_not_analyzed"] == 1
            recommendations = aggregator._create_recommendations_section()
            assert recommendations.severity == "warning"
            assert "No major issues found" not in recommendations.content

    def test_failure_is_listed_only_for_its_own_file(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A detector that raises on one file must not taint the others."""
        original = RaceConditionDetector.find_shared_state

        def fail_on_bad(detector: RaceConditionDetector) -> list:
            if any("bad<>" in path for path in detector.contexts):
                raise RuntimeError("boom <x>")
            return original(detector)

        monkeypatch.setattr(RaceConditionDetector, "find_shared_state", fail_on_bad)
        with tempfile.TemporaryDirectory() as tmpdir:
            for name in ("bad<>.py", "good_one.py", "good_two.py"):
                (Path(tmpdir) / name).write_text("x = 1\n")
            aggregator = ReportAggregator(tmpdir, verbose=False)
            aggregator.results = {"concurrency": aggregator._run_concurrency_analysis()}

            section = aggregator._create_concurrency_section()

            assert "Not analyzed: 1 file(s)" in section.content
            assert "bad&lt;&gt;.py" in section.content
            assert "boom &lt;x&gt;" in section.content

    def test_analysis_that_did_not_run_is_not_reported_as_clean(self) -> None:
        """An unavailable detector must not produce an all-clear."""
        with tempfile.TemporaryDirectory() as tmpdir:
            aggregator = ReportAggregator(tmpdir, verbose=False)
            aggregator.results = {
                "concurrency": {"race_conditions": 0, "error": ""}
            }

            section = aggregator._create_concurrency_section()

            assert section.severity == "warning"
            assert "Concurrency analysis did not run" in section.content
            recommendations = aggregator._create_recommendations_section()
            assert "No major issues found" not in recommendations.content

    def test_environment_directories_are_not_analyzed(self) -> None:
        """Third-party files in a virtual environment are not the project's."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            # A project that itself lives below a "venv" directory is still read
            project = Path(tmp_dir) / "venv" / "project"
            (project / ".venv" / "lib").mkdir(parents=True)
            (project / ".venv" / "lib" / "broken.py").write_text("def broken(:\n")
            (project / "app.py").write_text("x = 1\n")

            aggregator = ReportAggregator(str(project), verbose=False)
            aggregator.run_all_analyses()

            assert aggregator.results["concurrency"]["parse_errors"] == {}
            assert aggregator.results["quality"]["total_files"] == 1

    def test_circular_import_is_reported(self) -> None:
        """A real cycle reaches the report, wherever the project lives."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            project = Path(tmp_dir) / "venv" / "test_project"
            project.mkdir(parents=True)
            (project / "a.py").write_text("import b\n")
            (project / "b.py").write_text("import a\n")

            aggregator = ReportAggregator(str(project), verbose=False)
            report_data = aggregator.run_all_analyses()

            section = next(s for s in report_data.sections if s.id == "imports")
            assert section.metrics["circular_dependencies"] == 1
            assert "a → b" in section.content or "b → a" in section.content
            assert aggregator.results["quality"]["total_files"] == 2

    def test_create_concurrency_section_with_issues(self) -> None:
        """Test creating concurrency section with race conditions."""
        with tempfile.TemporaryDirectory() as tmpdir:
            aggregator = ReportAggregator(tmpdir, verbose=False)

            # Mock race condition
            class MockRace:
                def __init__(self, desc: str) -> None:
                    self.description = desc

            aggregator.results = {
                "concurrency": {
                    "race_conditions": 3,
                    "race_details": [
                        MockRace("Shared variable access without lock"),
                        MockRace("Unsynchronized dictionary access"),
                        MockRace("Race condition in counter"),
                    ],
                }
            }

            section = aggregator._create_concurrency_section()

            assert section.id == "concurrency"
            assert section.severity == "error"
            assert "3" in section.content

    def test_create_recommendations_section_no_issues(self) -> None:
        """Test recommendations with no issues."""
        with tempfile.TemporaryDirectory() as tmpdir:
            aggregator = ReportAggregator(tmpdir, verbose=False)
            aggregator.results = {
                "imports": {"circular_dependencies": 0},
                "architecture": {"god_classes": 0, "srp_violations": 0},
                "concurrency": {"race_conditions": 0},
            }

            section = aggregator._create_recommendations_section()

            assert section.id == "recommendations"
            assert section.severity == "success"
            assert (
                "Excellent" in section.content or "good work" in section.content.lower()
            )

    def test_create_recommendations_section_with_issues(self) -> None:
        """Test recommendations with issues."""
        with tempfile.TemporaryDirectory() as tmpdir:
            aggregator = ReportAggregator(tmpdir, verbose=False)
            aggregator.results = {
                "imports": {"circular_dependencies": 2},
                "architecture": {"god_classes": 3, "srp_violations": 5},
                "concurrency": {"race_conditions": 1},
            }

            section = aggregator._create_recommendations_section()

            assert section.id == "recommendations"
            assert section.severity in ["warning", "error"]
            assert "circular dependencies" in section.content.lower()
            assert "god class" in section.content.lower()
            assert "synchronization" in section.content.lower()


class TestReportAggregatorIntegration:
    """Integration tests for report aggregator."""

    def test_full_analysis_workflow(self) -> None:
        """Test complete analysis workflow."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create a realistic project structure
            src_dir = Path(tmpdir) / "src"
            src_dir.mkdir()

            # Create main module
            (src_dir / "main.py").write_text("""
import helper

def main():
    helper.do_something()

if __name__ == "__main__":
    main()
""")

            # Create helper module
            (src_dir / "helper.py").write_text("""
import threading

counter = 0
lock = threading.Lock()

def do_something():
    global counter
    with lock:
        counter += 1
""")

            # Create a large class
            (src_dir / "big_class.py").write_text("""
class BigClass:
    def method1(self): pass
    def method2(self): pass
    def method3(self): pass
    def method4(self): pass
    def method5(self): pass
    def method6(self): pass
    def method7(self): pass
    def method8(self): pass
    def method9(self): pass
    def method10(self): pass
""")

            # Run aggregator
            aggregator = ReportAggregator(str(src_dir), verbose=False)
            report_data = aggregator.run_all_analyses()

            # Verify report data
            assert report_data.project_name == "src"
            assert len(report_data.sections) >= 5

            # Verify summary metrics
            metrics = report_data.summary_metrics
            assert metrics["files_analyzed"] >= 3
            assert metrics["total_lines"] > 0

            # Verify sections exist
            section_ids = [s.id for s in report_data.sections]
            assert "imports" in section_ids
            assert "architecture" in section_ids
            assert "quality" in section_ids
            assert "concurrency" in section_ids
            assert "recommendations" in section_ids

            # Verify each section has valid content
            for section in report_data.sections:
                assert len(section.content) > 0
                assert section.severity in ["success", "warning", "error", "info"]
                assert isinstance(section.metrics, dict)
