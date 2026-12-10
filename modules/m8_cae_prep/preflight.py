"""Constraint preflight for decks produced by the VAIPER M8 template."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


@dataclass
class Card:
    keyword: str
    options: dict[str, str]
    rows: list[list[str]] = field(default_factory=list)
    nodes: set[int] = field(default_factory=set)


@dataclass
class Deck:
    cards: list[Card] = field(default_factory=list)
    inputs: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


_DATA_CARDS = {"NSET", "EQUATION", "BOUNDARY", "CLOAD"}
_MODEL_CARDS = _DATA_CARDS | {"NODE", "RIGID BODY", "STEP", "END STEP", "INCLUDE", "STATIC", "FREQUENCY"}
_UNSUPPORTED_CONSTRAINTS = {"MPC", "TIE", "COUPLING", "KINEMATIC COUPLING", "DISTRIBUTING COUPLING"}


def _read_deck(path: Path, cache: dict[Path, Deck], *, reviewed_assembly: bool = False) -> Deck:
    if path in cache:
        return cache[path]
    result = Deck()
    digest = hashlib.sha256()
    current = None
    try:
        if path.is_symlink():
            raise ValueError("Symbolic-link inputs are outside the M8 deck template.")
        with path.open("rb") as inp:
            for line_no, raw in enumerate(inp, 1):
                digest.update(raw)
                line = raw.decode("utf-8-sig").strip()
                if not line or line.startswith("**"):
                    continue
                if line.startswith("*"):
                    keyword, *parameters = [part.strip() for part in line[1:].split(",")]
                    keyword = keyword.upper()
                    if keyword in _UNSUPPORTED_CONSTRAINTS and not (reviewed_assembly and keyword == "TIE"):
                        result.errors.append(f"{path.name}:{line_no}: *{keyword} is outside the checked template.")
                    current = None
                    if keyword in _MODEL_CARDS or (reviewed_assembly and keyword in {"NODE PRINT", "PLASTIC"}):
                        options = {}
                        for parameter in parameters:
                            key, _, value = parameter.partition("=")
                            options[key.strip().upper()] = value.strip().strip("\"'")
                        current = Card(keyword, options)
                        result.cards.append(current)
                    continue
                if current and current.keyword == "NODE":
                    node = int(line.split(",", 1)[0])
                    if node in current.nodes:
                        result.errors.append(f"{path.name}:{line_no}: Duplicate node {node}.")
                    current.nodes.add(node)
                elif current and (current.keyword in _DATA_CARDS or current.keyword == "PLASTIC"):
                    current.rows.append([token.strip() for token in line.split(",")])
        result.inputs[path.name] = digest.hexdigest()
    except (OSError, ValueError) as exc:
        result.errors.append(f"{path.name}: {exc}")
    cache[path] = result
    return result


def inspect_calculix_deck(deck_path: Path, *, cache: dict[Path, Deck] | None = None,
                         working_load: float | None = None, plastic_curve: list | None = None) -> dict:
    """Check declared constraints and references. This does not solve for model stability."""
    cache = {} if cache is None else cache
    cards, inputs, errors = [], {}, []
    referenced: set[str] = set()

    def expand(path: Path, active: set[Path]) -> None:
        referenced.add(path.name)
        if path in active:
            errors.append(f"Recursive include: {path.name}.")
            return
        parsed = _read_deck(path, cache, reviewed_assembly=working_load is not None)
        errors.extend(parsed.errors)
        inputs.update(parsed.inputs)
        for card in parsed.cards:
            if card.keyword != "INCLUDE":
                cards.append(card)
                continue
            name = card.options.get("INPUT", "")
            if not name or "/" in name or "\\" in name or ":" in name or name in {".", ".."}:
                errors.append(f"{path.name}: *INCLUDE must name a file beside the deck.")
            else:
                expand(deck_path.parent / name, active | {path})

    expand(deck_path, set())
    if errors:
        return {"deck": deck_path.name, "status": "FAIL", "issues": list(dict.fromkeys(errors)), "inputs": inputs,
                "referenced_files": sorted(referenced)}

    nodes: set[int] = set()
    sets: dict[str, set[int]] = {}
    for card in cards:
        if card.keyword == "NODE":
            if repeated := nodes & card.nodes:
                errors.append(f"Node IDs are defined more than once, including {min(repeated)}.")
            nodes.update(card.nodes)
            if name := card.options.get("NSET"):
                sets.setdefault(name.upper(), set()).update(card.nodes)
    set_rows: dict[str, list[Card]] = {}
    for card in cards:
        if card.keyword == "NSET" and (name := card.options.get("NSET")):
            set_rows.setdefault(name.upper(), []).append(card)

    def resolve_set(name: str, active: set[str]) -> set[int]:
        if name in active or (name not in set_rows and name not in sets):
            raise ValueError(f"Missing or recursive node set {name}.")
        for card in set_rows.pop(name, []):
            members = sets.setdefault(name, set())
            for row in card.rows:
                entries = [token for token in row if token]
                if "GENERATE" in card.options:
                    first, last = map(int, entries[:2])
                    stride = int(entries[2]) if len(entries) > 2 else 1
                    if stride <= 0 or last < first or (last - first) // stride + 1 > len(nodes):
                        raise ValueError(f"Invalid generated range in node set {name}.")
                    members.update(range(first, last + 1, stride))
                else:
                    for token in entries:
                        members.update({int(token)} if token.isdigit() else resolve_set(token.upper(), active | {name}))
        return sets.get(name, set())

    def targets(target: str) -> set[int]:
        found = {int(target)} if target.isdigit() else resolve_set(target.upper(), set())
        if not found:
            raise ValueError(f"Empty node set {target}.")
        if missing := found - nodes:
            raise ValueError(f"{target} references undefined node {min(missing)}.")
        return found

    rigid: dict[str, tuple[set[int], int, int]] = {}
    dependent: set[tuple[int, int]] = set()
    equations: dict[tuple[int, int], set[tuple[int, int]]] = {}
    reference_nodes: set[int] = set()
    coupled_nodes: set[int] = set()
    steps = []
    boundary: dict[tuple[int, int], float] = {}
    loads: dict[tuple[int, int], float] = {}
    local_boundary: dict[tuple[int, int], float] = {}
    procedure = ""
    in_step = False
    print_sets: list[set[str]] = []
    output_sets: set[str] = set()

    def equation(card: Card) -> None:
        terms = iter([token for row in card.rows for token in row if token])
        while (count := next(terms, None)) is not None:
            n = int(count)
            if n < 2:
                raise ValueError("An equation requires at least two terms.")
            dofs = []
            for _ in range(n):
                node, direction, coefficient = int(next(terms)), int(next(terms)), float(next(terms))
                if node not in nodes or direction not in range(1, 4) or not math.isfinite(coefficient):
                    raise ValueError(f"Invalid equation term at node {node}, DOF {direction}.")
                dofs.append((node, direction, coefficient))
            first = dofs[0][:2]
            if dofs[0][2] == 0 or first in dependent or sum(term[:2] == first for term in dofs) > 1:
                raise ValueError(f"Invalid or repeated dependent equation DOF {first}.")
            dependent.add(first)
            equations[first] = {term[:2] for term in dofs[1:] if term[2] != 0}

    for card in cards:
        try:
            if card.keyword == "RIGID BODY":
                name = card.options["NSET"].upper()
                members = targets(name)
                ref, rot = (int(card.options[key]) for key in ("REF NODE", "ROT NODE"))
                if len({ref, rot}) != 2 or not {ref, rot} <= nodes:
                    raise ValueError(f"{name}: Missing or duplicate rigid-body reference/rotation nodes.")
                if members & (coupled_nodes | reference_nodes | {ref, rot}) or {ref, rot} & (reference_nodes | coupled_nodes):
                    raise ValueError(f"{name}: Rigid bodies overlap or reuse reference nodes as dependent nodes.")
                rigid[name] = (members, ref, rot)
                reference_nodes.update((ref, rot))
                coupled_nodes.update(members)
            elif card.keyword == "EQUATION":
                equation(card)
            elif card.keyword == "STEP":
                if in_step:
                    raise ValueError("A step is missing *END STEP.")
                in_step = True
                local_boundary = {}
                procedure = ""
                output_sets = set()
            elif card.keyword in {"STATIC", "FREQUENCY"}:
                procedure = card.keyword
            elif card.keyword == "END STEP":
                if not in_step or not procedure:
                    raise ValueError("A step has no supported analysis procedure.")
                steps.append((procedure, boundary.copy(), loads.copy()))
                print_sets.append(output_sets)
                in_step = False
            elif card.keyword == "NODE PRINT" and in_step:
                output_sets.add(card.options.get("NSET", "").upper())
            elif card.keyword in {"BOUNDARY", "CLOAD"}:
                is_boundary = card.keyword == "BOUNDARY"
                values = boundary if is_boundary else loads
                if card.options.get("OP", "").upper() == "NEW":
                    values.clear()
                    if is_boundary:
                        local_boundary.clear()
                for row in card.rows:
                    first = int(row[1])
                    last = int(row[2]) if is_boundary and len(row) > 2 and row[2] else first
                    pos = 3 if is_boundary else 2
                    value = float(row[pos]) if len(row) > pos and row[pos] else 0.0
                    if not 1 <= first <= last <= 3 or not math.isfinite(value):
                        raise ValueError(f"Invalid *{card.keyword} DOF range or value for {row[0]}.")
                    for node in targets(row[0]):
                        for dof in range(first, last + 1):
                            key = (node, dof)
                            if is_boundary and key in local_boundary and local_boundary[key] != value:
                                raise ValueError(f"Conflicting boundary values at node {node}, DOF {dof}.")
                            values[key] = value
                            if is_boundary:
                                local_boundary[key] = value
        except (ValueError, KeyError, IndexError, StopIteration) as exc:
            errors.append(str(exc) or f"Incomplete *{card.keyword} data.")

    if in_step or not steps:
        errors.append("Missing a complete CalculiX analysis step.")
    anchors = {}
    for role in ("FLOOR", "TRACK"):
        coupling = rigid.get(f"NSET_{role}_COUPLED")
        if not coupling and working_load is None:
            errors.append(f"Missing {role.lower()} rigid coupling.")
        elif coupling:
            anchors[role] = {(node, degree) for node in coupling[1:] for degree in range(1, 4)}
    if conflict := sorted(key for key in dependent if key[0] in coupled_nodes):
        errors.append(f"An equation and a rigid body share dependent DOFs, including {conflict[0]}.")
    if conflict := sorted(key for key in dependent if key[0] in reference_nodes):
        errors.append(f"A rigid-body reference is dependent in an explicit equation at {conflict[0]}.")
    # Eliminate equations with no remaining dependencies. Anything left is
    # cyclic or depends on a cycle, so CalculiX cannot decascade the equations.
    remaining = {key: upstream & equations.keys() for key, upstream in equations.items()}
    while remaining and (independent := {key for key, upstream in remaining.items() if not upstream}):
        remaining = {key: upstream - independent for key, upstream in remaining.items() if key not in independent}
    if remaining:
        errors.append(f"Cyclic equation dependency involving {min(remaining)}.")
    for number, (procedure, fixed, forces) in enumerate(steps, 1):
        prefix = f"Step {number}"
        if conflict := sorted(key for key in fixed if key in dependent or key[0] in coupled_nodes):
            node, degree = conflict[0]
            errors.append(f"{prefix}: {len(conflict)} dependent DOFs are also directly prescribed "
                          f"(first: node {node}, DOF {degree}).")
        if missing := sorted(key for key in anchors.get("FLOOR", set()) if fixed.get(key) != 0.0):
            errors.append(f"{prefix}: Floor reference or rotation is not grounded at {missing[0]}.")
        if conflict := sorted(anchors.get("TRACK", set()) & fixed.keys()):
            errors.append(f"{prefix}: Track reference or rotation is directly prescribed at {conflict[0]}.")
        if conflict := sorted(key for key, value in forces.items() if value and
                              (key in fixed or key in dependent or key[0] in coupled_nodes)):
            errors.append(f"{prefix}: Nonzero load on a constrained DOF {conflict[0]}.")
        if working_load is None and number == 1 and procedure == "STATIC" and not any(forces.values()):
            errors.append(f"{prefix}: No nonzero working load is defined.")
        if procedure == "FREQUENCY":
            try:
                cg_nodes = targets("NSET_SEAT_CG")
                if any((node, degree) not in dependent for node in cg_nodes for degree in range(1, 4)):
                    errors.append(f"{prefix}: Seat CG is missing an equation for one or more translations.")
            except ValueError as exc:
                errors.append(f"{prefix}: {exc}")

    if working_load is not None:
        names = ("NSET_TRACK_SEATED_REF", "NSET_TRACK_REF", "NSET_TRACK_UNLOAD_REF")
        try:
            references = [targets(name) for name in names]
            if len(references[0]) != 1 or any(group != references[0] for group in references[1:]):
                raise ValueError("Seating, load, and unloading must measure the same single track reference node.")
            node = next(iter(references[0]))
            if len(steps) != 3:
                raise ValueError("Provide three static steps in order: seat under preload, apply working load, unload.")
            seated_loads = {key: value for key, value in steps[0][2].items() if value}
            for i, ((procedure, fixed, forces), name) in enumerate(zip(steps, names)):
                if procedure != "STATIC" or not fixed or name not in print_sets[i]:
                    raise ValueError(f"Step {i + 1} must be static with supports and *NODE PRINT for {name}.")
                vector = tuple(forces.get((node, dof), 0.0) for dof in range(1, 4))
                if vector != (0.0, 0.0, working_load if i == 1 else 0.0):
                    raise ValueError(f"Step {i + 1} has the wrong working force at the track reference.")
                other_loads = {key: value for key, value in forces.items() if value and key[0] != node}
                if other_loads != seated_loads:
                    raise ValueError(f"Step {i + 1} changes a seated concentrated load outside the working-load reference.")
            curves = [[[float(x) for x in row[:2]] for row in card.rows]
                      for card in cards if card.keyword == "PLASTIC"]
            if plastic_curve not in curves:
                raise ValueError("Deck must contain the reviewed true-stress/plastic-strain curve.")
        except ValueError as exc:
            errors.append(str(exc))

    return {"deck": deck_path.name, "status": "FAIL" if errors else "PASS",
            "issues": list(dict.fromkeys(errors)), "inputs": inputs, "referenced_files": sorted(referenced)}


def run_m8_preflight(mesh_dir: Path, concept_id: str, cases: list[dict]) -> dict:
    """Check every planned deck against the actual files in the run."""
    cache: dict[Path, Deck] = {}
    results = []
    fingerprints: dict[str, str | None] = {}
    for case in cases:
        name = f"{concept_id}_{case['load_case_id']}.inp"
        if Path(name).name != name:
            raise ValueError("Invalid deck filename in the saved verification plan.")
        result = inspect_calculix_deck(mesh_dir / name, cache=cache)
        fingerprints.update(result["inputs"])
        results.append({"activity_id": case["dvp_id"], **result,
                        "checked_files": _deck_fingerprints(mesh_dir, concept_id, result, fingerprints)})
    passed = sum(result["status"] == "PASS" for result in results)
    report = {"checked_at": datetime.now(timezone.utc).isoformat(), "passed": passed,
              "failed": len(results) - passed, "decks": results}
    if mesh_dir.is_dir():
        path = mesh_dir / "preflight_report.json"
        temporary = path.with_suffix(f".{uuid4().hex}.tmp")
        temporary.write_text(json.dumps(report, indent=2), encoding="utf-8")
        temporary.replace(path)
    return report


def _deck_fingerprints(mesh_dir: Path, concept: str, row: dict, cache: dict[str, str | None]) -> dict:
    files = dict.fromkeys([row["deck"], f"{concept}_mesh.inp", f"{concept}_sets.inp",
                          *row.get("referenced_files", row["inputs"])])
    for name in files:
        if name not in cache:
            path = mesh_dir / name
            try:
                if not name or "/" in name or "\\" in name or ":" in name or path.is_symlink():
                    raise ValueError("Invalid deck input.")
                with path.open("rb") as stream:
                    cache[name] = hashlib.file_digest(stream, "sha256").hexdigest()
            except (OSError, ValueError):
                cache[name] = None
        files[name] = cache[name]
    return files


def current_preflight(mesh_dir: Path, concept: str, cases: list[dict], report: dict) -> dict:
    """Show which preflight rows still describe the saved deck inputs."""
    if not report.get("decks") or not concept:
        return report
    rows = {row["activity_id"]: row for row in report["decks"]}
    cache: dict[str, str | None] = {}
    results = []
    for case in cases:
        activity = case["dvp_id"]
        deck = f"{concept}_{case['load_case_id']}.inp"
        row = rows.get(activity)
        if not row or row["deck"] != deck:
            results.append({"activity_id": activity, "deck": deck, "status": "NOT_CHECKED", "issues": []})
            continue
        actual = _deck_fingerprints(mesh_dir, concept, row, cache)
        previous = row.get("checked_files")
        if previous is None:
            previous = {name: row["inputs"].get(name) for name in actual}
            # Old reports could omit unused or unparsed includes on failed decks.
            if row["status"] == "FAIL":
                results.append({**row, "status": "STALE", "issues": ["Recheck this archived failure."]})
                continue
        results.append(row if actual == previous else {
            **row, "status": "STALE", "issues": ["Deck inputs changed after preflight. Run preflight again."],
        })
    counts = {status: sum(row["status"] == status for row in results)
              for status in ("PASS", "FAIL", "STALE", "NOT_CHECKED")}
    return {**report, "decks": results, "passed": counts["PASS"], "failed": counts["FAIL"],
            "stale": counts["STALE"], "unchecked": counts["NOT_CHECKED"]}
