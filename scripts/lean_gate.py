#!/usr/bin/env python3
"""lean_gate.py — гейт без sorry (совет №8 §22): ищет sorry-заглушки в .lean файлах.

Выход 0 = гейт зелёный (sorry нет или .lean файлов нет),
1 = найдены заглушки (клейм не выходит из протокола с sorry).
"""
import pathlib
import re
import sys

PAT = re.compile(r"\bsorry\b")


def main() -> int:
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    files = [p for p in root.rglob("*.lean") if p.is_file()]
    if not files:
        print("ГЕЙТ ПРОПУЩЕН: .lean файлов нет")
        return 0
    bad = []
    for p in files:
        for i, line in enumerate(p.read_text(errors="replace").splitlines(), 1):
            if PAT.search(line):
                bad.append(f"{p}:{i}: {line.strip()[:90]}")
    if bad:
        print("ГЕЙТ КРАСНЫЙ: sorry в файлах:")
        print("\n".join(bad[:50]))
        return 1
    print(f"ГЕЙТ ЗЕЛЁНЫЙ: sorry нет в {len(files)} .lean файлах")
    return 0


if __name__ == "__main__":
    sys.exit(main())
