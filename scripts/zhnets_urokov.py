#!/usr/bin/env python3
"""zhnets_urokov.py — жнец уроков (совет №2 §22): красный прогон -> кандидат-урок.

Кандидаты пишутся ТОЛЬКО в append-only очередь docs/lessons_queue.md.
В канон не входят: минт требует слово КЛЮЧНИКА (fail-closed).

Использование:
  GH_TOKEN=... python3 scripts/zhnets_urokov.py <owner/repo> <run_id> [след]
"""
import datetime
import json
import os
import pathlib
import sys
import urllib.request


def api(url: str):
    tok = os.environ["GH_TOKEN"]
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"token {tok}", "User-Agent": "house"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    repo, run_id = sys.argv[1], sys.argv[2]
    sled = sys.argv[3] if len(sys.argv) > 3 else "-"
    run = api(f"https://api.github.com/repos/{repo}/actions/runs/{run_id}")
    jobs = api(f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/jobs")
    failed = [
        j["name"]
        for j in jobs.get("jobs", [])
        if j.get("conclusion") not in ("success", "skipped", None)
    ]
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
    root = pathlib.Path(__file__).resolve().parents[1]
    queue = root / "docs" / "lessons_queue.md"
    queue.parent.mkdir(parents=True, exist_ok=True)
    if not queue.exists():
        queue.write_text(
            "# ОЧЕРЕДЬ УРОКОВ · жнец уроков (append-only)\n\n"
            "Кандидаты-уроки из красных прогонов. В канон не входят без слова КЛЮЧНИКА.\n\n---\n",
            encoding="utf-8",
        )
    block = (
        f"\n### Урок · {stamp} · {repo} · run {run_id} · след {sled}\n\n"
        f"- статус: {run.get('conclusion')}; URL: {run.get('html_url')}\n"
        f"- упавшие работы: {', '.join(failed) if failed else '(пусто — проверить руками)'}\n"
        f"- вопрос-кандидат: какой закон дома не поймал это тело?\n"
    )
    with queue.open("a", encoding="utf-8") as f:
        f.write(block)
    print(f"УРОК В ОЧЕРЕДИ: {queue} (run {run_id})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
