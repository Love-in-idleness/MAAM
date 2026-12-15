"""Tier 2 typed cross-theorem / cross-module shared lemma extraction.

Clusters live outer `have` bindings with alpha-equivalent normalized type shapes
(from RefactorSites.lean), matches call arguments unambiguously, extracts shared
helper theorems, and prunes newly-dead upstream local bindings.
"""
from __future__ import annotations

from collections import defaultdict

from _common import format_imports
from local_rewrites import line_indent, splice_bytes


def call_arguments(anchor: dict, target: dict) -> list[str] | None:
    """Resolve unambiguous local argument names for calling `anchor` at `target`."""
    args: list[str] = []
    for binder in anchor["binders"]:
        if binder["index"] is not None:
            options = [target["support"][binder["index"]]]
        else:
            options = [row["name"] for row in target["context"] if row["key"] == binder["key"]]
        if len(options) != 1 or not options[0].isidentifier():
            return None
        args.append(options[0])
    return args


def shared_candidates(texts: dict[str, str], sites: dict[str, list[dict]], scope: list[str]) -> list[dict]:
    """Rank source-backed shared lemma candidates across `scope` (single or multiple items)."""
    groups: dict[tuple[str, ...], list[tuple[str, dict]]] = defaultdict(list)
    for item_id in scope:
        for site in sites.get(item_id, ()):
            if site["live"] and site["name"].isidentifier():
                groups[tuple(site["shape"])].append((item_id, site))

    candidates: list[dict] = []
    for group in groups.values():
        alternatives: list[dict] = []
        for item_id, anchor in group:
            if not anchor["eligible"] or any(not b["name"].isidentifier() for b in anchor["binders"]):
                continue
            calls: list[tuple[str, dict, list[str]]] = []
            for target_id, site in group:
                arguments = call_arguments(anchor, site)
                if arguments is not None:
                    calls.append((target_id, site, arguments))
            if len(calls) < 2 or (len(scope) > 1 and len({c[0] for c in calls}) < 2):
                continue
            raw = texts[item_id].encode("utf-8")
            tail = raw[anchor["after_name"] : anchor["stop"]].decode("utf-8")
            padding = line_indent(raw, anchor["start"])
            lines = tail.splitlines()
            tail = "\n".join([lines[0], *(line.removeprefix(padding) for line in lines[1:])])
            binders = "".join(f"\n    ({b['name']} : {b['type']})" for b in anchor["binders"])
            body = binders + tail
            rough_saving = (
                sum(
                    site["stop"] - site["start"] - len(" ".join(args)) - len(site["name"]) - 26
                    for _, site, args in calls
                )
                - len(body.encode("utf-8"))
            )
            alternatives.append(
                {"seed": (item_id, anchor), "calls": calls, "body": body, "rough_saving": rough_saving}
            )
        if alternatives:
            candidates.append(max(alternatives, key=lambda c: c["rough_saving"]))
    return sorted(candidates, key=lambda c: -c["rough_saving"])


def apply_shared(
    texts: dict[str, str],
    sites: dict[str, list[dict]],
    candidates: list[dict],
    base_imports: list[str],
    *,
    namespace: str = "CompressedShared",
    local: bool = False,
) -> tuple[dict[str, str], str | None, tuple[str, ...], dict]:
    """Generate a shared helper module (or local helper block) and rewrite all call sites."""
    edits: dict[str, list[tuple[dict, str]]] = defaultdict(list)
    declarations: list[str] = []
    evidence: list[dict] = []
    arguments: dict[str, set[str]] = defaultdict(set)

    for idx, candidate in enumerate(candidates, 1):
        name = f"shared_{idx}"
        qualified = name if local else f"{namespace}.{name}"
        seed_id, seed = candidate["seed"]
        calls_log: list[dict] = []
        for item_id, site, args in sorted(candidate["calls"], key=lambda call: call[1]["start"]):
            application = " ".join([qualified, *args])
            replacement = f"have {site['name']} := {application}"
            if local and not calls_log:
                indent_str = line_indent(texts[item_id].encode("utf-8"), site["start"])
                helper = "have " + name + candidate["body"]
                replacement = helper.replace("\n", "\n" + indent_str) + "\n" + indent_str + replacement
            edits[item_id].append((site, replacement))
            arguments[item_id].update(args)
            calls_log.append(
                {
                    "item": item_id,
                    "local_name": site["name"],
                    "arguments": args,
                    "source_start_byte": site["start"],
                }
            )
        declarations.append(f"theorem {name}{candidate['body']}\n")
        evidence.append(
            {
                "name": qualified,
                "seed_item": seed_id,
                "seed_local_name": seed["name"],
                "seed_source_start_byte": seed["start"],
                "call_sites": calls_log,
            }
        )

    uses = tuple(edits)
    removed: list[dict] = []
    for item_id in uses:
        if local:
            continue
        replaced = {s["name"] for s, _ in edits[item_id]}
        for site in sites.get(item_id, ()):
            if (
                site["name"] not in replaced | arguments[item_id]
                and not site["in_body"]
                and site["users"]
                and set(site["users"]) <= replaced
            ):
                edits[item_id].append((site, ""))
                removed.append(
                    {"item": item_id, "local_name": site["name"], "former_users": site["users"]}
                )

    changed = {
        item_id: splice_bytes(text, edits.get(item_id, []), require_have_prefix=True)
        for item_id, text in texts.items()
    }
    shared_source = (
        None
        if local or not declarations
        else (
            format_imports(base_imports)
            + f"\nnamespace {namespace}\n\n"
            + "\n".join(declarations)
            + f"\nend {namespace}\n"
        )
    )
    return changed, shared_source, uses, {"lemmas": evidence, "removed_bindings": removed}


def verify_shared_reachability(declarations: list[dict], shared_module: str) -> dict[str, list[str]]:
    """Return mapping of shared declaration name -> list of target names that actually reach it."""
    reached: dict[str, list[str]] = {}
    for decl in declarations:
        if decl["module"] == shared_module:
            reached[decl["name"]] = list(decl.get("reachable_from_targets", ()))
    return reached
