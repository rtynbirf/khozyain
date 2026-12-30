#!/usr/bin/env python3
"""Тесты критерий-гейта (tools/criterion_gate.py) — без сети, на фикстурах.

Запуск из корня репозитория:
    python3 -m unittest tests.test_criterion_gate -v
или напрямую:
    python3 tests/test_criterion_gate.py

Сеть не используется: GitHubClient получает FakeTransport с маршрутами.
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import criterion_gate as gate  # noqa: E402

REPO = "octo/fixtures"
SHA = "a" * 40
BASE = "b" * 40
MERGE_SHA = "c" * 40
API = "https://api.github.com"
SIGNATURE = gate.LAW_SIGNATURE


class FakeTransport:
    """Маршруты (method, подстрока пути, статус, JSON) проверяются по порядку."""

    def __init__(self, routes: list[tuple[str, str, int, Any]],
                 consume: bool = False):
        self.routes = list(routes)
        self.consume = consume
        self.calls: list[tuple[str, str, bytes | None]] = []

    def __call__(self, method: str, url: str, headers: dict, body):
        path = url.split("?", 1)[0].replace(API, "")
        self.calls.append((method, path, body))
        for index, route in enumerate(self.routes):
            route_method, needle, status, payload = route
            if route_method == method and needle in path:
                if self.consume:
                    self.routes.pop(index)
                return status, {}, json.dumps(payload).encode("utf-8")
        return 404, {}, json.dumps({"message": f"нет маршрута: {method} {path}"}).encode()


def pr_fixture(**overrides: Any) -> dict[str, Any]:
    pr = {
        "number": 7,
        "state": "open",
        "draft": False,
        "mergeable": True,
        "mergeable_state": "clean",
        "head": {"sha": SHA, "ref": "feature/x"},
        "base": {"sha": BASE, "ref": "main"},
        "additions": 12,
        "deletions": 3,
        "changed_files": 2,
        "title": "fixture",
        "html_url": f"{API.replace('api.', 'github.com')}/{REPO}/pull/7",
    }
    pr.update(overrides)
    return pr


def check_run(name: str, status: str = "completed",
              conclusion: str | None = "success") -> dict[str, Any]:
    return {"name": name, "status": status, "conclusion": conclusion,
            "html_url": "https://github.com/octo/fixtures/actions/runs/1"}


def file_entry(name: str, additions: int = 1, deletions: int = 0,
               status: str = "modified",
               previous_filename: str | None = None) -> dict[str, Any]:
    entry = {"filename": name, "additions": additions, "deletions": deletions,
             "status": status}
    if previous_filename:
        entry["previous_filename"] = previous_filename
    return entry


class GateHarness(unittest.TestCase):
    """Прогон гейта с подменным транспортом, манифестом и журналом."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.ledger = self.root / "criterion_ledger.jsonl"
        self.manifest_path = self.root / "manifest.json"

    def write_manifest(self, **manifest: Any) -> str:
        data = {"schema_version": 1}
        data.update(manifest)
        self.manifest_path.write_text(json.dumps(data), encoding="utf-8")
        return str(self.manifest_path)

    def run_gate(self, transport: FakeTransport, *extra: str,
                 manifest: str | None = None,
                 review_note: str = "дифф прочитан: делает заявленное, секретов нет") -> dict:
        if manifest is None:
            manifest = self.write_manifest(review_note=review_note)
        client = gate.GitHubClient(transport=transport, sleep=lambda _: None)
        argv = ["--repo", REPO, "--pr", "7", "--manifest", manifest,
                "--ledger", str(self.ledger), *extra]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = gate.run(argv, client=client)
        report = json.loads(out.getvalue()) if out.getvalue().strip() else None
        return {"code": code, "report": report, "stdout": out.getvalue(),
                "stderr": err.getvalue(),
                "calls": transport.calls,
                "ledger": ([json.loads(line) for line
                            in self.ledger.read_text(encoding="utf-8").splitlines()]
                           if self.ledger.exists() else [])}

    def default_routes(self, pr=None, runs=None, files=None,
                       merge_status=200, merge_payload=None) -> FakeTransport:
        pr = pr_fixture() if pr is None else pr
        runs = [check_run("tests"), check_run("protocol / verify")] if runs is None else runs
        files = [file_entry("src/kernel.py", 10, 2),
                 file_entry("tests/test_kernel.py", 2, 1)] if files is None else files
        return FakeTransport([
            ("GET", f"/repos/{REPO}/pulls/7/files", 200, files),
            ("GET", f"/repos/{REPO}/commits/{SHA}/check-runs", 200,
             {"total_count": len(runs), "check_runs": runs}),
            ("GET", f"/repos/{REPO}/pulls/7", 200, pr),
            ("PUT", f"/repos/{REPO}/pulls/7/merge", merge_status,
             merge_payload if merge_payload is not None else
             {"merged": True, "sha": MERGE_SHA, "message": "merged"}),
            ("POST", f"/repos/{REPO}/issues/7/comments", 201,
             {"html_url": "https://github.com/octo/fixtures/issues/7#comment"}),
        ])

    def merge_call(self, result: dict) -> tuple[str, str, bytes | None] | None:
        return next((c for c in result["calls"] if c[0] == "PUT"), None)

    def comment_call(self, result: dict) -> tuple[str, str, bytes | None] | None:
        return next((c for c in result["calls"] if c[0] == "POST"), None)


class TestVerdicts(GateHarness):

    def test_all_green_pass_and_merges(self):
        """(a) всё зелёное → PASS + merge вызван с точным head SHA."""
        result = self.run_gate(self.default_routes(), "--merge", "--comment")
        self.assertEqual(result["code"], 0)
        report = result["report"]
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["criteria_verdict"], "PASS")
        self.assertTrue(report["merged"])
        self.assertEqual(report["action"], "merged")
        self.assertEqual(report["merge_sha"], MERGE_SHA)
        merge = self.merge_call(result)
        self.assertIsNotNone(merge, "merge не вызван при PASS")
        body = json.loads(merge[2])
        self.assertEqual(body["sha"], SHA, "merge должен фиксировать head SHA")
        self.assertEqual(body["merge_method"], "merge")
        entry = result["ledger"][-1]
        self.assertEqual(entry["verdict"], "PASS")
        self.assertTrue(entry["merged"])
        self.assertEqual(entry["head_sha"], SHA)
        self.assertTrue(all(c["pass"] for c in entry["checks"]))
        self.assertTrue(all(c["evidence_url"] for c in entry["checks"]))

    def test_red_check_fails_and_blocks_merge(self):
        """(b) красный check → FAIL, merge не вызывается."""
        runs = [check_run("tests", conclusion="failure"), check_run("strazh")]
        result = self.run_gate(self.default_routes(runs=runs), "--merge")
        self.assertEqual(result["code"], 1)
        self.assertEqual(result["report"]["verdict"], "FAIL")
        self.assertFalse(result["report"]["merged"])
        self.assertIsNone(self.merge_call(result), "merge не должен вызываться при FAIL")
        entry = result["ledger"][-1]
        self.assertEqual(entry["verdict"], "FAIL")
        self.assertFalse(entry["merged"])
        statuses = {c["name"]: c["status"] for c in result["report"]["criteria"]}
        self.assertEqual(statuses["checks_green_exact_head"], "FAIL")

    def test_pr_404_unknown(self):
        """(c) 404 на PR → UNKNOWN всего гейта, журнал записан."""
        transport = FakeTransport([("GET", f"/repos/{REPO}/pulls/7", 404,
                                    {"message": "Not Found"})])
        result = self.run_gate(transport, "--merge")
        self.assertEqual(result["code"], 2)
        report = result["report"]
        self.assertEqual(report["verdict"], "UNKNOWN")
        self.assertFalse(report["merged"])
        self.assertIsNone(self.merge_call(result))
        self.assertEqual(len(result["ledger"]), 1)
        self.assertEqual(result["ledger"][0]["verdict"], "UNKNOWN")
        self.assertIn("PR недоступен", result["ledger"][0]["note"])

    def test_protected_path_fails(self):
        """(d) защищённый путь в диффе → FAIL (полный путь, имя файла, ренейм)."""
        cases = [
            [file_entry(".github/workflows/ci.yml")],
            [file_entry("dm/state.jsonl")],
            [file_entry("docs/law.md", previous_filename="AGENTS.md")],
            [file_entry("PRODUCTION_PIPELINE.json")],
        ]
        for files in cases:
            with self.subTest(files=files):
                pr = pr_fixture(changed_files=len(files))
                result = self.run_gate(self.default_routes(files=files, pr=pr),
                                       "--merge")
                self.assertEqual(result["code"], 1, files)
                self.assertEqual(result["report"]["verdict"], "FAIL")
                statuses = {c["name"]: c["status"] for c in result["report"]["criteria"]}
                self.assertEqual(statuses["no_protected_paths"], "FAIL")
                self.assertIsNone(self.merge_call(result))

    def test_merge_403_blocked_protection(self):
        """(e) 403 на merge → BLOCKED_PROTECTION: записан, ошибкой не считается."""
        transport = self.default_routes(merge_status=403, merge_payload={
            "message": "At least 1 approving review is required by reviewers "
                       "with write access"})
        result = self.run_gate(transport, "--merge")
        self.assertEqual(result["code"], 0, "BLOCKED_PROTECTION — честный исход")
        report = result["report"]
        self.assertEqual(report["verdict"], "BLOCKED_PROTECTION")
        self.assertEqual(report["criteria_verdict"], "PASS")
        self.assertFalse(report["merged"])
        self.assertEqual(report["action"], "merge_blocked_protection")
        entry = result["ledger"][-1]
        self.assertEqual(entry["verdict"], "BLOCKED_PROTECTION")
        self.assertFalse(entry["merged"])
        self.assertIn("approving review", report["merge_message"])

    def test_merge_405_blocked_protection(self):
        transport = self.default_routes(merge_status=405, merge_payload={
            "message": "Pull Request is not mergeable"})
        result = self.run_gate(transport, "--merge")
        self.assertEqual(result["code"], 0)
        self.assertEqual(result["report"]["verdict"], "BLOCKED_PROTECTION")

    def test_in_progress_check_unknown(self):
        """Незавершённый прогон → UNKNOWN всего гейта, merge не вызывается."""
        runs = [check_run("tests", status="in_progress", conclusion=None),
                check_run("strazh")]
        result = self.run_gate(self.default_routes(runs=runs), "--merge")
        self.assertEqual(result["code"], 2)
        self.assertEqual(result["report"]["verdict"], "UNKNOWN")
        self.assertIsNone(self.merge_call(result))
        statuses = {c["name"]: c["status"] for c in result["report"]["criteria"]}
        self.assertEqual(statuses["checks_green_exact_head"], "UNKNOWN")

    def test_no_check_runs_unknown_by_default(self):
        result = self.run_gate(self.default_routes(runs=[]), "--merge")
        self.assertEqual(result["code"], 2)
        statuses = {c["name"]: c["status"] for c in result["report"]["criteria"]}
        self.assertEqual(statuses["checks_green_exact_head"], "UNKNOWN")

    def test_no_check_runs_pass_when_manifest_allows(self):
        manifest = self.write_manifest(review_note="ок",
                                       require_at_least_one_check=False)
        result = self.run_gate(self.default_routes(runs=[]), "--merge",
                               manifest=manifest)
        self.assertEqual(result["code"], 0)
        self.assertEqual(result["report"]["verdict"], "PASS")
        self.assertTrue(result["report"]["merged"])

    def test_diff_bounds_exceeded_fails(self):
        files = [file_entry(f"src/file_{i}.py", 10, 5) for i in range(31)]
        result = self.run_gate(self.default_routes(
            files=files, pr=pr_fixture(changed_files=31, additions=310,
                                       deletions=155)), "--merge")
        self.assertEqual(result["code"], 1)
        statuses = {c["name"]: c["status"] for c in result["report"]["criteria"]}
        self.assertEqual(statuses["diff_bounds"], "FAIL")
        self.assertIsNone(self.merge_call(result))

    def test_declared_files_mismatch_unknown(self):
        """API объявляет больше файлов, чем прочитано → границы не проверяемы."""
        result = self.run_gate(self.default_routes(
            pr=pr_fixture(changed_files=5)), "--merge")
        self.assertEqual(result["code"], 2)
        statuses = {c["name"]: c["status"] for c in result["report"]["criteria"]}
        self.assertEqual(statuses["diff_bounds"], "UNKNOWN")


class TestMergeability(GateHarness):

    def test_blocked_state_passes_criterion_but_protection_records(self):
        """mergeable_state=blocked — защита ветки, не свойство PR: критерий PASS,
        слияние вскрывает защиту → BLOCKED_PROTECTION."""
        pr = pr_fixture(mergeable_state="blocked")
        transport = self.default_routes(pr=pr, merge_status=403, merge_payload={
            "message": "At least 1 approving review is required"})
        result = self.run_gate(transport, "--merge")
        self.assertEqual(result["code"], 0)
        report = result["report"]
        self.assertEqual(report["criteria_verdict"], "PASS")
        self.assertEqual(report["verdict"], "BLOCKED_PROTECTION")
        criterion = next(c for c in report["criteria"]
                         if c["name"] == "pr_open_mergeable")
        self.assertEqual(criterion["status"], "PASS")

    def test_unstable_state_fails(self):
        result = self.run_gate(self.default_routes(
            pr=pr_fixture(mergeable_state="unstable")))
        self.assertEqual(result["code"], 1)
        criterion = next(c for c in result["report"]["criteria"]
                         if c["name"] == "pr_open_mergeable")
        self.assertEqual(criterion["status"], "FAIL")

    def test_conflicts_fail(self):
        result = self.run_gate(self.default_routes(
            pr=pr_fixture(mergeable=False, mergeable_state="dirty")))
        self.assertEqual(result["code"], 1)
        self.assertEqual(result["report"]["verdict"], "FAIL")

    def test_closed_pr_fails(self):
        result = self.run_gate(self.default_routes(pr=pr_fixture(state="closed")))
        self.assertEqual(result["code"], 1)

    def test_draft_pr_fails(self):
        result = self.run_gate(self.default_routes(pr=pr_fixture(draft=True)))
        self.assertEqual(result["code"], 1)

    def test_mergeable_null_then_computed(self):
        """mergeable=None (гонка вычисления) → повторный запрос решает исход."""
        pr_null = pr_fixture(mergeable=None, mergeable_state="unknown")
        pr_ok = pr_fixture(changed_files=1, additions=10, deletions=2)
        transport = FakeTransport([
            ("GET", f"/repos/{REPO}/pulls/7", 200, pr_null),   # первый ответ
            ("GET", f"/repos/{REPO}/pulls/7", 200, pr_ok),     # повтор
            ("GET", f"/repos/{REPO}/pulls/7/files", 200,
             [file_entry("src/kernel.py", 10, 2)]),
            ("GET", f"/repos/{REPO}/commits/{SHA}/check-runs", 200,
             {"total_count": 1, "check_runs": [check_run("tests")]}),
            ("PUT", f"/repos/{REPO}/pulls/7/merge", 200,
             {"merged": True, "sha": MERGE_SHA}),
        ], consume=True)
        result = self.run_gate(transport, "--merge")
        self.assertEqual(result["code"], 0)
        self.assertEqual(result["report"]["verdict"], "PASS")

    def test_merge_409_race_unknown(self):
        transport = self.default_routes(merge_status=409, merge_payload={
            "message": "Head branch was modified"})
        result = self.run_gate(transport, "--merge")
        self.assertEqual(result["code"], 2)
        self.assertEqual(result["report"]["verdict"], "UNKNOWN")
        self.assertEqual(result["report"]["action"], "merge_race")


class TestReviewNote(GateHarness):

    def test_merge_without_review_note_refused(self):
        """--merge без review_note → FAIL, merge не вызывается."""
        manifest = self.write_manifest()  # без review_note
        result = self.run_gate(self.default_routes(), "--merge", manifest=manifest)
        self.assertEqual(result["code"], 1)
        self.assertEqual(result["report"]["verdict"], "FAIL")
        self.assertIsNone(self.merge_call(result))
        criterion = next(c for c in result["report"]["criteria"]
                         if c["name"] == "code_review_read")
        self.assertEqual(criterion["status"], "FAIL")

    def test_report_without_review_note_unknown(self):
        manifest = self.write_manifest()
        result = self.run_gate(self.default_routes(), manifest=manifest)
        self.assertEqual(result["code"], 2)
        self.assertEqual(result["report"]["verdict"], "UNKNOWN")
        criterion = next(c for c in result["report"]["criteria"]
                         if c["name"] == "code_review_read")
        self.assertEqual(criterion["status"], "UNKNOWN")


class TestComment(GateHarness):

    def test_comment_contains_table_runs_and_signature(self):
        result = self.run_gate(self.default_routes(), "--comment")
        comment = self.comment_call(result)
        self.assertIsNotNone(comment)
        body = json.loads(comment[2])["body"]
        for fragment in ("Критерий-гейт", "| Критерий | Статус | Детали |",
                         "pr_open_mergeable", "checks_green_exact_head",
                         "no_protected_paths", "diff_bounds", "code_review_read",
                         "tests (success)", "actions/runs/1", SIGNATURE):
            self.assertIn(fragment, body)
        self.assertIn("Ревью диффа", body)

    def test_comment_after_blocked_protection_names_outcome(self):
        transport = self.default_routes(merge_status=403, merge_payload={
            "message": "At least 1 approving review is required"})
        result = self.run_gate(transport, "--merge", "--comment")
        body = json.loads(self.comment_call(result)[2])["body"]
        self.assertIn("BLOCKED_PROTECTION", body)
        self.assertIn("## Критерий-гейт: BLOCKED_PROTECTION", body)
        self.assertTrue(result["report"]["comment_posted"])


class TestManifestAndLedger(GateHarness):

    def test_manifest_overrides_protected_paths(self):
        manifest = self.write_manifest(review_note="ок",
                                       protected_paths=["*.jsonl"])
        files = [file_entry(".github/workflows/ci.yml")]
        pr = pr_fixture(changed_files=1, additions=1)
        result = self.run_gate(self.default_routes(files=files, pr=pr),
                               manifest=manifest)
        statuses = {c["name"]: c["status"] for c in result["report"]["criteria"]}
        self.assertEqual(statuses["no_protected_paths"], "PASS")

    def test_unknown_manifest_key_rejected(self):
        manifest = self.write_manifest(bogus_key=1)
        result = self.run_gate(self.default_routes(), manifest=manifest)
        self.assertEqual(result["code"], 3)

    def test_missing_manifest_file_rejected(self):
        argv = ["--repo", REPO, "--pr", "7", "--manifest", "/nonexistent.json",
                "--ledger", str(self.ledger)]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = gate.run(argv, client=gate.GitHubClient(
                transport=self.default_routes(), sleep=lambda _: None))
        self.assertEqual(code, 3)

    def test_bad_repo_argument_rejected(self):
        argv = ["--repo", "not-a-repo", "--pr", "7", "--ledger", str(self.ledger)]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = gate.run(argv, client=gate.GitHubClient(
                transport=self.default_routes(), sleep=lambda _: None))
        self.assertEqual(code, 3)

    def test_ledger_is_append_only(self):
        self.run_gate(self.default_routes())
        self.run_gate(self.default_routes())
        lines = self.ledger.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        first, second = (json.loads(line) for line in lines)
        for entry in (first, second):
            self.assertEqual(
                sorted(entry),
                sorted(["ts", "repo", "pr", "head_sha", "verdict", "checks",
                        "merged", "note", "action", "criteria_verdict", "gate"]))
            self.assertEqual(entry["repo"], REPO)
            self.assertEqual(entry["pr"], 7)

    def test_note_argument_lands_in_ledger(self):
        result = self.run_gate(self.default_routes(), "--note",
                               "superseded каноническим №7")
        self.assertIn("superseded каноническим №7", result["ledger"][0]["note"])

    def test_stdout_is_pure_json_stderr_is_table(self):
        result = self.run_gate(self.default_routes())
        json.loads(result["stdout"])  # stdout — один JSON-документ
        self.assertIn("ВЕРДИКТ", result["stderr"])
        self.assertIn("pr_open_mergeable", result["stderr"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
