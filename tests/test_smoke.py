#!/usr/bin/env python3
"""СМОУК-СТРАЖ тела (В6/К6, штамп 2026-12-05): минимальная живость скелета дома.
Запуск локально и в CI: python3 tests/test_smoke.py"""
import glob, os, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

class Smouk(unittest.TestCase):
    def test_лицензия_есть(self):
        self.assertTrue(glob.glob(os.path.join(ROOT, "LICENSE*")), "LICENSE* отсутствует (DoD дома)")

    def test_безопасность_есть(self):
        self.assertTrue(os.path.exists(os.path.join(ROOT, "SECURITY.md")), "SECURITY.md отсутствует (DoD дома)")

    def test_тело_не_пустое(self):
        entries = [e for e in os.listdir(ROOT) if not e.startswith(".")]
        self.assertGreaterEqual(len(entries), 3, f"тело почти пустое: {entries}")

    def test_witness_provenance_and_checksum(self):
        import hashlib, json, subprocess, tempfile
        witness = os.path.join(ROOT, "witness", "witness_fsm.py")
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
            with open(os.path.join(tmp, "tracked.txt"), "w", encoding="utf-8") as stream:
                stream.write("fixture\\n")
            subprocess.run(["git", "add", "tracked.txt"], cwd=tmp, check=True)
            subprocess.run(["git", "-c", "user.name=CI", "-c", "user.email=ci@example.invalid",
                            "commit", "-qm", "fixture"], cwd=tmp, check=True)
            env = dict(os.environ, GITHUB_REPOSITORY="fixture/caller",
                       WITNESS_SSOT_REPOSITORY="rtynbirf/khozyain",
                       WITNESS_SSOT_REF="main", WITNESS_SSOT_SHA="a" * 40)
            subprocess.run(["python3", witness, "--root", tmp], cwd=tmp, env=env, check=True)
            with open(os.path.join(tmp, "WITNESS.json"), encoding="utf-8") as stream:
                tape = json.load(stream)
            self.assertEqual(tape["ssot_репо"], "rtynbirf/khozyain")
            self.assertEqual(tape["ssot_ref"], "main")
            self.assertEqual(tape["ssot_sha"], "a" * 40)
            expected = hashlib.sha256(json.dumps(
                tape["хопы"], sort_keys=True, ensure_ascii=False
            ).encode()).hexdigest()
            self.assertEqual(tape["контрольная_сумма_хопов_sha256"], expected)
            self.assertNotIn("подпись", tape)

if __name__ == "__main__":
    unittest.main(verbosity=1)
