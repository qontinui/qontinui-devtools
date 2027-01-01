"""
Tests for the orchestrator behind the discover and validate commands.
"""

from pathlib import Path

from ..core.models import MigrationConfig
from ..minimal_orchestrator import MinimalMigrationOrchestrator


def test_discovers_and_validates_tests(tmp_path: Path) -> None:
    source_dir = tmp_path / "source"
    target_dir = tmp_path / "target"
    source_dir.mkdir()
    target_dir.mkdir()
    (source_dir / "SampleTest.java").write_text("""
package com.example;

import org.junit.jupiter.api.Test;

public class SampleTest {

    @Test
    public void testSample() {
    }
}
""")
    (target_dir / "test_sample.py").write_text("def test_sample():\n    assert 1 == 1\n")
    orchestrator = MinimalMigrationOrchestrator(
        MigrationConfig(
            source_directories=[source_dir],
            target_directory=target_dir,
            preserve_structure=False,
            parallel_execution=False,
        )
    )
    assert orchestrator.get_migration_progress()["execution_status"] == "pending"

    discovered_tests = orchestrator.discover_tests(source_dir)
    results = orchestrator.validate_migration(target_dir)

    assert [test.class_name for test in discovered_tests] == ["SampleTest"]
    assert (results.total_tests, results.passed_tests) == (1, 1)
    assert orchestrator.get_migration_progress() == {
        "discovered_tests": 1,
        "migrated_tests": 0,
        "failed_migrations": 0,
        "execution_status": "completed",
    }
