#!/usr/bin/env python3
"""Package a grouped proof-compression worker response without importing MAAM or running Lean."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def canonical(value) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_response(
    request: dict,
    *,
    action: str,
    helpers: str = "",
    proofs: dict[str, str] | None = None,
    bridge: str = "",
    reason: str = "",
) -> dict:
    unsigned = {k: v for k, v in request.items() if k != "request_sha256"}
    if request.get("request_sha256") != sha256(canonical(unsigned)):
        raise ValueError("request fingerprint mismatch")

    inner = request.get("inner_request", {})
    for source in inner.get("sources", []):
        if sha256(source["content"].encode("utf-8")) != source["sha256"]:
            raise ValueError(f"source fingerprint mismatch: {source['module']}")

    if action == "retain":
        if not reason.strip():
            raise ValueError("retain action requires a nonempty --reason")
        response = {
            "action": "retain",
            "request_sha256": request["request_sha256"],
            "reason": reason.strip(),
        }
    elif action == "candidate":
        expected_ids = {t["id"] for t in request.get("targets", [])}
        if not expected_ids:
            raise ValueError("request has no targets")
        if not isinstance(proofs, dict) or set(proofs) != expected_ids:
            raise ValueError(f"proofs must cover exact target IDs: {sorted(expected_ids)}")
        for tid, term in proofs.items():
            if not isinstance(term, str) or not term.strip():
                raise ValueError(f"proof term for {tid} must be nonempty")
        if not bridge.strip():
            raise ValueError("candidate action requires a nonempty --bridge explanation")
        response = {
            "action": "candidate",
            "request_sha256": request["request_sha256"],
            "helpers": helpers,
            "proofs": proofs,
            "bridge": bridge.strip(),
        }
    else:
        raise ValueError(f"unsupported action: {action}")

    max_bytes = inner.get("budget", {}).get("max_proof_bytes")
    if isinstance(max_bytes, int) and len(canonical(response)) > max_bytes:
        raise ValueError("packed response exceeds the request byte budget")
    return response


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--action", choices=("candidate", "retain"), required=True)
    parser.add_argument("--helpers", type=Path, help="optional file containing shared local Lean helper tactics")
    parser.add_argument(
        "--proof",
        action="append",
        default=[],
        help="mapping TARGET_ID=PATH_TO_TERM_FILE (repeatable for candidate action)",
    )
    parser.add_argument("--bridge", type=Path, help="file explaining helper/bridge usage (candidate action)")
    parser.add_argument("--reason", help="nonempty explanation (retain action)")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)

    request = json.loads(args.request.read_text(encoding="utf-8"))
    helpers_text = args.helpers.read_text(encoding="utf-8") if args.helpers else ""
    proofs_map: dict[str, str] = {}
    for item in args.proof:
        if "=" not in item:
            parser.error("--proof must use TARGET_ID=PATH format")
        tid, _, raw_path = item.partition("=")
        proofs_map[tid.strip()] = Path(raw_path).read_text(encoding="utf-8")
    bridge_text = args.bridge.read_text(encoding="utf-8") if args.bridge else ""

    try:
        response = build_response(
            request,
            action=args.action,
            helpers=helpers_text,
            proofs=proofs_map if args.action == "candidate" else None,
            bridge=bridge_text,
            reason=args.reason or "",
        )
    except ValueError as exc:
        parser.error(str(exc))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(response, ensure_ascii=False, indent=2) + "\n")
    print(str(args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
