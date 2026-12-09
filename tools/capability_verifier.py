#!/usr/bin/env python3
"""Repository-count-independent capability registry and evidence verifier.

Input is explicit JSON; this tool does not infer runtime success from workflow
configuration. See docs/ORGANISM-CAPABILITY-CONTRACT.md for the contract.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SHA = re.compile(r"^[0-9a-f]{40}$")


def _load(path: str) -> dict[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path}: top-level JSON value must be an object")
    return value


def _utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamps must include a timezone")
    return parsed.astimezone(timezone.utc)


def verify(registry: dict[str, Any], observations: dict[str, Any],
           subject_sha: str, now: datetime | None = None) -> dict[str, Any]:
    """Return deterministic per-capability verdicts; never carry old PASS forward."""
    if not _SHA.fullmatch(subject_sha):
        raise ValueError("subject_sha must be a full 40-character commit SHA")
    if registry.get("schema_version") != 1:
        raise ValueError("unsupported registry schema_version")
    now = now or datetime.now(timezone.utc)
    capabilities = registry.get("capabilities", [])
    components = registry.get("components", [])
    edges = registry.get("edges", [])
    if not all(isinstance(x, list) for x in (capabilities, components, edges)):
        raise ValueError("capabilities, components and edges must be arrays")

    cap_by_id: dict[str, dict[str, Any]] = {}
    for cap in capabilities:
        cid = cap.get("id")
        if not isinstance(cid, str) or not cid or cid in cap_by_id:
            raise ValueError(f"invalid or duplicate capability id: {cid!r}")
        cap_by_id[cid] = cap

    component_by_id: dict[str, dict[str, Any]] = {}
    for component in components:
        ident = component.get("id")
        if not isinstance(ident, str) or not ident or ident in component_by_id:
            raise ValueError(f"invalid or duplicate component id: {ident!r}")
        component_by_id[ident] = component

    active_providers: dict[str, set[str]] = {cid: set() for cid in cap_by_id}
    for ident, component in component_by_id.items():
        for cid in component.get("provides", []):
            if cid not in cap_by_id:
                raise ValueError(f"component {ident} provides unknown capability {cid}")
            active_providers[cid].add(ident)

    edge_ids: set[str] = set()
    for edge in edges:
        eid = edge.get("id")
        if not isinstance(eid, str) or not eid or eid in edge_ids:
            raise ValueError(f"invalid or duplicate edge id: {eid!r}")
        edge_ids.add(eid)
        if edge.get("from") not in component_by_id or edge.get("to") not in component_by_id:
            raise ValueError(f"edge {eid} references unknown component")

    evidence: dict[str, list[dict[str, Any]]] = {cid: [] for cid in cap_by_id}
    for item in observations.get("observations", []):
        cid = item.get("capability_id")
        if cid not in cap_by_id:
            continue
        # Evidence is eligible only for this exact subject and a registered provider.
        if item.get("subject_sha") != subject_sha:
            continue
        provider = item.get("provider")
        if provider not in active_providers[cid]:
            continue
        if item.get("status") != "passed" or not item.get("run_id") or not item.get("probe_id"):
            continue
        if not item.get("evidence_uri"):
            continue
        observed_at = _utc(item["observed_at"])
        max_age = int(cap_by_id[cid].get("evidence_max_age_seconds", 86400))
        age = (now - observed_at).total_seconds()
        if age < 0 or age > max_age:
            continue
        evidence[cid].append(item)

    results = []
    for cid, cap in sorted(cap_by_id.items()):
        providers = sorted(active_providers[cid])
        fresh = evidence[cid]
        if not providers:
            verdict = "FAIL" if cap.get("required", False) else "UNVERIFIABLE"
            reason = "no active provider"
        elif not fresh:
            verdict = "UNVERIFIABLE"
            reason = "no fresh primary probe evidence for this subject SHA"
        else:
            verdict = "PASS"
            reason = "fresh primary probe evidence from an active provider"
        results.append({
            "capability_id": cid,
            "contract_version": cap.get("version"),
            "required": bool(cap.get("required", False)),
            "verdict": verdict,
            "reason": reason,
            "active_providers": providers,
            "evidence": sorted(fresh, key=lambda x: (x["provider"], x["run_id"], x["probe_id"])),
        })

    # Runtime edges are reported separately: declarations never imply observation.
    edge_results = []
    observed_edge_ids: set[str] = set()
    for item in observations.get("edge_observations", []):
        eid = item.get("edge_id")
        if eid not in edge_ids or item.get("subject_sha") != subject_sha:
            continue
        if item.get("status") != "passed" or not item.get("run_id"):
            continue
        if not item.get("probe_id") or not item.get("evidence_uri"):
            continue
        observed_at = _utc(item["observed_at"])
        edge = next(x for x in edges if x["id"] == eid)
        max_age = int(edge.get("evidence_max_age_seconds", 86400))
        age = (now - observed_at).total_seconds()
        if 0 <= age <= max_age:
            observed_edge_ids.add(eid)
    for edge in sorted(edges, key=lambda x: x["id"]):
        observed = edge["id"] in observed_edge_ids
        edge_results.append({
            "edge_id": edge["id"],
            "kind": edge.get("kind", "unspecified"),
            "from": edge["from"],
            "to": edge["to"],
            "declared": True,
            "observed": observed,
            "verified": observed and bool(edge.get("contract_version")),
            "verdict": "PASS" if observed and edge.get("contract_version") else "UNVERIFIABLE",
        })

    required_failed = any(x["required"] and x["verdict"] != "PASS" for x in results)
    return {
        "schema_version": 1,
        "subject_sha": subject_sha,
        "generated_at": now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "summary": {
            "capabilities": len(results),
            "required": sum(x["required"] for x in results),
            "pass": sum(x["verdict"] == "PASS" for x in results),
            "fail": sum(x["verdict"] == "FAIL" for x in results),
            "unverifiable": sum(x["verdict"] == "UNVERIFIABLE" for x in results),
            "declared_edges": len(edge_results),
            "observed_edges": sum(x["observed"] for x in edge_results),
        },
        "capabilities": results,
        "runtime_edges": edge_results,
        "overall": "FAIL" if required_failed else "PASS",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", required=True)
    parser.add_argument("--observations", required=True)
    parser.add_argument("--subject-sha", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        result = verify(_load(args.registry), _load(args.observations), args.subject_sha)
        Path(args.out).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print(f"capability-verifier: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result["summary"], sort_keys=True))
    return 0 if result["overall"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
