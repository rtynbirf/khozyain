# WITNESS Ed25519 signature envelope (design; not enabled)

## Current status

WITNESS currently carries a SHA-256 checksum over the ordered transition hops. This detects accidental changes only when the expected digest is independently trusted. It does **not** authenticate the producer. Until a private signing key and independently managed public-key registry are provisioned, artifacts MUST say `signature_status: "unsigned"` and MUST NOT claim cryptographic authenticity.

## Versioned envelope

The signed payload is canonical UTF-8 JSON (RFC 8785 JCS), with these fields and no signature field:

```json
{
  "schema": "witness-attestation/v2",
  "repository": "owner/repository",
  "subject_commit": "<40-hex caller commit>",
  "subject_tree": "<40-hex caller tree>",
  "ssot": {
    "repository": "rtynbirf/khozyain",
    "ref": "main",
    "commit": "<40-hex checked-out SSOT commit>"
  },
  "workflow": {
    "repository": "owner/repository",
    "path": ".github/workflows/witness.yml",
    "ref": "<workflow ref>",
    "run_id": "<GitHub run id>",
    "run_attempt": 1
  },
  "issued_at": "<RFC3339 UTC>",
  "transition_hops": [],
  "hop_checksum_sha256": "<hex>"
}
```

The envelope adds `signature: { algorithm: "Ed25519", key_id: "...", encoding: "base64", value: "..." }`. Sign the exact canonical payload bytes; do not sign a reserialized or presentation form. The verifier reconstructs the canonical bytes, checks the checksum, resolves `key_id` from an independently trusted allow-listed public-key set, verifies Ed25519, and checks repository/workflow/run identity and freshness.

## Key handling and rotation

- Private key is stored only as an Actions environment secret or HSM-backed signing service; never in the repository, artifact, logs, or workflow output.
- Public keys and key IDs are distributed through a separately protected trust store, not from the artifact being verified.
- Rotation is additive: publish new public key first, allow an overlap window, switch signer, then revoke the old key with an auditable revocation record.
- Unknown, revoked, expired, malformed, or unavailable keys produce `UNVERIFIED`/failure, never a successful signature result.
- Fork/untrusted pull-request workflows must not receive signing secrets. Sign only on protected trusted refs after required checks.
- The verifier is independent of the signer implementation and has positive, tamper, wrong-key, revoked-key, malformed-envelope, and replay/freshness tests.

## Enablement gate

Do not emit `signature_status: "verified"` until the key custody, trust-store distribution, independent verifier, rotation/revocation process, and negative tests are operational. The current checksum remains a checksum; it is not upgraded by this design document.
