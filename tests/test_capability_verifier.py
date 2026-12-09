import unittest
from datetime import datetime, timezone

from tools.capability_verifier import verify


SHA = "a" * 40
NOW = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)


def fixture():
    registry = {
        "schema_version": 1,
        "capabilities": [
            {"id": "messaging.send", "version": "1.0", "required": True,
             "evidence_max_age_seconds": 3600},
            {"id": "storage.backup", "version": "1.0", "required": True},
        ],
        "components": [
            {"id": "api", "provides": ["messaging.send"]},
            {"id": "worker", "provides": []},
        ],
        "edges": [
            {"id": "api-to-worker", "from": "api", "to": "worker",
             "kind": "http", "contract_version": "1"},
        ],
    }
    observations = {
        "observations": [{
            "capability_id": "messaging.send", "provider": "api",
            "subject_sha": SHA, "status": "passed", "run_id": "123",
            "probe_id": "send-contract", "evidence_uri": "artifact://run/123",
            "observed_at": "2026-12-09T09:30:00Z",
        }],
        "edge_observations": [{
            "edge_id": "api-to-worker", "subject_sha": SHA, "status": "passed",
            "run_id": "123", "probe_id": "http-contract",
            "evidence_uri": "artifact://run/123/trace",
            "observed_at": "2026-12-09T09:30:00Z",
        }],
    }
    return registry, observations


class CapabilityVerifierTests(unittest.TestCase):
    def test_fresh_primary_evidence_passes(self):
        registry, observations = fixture()
        result = verify(registry, observations, SHA, NOW)
        self.assertEqual(result["capabilities"][0]["verdict"], "PASS")
        self.assertEqual(result["runtime_edges"][0]["verdict"], "PASS")

    def test_stale_or_other_sha_evidence_does_not_carry_forward(self):
        registry, observations = fixture()
        observations["observations"][0]["subject_sha"] = "b" * 40
        result = verify(registry, observations, SHA, NOW)
        self.assertEqual(result["capabilities"][0]["verdict"], "UNVERIFIABLE")
        self.assertEqual(result["overall"], "FAIL")

    def test_missing_required_provider_fails(self):
        registry, observations = fixture()
        registry["components"] = [{"id": "api", "provides": ["messaging.send"]}]
        registry["edges"] = []
        result = verify(registry, observations, SHA, NOW)
        backup = next(x for x in result["capabilities"] if x["capability_id"] == "storage.backup")
        self.assertEqual(backup["verdict"], "FAIL")

    def test_declared_edge_is_not_assumed_observed(self):
        registry, observations = fixture()
        observations["edge_observations"] = []
        result = verify(registry, observations, SHA, NOW)
        self.assertTrue(result["runtime_edges"][0]["declared"])
        self.assertFalse(result["runtime_edges"][0]["observed"])
        self.assertEqual(result["runtime_edges"][0]["verdict"], "UNVERIFIABLE")

    def test_runtime_edge_without_probe_identity_is_not_observed(self):
        registry, observations = fixture()
        del observations["edge_observations"][0]["run_id"]
        result = verify(registry, observations, SHA, NOW)
        self.assertFalse(result["runtime_edges"][0]["observed"])
        self.assertEqual(result["runtime_edges"][0]["verdict"], "UNVERIFIABLE")

    def test_stale_runtime_edge_evidence_is_not_observed(self):
        registry, observations = fixture()
        observations["edge_observations"][0]["observed_at"] = "2026-12-01T09:30:00Z"
        observations["edge_observations"][0]["probe_id"] = "http-contract"
        result = verify(registry, observations, SHA, NOW)
        self.assertFalse(result["runtime_edges"][0]["observed"])
        self.assertEqual(result["runtime_edges"][0]["verdict"], "UNVERIFIABLE")

    def test_duplicate_capability_identity_is_rejected(self):
        registry, observations = fixture()
        registry["capabilities"].append(dict(registry["capabilities"][0]))
        with self.assertRaises(ValueError):
            verify(registry, observations, SHA, NOW)


if __name__ == "__main__":
    unittest.main()
