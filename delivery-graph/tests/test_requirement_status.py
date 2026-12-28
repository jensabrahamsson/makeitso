"""Tests for requirement status (`makeitso requirements`, requirements.derive).

Run: python3 -m unittest discover -s delivery-graph/tests -p test_requirement_status.py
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
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL = os.path.dirname(HERE)
sys.path.insert(0, SKILL)

import jstack_cli as jc  # noqa: E402
from test_quality_candidate import cand_policy, shared_record  # noqa: E402

FAKE_TIP = "b" * 40
FAKE_LAND = "c" * 40

BASE_VALIDATE_TEMPLATES = {
    "unknown": "error: T2: traces_to unknown requirement R9 (known: R1, R2, R3, R4)\n",
    "no_file": "warning: requirement IDs were not checked: no REQUIREMENTS.md found next to %(plan)s\n"
               "valid: 2 tasks\n",
    "no_ids": "warning: requirement IDs were not checked: no recognisable requirement IDs in %(req)s\n"
              "valid: 2 tasks\n",
    "explicit_missing": "error: cannot read requirements file %(missing)s: [Errno 2] No such file or "
                        "directory: '%(missing)s'\n",
    "explicit_empty": "error: requirements file path must not be empty\n",
    "valid": "valid: 1 tasks\n",
}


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


def write_text(path, content):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(content)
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


def review(sha, verdict="pass"):
    return {"sha": sha, "verdict": verdict, "reviewer": "r"}


def cli_record(revision, criteria=("AC1",), result="pass"):
    """A cli-run record with every field the CLI writes (valid per is_valid_cli_run_verification)."""
    record = {
        "command": "pytest -q",
        "argv": ["pytest", "-q"],
        "result": result,
        "revision": revision,
        "environment": "cli-run",
        "criteria": list(criteria),
        "attested": False,
        "kind": "cli-run",
        "run_id": "run-1",
        "exit_code": 0 if result == "pass" else 1,
        "started_at": "2026-12-27T10:00:00+00:00",
        "ended_at": "2026-12-27T10:00:01+00:00",
        "timeout_seconds": 600.0,
        "timed_out": False,
        "output_sha256": "e" * 64,
        "output_bytes": 0,
        "output_tail": "",
    }
    assert jc.is_valid_cli_run_verification(record)
    return record


def hand_record(revision, criteria=("AC1",), result="pass"):
    """A hand-recorded (attested) record, as record-verification writes it."""
    return {
        "command": "make test",
        "result": result,
        "revision": revision,
        "environment": "local",
        "criteria": list(criteria),
        "attested": True,
        "kind": "attested",
    }


class StatusCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(self.dir, ignore_errors=True))

    def write_reqs(self, content, directory=None):
        return write_text(os.path.join(directory or self.dir, "REQUIREMENTS.md"), content)

    def status_json(self, plan, *extra):
        code, out = run_cli("--plan", plan, "requirements", "--json", *extra)
        return code, json.loads(out)

    def make_repo(self):
        repo = os.path.join(self.dir, "repo")
        os.makedirs(repo)
        git(repo, "init", "-q", "-b", "main")
        self.commit_file(repo, "f.txt", "base\n", "base")
        return repo

    def commit_file(self, repo, name, text, message):
        os.makedirs(os.path.dirname(os.path.join(repo, name)), exist_ok=True)
        write_text(os.path.join(repo, name), text)
        git(repo, "add", name)
        git(repo, "commit", "-q", "-m", message)
        return git(repo, "rev-parse", "HEAD")

    def landed_fixture(self):
        """main with base; feat with one commit merged into main (--no-ff)."""
        repo = self.make_repo()
        base = git(repo, "rev-parse", "HEAD")
        git(repo, "checkout", "-q", "-b", "feat")
        tip = self.commit_file(repo, "feat.txt", "feat\n", "feat work")
        git(repo, "checkout", "-q", "main")
        git(repo, "merge", "-q", "--no-ff", "-m", "merge feat", "feat")
        landing = git(repo, "rev-parse", "HEAD")
        return {"repo": repo, "base": base, "tip": tip, "landing": landing}

    def same_tree_commit(self, repo, parent, tree_of, message="same content"):
        """A commit on parent that carries the tree of tree_of; no branch points at it."""
        tree = git(repo, "rev-parse", "%s^{tree}" % tree_of)
        return git(repo, "commit-tree", tree, "-p", parent, "-m", message)

    def side_commit(self, repo, base):
        """A commit on a side branch that is never merged into main."""
        git(repo, "checkout", "-q", "-b", "side", base)
        side = self.commit_file(repo, "side.txt", "side\n", "side work")
        git(repo, "checkout", "-q", "main")
        return side


def by_id(payload):
    return {r["id"]: r for r in payload["requirements"]}


class NotStartedAndInProgressTests(StatusCase):
    def test_no_task_is_not_started(self):
        plan = write_plan(self.dir, graph(task("T1", traces_to=["R2"])))
        self.write_reqs("- R1: no task yet\n- R2: has a task\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        rows = by_id(payload)
        self.assertEqual(rows["R1"]["status"], "not started")
        self.assertEqual(rows["R1"]["reasons"], ["no task"])
        self.assertEqual(rows["R1"]["tasks"], [])
        self.assertEqual(rows["R2"]["tasks"], [{"id": "T1", "status": "ready"}])

    def test_ready_and_blocked_only_is_not_started(self):
        plan = write_plan(self.dir, graph(
            task("T1", status="ready"),
            task("T2", status="blocked"),
        ))
        self.write_reqs("- R1: waiting\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "not started")
        self.assertEqual(r1["reasons"], ["every task is blocked or ready: T1 ready, T2 blocked"])

    def test_mixed_statuses_are_in_progress(self):
        plan = write_plan(self.dir, graph(
            task("T1", status="done"),
            task("T2", status="in_progress"),
        ))
        self.write_reqs("- R1: mixed\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "in progress")
        self.assertEqual(r1["reasons"], ["T2 is in_progress"])
        self.assertIsNone(r1["commit"])

    def test_stopped_task_is_named_and_never_counts_as_finished(self):
        plan = write_plan(self.dir, graph(
            task("T1", status="done"),
            task("T2", status="stopped"),
        ))
        self.write_reqs("- R1: stopped\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "in progress")
        self.assertEqual(
            r1["reasons"],
            ["T2 is stopped; a stopped task never counts as finished"],
        )

    def test_requirement_shared_by_two_tasks_with_one_unfinished_is_in_progress(self):
        plan = write_plan(self.dir, graph(
            task("T1", status="done", traces_to=["R1"]),
            task("T2", status="in_progress", traces_to=["R1", "R2"]),
        ))
        self.write_reqs("- R1: shared\n- R2: second\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        rows = by_id(payload)
        self.assertEqual(rows["R1"]["status"], "in progress")
        self.assertEqual(rows["R1"]["reasons"], ["T2 is in_progress"])
        self.assertEqual(rows["R1"]["tasks"], [
            {"id": "T1", "status": "done"},
            {"id": "T2", "status": "in_progress"},
        ])
        self.assertEqual(rows["R2"]["status"], "in progress")


class VerifiedAndUnverifiedTests(StatusCase):
    def verified_plan(self, fx, verifications, **task_kw):
        values = dict(
            status="verified", branch="feat", base_sha=fx["base"], tip_sha=fx["tip"],
            review=review(fx["tip"]), verifications=verifications,
        )
        values.update(task_kw)
        plan = write_plan(fx["repo"], graph(task("T1", **values), candidate_sha=fx["landing"]))
        self.write_reqs("- R1: verified claim\n", directory=fx["repo"])
        return plan

    def test_verified_with_evidence_at_candidate(self):
        fx = self.landed_fixture()
        plan = self.verified_plan(fx, [cli_record(fx["landing"])])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "verified")
        self.assertEqual(r1["reasons"], ["T1 is verified but not done"])
        self.assertEqual(r1["commit"], fx["landing"])
        self.assertEqual(r1["evidence"], {"cli_run": 1, "recorded": 0})

    def test_verified_without_evidence_is_unverified(self):
        fx = self.landed_fixture()
        plan = self.verified_plan(fx, [])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertEqual(len(r1["reasons"]), 1)
        self.assertTrue(r1["reasons"][0].startswith("T1: "), r1["reasons"])
        self.assertIn("no passing verification at candidate %s" % fx["landing"], r1["reasons"][0])
        self.assertIsNone(r1["commit"])

    def test_evidence_at_another_revision_is_unverified(self):
        fx = self.landed_fixture()
        plan = self.verified_plan(fx, [cli_record(fx["base"])])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertIn("no passing verification at candidate %s" % fx["landing"], r1["reasons"][0])

    def test_failed_latest_evidence_is_unverified_and_a_later_pass_counts(self):
        fx = self.landed_fixture()
        plan = self.verified_plan(fx, [
            cli_record(fx["landing"], result="pass"),
            cli_record(fx["landing"], result="fail"),
        ])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertIn("latest verification at candidate %s is fail" % fx["landing"], r1["reasons"][0])

        plan = self.verified_plan(fx, [
            cli_record(fx["landing"], result="fail"),
            cli_record(fx["landing"], result="pass"),
        ])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        self.assertEqual(by_id(payload)["R1"]["status"], "verified")

    def test_quality_policy_gate_applies_as_it_does_to_the_transition(self):
        fx = self.landed_fixture()
        policy = os.path.join(fx["repo"], ".jstack", "quality.json")
        os.makedirs(os.path.dirname(policy))
        write_text(policy, "{not json")
        plan = self.verified_plan(fx, [cli_record(fx["landing"])])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertIn("quality gate (candidate): invalid policy", r1["reasons"][0])

    def test_failing_review_is_unverified(self):
        fx = self.landed_fixture()
        plan = self.verified_plan(fx, [cli_record(fx["landing"])], review=review(fx["tip"], "fail"))
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertIn("review verdict is fail, not pass", r1["reasons"][0])

    def test_reviewed_sha_not_in_candidate_is_unverified(self):
        fx = self.landed_fixture()
        plan = self.verified_plan(fx, [cli_record(fx["base"])], review=review(fx["tip"]))
        graph_doc = jc.load_plan(plan)[1]
        graph_doc["candidate_sha"] = fx["base"]
        write_plan(fx["repo"], graph_doc)
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertIn("reviewed SHA %s is not in candidate %s" % (fx["tip"], fx["base"]), r1["reasons"][0])

    def test_candidate_that_is_not_a_full_sha_is_unverified(self):
        plan = write_plan(self.dir, graph(
            task("T1", status="verified", review=review(FAKE_TIP), verifications=[cli_record("main")]),
            candidate_sha="main",
        ))
        self.write_reqs("- R1: name not sha\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertIn("candidate_sha 'main' is not a full 40-hex SHA", r1["reasons"][0])
        self.assertIsNone(r1["commit"])

    def test_no_candidate_revision_is_unverified(self):
        plan = write_plan(self.dir, graph(
            task("T1", status="verified", review=review(FAKE_TIP), verifications=[cli_record(FAKE_TIP)]),
        ))
        self.write_reqs("- R1: no candidate\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertEqual(r1["reasons"], ["T1: no candidate revision recorded"])

    def test_hand_recorded_and_cli_run_evidence_are_counted_apart(self):
        fx = self.landed_fixture()
        plan = self.verified_plan(fx, [cli_record(fx["landing"]), hand_record(fx["landing"])])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "verified")
        self.assertEqual(r1["evidence"], {"cli_run": 1, "recorded": 1})

        code, out = run_cli("--plan", plan, "requirements")
        self.assertEqual(code, 0, out)
        self.assertIn("2 passing (1 cli-run, 1 recorded by hand)", out)

    def test_hand_recorded_only_is_never_shown_as_cli_run(self):
        fx = self.landed_fixture()
        plan = self.verified_plan(fx, [hand_record(fx["landing"])])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "verified")
        self.assertEqual(r1["evidence"], {"cli_run": 0, "recorded": 1})

    def test_hand_flipped_cli_run_claim_is_a_validation_error(self):
        fx = self.landed_fixture()
        flipped = {
            "command": "pytest", "result": "pass", "revision": fx["landing"],
            "environment": "cli-run", "criteria": ["AC1"], "attested": False, "kind": "cli-run",
        }
        plan = self.verified_plan(fx, [flipped])
        code, out = run_cli("--plan", plan, "requirements")
        self.assertEqual(code, 1, out)
        self.assertIn("error:", out)
        self.assertIn("cli-run record missing", out)
        self.assertNotIn("PRIORITY", out)


class LandedTests(StatusCase):
    def test_done_and_merged_is_landed(self):
        fx = self.landed_fixture()
        plan = write_plan(fx["repo"], graph(
            task("T1", status="done", branch="feat", base_sha=fx["base"], tip_sha=fx["tip"],
                 review=review(fx["tip"]), verifications=[cli_record(fx["landing"])],
                 landed={"tip_sha": fx["tip"], "landing_sha": fx["landing"]}),
            candidate_sha=fx["landing"],
        ))
        self.write_reqs("- R1: landed\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "landed")
        self.assertEqual(r1["reasons"], [])
        self.assertEqual(r1["commit"], fx["landing"])
        self.assertEqual(r1["tasks"], [{"id": "T1", "status": "done"}])
        self.assertEqual(r1["evidence"], {"cli_run": 1, "recorded": 0})

    def test_done_but_not_merged_is_verified_with_landing_reason(self):
        fx = self.landed_fixture()
        side = self.same_tree_commit(fx["repo"], fx["base"], fx["tip"])
        plan = write_plan(fx["repo"], graph(
            task("T1", status="done", branch="feat", base_sha=fx["base"], tip_sha=fx["tip"],
                 review=review(fx["tip"]), verifications=[cli_record(fx["tip"])],
                 landed={"tip_sha": fx["tip"], "landing_sha": side}),
            candidate_sha=fx["tip"],
        ))
        self.write_reqs("- R1: not merged\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "verified")
        self.assertEqual(len(r1["reasons"]), 1, r1["reasons"])
        self.assertTrue(r1["reasons"][0].startswith("landing not proven: T1: "), r1["reasons"])
        self.assertIn("is not an ancestor of main", r1["reasons"][0])
        self.assertEqual(r1["commit"], fx["tip"])

    def test_landing_with_a_different_tree_needs_its_own_evidence(self):
        fx = self.landed_fixture()
        landing = self.commit_file(fx["repo"], "tweak.txt", "tweak\n", "tweak on main")
        landed = {"tip_sha": fx["tip"], "landing_sha": landing}
        plan = write_plan(fx["repo"], graph(
            task("T1", status="done", branch="feat", base_sha=fx["base"], tip_sha=fx["tip"],
                 review=review(fx["tip"]), verifications=[cli_record(fx["tip"])], landed=landed),
            candidate_sha=fx["tip"],
        ))
        self.write_reqs("- R1: tree differs\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertEqual(len(r1["reasons"]), 1, r1["reasons"])
        self.assertTrue(r1["reasons"][0].startswith(
            "T1: landing %s tree differs from candidate %s tree" % (landing, fx["tip"])),
            r1["reasons"])
        self.assertIn("needs passing verification at the landing revision %s" % landing, r1["reasons"][0])
        self.assertIn("passing evidence exists only at %s" % fx["tip"], r1["reasons"][0])

        plan = write_plan(fx["repo"], graph(
            task("T1", status="done", branch="feat", base_sha=fx["base"], tip_sha=fx["tip"],
                 review=review(fx["tip"]),
                 verifications=[cli_record(fx["tip"]), cli_record(landing)], landed=landed),
            candidate_sha=fx["tip"],
        ))
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "landed")
        self.assertEqual(r1["commit"], landing)

    def test_done_without_landed_record_is_verified_not_landed(self):
        fx = self.landed_fixture()
        plan = write_plan(fx["repo"], graph(
            task("T1", status="done", branch="feat", base_sha=fx["base"], tip_sha=fx["tip"],
                 review=review(fx["tip"]), verifications=[cli_record(fx["landing"])]),
            candidate_sha=fx["landing"],
        ))
        self.write_reqs("- R1: no record\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "verified")
        self.assertEqual(r1["reasons"], ["landing not proven: T1: no landed record (landing_sha)"])

    def test_no_repo_gives_verified_with_landing_reason(self):
        plan = write_plan(self.dir, graph(
            task("T1", status="done", branch="feat", base_sha=None, tip_sha=FAKE_TIP,
                 review=review(FAKE_TIP), verifications=[cli_record(FAKE_TIP)],
                 landed={"tip_sha": FAKE_TIP, "landing_sha": FAKE_LAND}),
            candidate_sha=FAKE_TIP,
        ))
        self.write_reqs("- R1: no repo\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "verified")
        self.assertEqual(r1["reasons"], [
            "landing not proven: T1: no git repo or no branch recorded",
            "review containment not checked: no git repository",
        ])
        self.assertEqual(r1["commit"], FAKE_TIP)

    def test_no_candidate_evidence_at_landing_without_repo_is_verified(self):
        plan = write_plan(self.dir, graph(
            task("T1", status="done", review=review(FAKE_TIP),
                 verifications=[cli_record(FAKE_LAND)],
                 landed={"tip_sha": FAKE_TIP, "landing_sha": FAKE_LAND}),
        ))
        self.write_reqs("- R1: no candidate\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "verified")
        self.assertEqual(r1["commit"], FAKE_LAND)
        self.assertEqual(r1["reasons"], [
            "landing not proven: T1: no git repo or no branch recorded",
            "review containment not checked: no git repository",
        ])

    def test_done_without_candidate_and_without_landing_is_unverified(self):
        plan = write_plan(self.dir, graph(
            task("T1", status="done", review=review(FAKE_TIP), verifications=[cli_record(FAKE_LAND)]),
        ))
        self.write_reqs("- R1: nothing recorded\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertEqual(r1["reasons"], [
            "T1: no candidate revision recorded; no landed record (landing_sha); "
            "passing evidence exists only at %s" % FAKE_LAND,
        ])


class TextAndOutputTests(StatusCase):
    def test_text_table_sample(self):
        fx = self.landed_fixture()
        plan = write_plan(fx["repo"], graph(
            task("T1", status="verified", branch="feat", base_sha=fx["base"], tip_sha=fx["tip"],
                 review=review(fx["tip"]), verifications=[cli_record(fx["landing"])]),
            task("T2", status="ready", traces_to=["R2"]),
            candidate_sha=fx["landing"],
        ))
        self.write_reqs("| ID | Requirement | Priority |\n|---|---|---|\n"
                        "| R1 | shipped | must |\n| R2 | later | |\n",
                        directory=fx["repo"])
        code, out = run_cli("--plan", plan, "requirements")
        self.assertEqual(code, 0, out)
        lines = out.splitlines()
        self.assertRegex(lines[0], r"^ID\s+PRIORITY\s+STATUS\s+TASKS\s+CRITERIA\s+COMMIT\s+EVIDENCE$")
        self.assertRegex(lines[1], r"^R1\s+must\s+verified\s+T1 verified\s+AC1\s+%s\s+1 passing \(1 cli-run\)$"
                         % fx["landing"][:7])
        self.assertEqual(lines[2], "  - T1 is verified but not done")
        self.assertRegex(lines[3], r"^R2\s+-\s+not started\s+T2 ready\s+AC1\s+-\s+none$")
        self.assertEqual(lines[4], "  - every task is blocked or ready: T2 ready")
        self.assertEqual(lines[-1], "1 of 2 requirements verified or landed")

    def test_text_shows_reasons_indented_under_row(self):
        plan = write_plan(self.dir, graph(task("T1", status="in_progress")))
        self.write_reqs("- R1: busy\n")
        code, out = run_cli("--plan", plan, "requirements")
        self.assertEqual(code, 0, out)
        self.assertIn("\n  - T1 is in_progress\n", out)

    def test_unknown_id_shows_table_then_errors_and_exits_1(self):
        plan = write_plan(self.dir, graph(
            task("T1", traces_to=["R1"]),
            task("T2", traces_to=["R9"]),
        ))
        self.write_reqs("- R1: ok\n")
        code, out = run_cli("--plan", plan, "requirements")
        self.assertEqual(code, 1, out)
        self.assertRegex(out, r"(?m)^R1 ")
        self.assertNotRegex(out, r"(?m)^R9 ")
        self.assertLess(out.index("R1 "), out.index("error: T2: traces_to unknown requirement R9"))
        self.assertIn("0 of 1 requirements verified or landed", out)

        code, payload = self.status_json(plan)
        self.assertEqual(code, 1)
        self.assertEqual([r["id"] for r in payload["requirements"]], ["R1"])
        self.assertEqual(payload["errors"], ["T2: traces_to unknown requirement R9 (known: R1)"])

    def test_invalid_graph_reports_errors_without_table(self):
        plan = write_plan(self.dir, graph(task("T1", blocked_by=["T999"])))
        self.write_reqs("- R1: x\n")
        code, out = run_cli("--plan", plan, "requirements")
        self.assertEqual(code, 1, out)
        self.assertIn("error:", out)
        self.assertIn("T999", out)
        self.assertNotIn("PRIORITY", out)

        code, payload = self.status_json(plan)
        self.assertEqual(code, 1)
        self.assertEqual(payload["requirements"], [])
        self.assertEqual(payload["warnings"], [])
        self.assertTrue(payload["errors"])

    def test_explicit_missing_requirements_file_exits_1(self):
        plan = write_plan(self.dir, graph(task("T1")))
        missing = os.path.join(self.dir, "nope.md")
        code, out = run_cli("--plan", plan, "requirements", "--requirements", missing)
        self.assertEqual(code, 1, out)
        self.assertIn("error: cannot read requirements file %s" % missing, out)

    def test_missing_plan_with_json_prints_only_json(self):
        missing = os.path.join(self.dir, "NOPLAN.md")
        code, out = run_cli("--plan", missing, "requirements", "--json")
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["requirements"], [])
        self.assertIn("cannot read plan", payload["errors"][0])

    def test_no_requirements_file_lists_traced_ids_with_one_warning(self):
        plan = write_plan(self.dir, graph(
            task("T1", traces_to=["R2", "R1"]),
            task("T2", traces_to=["R2"]),
        ))
        code, out = run_cli("--plan", plan, "requirements")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.count("warning:"), 1, out)
        self.assertIn("may be incomplete", out)
        self.assertLess(out.index("\nR2 "), out.index("\nR1 "))
        self.assertRegex(out, r"(?m)^R2\s+-\s+")

        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        self.assertEqual([r["id"] for r in payload["requirements"]], ["R2", "R1"])
        self.assertEqual(len(payload["warnings"]), 1)
        self.assertIsNone(payload["requirements"][0]["priority"])

    def test_file_without_recognisable_ids_lists_traced_ids_with_one_warning(self):
        plan = write_plan(self.dir, graph(task("T1", traces_to=["R1"])))
        self.write_reqs("Just prose about R1.\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        self.assertEqual([r["id"] for r in payload["requirements"]], ["R1"])
        self.assertEqual(len(payload["warnings"]), 1)
        self.assertIn("no recognisable requirement IDs", payload["warnings"][0])

    def test_json_shape_and_file_order(self):
        fx = self.landed_fixture()
        plan = write_plan(fx["repo"], graph(
            task("T1", status="verified", branch="feat", base_sha=fx["base"], tip_sha=fx["tip"],
                 review=review(fx["tip"]), verifications=[cli_record(fx["landing"])],
                 traces_to=["R1"]),
            task("T2", status="ready", traces_to=["R2"]),
            candidate_sha=fx["landing"],
        ))
        self.write_reqs("| ID | Requirement | Priority |\n|---|---|---|\n"
                        "| R2 | second in file | should |\n| R1 | first in graph | must |\n",
                        directory=fx["repo"])
        code, out = run_cli("--plan", plan, "requirements", "--json")
        self.assertEqual(code, 0, out)
        payload = json.loads(out)
        self.assertEqual(list(payload.keys()), ["requirements", "summary", "warnings", "errors"])
        self.assertEqual([r["id"] for r in payload["requirements"]], ["R2", "R1"])
        first = payload["requirements"][1]
        self.assertEqual(list(first.keys()),
                         ["id", "priority", "status", "reasons", "tasks", "criteria", "commit", "evidence"])
        self.assertEqual(first["criteria"], ["AC1"])
        self.assertEqual(first["priority"], "must")
        self.assertEqual(first["status"], "verified")
        self.assertEqual(first["commit"], fx["landing"])
        self.assertEqual(first["tasks"], [{"id": "T1", "status": "verified"}])
        self.assertEqual(first["evidence"], {"cli_run": 1, "recorded": 0})
        self.assertEqual(payload["requirements"][0]["priority"], "should")
        self.assertEqual(payload["requirements"][0]["status"], "not started")
        self.assertEqual(payload["summary"], {
            "total": 2,
            "verified_or_landed": 1,
            "by_status": {"not started": 1, "in progress": 0, "unverified": 0,
                          "verified": 1, "landed": 0},
        })
        self.assertEqual(payload["warnings"], [])
        self.assertEqual(payload["errors"], [])

    def test_plan_file_bytes_and_directory_unchanged(self):
        fx = self.landed_fixture()
        plan = write_plan(fx["repo"], graph(
            task("T1", status="verified", branch="feat", base_sha=fx["base"], tip_sha=fx["tip"],
                 review=review(fx["tip"]), verifications=[cli_record(fx["landing"])]),
            candidate_sha=fx["landing"],
        ))
        self.write_reqs("- R1: unchanged\n", directory=fx["repo"])
        with open(plan, "rb") as handle:
            before = handle.read()
        listing = sorted(os.listdir(fx["repo"]))
        git_state = git(fx["repo"], "status", "--porcelain")
        self.assertEqual(run_cli("--plan", plan, "requirements")[0], 0)
        self.assertEqual(run_cli("--plan", plan, "requirements", "--json")[0], 0)
        with open(plan, "rb") as handle:
            self.assertEqual(handle.read(), before)
        self.assertEqual(sorted(os.listdir(fx["repo"])), listing)
        self.assertEqual(git(fx["repo"], "status", "--porcelain"), git_state)

    def test_validate_output_unchanged(self):
        plan = write_plan(self.dir, graph(
            task("T1", traces_to=["R1"]),
            task("T2", traces_to=["R9"]),
        ))
        req = os.path.join(self.dir, "REQUIREMENTS.md")
        missing = os.path.join(self.dir, "nope.md")
        values = {"plan": plan, "req": req, "missing": missing}

        self.write_reqs("| ID | Requirement | Priority |\n|---|---|---|\n| R1 | ok | must |\n"
                        "| R2 | uncovered | must |\n| R3 | x | should |\n| R4 | y | |\n")
        code, out = run_cli("--plan", plan, "validate")
        self.assertEqual(code, 1)
        self.assertEqual(out, BASE_VALIDATE_TEMPLATES["unknown"] % values)

        os.remove(req)
        code, out = run_cli("--plan", plan, "validate")
        self.assertEqual(code, 0)
        self.assertEqual(out, BASE_VALIDATE_TEMPLATES["no_file"] % values)

        self.write_reqs("Prose only R1.\n")
        code, out = run_cli("--plan", plan, "validate")
        self.assertEqual(code, 0)
        self.assertEqual(out, BASE_VALIDATE_TEMPLATES["no_ids"] % values)

        code, out = run_cli("--plan", plan, "validate", "--requirements", missing)
        self.assertEqual(code, 1)
        self.assertEqual(out, BASE_VALIDATE_TEMPLATES["explicit_missing"] % values)

        code, out = run_cli("--plan", plan, "validate", "--requirements", "  ")
        self.assertEqual(code, 1)
        self.assertEqual(out, BASE_VALIDATE_TEMPLATES["explicit_empty"] % values)

        ok_plan = write_plan(self.dir, graph(task("T1", traces_to=["R1"])), "OK.md")
        self.write_reqs("- R1: fine\n")
        code, out = run_cli("--plan", ok_plan, "validate")
        self.assertEqual(code, 0)
        self.assertEqual(out, BASE_VALIDATE_TEMPLATES["valid"] % values)

    def test_command_module_does_not_import_the_cli(self):
        with open(os.path.join(SKILL, "requirements.py"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertNotRegex(text, r"(?m)^\s*(import|from)\s+jstack_cli\b")


class FixRoundStatusTests(StatusCase):
    """Behaviour from fix round 1: proof routes for done tasks, review of the landed tip,
    shared candidate passes, criteria, and the no-repo reason."""

    def tip_task(self, fx, tid="T1", **kw):
        values = dict(status="done", branch="feat", base_sha=fx["base"], tip_sha=fx["tip"],
                      review=review(fx["tip"]), verifications=[cli_record(fx["landing"])],
                      landed={"tip_sha": fx["tip"], "landing_sha": fx["landing"]})
        values.update(kw)
        return task(tid, **values)

    def test_done_and_verified_with_good_evidence_is_verified_not_landed(self):
        fx = self.landed_fixture()
        plan = write_plan(fx["repo"], graph(
            self.tip_task(fx, "T1"),
            task("T2", status="verified", traces_to=["R1"], branch="feat", base_sha=fx["base"],
                 tip_sha=fx["tip"], review=review(fx["tip"]), verifications=[cli_record(fx["landing"])]),
            candidate_sha=fx["landing"],
        ))
        self.write_reqs("- R1: mixed\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "verified")
        self.assertEqual(r1["reasons"], ["T2 is verified but not done"])

    def test_evidence_covering_only_ac1_of_ac1_and_ac2_is_unverified(self):
        fx = self.landed_fixture()
        plan = write_plan(fx["repo"], graph(
            task("T1", status="verified", traces_to=["R1"], acceptance_criteria=["AC1", "AC2"],
                 branch="feat", base_sha=fx["base"], tip_sha=fx["tip"], review=review(fx["tip"]),
                 verifications=[cli_record(fx["landing"], criteria=["AC1"])]),
            candidate_sha=fx["landing"],
        ))
        self.write_reqs("- R1: two criteria\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertIn("does not cover criteria AC2", r1["reasons"][0])
        self.assertEqual(r1["criteria"], ["AC1", "AC2"])

    def test_ready_and_in_progress_is_in_progress(self):
        plan = write_plan(self.dir, graph(task("T1", status="ready"), task("T2", status="in_progress")))
        self.write_reqs("- R1: started\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "in progress")
        self.assertEqual(r1["reasons"], ["T1 is ready", "T2 is in_progress"])

    def test_no_candidate_is_landed_when_merged_and_verified_when_not(self):
        fx = self.landed_fixture()
        plan = write_plan(fx["repo"], graph(self.tip_task(fx, "T1")))
        self.write_reqs("- R1: merged\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "landed")
        self.assertEqual(r1["commit"], fx["landing"])
        self.assertEqual(r1["reasons"], [])

        side = self.same_tree_commit(fx["repo"], fx["base"], fx["tip"])
        plan = write_plan(fx["repo"], graph(self.tip_task(
            fx, "T1", landed={"tip_sha": fx["tip"], "landing_sha": side}, verifications=[cli_record(side)])))
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "verified")
        self.assertEqual(r1["commit"], side)
        self.assertEqual(len(r1["reasons"]), 1, r1["reasons"])
        self.assertTrue(r1["reasons"][0].startswith("landing not proven: T1: landing commit %s" % side),
                        r1["reasons"])

    def test_failed_record_at_another_revision_does_not_block_a_pass_at_the_candidate(self):
        fx = self.landed_fixture()
        plan = write_plan(fx["repo"], graph(
            task("T1", status="verified", traces_to=["R1"], branch="feat", base_sha=fx["base"],
                 tip_sha=fx["tip"], review=review(fx["tip"]),
                 verifications=[cli_record(fx["base"], result="fail"),
                                cli_record(fx["landing"], result="pass")]),
            candidate_sha=fx["landing"],
        ))
        self.write_reqs("- R1: other revision failed\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        self.assertEqual(by_id(payload)["R1"]["status"], "verified")

    def test_candidate_moved_past_the_landing_is_landed_with_the_proven_at_reason(self):
        fx = self.landed_fixture()
        candidate = self.commit_file(fx["repo"], "later.txt", "later\n", "after landing")
        plan = write_plan(fx["repo"], graph(self.tip_task(fx, "T1"), candidate_sha=candidate))
        self.write_reqs("- R1: moved\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "landed")
        self.assertEqual(r1["commit"], fx["landing"])
        self.assertEqual(r1["reasons"], [
            "T1: proven at %s; not rechecked at the current candidate %s" % (fx["landing"], candidate),
        ])

    def test_tree_identical_revision_with_evidence_proves_the_landing(self):
        fx = self.landed_fixture()
        candidate = self.commit_file(fx["repo"], "later.txt", "later\n", "after landing")
        same = self.same_tree_commit(fx["repo"], fx["base"], fx["landing"])
        plan = write_plan(fx["repo"], graph(
            self.tip_task(fx, "T1", verifications=[cli_record(same)]), candidate_sha=candidate))
        self.write_reqs("- R1: identical tree\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "landed")
        self.assertEqual(r1["commit"], fx["landing"])
        self.assertEqual(r1["reasons"], [
            "T1: proven at %s; not rechecked at the current candidate %s" % (same, candidate),
        ])
        self.assertEqual(r1["evidence"], {"cli_run": 1, "recorded": 0})

    def test_evidence_at_a_non_identical_or_unreadable_revision_does_not_prove_the_landing(self):
        fx = self.landed_fixture()
        other = self.side_commit(fx["repo"], fx["base"])
        for label, revision in (("non-identical", other), ("unreadable", "e" * 40)):
            with self.subTest(label):
                plan = write_plan(fx["repo"], graph(self.tip_task(
                    fx, "T1", verifications=[cli_record(revision)])))
                code, payload = self.status_json(plan)
                self.assertEqual(code, 0)
                r1 = by_id(payload)["R1"]
                self.assertEqual(r1["status"], "unverified")
                self.assertEqual(r1["reasons"], [
                    "T1: no passing verification at landing %s; passing evidence exists only at %s"
                    % (fx["landing"], revision),
                ])
                self.assertIsNone(r1["commit"])

    def test_failing_evidence_at_a_same_tree_revision_does_not_prove_the_landing(self):
        fx = self.landed_fixture()
        candidate = self.commit_file(fx["repo"], "later.txt", "later\n", "after landing")
        same = self.same_tree_commit(fx["repo"], fx["base"], fx["landing"])
        plan = write_plan(fx["repo"], graph(
            self.tip_task(fx, "T1", verifications=[cli_record(same, result="fail")]),
            candidate_sha=candidate))
        self.write_reqs("- R1: failing same tree\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertEqual(len(r1["reasons"]), 1, r1["reasons"])
        self.assertTrue(r1["reasons"][0].startswith(
            "T1: no passing verification at candidate %s; " % candidate), r1["reasons"])
        self.assertNotIn("proven at", r1["reasons"][0])
        self.assertNotIn("passing evidence exists only at", r1["reasons"][0])

    def test_pass_then_later_fail_at_a_same_tree_revision_does_not_prove_the_landing(self):
        fx = self.landed_fixture()
        candidate = self.commit_file(fx["repo"], "later.txt", "later\n", "after landing")
        same = self.same_tree_commit(fx["repo"], fx["base"], fx["landing"])
        plan = write_plan(fx["repo"], graph(
            self.tip_task(fx, "T1", verifications=[cli_record(same, result="pass"),
                                                   cli_record(same, result="fail")]),
            candidate_sha=candidate))
        self.write_reqs("- R1: pass then fail\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertTrue(r1["reasons"][0].startswith(
            "T1: no passing verification at candidate %s; " % candidate), r1["reasons"])
        self.assertNotIn("proven at", r1["reasons"][0])
        self.assertNotIn("passing evidence exists only at", r1["reasons"][0])

    def test_same_tree_revision_whose_pass_misses_a_criterion_does_not_prove_the_landing(self):
        fx = self.landed_fixture()
        candidate = self.commit_file(fx["repo"], "later.txt", "later\n", "after landing")
        same = self.same_tree_commit(fx["repo"], fx["base"], fx["landing"])
        plan = write_plan(fx["repo"], graph(
            self.tip_task(fx, "T1", verifications=[cli_record(same, criteria=["AC2"])]),
            candidate_sha=candidate))
        self.write_reqs("- R1: wrong criterion\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertIn("passing evidence exists only at %s" % same, r1["reasons"][0])
        self.assertNotIn("proven at", r1["reasons"][0])

    def test_task_level_fail_at_candidate_blocks_landing_proof(self):
        fx = self.landed_fixture()
        candidate = self.commit_file(fx["repo"], "later.txt", "later\n", "after landing")
        plan = write_plan(fx["repo"], graph(
            self.tip_task(fx, "T1", verifications=[cli_record(fx["landing"]),
                                                   cli_record(candidate, result="fail")]),
            candidate_sha=candidate))
        self.write_reqs("- R1: candidate failed\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertIn("latest verification at candidate %s is fail" % candidate, r1["reasons"][0])
        self.assertIn("passing evidence exists only at %s" % fx["landing"], r1["reasons"][0])
        self.assertNotIn("proven at", r1["reasons"][0])
        self.assertIsNone(r1["commit"])

    def shared_landing_plan(self, fx, record):
        """T1 landed at c3 with its own passing record; candidate c4 is after the landing."""
        g = graph(task("T1", status="done", traces_to=["R1"], branch="t1", base_sha=fx["base"],
                       tip_sha=fx["c1"], review=review(fx["c1"]),
                       verifications=[cli_record(fx["c3"])],
                       landed={"tip_sha": fx["c1"], "landing_sha": fx["c3"]}),
                  candidate_sha=fx["c4"])
        g["candidate_verifications"] = [record]
        return write_plan(fx["repo"], g)

    def shared_candidate_record(self, fx, result, revision=None, **over):
        pol = cand_policy()
        check = dict(pol["checks"][0], origin="policy")
        return shared_record(fx["repo"], pol, check, revision or fx["c4"], [("T1", fx["c1"], fx["c1"])],
                             {"T1": ["AC1"]}, cv_id="cv-1", result=result, **over)

    def test_shared_fail_at_candidate_blocks_landing_proof(self):
        fx = self.shared_fixture()
        fx["c4"] = self.commit_file(fx["repo"], "src/t4.txt", "four\n", "after landing")
        plan = self.shared_landing_plan(fx, self.shared_candidate_record(fx, "fail"))
        self.write_reqs("- R1: shared fail\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertIn("shared check cand failed at candidate %s (shared run cv-1)" % fx["c4"], r1["reasons"][0])
        self.assertIn("passing evidence exists only at %s" % fx["c3"], r1["reasons"][0])
        self.assertNotIn("proven at", r1["reasons"][0])
        self.assertIsNone(r1["commit"])

    def test_shared_timeout_at_candidate_blocks_landing_proof(self):
        fx = self.shared_fixture()
        fx["c4"] = self.commit_file(fx["repo"], "src/t4.txt", "four\n", "after landing")
        # A timed-out run is recorded as a fail: validate rejects a pass that timed out.
        record = self.shared_candidate_record(fx, "fail", timed_out=True, exit_code=None)
        plan = self.shared_landing_plan(fx, record)
        self.write_reqs("- R1: shared timeout\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified", r1["reasons"])
        self.assertIn("shared check cand timed out at candidate %s (shared run cv-1)" % fx["c4"],
                      r1["reasons"][0])
        self.assertNotIn("proven at", r1["reasons"][0])

    def test_malformed_candidate_sha_blocks_landing_proof(self):
        fx = self.landed_fixture()
        plan = write_plan(fx["repo"], graph(self.tip_task(fx, "T1"), candidate_sha="abc123"))
        self.write_reqs("- R1: malformed candidate\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertIn("candidate_sha 'abc123' is not a full 40-hex SHA", r1["reasons"][0])
        self.assertIn("passing evidence exists only at %s" % fx["landing"], r1["reasons"][0])
        self.assertNotIn("proven at", r1["reasons"][0])

    def test_landed_through_landing_counts_its_evidence_in_text_and_json(self):
        fx = self.landed_fixture()
        candidate = self.commit_file(fx["repo"], "later.txt", "later\n", "after landing")
        plan = write_plan(fx["repo"], graph(self.tip_task(fx, "T1"), candidate_sha=candidate))
        self.write_reqs("- R1: landed at the landing\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "landed")
        self.assertEqual(r1["commit"], fx["landing"])
        self.assertEqual(r1["reasons"], [
            "T1: proven at %s; not rechecked at the current candidate %s" % (fx["landing"], candidate),
        ])
        self.assertEqual(r1["evidence"], {"cli_run": 1, "recorded": 0})
        code, out = run_cli("--plan", plan, "requirements")
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"(?m)^R1\s+-\s+landed\s+T1 done\s+\S+\s+%s\s+1 passing \(1 cli-run\)$"
                         % fx["landing"][:7])

    def test_passing_revision_with_the_landing_tree_is_blocked_by_a_later_fail_at_the_landing(self):
        fx = self.landed_fixture()
        same = self.same_tree_commit(fx["repo"], fx["base"], fx["landing"])
        candidate = self.commit_file(fx["repo"], "later.txt", "later\n", "after landing")
        plan = write_plan(fx["repo"], graph(
            self.tip_task(fx, "T1", verifications=[cli_record(same), cli_record(fx["landing"]),
                                                   cli_record(fx["landing"], result="fail")]),
            candidate_sha=candidate))
        self.write_reqs("- R1: landing fails later\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified", r1)
        self.assertIn("latest verification at landing %s is fail" % fx["landing"], r1["reasons"][0])
        self.assertIn("passing evidence exists only at %s" % same, r1["reasons"][0])
        self.assertNotIn("proven at", r1["reasons"][0])
        self.assertIsNone(r1["commit"])

    def test_a_failing_revision_with_the_landing_tree_blocks_a_passing_one(self):
        fx = self.landed_fixture()
        passing = self.same_tree_commit(fx["repo"], fx["base"], fx["landing"])
        failing = self.same_tree_commit(fx["repo"], fx["base"], fx["landing"], "another same content")
        plan = write_plan(fx["repo"], graph(self.tip_task(
            fx, "T1", verifications=[cli_record(passing), cli_record(failing, result="fail")])))
        self.write_reqs("- R1: same tree fails\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified", r1)
        self.assertIn("latest verification at %s (same tree as the landing) is fail" % failing,
                      r1["reasons"][0])
        self.assertIn("passing evidence exists only at %s" % passing, r1["reasons"][0])
        self.assertNotIn("proven at", r1["reasons"][0])

    def test_squash_landing_with_a_later_fail_blocks_the_tip_evidence(self):
        fx = self.landed_fixture()
        squash = self.same_tree_commit(fx["repo"], fx["base"], fx["tip"], "squash landing")
        plan = write_plan(fx["repo"], graph(self.tip_task(
            fx, "T1", landed={"tip_sha": fx["tip"], "landing_sha": squash},
            verifications=[cli_record(fx["tip"]), cli_record(squash, result="fail")])))
        self.write_reqs("- R1: squash fails later\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified", r1)
        self.assertIn("latest verification at landing %s is fail" % squash, r1["reasons"][0])
        self.assertIn("passing evidence exists only at %s" % fx["tip"], r1["reasons"][0])
        self.assertNotIn("proven at", r1["reasons"][0])

    def test_shared_fail_at_the_landing_blocks_the_landing_proof(self):
        fx = self.shared_fixture()
        fx["c4"] = self.commit_file(fx["repo"], "src/t4.txt", "four\n", "after landing")
        record = self.shared_candidate_record(fx, "fail", revision=fx["c3"])
        plan = self.shared_landing_plan(fx, record)
        self.write_reqs("- R1: shared fail at landing\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified", r1)
        self.assertIn("shared check cand failed at landing %s (shared run cv-1)" % fx["c3"],
                      r1["reasons"][0])
        self.assertNotIn("proven at", r1["reasons"][0])

    def test_a_shared_fail_at_a_same_tree_revision_known_only_through_a_shared_decision_blocks(self):
        fx = self.shared_fixture()
        fx["c4"] = self.commit_file(fx["repo"], "src/t4.txt", "four\n", "after landing")
        same = self.same_tree_commit(fx["repo"], fx["c2"], fx["c3"], "shared same tree")
        # A usable shared pass at the landing proves T1 there; the failing shared
        # run at `same` is known only through candidate_verifications (no task
        # record at `same`) but carries the landing's tree, so it must block.
        fail_record = self.shared_candidate_record(fx, "fail", revision=same)
        fail_record["id"] = "cv-2"
        records = [self.shared_candidate_record(fx, "pass", revision=fx["c3"]), fail_record]
        g = graph(task("T1", status="done", traces_to=["R1"], branch="t1", base_sha=fx["base"],
                       tip_sha=fx["c1"], review=review(fx["c1"]),
                       verifications=[cli_record(fx["c3"])],
                       landed={"tip_sha": fx["c1"], "landing_sha": fx["c3"]}),
                  candidate_sha=fx["c4"])
        g["candidate_verifications"] = records
        plan = write_plan(fx["repo"], g)
        self.write_reqs("- R1: shared same-tree fail\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified", r1)
        self.assertIn("shared check cand failed at %s (same tree as the landing) (shared run cv-2)" % same,
                      r1["reasons"][0])
        self.assertNotIn("proven at", r1["reasons"][0])
        self.assertIsNone(r1["commit"])

    def test_a_fail_followed_by_a_pass_at_the_same_revision_counts_as_a_pass(self):
        fx = self.landed_fixture()
        same = self.same_tree_commit(fx["repo"], fx["base"], fx["landing"])
        plan = write_plan(fx["repo"], graph(self.tip_task(
            fx, "T1", verifications=[cli_record(same, result="fail"), cli_record(same)])))
        self.write_reqs("- R1: fail then pass\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "landed", r1)
        self.assertEqual(r1["commit"], fx["landing"])
        self.assertEqual(r1["reasons"], [])
        self.assertEqual(r1["evidence"], {"cli_run": 1, "recorded": 0})

    def test_candidate_that_is_not_a_commit_in_the_repository_blocks(self):
        fx = self.landed_fixture()
        missing = "d" * 40
        plan = write_plan(fx["repo"], graph(self.tip_task(fx, "T1"), candidate_sha=missing))
        self.write_reqs("- R1: missing candidate\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified", r1)
        self.assertIn("candidate_sha %s is not a commit in the repository" % missing, r1["reasons"][0])
        self.assertIn("passing evidence exists only at %s" % fx["landing"], r1["reasons"][0])
        self.assertNotIn("proven at", r1["reasons"][0])

    def test_a_fail_at_the_landing_does_not_block_route_1_when_the_candidate_passes(self):
        fx = self.landed_fixture()
        candidate = self.same_tree_commit(fx["repo"], fx["landing"], fx["landing"], "candidate, same tree")
        plan = write_plan(fx["repo"], graph(self.tip_task(
            fx, "T1", verifications=[cli_record(candidate), cli_record(fx["landing"], result="fail")]),
            candidate_sha=candidate))
        self.write_reqs("- R1: candidate passes\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "landed", r1)
        self.assertEqual(r1["commit"], fx["landing"])
        self.assertEqual(r1["reasons"], [])
        self.assertEqual(r1["evidence"], {"cli_run": 1, "recorded": 0})

    def test_later_unreviewed_commit_in_the_landed_tip_is_not_landed(self):
        repo = self.make_repo()
        base = git(repo, "rev-parse", "HEAD")
        git(repo, "checkout", "-q", "-b", "feat")
        reviewed = self.commit_file(repo, "feat.txt", "reviewed\n", "reviewed work")
        later = self.commit_file(repo, "later.txt", "unreviewed\n", "later commit")
        git(repo, "checkout", "-q", "main")
        git(repo, "merge", "-q", "--no-ff", "-m", "merge feat", "feat")
        landing = git(repo, "rev-parse", "HEAD")
        plan = write_plan(repo, graph(task(
            "T1", status="done", traces_to=["R1"], branch="feat", base_sha=base, tip_sha=later,
            review=review(reviewed), verifications=[cli_record(landing)],
            landed={"tip_sha": later, "landing_sha": landing}), candidate_sha=landing))
        self.write_reqs("- R1: unreviewed tip\n", directory=repo)
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertNotEqual(r1["status"], "landed")
        self.assertEqual(r1["status"], "unverified")
        self.assertTrue(r1["reasons"][0].startswith(
            "T1: review is of %s but the task tip is %s" % (reviewed, later)), r1["reasons"])

    def test_review_of_another_commit_than_the_verified_task_tip_is_unverified(self):
        fx = self.landed_fixture()
        plan = write_plan(fx["repo"], graph(
            task("T1", status="verified", traces_to=["R1"], branch="feat", base_sha=fx["base"],
                 tip_sha=fx["tip"], review=review(fx["base"]),
                 verifications=[cli_record(fx["landing"])]),
            candidate_sha=fx["landing"],
        ))
        self.write_reqs("- R1: wrong review\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertEqual(r1["reasons"][0],
                         "T1: review is of %s but the task tip is %s" % (fx["base"], fx["tip"]))

    def test_verified_without_a_repo_says_containment_is_not_checked(self):
        plan = write_plan(self.dir, graph(task("T1", status="verified", review=review(FAKE_TIP),
                                              tip_sha=FAKE_TIP, verifications=[cli_record(FAKE_TIP)]),
                                          candidate_sha=FAKE_TIP))
        self.write_reqs("- R1: no repo\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        self.assertEqual(by_id(payload)["R1"]["reasons"], [
            "T1 is verified but not done",
            "review containment not checked: no git repository",
        ])

    def test_criteria_are_the_sorted_unique_names_of_the_tasks(self):
        plan = write_plan(self.dir, graph(
            task("T1", traces_to=["R1"], acceptance_criteria=["AC2", "AC1"]),
            task("T2", traces_to=["R1"], acceptance_criteria=["AC1", "AC3"]),
        ))
        self.write_reqs("- R1: criteria\n- R2: none\n")
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        rows = by_id(payload)
        self.assertEqual(rows["R1"]["criteria"], ["AC1", "AC2", "AC3"])
        self.assertEqual(rows["R2"]["criteria"], [])
        code, out = run_cli("--plan", plan, "requirements")
        self.assertEqual(code, 0, out)
        self.assertRegex(out, r"(?m)^R1\s+-\s+not started\s+T1 ready, T2 ready\s+AC1, AC2, AC3\s+-\s+none$")
        self.assertRegex(out, r"(?m)^R2\s+-\s+not started\s+-\s+-\s+-\s+none$")

    def test_missing_requirements_module_is_a_one_line_error(self):
        plan = write_plan(self.dir, graph(task("T1")))
        with mock.patch.dict(sys.modules, {"requirements": None}):
            code, out = run_cli("--plan", plan, "requirements")
            self.assertEqual(code, 1)
            self.assertEqual(out.count("\n"), 1, out)
            self.assertTrue(out.startswith("error: requirements command needs requirements.py"), out)
            code, out = run_cli("--plan", plan, "requirements", "--json")
            self.assertEqual(code, 1)
            payload = json.loads(out)
            self.assertIsNone(payload["summary"])
            self.assertEqual(payload["requirements"], [])
            self.assertEqual(len(payload["errors"]), 1)

    def shared_fixture(self):
        """main: base (policy and REQUIREMENTS.md committed), c1 = T1's work, c2 = T2's work,
        c3 = the candidate. Branches t1 at c1 and t2 at c2; both landed at c3."""
        repo = self.make_repo()
        os.makedirs(os.path.join(repo, ".jstack"))
        write_text(os.path.join(repo, ".jstack", "quality.json"), json.dumps(cand_policy(), indent=2))
        write_text(os.path.join(repo, "REQUIREMENTS.md"), "- R1: shared\n")
        base = git(repo, "rev-parse", "HEAD")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "policy")
        base = git(repo, "rev-parse", "HEAD")
        c1 = self.commit_file(repo, "src/t1.txt", "one\n", "T1 work")
        git(repo, "branch", "t1", c1)
        c2 = self.commit_file(repo, "src/t2.txt", "two\n", "T2 work")
        git(repo, "branch", "t2", c2)
        c3 = self.commit_file(repo, "src/t3.txt", "three\n", "candidate")
        return {"repo": repo, "base": base, "c1": c1, "c2": c2, "c3": c3}

    def shared_plan(self, fx, records):
        tasks = [
            task("T1", status="done", traces_to=["R1"], branch="t1", base_sha=fx["base"],
                 tip_sha=fx["c1"], review=review(fx["c1"]), verifications=[],
                 landed={"tip_sha": fx["c1"], "landing_sha": fx["c3"]}),
            task("T2", status="done", traces_to=["R1"], branch="t2", base_sha=fx["base"],
                 tip_sha=fx["c2"], review=review(fx["c2"]), verifications=[],
                 landed={"tip_sha": fx["c2"], "landing_sha": fx["c3"]}),
        ]
        g = graph(*tasks, candidate_sha=fx["c3"])
        g["candidate_verifications"] = records
        return write_plan(fx["repo"], g)

    def shared_record_for(self, fx, revision=None, result="pass", cv_id="cv-1", covers=None,
                          criteria=("AC1",)):
        pol = cand_policy()
        check = dict(pol["checks"][0], origin="policy")
        expected = [("T1", fx["c1"], fx["c1"]), ("T2", fx["c2"], fx["c2"])]
        covers = covers if covers is not None else {"T1": list(criteria), "T2": list(criteria)}
        return shared_record(fx["repo"], pol, check, revision or fx["c3"], expected, covers,
                             cv_id=cv_id, result=result)

    def test_shared_pass_covering_both_tasks_lands_the_requirement(self):
        fx = self.shared_fixture()
        plan = self.shared_plan(fx, [self.shared_record_for(fx)])
        self.write_reqs("- R1: shared\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "landed", r1)
        self.assertEqual(r1["commit"], fx["c3"])
        self.assertEqual(r1["evidence"], {"cli_run": 2, "recorded": 0})

    def test_shared_pass_then_later_fail_for_the_same_check_is_unverified(self):
        fx = self.shared_fixture()
        plan = self.shared_plan(fx, [
            self.shared_record_for(fx, cv_id="cv-1"),
            self.shared_record_for(fx, result="fail", cv_id="cv-2"),
        ])
        self.write_reqs("- R1: shared\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertEqual(r1["evidence"], {"cli_run": 0, "recorded": 0})
        self.assertTrue(any(reason.startswith("T1:") for reason in r1["reasons"]), r1["reasons"])
        self.assertTrue(any(reason.startswith("T2:") for reason in r1["reasons"]), r1["reasons"])

    def test_shared_pass_covering_only_t1_leaves_t2_unverified(self):
        fx = self.shared_fixture()
        plan = self.shared_plan(fx, [self.shared_record_for(
            fx, covers={"T1": ["AC1"]})])
        self.write_reqs("- R1: shared\n", directory=fx["repo"])
        code, payload = self.status_json(plan)
        self.assertEqual(code, 0)
        r1 = by_id(payload)["R1"]
        self.assertEqual(r1["status"], "unverified")
        self.assertEqual(len(r1["reasons"]), 1, r1["reasons"])
        self.assertTrue(r1["reasons"][0].startswith("T2: "), r1["reasons"])

    def test_shared_pass_at_a_stale_revision_or_with_wrong_criteria_is_unverified(self):
        fx = self.shared_fixture()
        cases = {
            "stale revision": [self.shared_record_for(fx, revision=fx["c2"])],
            "wrong criteria": [self.shared_record_for(fx, criteria=("AC2",))],
        }
        for label, records in cases.items():
            with self.subTest(label):
                plan = self.shared_plan(fx, records)
                self.write_reqs("- R1: shared\n", directory=fx["repo"])
                code, payload = self.status_json(plan)
                self.assertEqual(code, 0)
                r1 = by_id(payload)["R1"]
                self.assertEqual(r1["status"], "unverified", r1)
                self.assertEqual(r1["evidence"], {"cli_run": 0, "recorded": 0})



if __name__ == "__main__":
    unittest.main()
