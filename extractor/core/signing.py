"""Signatures over RFC 8785 canonical JSON with ECDSA P-256 / SHA-256 (spec 01 §13.3).
Orchestrator signs every Assign; nodes sign every Result with their certificate's key."""

from __future__ import annotations

import hashlib

import rfc8785
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec


def deadline_iso(ts) -> str:
    """The exec deadline as signed: derived from the protobuf Timestamp on both sides, so formats can't drift."""
    import datetime as dt

    return ts.ToDatetime(tzinfo=dt.UTC).isoformat()


def canonical(obj) -> bytes:
    return rfc8785.dumps(obj)


def output_sha256(output: dict) -> bytes:
    return hashlib.sha256(canonical(output)).digest()


def assign_payload(
    attempt_id: str, task_id: str, task_type: str, pipeline_version: str, input_obj: dict, exec_deadline_iso: str
) -> bytes:
    return canonical(
        {
            "attempt_id": attempt_id,
            "task_id": task_id,
            "type": task_type,
            "pipeline_version": pipeline_version,
            "input": input_obj,
            "exec_deadline": exec_deadline_iso,
        }
    )


def result_payload(attempt_id: str, task_id: str, output_digest: bytes) -> bytes:
    return canonical({"attempt_id": attempt_id, "task_id": task_id, "output_sha256": output_digest.hex()})


def sign(private_key: ec.EllipticCurvePrivateKey, payload: bytes) -> bytes:
    return private_key.sign(payload, ec.ECDSA(hashes.SHA256()))


def verify(public_key: ec.EllipticCurvePublicKey, signature: bytes, payload: bytes) -> bool:
    try:
        public_key.verify(signature, payload, ec.ECDSA(hashes.SHA256()))
        return True
    except InvalidSignature:
        return False


def load_public_pem(pem: str | bytes) -> ec.EllipticCurvePublicKey:
    return serialization.load_pem_public_key(pem.encode() if isinstance(pem, str) else pem)
