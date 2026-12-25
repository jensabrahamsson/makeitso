"""Tests for requirements.py and `makeitso validate` requirement ID checks.
Run: python3 -m unittest discover -s delivery-graph/tests -p test_requirements.py
"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
REPO_ROOT = os.path.dirname(SKILL)
sys.path.insert(0, SKILL)

import jstack_cli as jc  # noqa: E402
import requirements  # noqa: E402


def task(tid, **kw):
    base = {
        "id": tid,
        "title": tid,
        "traces_to": ["R1"],
        "acceptance_criteria": ["AC1"],
        "blocked_by": [],
        "scope": ["src/%s/" % tid.lower()],
        "status": "ready",
        "branch": None,
        "base_sha": None,
        "tip_sha": None,
        "worktree": None,
        "review": None,
        "verifications": [],
        "repair": {"max_attempts": 3, "attempts": []},
        "landed": None,
    }
    base.update(kw)
    return base


def graph(*tasks, **kw):
    g = {"version": 1, "questions": [], "tasks": list(tasks)}
    g.update(kw)
    return g


def write_plan(directory, g, name="PLAN.md"):
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(
            "# Plan\n\n%s\nplaceholder\n%s\n\n```jstack-graph\n%s\n```\n"
            % (jc.VIEW_START, jc.VIEW_END, json.dumps(g, indent=2))
        )
    return path


def run_cli(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = jc.main(list(argv))
    return code, out.getvalue()


def git(repo, *args):
    proc = subprocess.run(
        ["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t"] + list(args),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, (args, proc.stdout, proc.stderr)
    return proc.stdout.strip()


class ParseTests(unittest.TestCase):
    def test_parses_delegated_autonomy_table_template(self):
        path = os.path.join(REPO_ROOT, "delegated-autonomy", "templates", "REQUIREMENTS.md")
        with open(path, encoding="utf-8") as handle:
            parsed = requirements.parse(handle.read())
        self.assertEqual(list(parsed.items()), [("R1", "must"), ("R2", "should")])

    def test_parses_md_table_example_list_template(self):
        path = os.path.join(REPO_ROOT, "delivery-graph", "examples", "md-table", "REQUIREMENTS.md")
        with open(path, encoding="utf-8") as handle:
            parsed = requirements.parse(handle.read())
        self.assertEqual(list(parsed.items()), [("R1", None), ("R2", None)])

    def test_id_pattern_variants_and_case_sensitivity(self):
        text = "\n".join([
            "- R1: simple",
            "- R-2: hyphen",
            "- R_3: underscore",
            "- REQ10: req digits",
            "- REQ-12: req hyphen",
            "- REQ_14: req underscore",
            "- R1a: letter suffix",
            "- R1.2: dotted digits",
            "- R1.2.3: multi dotted digits",
            "- AC1: acceptance criterion is not a requirement",
            "- Q1: question is not a requirement",
            "- T1: task is not a requirement",
            "- r1: lowercase r is ignored",
            "- req-1: lowercase req is ignored",
            "- Req1: mixed case is ignored",
        ])
        parsed = requirements.parse(text)
        self.assertEqual(
            list(parsed.keys()),
            ["R1", "R-2", "R_3", "REQ10", "REQ-12", "REQ_14", "R1a", "R1.2", "R1.2.3"],
        )
        self.assertTrue(all(v is None for v in parsed.values()))

    def test_whole_token_boundary(self):
        text = "\n".join([
            "| ID | Requirement | Priority |",
            "|---|---|---|",
            "| R999-does-not-exist | not an id | must |",
            "| R1 | real | must |",
            "",
            "- R999-does-not-exist: not a requirement",
            "- R1_extra: not R1",
            "- R1a2: not R1a",
            "- R1.foo: not R1",
            "### R999-does-not-exist",
            "### R2.1 Real heading",
        ])
        parsed = requirements.parse(text)
        self.assertEqual(list(parsed.items()), [("R1", "must"), ("R2.1", None)])

    def test_list_items_and_headings_with_bold_and_backticks(self):
        text = "\n".join([
            "# R1 Top heading",
            "### `R2` Backtick heading",
            "## **R3** Bold heading",
            "- **R4**: bold colon outside",
            "* **R5:** bold colon inside",
            "+ `REQ-6` backtick list",
            "  - **`R7`** bold and backtick",
            "1. R8: numbered list",
        ])
        parsed = requirements.parse(text)
        self.assertEqual(
            list(parsed.keys()),
            ["R1", "R2", "R3", "R4", "R5", "REQ-6", "R7", "R8"],
        )
        self.assertTrue(all(v is None for v in parsed.values()))

    def test_ignores_fenced_code_blocks(self):
        text = "\n".join([
            "- R1: real before fence",
            "```markdown",
            "- R99: inside backtick fence",
            "| ID | Priority |",
            "|---|---|",
            "| R98 | must |",
            "```",
            "Inline ```R97``` does not open a fence.",
            "~~~",
            "### R96: inside tilde fence",
            "~~~",
            "- R2: real after fences",
        ])
        parsed = requirements.parse(text)
        self.assertEqual(list(parsed.keys()), ["R1", "R2"])

    def test_ignores_html_comments(self):
        text = "\n".join([
            "<!-- - R99: single line comment -->",
            "<!--",
            "### R98: multiline comment",
            "| ID | Priority |",
            "|---|---|",
            "| R97 | must |",
            "-->",
            "| ID | Requirement | Priority |",
            "|---|---|---|",
            "| R1 | first | must |",
            "<!-- | R96 | commented table row | must | -->",
            "| R2 | second | should |",
            "<!-- - R95: trailing comment --> - R3: visible after inline comment",
        ])
        parsed = requirements.parse(text)
        self.assertEqual(
            list(parsed.items()),
            [("R1", "must"), ("R2", "should"), ("R3", None)],
        )

    def test_ignores_prose_and_later_table_cells(self):
        text = "\n".join([
            "R10 in prose at start of line is not a definition.",
            "Also see REQ-11 and **R12** in the middle of a sentence.",
            "",
            "| Criterion | Traces to | Notes |",
            "|---|---|---|",
            "| AC1 | R20 | relates to R21 |",
            "| Q1 | R22 | open question |",
        ])
        self.assertEqual(requirements.parse(text), {})

    def test_header_based_priority_across_tables(self):
        text = "\n".join([
            "| ID | Priority | Requirement |",
            "| :--- | :---: | :--- |",
            "| **R1** | MUST | first |",
            "| `R2` | Should | second |",
            "| R3 | | unstated empty |",
            "| R4 | - | unstated dash |",
            "",
            "| ID | Requirement |",
            "|---|---|",
            "| R5 | no priority column |",
            "",
            "| ID | Notes | **priority** |",
            "|---|---|---|",
            "| R6 | `a | b` | Could |",
        ])
        parsed = requirements.parse(text)
        self.assertEqual(
            list(parsed.items()),
            [
                ("R1", "must"),
                ("R2", "should"),
                ("R3", None),
                ("R4", None),
                ("R5", None),
                ("R6", "could"),
            ],
        )


class CheckTests(unittest.TestCase):
    def test_valid_tracing_has_no_errors_or_warnings(self):
        ids = {"R1": "must", "R2": "should"}
        g = graph(task("T1", traces_to=["R1"]))
        self.assertEqual(requirements.check(g, ids), ([], []))

    def test_unknown_id_names_task_bad_id_and_known_ids(self):
        ids = {"R1": "must", "R2": "should"}
        g = graph(task("T1", traces_to=["R1", "R999-does-not-exist"]))
        errors, warnings = requirements.check(g, ids)
        self.assertEqual(warnings, [])
        self.assertEqual(len(errors), 1)
        self.assertIn("T1", errors[0])
        self.assertIn("R999-does-not-exist", errors[0])
        self.assertIn("R1", errors[0])
        self.assertIn("R2", errors[0])

    def test_uncovered_priorities_must_should_unstated(self):
        ids = {"R1": "must", "R2": "must", "R3": "should", "R4": None, "R5": "could"}
        g = graph(task("T1", traces_to=["R1"]))
        errors, warnings = requirements.check(g, ids)
        self.assertEqual(errors, [])
        joined = "\n".join(warnings)
        self.assertIn("R2", joined)
        self.assertIn("R4", joined)
        self.assertNotIn("R1", joined)
        self.assertNotIn("R3", joined)
        self.assertNotIn("R5", joined)

    def test_empty_graph_emits_no_uncovered_warnings(self):
        ids = {"R1": "must", "R2": None}
        self.assertEqual(requirements.check(graph(), ids), ([], []))

    def test_malformed_traces_to_does_not_crash(self):
        ids = {"R1": "must"}
        bad_graphs = [
            graph(task("T1", traces_to=None)),
            graph(task("T1", traces_to="R999")),
            graph(task("T1", traces_to=123)),
            graph(task("T1", traces_to={"id": "R999"})),
            graph(task("T1", traces_to=[123, None, {"a": 1}, "R1"])),
            {"tasks": ["not-a-dict", None]},
            {"tasks": "not-a-list"},
        ]
        for g in bad_graphs:
            errors, warnings = requirements.check(g, ids)
            self.assertIsInstance(errors, list)
            self.assertIsInstance(warnings, list)


class ValidateCliTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))

    def make_repo(self):
        repo = os.path.join(self.dir, "repo")
        os.makedirs(repo)
        git(repo, "init", "-q", "-b", "main")
        with open(os.path.join(repo, "f.txt"), "w", encoding="utf-8") as handle:
            handle.write("base\n")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "base")
        return repo

    def write_reqs(self, path, content):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
        return path

    def test_unknown_id_exits_1_through_report_errors(self):
        plan = write_plan(self.dir, graph(task("T1", traces_to=["R999-does-not-exist"])))
        self.write_reqs(
            os.path.join(self.dir, "REQUIREMENTS.md"),
            "| ID | Requirement | Priority |\n|---|---|---|\n| R1 | ok | must |\n",
        )
        code, out = run_cli("--plan", plan, "validate")
        self.assertEqual(code, 1, out)
        self.assertIn("error:", out)
        self.assertIn("T1", out)
        self.assertIn("R999-does-not-exist", out)
        self.assertIn("R1", out)

    def test_uncovered_warnings_exit_0_and_should_is_quiet(self):
        plan = write_plan(self.dir, graph(task("T1", traces_to=["R1"])))
        self.write_reqs(
            os.path.join(self.dir, "REQUIREMENTS.md"),
            "\n".join([
                "| ID | Requirement | Priority |",
                "|---|---|---|",
                "| R1 | covered | must |",
                "| R2 | uncovered must | must |",
                "| R3 | uncovered should | should |",
                "| R4 | uncovered unstated | |",
            ]),
        )
        code, out = run_cli("--plan", plan, "validate")
        self.assertEqual(code, 0, out)
        self.assertIn("warning:", out)
        self.assertIn("R2", out)
        self.assertIn("R4", out)
        self.assertNotIn("R3", out)
        self.assertIn("valid: 1 tasks", out)

    def test_explicit_requirements_file_and_missing_or_unreadable_errors(self):
        plan = write_plan(self.dir, graph(task("T1", traces_to=["R2"])))
        self.write_reqs(os.path.join(self.dir, "REQUIREMENTS.md"), "- R1: default\n")
        custom = self.write_reqs(os.path.join(self.dir, "custom.md"), "- R2: custom\n")

        code, out = run_cli("--plan", plan, "validate", "--requirements", custom)
        self.assertEqual(code, 0, out)
        self.assertIn("valid: 1 tasks", out)

        missing = os.path.join(self.dir, "does-not-exist.md")
        code, out = run_cli("--plan", plan, "validate", "--requirements", missing)
        self.assertEqual(code, 1, out)
        self.assertIn("error:", out)

        subdir = os.path.join(self.dir, "subdir")
        os.makedirs(subdir)
        code, out = run_cli("--plan", plan, "validate", "--requirements", subdir)
        self.assertEqual(code, 1, out)
        self.assertIn("error:", out)

    def test_default_lookup_order_plan_dir_then_repo_root(self):
        repo = self.make_repo()
        ops_dir = os.path.join(repo, "ops")
        os.makedirs(ops_dir)
        plan = write_plan(ops_dir, graph(task("T1", traces_to=["R2"])))

        # Only repo root exists: used as fallback (R2 is defined there).
        root_req = self.write_reqs(os.path.join(repo, "REQUIREMENTS.md"), "- R2: at root\n")
        code, out = run_cli("--plan", plan, "--repo", repo, "validate")
        self.assertEqual(code, 0, out)

        # Next to plan takes precedence over repo root (R2 is NOT in ops/REQUIREMENTS.md).
        self.write_reqs(os.path.join(ops_dir, "REQUIREMENTS.md"), "- R1: next to plan\n")
        code, out = run_cli("--plan", plan, "--repo", repo, "validate")
        self.assertEqual(code, 1, out)
        self.assertIn("R2", out)
        self.assertIn("R1", out)
        self.assertTrue(os.path.isfile(root_req))

    def test_no_file_found_warns_and_exits_0(self):
        plan = write_plan(self.dir, graph(task("T1", traces_to=["R999"])))
        code, out = run_cli("--plan", plan, "validate")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("warning:"), 1, out)
        self.assertIn("not checked", out)
        self.assertIn("valid: 1 tasks", out)

    def test_file_with_no_recognisable_ids_warns_and_exits_0(self):
        plan = write_plan(self.dir, graph(task("T1", traces_to=["R999"])))
        reqs = self.write_reqs(
            os.path.join(self.dir, "REQUIREMENTS.md"),
            "# Requirements\n\nJust prose mentioning R1.\n",
        )
        code, out = run_cli("--plan", plan, "validate")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("warning:"), 1, out)
        self.assertIn("not checked", out)
        self.assertIn("valid: 1 tasks", out)

        # Also when explicitly passed.
        code, out = run_cli("--plan", plan, "validate", "--requirements", reqs)
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("warning:"), 1, out)
        self.assertIn("not checked", out)

    def test_validate_function_and_other_commands_unchanged(self):
        g = graph(task("T1", traces_to=["R999-does-not-exist"]))
        self.assertEqual(jc.validate(g), [])
        plan = write_plan(self.dir, g)
        self.write_reqs(os.path.join(self.dir, "REQUIREMENTS.md"), "- R1: real\n")
        self.assertEqual(run_cli("--plan", plan, "ready")[0], 0)
        self.assertEqual(run_cli("--plan", plan, "status")[0], 0)


if __name__ == "__main__":
    unittest.main()
