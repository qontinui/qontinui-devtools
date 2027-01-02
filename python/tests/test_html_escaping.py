"""Strings from a scanned project must not become markup in reports or terminal output."""

import json
from datetime import datetime
from html import unescape
from pathlib import Path
from types import SimpleNamespace

from click.testing import CliRunner
from qontinui_devtools.architecture.graph_visualizer import GraphEdge, GraphNode
from qontinui_devtools.architecture.html_graph import generate_html_graph
from qontinui_devtools.brobot_migration.reporting.dashboard import (
    MigrationReportingDashboard,
)
from qontinui_devtools.devtools_cli import (
    _build_html_cycle_block,
    generate_report,
    main,
)
from qontinui_devtools.documentation.doc_generator import DocumentationGenerator
from qontinui_devtools.documentation.models import (
    DocItem,
    DocItemType,
    DocumentationTree,
)
from qontinui_devtools.import_analysis.visualizer import generate_html_report
from qontinui_devtools.reporting.html_reporter import (
    HTMLReportGenerator,
    ReportData,
    ReportSection,
)

TAG = "<img src=x onerror=alert(1)>"
BREAKOUT = "</script><script>alert(1)</script>"


def test_cycle_block_escapes_every_scanned_string() -> None:
    class Import:
        module = f"module{TAG}"
        file_path = f"file{TAG}.py"
        line_number = 1

        def __str__(self) -> str:
            return f"import {TAG}"

    cycle = SimpleNamespace(
        severity="high",
        cycle=[f"a{TAG}", "b"],
        import_chain=[Import()],
        suggestion=SimpleNamespace(
            fix_type=TAG,
            description=TAG,
            code_example=TAG,
            affected_files=[TAG],
        ),
    )

    block = _build_html_cycle_block(1, cycle)

    assert "<img" not in block
    assert "&lt;img" in block


def test_analysis_report_escapes_results(tmp_path: Path) -> None:
    output = tmp_path / "report.html"

    generate_report({TAG: {"status": "fail", "path": TAG}}, str(output), "html")

    assert "<img" not in output.read_text()


def test_dependency_graph_keeps_names_inside_the_script() -> None:
    nodes = [GraphNode(id=BREAKOUT, label=BREAKOUT, node_type="module", metrics={})]
    edges = [GraphEdge(source=BREAKOUT, target=BREAKOUT, edge_type="imports")]

    page = generate_html_graph(nodes, edges, title=TAG)

    assert BREAKOUT not in page
    assert TAG not in page
    assert "${escapeHtml(d.id)}" in page


def test_import_report_escapes_cycles(tmp_path: Path) -> None:
    output = tmp_path / "imports.html"
    graph = SimpleNamespace(to_dict=lambda: {"nodes": [BREAKOUT], "edges": []})

    generate_html_report(graph, str(output), [[TAG, BREAKOUT]], title=TAG)

    page = output.read_text()
    assert BREAKOUT not in page
    assert TAG not in page


def test_quality_report_keeps_chart_data_inside_the_script(tmp_path: Path) -> None:
    output = tmp_path / "quality.html"
    data = ReportData(project_name="project", analysis_date=datetime(2026, 1, 1))
    data.add_section(
        ReportSection(
            id="imports",
            title=BREAKOUT,
            content="",
            severity="info",
            chart_data={"type": "bar", "data": {"labels": [BREAKOUT]}},
        )
    )

    HTMLReportGenerator().generate(data, str(output))
    chart = HTMLReportGenerator().create_charts({"labels": [BREAKOUT]})

    assert BREAKOUT not in output.read_text()
    assert BREAKOUT not in chart


def test_migration_dashboard_escapes_report_data(tmp_path: Path) -> None:
    output = tmp_path / "migration.html"
    report = {"metadata": {"generated_at": "now"}, "file": BREAKOUT + TAG}

    MigrationReportingDashboard(tmp_path, tmp_path).save_report(report, output)

    page = output.read_text()
    assert BREAKOUT not in page
    assert TAG not in page
    data = page.split("<pre>")[1].split("</pre>")[0]
    # What a browser shows is the data itself, not JSON escapes of it
    assert "\\u00" not in data
    assert json.loads(unescape(data)) == report


def test_migration_dashboard_keeps_data_inert_in_a_custom_script(
    tmp_path: Path,
) -> None:
    template = tmp_path / "template.html"
    template.write_text("<script>const data = {{REPORT_DATA}};</script>")
    output = tmp_path / "migration.html"
    report = {"metadata": {"generated_at": "now"}, "file": BREAKOUT + "a&b"}

    MigrationReportingDashboard(tmp_path, tmp_path).save_report(
        report, output, template_file=template
    )

    data = output.read_text().removeprefix("<script>const data = ")
    data = data.removesuffix(";</script>")
    assert "<" not in data and "&" not in data
    assert json.loads(data) == report


def _documentation_tree() -> DocumentationTree:
    item = DocItem(
        type=DocItemType.MODULE,
        name=BREAKOUT,
        qualified_name=BREAKOUT,
        docstring=TAG,
        file_path=f"{TAG}.py",
        line_number=1,
        summary=TAG,
    )
    tree = DocumentationTree(root=item, package_name=TAG)
    tree.modules[item.qualified_name] = item
    tree.all_items[item.qualified_name] = item
    return tree


def test_api_reference_escapes_documented_code(tmp_path: Path) -> None:
    DocumentationGenerator().write_docs(_documentation_tree(), tmp_path)

    page = (tmp_path / "index.html").read_text()
    assert BREAKOUT not in page
    assert TAG not in page
    assert "searchResults.innerHTML = matches" not in page


def test_api_reference_without_jinja_escapes_documented_code() -> None:
    page = DocumentationGenerator()._generate_basic_html(_documentation_tree())

    assert BREAKOUT not in page
    assert TAG not in page


def test_output_path_with_markup_is_printed_as_is() -> None:
    result = CliRunner().invoke(main, ["hal", "record", "[bold]session.json"])

    assert result.exit_code == 0, result.output
    assert "[bold]session.json" in result.output
