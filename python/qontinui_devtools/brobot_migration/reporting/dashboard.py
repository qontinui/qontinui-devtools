"""
Migration reporting dashboard for generating comprehensive reports.
"""

import html
import json
from pathlib import Path
from typing import Any

from qontinui_schemas.common import utc_now

_COUNT_FIELDS: dict[str, Any] = {
    "total_tests": int,
    "passed_tests": int,
    "failed_tests": int,
    "skipped_tests": int,
    "execution_time": (int, float),
}
_RESULT_FIELDS: dict[str, Any] = {
    "test_name": str,
    "test_file": str,
    "passed": bool,
    "error_message": (str, type(None)),
}


def _has_fields(value: Any, fields: dict[str, Any]) -> bool:
    return isinstance(value, dict) and all(
        name in value and isinstance(value[name], field_type)
        for name, field_type in fields.items()
    )


def load_test_results(results_file: Path) -> dict[str, Any]:
    """
    Load the counts and the failed tests of a validate or migrate run.

    Args:
        results_file: JSON file written by --report-file

    Returns:
        Dictionary with the counts and a list of the failed tests

    Raises:
        ValueError: If the file cannot be read or is not such a file
    """
    try:
        data = json.loads(results_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"Cannot read results file {results_file}: {e}") from e

    counts: Any = None
    results: Any = None
    if isinstance(data, dict):
        counts = data.get("validation_results", data.get("migration_results"))
        results = data.get("individual_results")
        if "migration_results" in data and counts is None:
            raise ValueError(
                f"Results file {results_file} has no test results, because migrate "
                "ran no tests. Save them with --report-file of validate"
            )
    if (
        not _has_fields(counts, _COUNT_FIELDS)
        or not isinstance(results, list)
        or not all(_has_fields(result, _RESULT_FIELDS) for result in results)
    ):
        raise ValueError(
            f"Results file {results_file} was not written by "
            "--report-file of validate or migrate"
        )

    return {
        **{name: counts[name] for name in _COUNT_FIELDS},
        "failures": [
            {name: result[name] for name in ("test_name", "test_file", "error_message")}
            for result in results
            if not result["passed"]
        ],
    }


class MigrationReportingDashboard:
    """
    Comprehensive reporting dashboard for test migration results.

    Generates reports in multiple formats:
    - HTML dashboard with interactive elements
    - JSON data for programmatic access
    - Text summaries for console output
    - PDF reports for documentation
    """

    def generate_comprehensive_report(
        self, test_directory: Path, test_results: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """
        Generate a comprehensive migration report.

        Args:
            test_directory: Directory containing migrated tests
            test_results: Results of a run, from load_test_results

        Returns:
            Dictionary containing all report data
        """
        report_data = {
            "metadata": self._generate_metadata(),
            "summary": self._generate_summary(test_directory),
            "migration_statistics": self._generate_migration_statistics(test_directory),
        }

        if test_results is not None:
            report_data["test_results"] = test_results

        return report_data

    def save_report(
        self,
        report_data: dict[str, Any],
        output_file: Path,
        format_type: str = "html",
        template_file: Path | None = None,
    ) -> None:
        """
        Save report in the specified format.

        Args:
            report_data: Report data dictionary
            output_file: Output file path
            format_type: Format type (html, json, yaml, text, pdf)
            template_file: Optional custom template file
        """
        if format_type == "html":
            self._save_html_report(report_data, output_file, template_file)
        elif format_type == "json":
            self._save_json_report(report_data, output_file)
        elif format_type == "yaml":
            self._save_yaml_report(report_data, output_file)
        elif format_type == "text":
            self._save_text_report(report_data, output_file)
        elif format_type == "pdf":
            self._save_pdf_report(report_data, output_file)
        else:
            raise ValueError(f"Unsupported format type: {format_type}")

    def save_migration_report(
        self, report_data: dict[str, Any], output_file: Path
    ) -> None:
        """Save a migration-specific report."""
        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(report_data, f, indent=2, default=str)

    def _generate_metadata(self) -> dict[str, Any]:
        """Generate report metadata."""
        return {
            "generated_at": self._get_timestamp(),
            "generator": "Qontinui Test Migration Tool",
            "version": "1.0.0",
        }

    def _find_test_files(self, test_directory: Path) -> list[Path]:
        """Find each test file once: test_x_test.py matches both patterns."""
        return sorted(
            {
                test_file
                for pattern in ("test_*.py", "*_test.py")
                for test_file in test_directory.rglob(pattern)
            }
        )

    def _generate_summary(self, test_directory: Path) -> dict[str, Any]:
        """Generate high-level summary."""
        test_files = self._find_test_files(test_directory)

        return {
            "test_directory": str(test_directory),
            "total_test_files": len(test_files),
            "test_file_list": [str(f.relative_to(test_directory)) for f in test_files],
        }

    def _generate_migration_statistics(self, test_directory: Path) -> dict[str, Any]:
        """Generate migration statistics."""
        test_files = self._find_test_files(test_directory)

        # Analyze test files for migration patterns
        migration_stats = {
            "total_migrated_files": len(test_files),
            "migration_patterns": self._analyze_migration_patterns(test_files),
            "complexity_analysis": self._analyze_test_complexity(test_files),
        }

        return migration_stats

    def _analyze_migration_patterns(self, test_files: list[Path]) -> dict[str, Any]:
        """Analyze migration patterns in test files."""
        patterns = {
            "pytest_fixtures": 0,
            "assert_statements": 0,
            "mock_usage": 0,
            "integration_tests": 0,
        }

        for test_file in test_files:
            try:
                content = test_file.read_text(encoding="utf-8")

                # Count pytest patterns
                if "@pytest.fixture" in content:
                    patterns["pytest_fixtures"] += content.count("@pytest.fixture")

                if "assert " in content:
                    patterns["assert_statements"] += content.count("assert ")

                if "mock" in content.lower():
                    patterns["mock_usage"] += 1

                if "@pytest.mark.integration" in content:
                    patterns["integration_tests"] += 1

            except (OSError, UnicodeDecodeError):
                # OSError: File system errors (permission denied, file not found, etc.)
                # UnicodeDecodeError: Invalid file encoding
                continue

        return patterns

    def _analyze_test_complexity(self, test_files: list[Path]) -> dict[str, Any]:
        """Analyze test complexity metrics."""
        file_sizes: list[tuple[int, Path]] = []

        for test_file in test_files:
            try:
                content = test_file.read_text(encoding="utf-8")
                file_sizes.append((len(content.splitlines()), test_file))
            except (OSError, UnicodeDecodeError):
                # OSError: File system errors (permission denied, file not found, etc.)
                # UnicodeDecodeError: Invalid file encoding
                continue

        if not file_sizes:
            return {
                "total_lines": 0,
                "average_file_size": 0,
                "largest_file": None,
                "smallest_file": None,
            }

        total_lines = sum(lines for lines, _ in file_sizes)
        largest_lines, largest_file = max(file_sizes)
        smallest_lines, smallest_file = min(file_sizes)
        return {
            "total_lines": total_lines,
            "average_file_size": total_lines / len(file_sizes),
            "largest_file": {"file": str(largest_file), "lines": largest_lines},
            "smallest_file": {"file": str(smallest_file), "lines": smallest_lines},
        }

    def _save_html_report(
        self, report_data: dict[str, Any], output_file: Path, template_file: Path | None
    ) -> None:
        """Save HTML report."""
        if template_file and template_file.exists():
            template_content = template_file.read_text(encoding="utf-8")
        else:
            template_content = self._get_default_html_template()

        # Simple template substitution
        html_content = template_content.replace(
            "{{REPORT_DATA}}",
            html.escape(json.dumps(report_data, indent=2, default=str)),
        )

        html_content = html_content.replace(
            "{{GENERATED_AT}}", report_data["metadata"]["generated_at"]
        )

        output_file.write_text(html_content, encoding="utf-8")

    def _save_json_report(self, report_data: dict[str, Any], output_file: Path) -> None:
        """Save JSON report."""
        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(report_data, f, indent=2, default=str)

    def _save_yaml_report(self, report_data: dict[str, Any], output_file: Path) -> None:
        """Save YAML report."""
        try:
            import yaml

            with open(output_file, "w", encoding="utf-8") as f:
                yaml.dump(report_data, f, default_flow_style=False)
        except ImportError as e:
            raise ImportError("PyYAML is required for YAML output") from e

    def _save_text_report(self, report_data: dict[str, Any], output_file: Path) -> None:
        """Save text report."""
        content = self._format_text_report(report_data)
        output_file.write_text(content, encoding="utf-8")

    def _save_pdf_report(self, report_data: dict[str, Any], output_file: Path) -> None:
        """Save PDF report."""
        try:
            from reportlab.lib.pagesizes import letter
            from reportlab.lib.styles import getSampleStyleSheet
            from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

            doc = SimpleDocTemplate(str(output_file), pagesize=letter)
            styles = getSampleStyleSheet()
            story: list[Any] = []  # List of Flowable objects (Paragraph, Spacer, etc.)

            # Title
            title = Paragraph("Test Migration Report", styles["Title"])
            story.append(title)
            story.append(Spacer(1, 12))

            # Summary
            summary_text = self._format_text_report(report_data)
            summary = Paragraph(
                html.escape(summary_text).replace("\n", "<br/>"), styles["Normal"]
            )
            story.append(summary)

            doc.build(story)

        except ImportError as e:
            raise ImportError("ReportLab is required for PDF output") from e

    def _format_text_report(self, report_data: dict[str, Any]) -> str:
        """Format report data as text."""
        lines: list[Any] = []
        lines.append("Test Migration Report")
        lines.append("=" * 50)
        lines.append(f"Generated: {report_data['metadata']['generated_at']}")
        lines.append("")

        # Summary
        summary = report_data.get("summary", {})
        lines.append("Summary:")
        lines.append(f"  Test Directory: {summary.get('test_directory', 'N/A')}")
        lines.append(f"  Total Test Files: {summary.get('total_test_files', 0)}")
        lines.append("")

        if test_results := report_data.get("test_results"):
            lines.append("Test Results:")
            lines.append(f"  Total: {test_results['total_tests']}")
            lines.append(f"  Passed: {test_results['passed_tests']}")
            lines.append(f"  Failed: {test_results['failed_tests']}")
            lines.append(f"  Skipped: {test_results['skipped_tests']}")
            lines.append(f"  Execution Time: {test_results['execution_time']:.2f}s")
            if test_results["failures"]:
                lines.append("  Failed Tests:")
                for failure in test_results["failures"]:
                    lines.append(
                        f"    {failure['test_name']} ({failure['test_file']}): "
                        f"{failure['error_message']}"
                    )
            lines.append("")

        # Migration Statistics
        stats = report_data.get("migration_statistics", {})
        lines.append("Migration Statistics:")
        lines.append(f"  Migrated Files: {stats.get('total_migrated_files', 0)}")

        patterns = stats.get("migration_patterns", {})
        if patterns:
            lines.append("  Migration Patterns:")
            for pattern, count in patterns.items():
                lines.append(f"    {pattern}: {count}")

        complexity = stats.get("complexity_analysis", {})
        if complexity:
            lines.append("  Complexity Analysis:")
            lines.append(f"    Total Lines: {complexity.get('total_lines', 0)}")
            lines.append(
                f"    Average File Size: {complexity.get('average_file_size', 0):.1f} lines"
            )

        return "\n".join(lines)

    def _get_default_html_template(self) -> str:
        """Get default HTML template."""
        return """
<!DOCTYPE html>
<html>
<head>
    <title>Test Migration Report</title>
    <style>
        body { font-family: Arial, sans-serif; margin: 20px; }
        .header { background-color: #f0f0f0; padding: 20px; border-radius: 5px; }
        .section { margin: 20px 0; }
        .data { background-color: #f9f9f9; padding: 10px; border-radius: 3px; }
        pre { background-color: #f5f5f5; padding: 10px; overflow-x: auto; }
    </style>
</head>
<body>
    <div class="header">
        <h1>Test Migration Report</h1>
        <p>Generated: {{GENERATED_AT}}</p>
    </div>

    <div class="section">
        <h2>Report Data</h2>
        <div class="data">
            <pre>{{REPORT_DATA}}</pre>
        </div>
    </div>
</body>
</html>
"""

    def _get_timestamp(self) -> str:
        """Get current timestamp."""
        return str(utc_now().isoformat())


class ReportFormatter:
    """Utility class for formatting report data."""

    @staticmethod
    def format_duration(seconds: float) -> str:
        """Format duration in human-readable format."""
        if seconds < 60:
            return f"{seconds:.2f}s"
        elif seconds < 3600:
            minutes = seconds / 60
            return f"{minutes:.1f}m"
        else:
            hours = seconds / 3600
            return f"{hours:.1f}h"

    @staticmethod
    def format_percentage(value: float, total: float) -> str:
        """Format percentage with proper handling of zero division."""
        if total == 0:
            return "0.0%"
        return f"{(value / total) * 100:.1f}%"

    @staticmethod
    def format_file_size(size_bytes: int) -> str:
        """Format file size in human-readable format."""
        size: float = float(size_bytes)
        for unit in ["B", "KB", "MB", "GB"]:
            if size < 1024.0:
                return f"{size:.1f} {unit}"
            size /= 1024.0
        return f"{size:.1f} TB"
