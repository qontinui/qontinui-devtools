"""Prove from a pytest JUnit file that a CI run ran the suite, and say what it skipped.

A green job does not show that tests ran: a collection that finds little and a suite that
skips itself are green too. This script counts what ran and fails when that is fewer than a
number written beside the job, or when a test was skipped that is not named there. It also
reports the time against the job's budget. Being over budget is reported and never fails.

It counts distinct (classname, name) pairs, because a test that fails and then errors in
teardown has two entries in the file. A test with an error that is not from its teardown did
not run: its module or a fixture failed, or the process that ran it crashed. An expected
failure (xfail), which JUnit writes as ``skipped``, is treated as a skip: a test that may
fail proves nothing.

Based on the script of the same name in qontinui, which reports skips but allows them.

Usage: check_test_run.py junit.xml --min-ran N --budget-minutes M
           [--started-at EPOCH_SECONDS] [--allow-skip CLASSNAME::NAME ...]
"""

from __future__ import annotations

import argparse
import os
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from pathlib import Path


@dataclass
class TestRun:
    """What one JUnit file says about a run."""

    outcomes: Counter[str]
    skipped: dict[str, str]
    """The reason of each skipped test, by its ``classname::name``."""
    pytest_seconds: float

    @property
    def ran(self) -> int:
        return self.outcomes["passed"] + self.outcomes["failed"]


def read_run(junit: Path) -> TestRun:
    """Count the tests of a JUnit file.

    Raises:
        OSError: the file cannot be read.
        ET.ParseError: the file is not complete XML.
    """
    root = ET.parse(junit).getroot()
    outcome_of: dict[str, str] = {}
    skipped_because: dict[str, str] = {}
    for case in root.iter("testcase"):
        test = f"{case.get('classname', '')}::{case.get('name', '')}"
        skipped = case.find("skipped")
        error = case.find("error")
        if skipped is not None:
            outcome_of[test] = "skipped"
            reason = " ".join((skipped.get("message") or "no reason given").split())
            expected_failure = skipped.get("type") == "pytest.xfail"
            skipped_because[test] = f"xfail: {reason}" if expected_failure else reason
        elif case.find("failure") is not None:
            outcome_of[test] = "failed"
        elif error is not None:
            did_run = error.get("message", "").startswith("failed on teardown")
            outcome_of[test] = "failed" if did_run else "no result"
        else:
            outcome_of.setdefault(test, "passed")
    return TestRun(
        outcomes=Counter(outcome_of.values()),
        skipped=skipped_because,
        pytest_seconds=sum(float(suite.get("time", 0)) for suite in root.iter("testsuite")),
    )


def describe_minutes(started_at: float | None, now: float, budget: float) -> str:
    """The job's minutes against its budget, or UNKNOWN when its start is not known."""
    if started_at is None:
        return f"UNKNOWN (no start time), budget {budget:g}"
    minutes = (now - started_at) / 60
    verdict = "OVER BUDGET" if minutes > budget else "within budget"
    return f"{minutes:.1f}, budget {budget:g}: {verdict}"


def render(run: TestRun, minutes: str, min_ran: int, allowed: set[str]) -> str:
    """The report, in Markdown, for the log and for the run summary."""
    lines = [
        f"- tests: {run.outcomes.total()}",
        f"- ran: {run.ran} (at least {min_ran} expected)",
        f"- failed: {run.outcomes['failed']}",
        f"- did not start or crashed: {run.outcomes['no result']}",
        f"- skipped: {run.outcomes['skipped']}",
        f"- job minutes: {minutes}",
        f"- pytest minutes: {run.pytest_seconds / 60:.1f}",
    ]
    if run.skipped:
        lines += ["", "Skipped:", ""]
        for test, reason in sorted(run.skipped.items()):
            verdict = "allowed" if test in allowed else "NOT ALLOWED"
            lines.append(f"- `{test}` ({verdict}): {reason}")
    return "\n".join(lines) + "\n"


def find_faults(run: TestRun, min_ran: int, allowed: set[str]) -> list[str]:
    """Why the run does not prove that the suite ran. Empty when it does."""
    faults = []
    if run.ran == 0:
        faults.append("no test ran")
    elif run.ran < min_ran:
        faults.append(
            f"only {run.ran} tests ran, at least {min_ran} expected. If tests were removed on "
            "purpose, lower --min-ran in .github/workflows/ci.yml in the same pull request"
        )
    if unexpected := run.skipped.keys() - allowed:
        faults.append(f"{len(unexpected)} skipped without --allow-skip: see the list above")
    return faults


def epoch_seconds(text: str) -> float | None:
    """A start time; an empty one (the step that records it did not run) is unknown."""
    return float(text) if text.strip() else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that a pytest run ran the suite.")
    parser.add_argument("junit", type=Path, help="the file pytest wrote with --junitxml")
    parser.add_argument("--min-ran", type=int, required=True, help="fail when fewer tests ran")
    parser.add_argument("--budget-minutes", type=float, required=True, help="reported only")
    parser.add_argument("--started-at", type=epoch_seconds, help="job start, in epoch seconds")
    parser.add_argument(
        "--allow-skip",
        action="append",
        default=[],
        metavar="CLASSNAME::NAME",
        help="a test that may be skipped, as the report names it; may be repeated",
    )
    args = parser.parse_args(argv)
    allowed = set(args.allow_skip)
    minutes = describe_minutes(args.started_at, time.time(), args.budget_minutes)

    try:
        run = read_run(args.junit)
    except (OSError, ET.ParseError) as error:
        report = f"- job minutes: {minutes}\n"
        faults = [f"no usable test report: {args.junit}: {error}"]
    else:
        report = render(run, minutes, args.min_ran, allowed)
        faults = find_faults(run, args.min_ran, allowed)
    report = f"### Test run\n\n{report}"
    for fault in faults:
        report += f"\n**FAILED:** {fault}\n"

    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as file:
            file.write(report)
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main())
