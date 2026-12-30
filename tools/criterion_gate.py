#!/usr/bin/env python3
"""Критерий-гейт v0.1 — орган слияния по проверяемым критериям.

Закон критерия (2026-12-31, polimat-hub #118 трек B): решение о слиянии PR
принимает не владелец и не автор, а проверяемый критерий. Гейт читает PR,
check-runs на ТОЧНОМ head SHA, дифф и манифест — и выносит вердикт:

  PASS    все критерии выполнены;
  FAIL    нарушен хотя бы один критерий (красный check, защищённый путь,
          выход за границы диффа, закрытый/черновый/конфликтный PR,
          попытка слияния без предъявленного ревью);
  UNKNOWN свидетельств недостаточно: API недоступен, 404, check ещё идёт,
          GitHub не вычислил mergeable, гонка состояний при слиянии.

Критерии (значения по умолчанию переопределяются манифестом --manifest):
  1. pr_open_mergeable       PR open, не черновик, mergeable=true (нет
          конфликтов), mergeable_state=clean. Штат mergeable_state=blocked
          (защита ветки: требуются ревью) НЕ проваливает критерий: защита —
          свойство базовой ветки, а не PR; она вскрывается попыткой слияния
          и честно записывается как BLOCKED_PROTECTION.
  2. checks_green_exact_head все check-runs на ТОЧНОМ head SHA завершены с
          conclusion из allowed_check_conclusions (default: success, skipped).
          Незавершённый прогон = UNKNOWN всего гейта. Ни одного прогона =
          UNKNOWN: зелёное не доказано (require_at_least_one_check).
  3. no_protected_paths      дифф не трогает защищённые пути (default:
          AGENTS.md, .github/**, *.jsonl, REPOSITORY_LAW*,
          PRODUCTION_PIPELINE*); шаблон проверяется по полному пути и по
          имени файла, переименование с защищённого пути тоже ловится.
  4. diff_bounds             additions+deletions <= max_diff_lines (2000),
          файлов <= max_files (30); перечислены все файлы PR.
  5. code_review_read        НЕ автоматизируется: вызывающий агент обязан
          прочитать дифф и предъявить review_note в манифесте. Без
          review_note вердикт целиком UNKNOWN; с --merge и без note — FAIL.

Действия:
  --merge    только при PASS: PUT /repos/{repo}/pulls/{n}/merge с фиксацией
             head SHA. 403/405 от защиты ветки — честный исход
             BLOCKED_PROTECTION: записывается, ошибкой не считается.
             409 (head сдвинулся) — гонка состояний, вердикт UNKNOWN.
  --comment  вердикт-комментарий в PR (русский: таблица критериев, ссылки на
             прогоны, подпись закона критерия).

Журнал: append-only criterion_ledger.jsonl — строка на прогон
  {ts, repo, pr, head_sha, verdict, checks[{name, pass, evidence_url}],
   merged, note} (+action, criteria_verdict, gate для полноты свидетельства).

Выход: JSON-отчёт (stdout), человекочитаемая таблица (stderr).
Коды выхода: 0 — PASS / слияние / BLOCKED_PROTECTION; 1 — FAIL;
2 — UNKNOWN; 3 — ошибка аргументов или манифеста; 4 — неожиданный сбой
слияния.

Python stdlib only.
"""
from __future__ import annotations

import argparse
import copy
import fnmatch
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

GATE_VERSION = "criterion-gate v0.1"
LAW_SIGNATURE = "критерий-гейт v0.1 · автономный такт Z.ai · закон критерия 2026-12-31"
API_BASE = "https://api.github.com"

DEFAULT_MANIFEST: dict[str, Any] = {
    "schema_version": 1,
    "protected_paths": [
        "AGENTS.md",
        ".github/**",
        "*.jsonl",
        "REPOSITORY_LAW*",
        "PRODUCTION_PIPELINE*",
    ],
    "max_diff_lines": 2000,
    "max_files": 30,
    "allowed_check_conclusions": ["success", "skipped"],
    "require_at_least_one_check": True,
    "merge_method": "merge",
    "review_note": "",
}

_MANIFEST_LIST_KEYS = ("protected_paths", "allowed_check_conclusions")
_MANIFEST_INT_KEYS = ("max_diff_lines", "max_files", "schema_version")
_MANIFEST_STR_KEYS = ("merge_method", "review_note")
_MANIFEST_BOOL_KEYS = ("require_at_least_one_check",)


class ManifestError(Exception):
    """Манифест не читается или не соответствует схеме."""


class ApiError(Exception):
    """HTTP-ошибка или недоступность API (transient=True — сеть/5xx/рейт-лимит)."""

    def __init__(self, status: int, message: str, transient: bool = False):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.message = message
        self.transient = transient


# ---------------------------------------------------------------- транспорт

def _real_transport(method: str, url: str, headers: dict[str, str],
                    body: bytes | None) -> tuple[int, dict[str, str], bytes]:
    """Единственное место с сетью: retry на 5xx/рейт-лимит/обрывы (3 попытки)."""
    delay: Callable[[float], None] = time.sleep
    last_error: ApiError | None = None
    for attempt in range(3):
        request = urllib.request.Request(url, data=body, method=method)
        for key, value in headers.items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, dict(response.headers.items()), response.read()
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            if exc.code >= 500 or (exc.code == 403 and b"rate limit" in payload.lower()):
                last_error = ApiError(exc.code, payload[:200].decode("utf-8", "replace"),
                                      transient=True)
                delay(2.0 * (attempt + 1))
                continue
            return exc.code, {}, payload
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = ApiError(0, f"сеть недоступна: {exc}", transient=True)
            delay(2.0 * (attempt + 1))
    assert last_error is not None
    raise last_error


class GitHubClient:
    """Тонкий клиент REST API. transport инъектируется в тестах (сети нет)."""

    def __init__(self, token: str | None = None,
                 transport: Callable[..., tuple[int, dict[str, str], bytes]] | None = None,
                 api_base: str = API_BASE,
                 sleep: Callable[[float], None] = time.sleep):
        self.api_base = api_base.rstrip("/")
        self._transport = transport or _real_transport
        self._sleep = sleep
        self._headers = {
            # HTTP-заголовки обязаны быть latin-1: только ASCII.
            "User-Agent": "criterion-gate/0.1 (criterion-law-2026-12-31)",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            self._headers["Authorization"] = f"Bearer {token}"

    def _request(self, method: str, path: str,
                 payload: dict[str, Any] | None = None) -> tuple[int, Any, str]:
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        status, _, raw = self._transport(method, self.api_base + path, self._headers, body)
        try:
            parsed = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            parsed = None
        message = str(parsed.get("message", "")) if isinstance(parsed, dict) else ""
        return status, parsed, message

    def get_pull(self, repo: str, number: int) -> dict[str, Any]:
        """PR; mergeable=None (гонка вычисления) → один повтор через паузу."""
        for attempt in range(2):
            status, parsed, message = self._request("GET", f"/repos/{repo}/pulls/{number}")
            if status != 200:
                raise ApiError(status, message or f"pulls/{number}: HTTP {status}")
            if parsed.get("mergeable") is not None or attempt:
                return parsed
            self._sleep(3.0)
        raise ApiError(0, "mergeable не вычислен повторно", transient=True)  # pragma: no cover

    def _get_pages(self, path: str, key: str | None, cap_pages: int,
                   what: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for page in range(1, cap_pages + 1):
            status, parsed, message = self._request(
                "GET", f"{path}?per_page=100&page={page}")
            if status != 200:
                raise ApiError(status, message or f"{what}: HTTP {status}")
            batch = parsed.get(key, []) if key else parsed
            if not isinstance(batch, list):
                raise ApiError(status, f"{what}: неожиданный формат ответа")
            items.extend(batch)
            if len(batch) < 100:
                return items
        raise ApiError(0, f"{what}: больше {cap_pages * 100} записей — отказ перечислять",
                       transient=False)

    def get_check_runs(self, repo: str, sha: str) -> list[dict[str, Any]]:
        return self._get_pages(f"/repos/{repo}/commits/{sha}/check-runs",
                               "check_runs", 10, "check-runs")

    def get_pr_files(self, repo: str, number: int) -> list[dict[str, Any]]:
        return self._get_pages(f"/repos/{repo}/pulls/{number}/files", None, 30, "files")

    def merge_pull(self, repo: str, number: int, sha: str,
                   method: str) -> tuple[int, Any, str]:
        return self._request("PUT", f"/repos/{repo}/pulls/{number}/merge",
                             {"sha": sha, "merge_method": method})

    def post_comment(self, repo: str, number: int,
                     body: str) -> tuple[int, Any, str]:
        return self._request("POST", f"/repos/{repo}/issues/{number}/comments",
                             {"body": body})


# ---------------------------------------------------------------- манифест

def load_manifest(path: str | None) -> dict[str, Any]:
    manifest = copy.deepcopy(DEFAULT_MANIFEST)
    if not path:
        return manifest
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"манифест {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError(f"манифест {path}: верхний уровень должен быть объектом")
    for key, value in data.items():
        if key in _MANIFEST_LIST_KEYS:
            if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                raise ManifestError(f"манифест: {key} должен быть списком строк")
        elif key in _MANIFEST_INT_KEYS:
            if not isinstance(value, int) or isinstance(value, bool):
                raise ManifestError(f"манифест: {key} должен быть целым")
        elif key in _MANIFEST_STR_KEYS:
            if not isinstance(value, str):
                raise ManifestError(f"манифест: {key} должен быть строкой")
        elif key in _MANIFEST_BOOL_KEYS:
            if not isinstance(value, bool):
                raise ManifestError(f"манифест: {key} должен быть bool")
        else:
            raise ManifestError(f"манифест: неизвестный ключ {key!r}")
        manifest[key] = value
    return manifest


# ---------------------------------------------------------------- критерии

def _crit(name: str, status: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": status, "detail": detail}


def _criterion_pr_open_mergeable(pr: dict[str, Any]) -> dict[str, str]:
    state = pr.get("state")
    mergeable = pr.get("mergeable")
    mergeable_state = pr.get("mergeable_state") or ""
    if pr.get("draft"):
        return _crit("pr_open_mergeable", "FAIL", "PR — черновик (draft)")
    if state != "open":
        return _crit("pr_open_mergeable", "FAIL", f"state={state!r}, требуется open")
    if mergeable is None:
        return _crit("pr_open_mergeable", "UNKNOWN",
                     "GitHub не вычислил mergeable (гонка состояний)")
    if mergeable is False or mergeable_state == "dirty":
        return _crit("pr_open_mergeable", "FAIL",
                     "конфликт с базой: mergeable=false (dirty)")
    if mergeable_state == "clean":
        return _crit("pr_open_mergeable", "PASS",
                     "open, mergeable=true, mergeable_state=clean")
    if mergeable_state == "blocked":
        return _crit("pr_open_mergeable", "PASS",
                     "open, конфликтов нет; mergeable_state=blocked — защита ветки "
                     "(требуются ревью), вскроется попыткой слияния → BLOCKED_PROTECTION")
    if mergeable_state == "unstable":
        return _crit("pr_open_mergeable", "FAIL",
                     "mergeable_state=unstable — незелёные или незавершённые проверки")
    if mergeable_state in ("behind", "draft"):
        return _crit("pr_open_mergeable", "FAIL",
                     f"mergeable_state={mergeable_state} — ветку нужно обновить/открыть")
    return _crit("pr_open_mergeable", "UNKNOWN",
                 f"mergeable_state={mergeable_state!r} — состояние не интерпретируемо")


def _criterion_checks(check_runs: list[dict[str, Any]],
                      manifest: dict[str, Any]) -> dict[str, str]:
    allowed = set(manifest["allowed_check_conclusions"])
    if not check_runs:
        if manifest["require_at_least_one_check"]:
            return _crit("checks_green_exact_head", "UNKNOWN",
                         "на head SHA нет ни одного check-run — зелёное не доказано")
        return _crit("checks_green_exact_head", "PASS",
                     "check-runs нет, манифест не требует свидетельств")
    failed = [r for r in check_runs
              if r.get("status") == "completed" and r.get("conclusion") not in allowed]
    running = [r for r in check_runs if r.get("status") != "completed"]
    if failed:
        head = ", ".join(f"{r.get('name')}: {r.get('conclusion')}" for r in failed[:5])
        return _crit("checks_green_exact_head", "FAIL",
                     f"красные прогоны на head SHA: {head}")
    if running:
        names = ", ".join(str(r.get("name")) for r in running[:5])
        return _crit("checks_green_exact_head", "UNKNOWN",
                     f"не завершены (status != completed): {names} — вердикт всего "
                     "гейта UNKNOWN")
    return _crit("checks_green_exact_head", "PASS",
                 f"{len(check_runs)}/{len(check_runs)} прогонов зелёные "
                 f"(conclusion ∈ {sorted(allowed)})")


def _path_matches(filename: str, patterns: list[str]) -> bool:
    base = filename.rsplit("/", 1)[-1]
    return any(fnmatch.fnmatch(filename, pattern) or fnmatch.fnmatch(base, pattern)
               for pattern in patterns)


def _criterion_protected_paths(files: list[dict[str, Any]],
                               manifest: dict[str, Any]) -> dict[str, str]:
    patterns = manifest["protected_paths"]
    violations: list[str] = []
    for item in files:
        for name in (item.get("filename"), item.get("previous_filename")):
            if name and _path_matches(name, patterns):
                violations.append(name)
    if violations:
        unique = sorted(set(violations))
        return _crit("no_protected_paths", "FAIL",
                     "защищённые пути в диффе: " + ", ".join(unique[:10]))
    return _crit("no_protected_paths", "PASS",
                 f"{len(files)} файлов, совпадений с защищёнными шаблонами "
                 f"({', '.join(patterns)}) нет")


def _criterion_bounds(files: list[dict[str, Any]], pr: dict[str, Any],
                      manifest: dict[str, Any]) -> dict[str, str]:
    declared = pr.get("changed_files")
    if isinstance(declared, int) and declared != len(files):
        return _crit("diff_bounds", "UNKNOWN",
                     f"перечислены не все файлы: API объявляет {declared}, "
                     f"прочитано {len(files)} — границы диффа не проверяемы")
    lines = sum(int(f.get("additions", 0)) + int(f.get("deletions", 0)) for f in files)
    max_lines, max_files = manifest["max_diff_lines"], manifest["max_files"]
    problems = []
    if lines > max_lines:
        problems.append(f"строк {lines} > {max_lines}")
    if len(files) > max_files:
        problems.append(f"файлов {len(files)} > {max_files}")
    if problems:
        return _crit("diff_bounds", "FAIL", "; ".join(problems))
    return _crit("diff_bounds", "PASS",
                 f"{lines} строк, {len(files)} файлов (лимиты {max_lines}/{max_files})")


def _criterion_review(review_note: Any, merge_requested: bool) -> dict[str, str]:
    if isinstance(review_note, str) and review_note.strip():
        return _crit("code_review_read", "PASS",
                     "ревью диффа прочитано вызывающим агентом: " + review_note.strip())
    if merge_requested:
        return _crit("code_review_read", "FAIL",
                     "слияние запрещено: review_note не предъявлен — "
                     "код-ревью не автоматизируется")
    return _crit("code_review_read", "UNKNOWN",
                 "review_note не предъявлен — вердикт целиком UNKNOWN до ревью диффа")


def evaluate(pr: dict[str, Any], check_runs: list[dict[str, Any]],
             files: list[dict[str, Any]], manifest: dict[str, Any],
             merge_requested: bool,
             check_runs_error: str | None = None,
             files_error: str | None = None) -> tuple[list[dict[str, str]], str]:
    criteria = [_criterion_pr_open_mergeable(pr)]
    if check_runs_error:
        criteria.append(_crit("checks_green_exact_head", "UNKNOWN",
                              f"check-runs недоступны: {check_runs_error}"))
    else:
        criteria.append(_criterion_checks(check_runs, manifest))
    if files_error:
        criteria.append(_crit("no_protected_paths", "UNKNOWN",
                              f"дифф недоступен: {files_error}"))
        criteria.append(_crit("diff_bounds", "UNKNOWN",
                              f"дифф недоступен: {files_error}"))
    else:
        criteria.append(_criterion_protected_paths(files, manifest))
        criteria.append(_criterion_bounds(files, pr, manifest))
    criteria.append(_criterion_review(manifest.get("review_note"), merge_requested))
    statuses = [c["status"] for c in criteria]
    verdict = ("FAIL" if "FAIL" in statuses
               else "UNKNOWN" if "UNKNOWN" in statuses else "PASS")
    return criteria, verdict


# ---------------------------------------------------------------- формат

def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def format_table(report: dict[str, Any]) -> str:
    diff = report["diff"]
    lines = [
        f"критерий-гейт: {report['repo']}#{report['pr']} · head "
        f"{str(report['head_sha'])[:12]} · {report['generated_at']}",
        f"ВЕРДИКТ: {report['verdict']} (по критериям: {report['criteria_verdict']})",
        f"{'критерий':<26}{'статус':<9}детали",
    ]
    for c in report["criteria"]:
        lines.append(f"{c['name']:<26}{c['status']:<9}{c['detail']}")
    for check in report["checks"]:
        mark = "PASS" if check["pass"] else "НЕТ"
        lines.append(f"  прогон {check['name']}: {check['conclusion'] or check['status']}"
                     f" [{mark}] {check['evidence_url'] or ''}")
    lines.append(f"дифф: {diff['files']} файлов, +{diff['additions']}/"
                 f"-{diff['deletions']}")
    lines.append(f"действие: {report['action']} · merged={report['merged']}")
    if report.get("merge_message"):
        lines.append(f"ответ слияния: {report['merge_message']}")
    if report.get("comment_posted") is not None:
        lines.append(f"комментарий: {'опубликован' if report['comment_posted'] else 'НЕ опубликован'}")
    if report["note"]:
        lines.append(f"заметка: {report['note']}")
    lines.append(LAW_SIGNATURE)
    return "\n".join(lines)


def format_comment(report: dict[str, Any]) -> str:
    def cell(text: Any) -> str:
        return str(text).replace("|", "/").replace("\n", " ")

    rows = "\n".join(
        f"| {c['name']} | {c['status']} | {cell(c['detail'])} |"
        for c in report["criteria"])
    run_links: list[str] = []
    for check in report["checks"]:
        if check.get("evidence_url"):
            label = f"{check['name']} ({check['conclusion'] or check['status']})"
            run_links.append(f"[{label}]({check['evidence_url']})")
    runs = " · ".join(dict.fromkeys(run_links)) or "—"
    outcome = {
        "merged": f"слито merge-коммитом `{report.get('merge_sha')}`",
        "merge_blocked_protection":
            "слияние заблокировано защитой ветки (BLOCKED_PROTECTION) — "
            "критерии пройдены, решение остаётся за ревью-правилами репозитория",
        "merge_race": "слияние не выполнено: гонка состояний (head сдвинулся, 409)",
        "merge_error": "слияние не выполнено: неожиданный ответ API",
        "merge_refused_verdict": "слияние не предпринималось: вердикт не PASS",
        "comment": "вердикт опубликован, слияние не запрашивалось",
        "report": "отчёт без действий",
    }.get(report["action"], report["action"])
    blocks = [
        f"## Критерий-гейт: {report['verdict']}",
        "",
        f"{report['repo']}#{report['pr']} · head `{report['head_sha']}` · "
        f"{report['generated_at']} · решение по закону критерия, не по желанию.",
        "",
        "| Критерий | Статус | Детали |",
        "| --- | --- | --- |",
        rows,
        "",
        f"Прогоны на точном head SHA: {runs}",
        "",
        f"Дифф: {report['diff']['files']} файлов, "
        f"+{report['diff']['additions']}/-{report['diff']['deletions']}.",
        "",
        f"Исход: {outcome}.",
    ]
    if report.get("review_note"):
        blocks += ["", f"Ревью диффа (вызывающий агент): {report['review_note']}"]
    if report["note"]:
        blocks += ["", f"Заметка: {report['note']}"]
    blocks += ["", f"— {LAW_SIGNATURE}"]
    return "\n".join(blocks)


# ---------------------------------------------------------------- журнал

def append_ledger(path: str, report: dict[str, Any]) -> None:
    entry = {
        "ts": report["generated_at"],
        "repo": report["repo"],
        "pr": report["pr"],
        "head_sha": report["head_sha"],
        "verdict": report["verdict"],
        "checks": [{"name": c["name"], "pass": bool(c["pass"]),
                    "evidence_url": c["evidence_url"]} for c in report["checks"]],
        "merged": bool(report["merged"]),
        "note": report["note"],
        "action": report["action"],
        "criteria_verdict": report["criteria_verdict"],
        "gate": GATE_VERSION,
    }
    with open(path, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- оркестр

EXIT_CODES = {"PASS": 0, "FAIL": 1, "UNKNOWN": 2, "BLOCKED_PROTECTION": 0}

_UNKNOWN_FETCH_CRITERIA = [
    ("pr_open_mergeable", "UNKNOWN", "PR не прочитан — критерий не проверяем"),
    ("checks_green_exact_head", "UNKNOWN", "PR не прочитан — критерий не проверяем"),
    ("no_protected_paths", "UNKNOWN", "PR не прочитан — критерий не проверяем"),
    ("diff_bounds", "UNKNOWN", "PR не прочитан — критерий не проверяем"),
    ("code_review_read", "UNKNOWN", "PR не прочитан — критерий не проверяем"),
]


def _base_report(repo: str, number: int) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "gate": GATE_VERSION,
        "generated_at": _utcnow(),
        "repo": repo,
        "pr": number,
        "head_sha": None,
        "verdict": "UNKNOWN",
        "criteria_verdict": "UNKNOWN",
        "action": "report",
        "merged": False,
        "merge_sha": None,
        "merge_message": "",
        "comment_posted": None,
        "criteria": [],
        "checks": [],
        "diff": {"files": 0, "additions": 0, "deletions": 0},
        "review_note": None,
        "note": "",
    }


def run(argv: list[str] | None = None, client: GitHubClient | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="criterion_gate.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True, help="owner/name")
    parser.add_argument("--pr", required=True, type=int, help="номер PR")
    parser.add_argument("--manifest", help="JSON-манифест критериев "
                        "(см. tools/criterion_manifest.example.json)")
    parser.add_argument("--merge", action="store_true",
                        help="слить PR при вердикте PASS")
    parser.add_argument("--comment", action="store_true",
                        help="опубликовать вердикт-комментарий в PR")
    parser.add_argument("--ledger", default="criterion_ledger.jsonl",
                        help="append-only журнал (JSONL)")
    parser.add_argument("--token-file",
                        help="файл с GitHub-токеном (или env GITHUB_TOKEN)")
    parser.add_argument("--note", default="",
                        help="заметка вызывающего в журнал/отчёт")
    args = parser.parse_args(argv)

    if args.repo.count("/") != 1 or not all(args.repo.split("/")):
        print("criterion-gate: --repo должен быть вида owner/name", file=sys.stderr)
        return 3
    try:
        manifest = load_manifest(args.manifest)
    except ManifestError as exc:
        print(f"criterion-gate: {exc}", file=sys.stderr)
        return 3

    if client is None:
        token = None
        if args.token_file:
            try:
                token = Path(args.token_file).read_text(encoding="utf-8").strip()
            except OSError as exc:
                print(f"criterion-gate: токен: {exc}", file=sys.stderr)
                return 3
        elif os.environ.get("GITHUB_TOKEN"):
            token = os.environ["GITHUB_TOKEN"].strip()
        client = GitHubClient(token=token)

    report = _base_report(args.repo, args.pr)
    notes = [args.note] if args.note else []

    # 1. PR
    try:
        pr = client.get_pull(args.repo, args.pr)
    except ApiError as exc:
        report["criteria"] = [dict(zip(("name", "status", "detail"), row))
                              for row in _UNKNOWN_FETCH_CRITERIA]
        report["note"] = " ".join(filter(None, [
            args.note, f"PR недоступен: {exc}"]))
        append_ledger(args.ledger, report)
        print(format_table(report), file=sys.stderr)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2

    head_sha = pr["head"]["sha"]
    report["head_sha"] = head_sha
    report["pr_state"] = pr.get("state")
    report["mergeable_state"] = pr.get("mergeable_state")

    # 2-4. свидетельства
    check_runs: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    check_runs_error: str | None = None
    files_error: str | None = None
    try:
        check_runs = client.get_check_runs(args.repo, head_sha)
    except ApiError as exc:
        check_runs_error = str(exc)
    try:
        files = client.get_pr_files(args.repo, args.pr)
    except ApiError as exc:
        files_error = str(exc)

    criteria, verdict = evaluate(pr, check_runs, files, manifest, args.merge,
                                 check_runs_error, files_error)
    report["criteria"] = criteria
    report["criteria_verdict"] = verdict
    report["verdict"] = verdict
    report["diff"] = {
        "files": len(files),
        "additions": sum(int(f.get("additions", 0)) for f in files),
        "deletions": sum(int(f.get("deletions", 0)) for f in files),
    }
    allowed = set(manifest["allowed_check_conclusions"])
    report["checks"] = [{
        "name": str(r.get("name")),
        "status": r.get("status"),
        "conclusion": r.get("conclusion"),
        "pass": r.get("status") == "completed" and r.get("conclusion") in allowed,
        "evidence_url": r.get("html_url"),
    } for r in check_runs]
    report["review_note"] = manifest.get("review_note") or None

    # 5. слияние (только при PASS)
    exit_code = EXIT_CODES[verdict]
    if args.merge:
        if verdict == "PASS":
            try:
                status, parsed, message = client.merge_pull(
                    args.repo, args.pr, head_sha, manifest["merge_method"])
            except ApiError as exc:
                report["verdict"] = "UNKNOWN"
                report["action"] = "merge_error"
                report["merge_message"] = str(exc)
                notes.append(f"слияние: {exc}")
                exit_code = 4
            else:
                report["merge_message"] = message
                if status == 200 and isinstance(parsed, dict) and parsed.get("merged"):
                    report["merged"] = True
                    report["action"] = "merged"
                    report["merge_sha"] = parsed.get("sha")
                    notes.append("PR слит критерий-гейтом")
                elif status in (403, 405):
                    report["verdict"] = "BLOCKED_PROTECTION"
                    report["action"] = "merge_blocked_protection"
                    notes.append("защита ветки отклонила слияние — честный исход "
                                 f"(HTTP {status})")
                    exit_code = 0
                elif status == 409:
                    report["verdict"] = "UNKNOWN"
                    report["action"] = "merge_race"
                    notes.append("гонка состояний: head или база сдвинулись (409)")
                    exit_code = 2
                else:
                    report["verdict"] = "UNKNOWN"
                    report["action"] = "merge_error"
                    notes.append(f"неожиданный ответ слияния: HTTP {status} {message}")
                    exit_code = 4
        else:
            report["action"] = "merge_refused_verdict"
            notes.append(f"слияние не предпринималось: вердикт {verdict}")

    # 6. вердикт-комментарий (после исхода слияния — с полным результатом)
    if args.comment:
        body = format_comment(report)
        try:
            status, parsed, message = client.post_comment(args.repo, args.pr, body)
            report["comment_posted"] = status == 201
            if status == 201 and isinstance(parsed, dict):
                report["comment_url"] = parsed.get("html_url")
            if status != 201:
                notes.append(f"комментарий не опубликован: HTTP {status} {message}")
            elif report["action"] == "report":
                report["action"] = "comment"
        except ApiError as exc:
            report["comment_posted"] = False
            notes.append(f"комментарий не опубликован: {exc}")

    report["note"] = "; ".join(filter(None, notes))
    append_ledger(args.ledger, report)
    print(format_table(report), file=sys.stderr)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return exit_code


def main() -> int:
    return run(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())
