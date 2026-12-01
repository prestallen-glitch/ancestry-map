"""Family-line (branch) tagging for Lineage Compass maps.

Every person gets:
  side       "root" (the starting person), "paternal", "maternal", "both" (pedigree collapse)
             or, for multi-root maps (e.g. four grandparents), the root's own side if known;
  branchId   the person's primary line ("FF", "FM", "MF", "MM", "paternal", "maternal",
             "line1".., or "root");
  branchIds  every selectable line the person belongs to (a parent belongs to both of
             their parents' grandparent lines), used by the "Filter lines" control;
  branchLabel e.g. "Father's Father — Allen".

Labels only ever use surnames of people who are NOT living, so the summary never
reveals a living relative.
"""

from __future__ import annotations

from collections import deque
from typing import Any

BRANCH_ORDER = ["FF", "FM", "MF", "MM", "paternal", "maternal"]
BRANCH_COLORS = {
    "FF": "#7ea0b8", "FM": "#9b7bb8", "MF": "#d4b26a", "MM": "#c96b5a",
    "paternal": "#7ea0b8", "maternal": "#c96b5a",
}
LINE_COLORS = ["#7ea0b8", "#9b7bb8", "#d4b26a", "#c96b5a", "#7b9e8a", "#c4844a", "#b8876b", "#e0a45a"]
GP_TITLES = {"FF": "Father's Father", "FM": "Father's Mother", "MF": "Mother's Father", "MM": "Mother's Mother"}
SIDE_TITLES = {"paternal": "Paternal", "maternal": "Maternal"}


def _surname_along(by_id: dict[str, dict[str, Any]], pid: str | None, prefer: str = "fatherId", depth: int = 4) -> str | None:
    """Surname of `pid` if they're not living, otherwise of their nearest non-living forebear."""
    seen = 0
    while pid and pid in by_id and seen <= depth:
        p = by_id[pid]
        if not p.get("living") and not p.get("isRootAnchor") and (p.get("surname") or "").strip():
            s = p["surname"].strip()
            if s.lower() not in ("living", "private", "unknown"):
                return s
        pid = p.get(prefer) or p.get("motherId" if prefer == "fatherId" else "fatherId")
        seen += 1
    return None


def _label(title: str, surname: str | None) -> str:
    return f"{title} — {surname}" if surname else title


def tag_branches(people: list[dict[str, Any]], root_ids: list[str] | None) -> list[dict[str, Any]]:
    """Tag people in place (and return the branch definitions found)."""
    by_id = {p.get("id"): p for p in people if p.get("id")}
    roots = [r for r in (root_ids or []) if r in by_id]
    for p in people:
        p["branchIds"] = []
        p.pop("branchId", None)
    defs: dict[str, dict[str, Any]] = {}

    if len(roots) == 1:
        root = by_id[roots[0]]
        root.update(side="root", branchId="root", branchIds=["root"], branchLabel="Starting person")
        # paths: list of codes from the root: "F", "M", "FF", "FMF", ...
        paths: dict[str, list[str]] = {}
        queue: deque[tuple[str, str]] = deque()
        for key, code in (("fatherId", "F"), ("motherId", "M")):
            if root.get(key) in by_id:
                queue.append((root[key], code))
        seen: set[tuple[str, str]] = set()
        while queue:
            pid, path = queue.popleft()
            key2 = (pid, path[:2])
            if key2 in seen or len(path) > 40:
                continue
            seen.add(key2)
            paths.setdefault(pid, []).append(path)
            p = by_id[pid]
            for key, code in (("fatherId", "F"), ("motherId", "M")):
                if p.get(key) in by_id and p[key] not in roots:
                    queue.append((p[key], path + code))
        # Which grandparent lines exist at all?
        gp_present = {path[:2] for ps in paths.values() for path in ps if len(path) >= 2}
        for code in ("FF", "FM", "MF", "MM"):
            if code in gp_present:
                gp = by_id.get((by_id.get(root.get("fatherId" if code[0] == "F" else "motherId")) or {})
                                .get("fatherId" if code[1] == "F" else "motherId"))
                surname = _surname_along(by_id, gp.get("id") if gp else None)
                defs[code] = {"id": code, "side": "paternal" if code[0] == "F" else "maternal",
                              "surname": surname, "label": _label(GP_TITLES[code], surname)}
        for side_code, side in (("F", "paternal"), ("M", "maternal")):
            if not any(c.startswith(side_code) for c in gp_present) and root.get("fatherId" if side_code == "F" else "motherId") in by_id:
                parent_id = root.get("fatherId" if side_code == "F" else "motherId")
                surname = _surname_along(by_id, parent_id)
                defs[side] = {"id": side, "side": side, "surname": surname, "label": _label(SIDE_TITLES[side], surname)}
        for pid, ps in paths.items():
            p = by_id[pid]
            ids: list[str] = []
            sides = set()
            for path in ps:
                side = "paternal" if path[0] == "F" else "maternal"
                sides.add(side)
                if len(path) >= 2:
                    ids.append(path[:2])
                else:  # a parent: belongs to every grandparent line above them, or to the side line
                    sub = [c for c in ("FF", "FM", "MF", "MM") if c[0] == path[0] and c in defs]
                    ids.extend(sub or [side])
            ids = [i for i in dict.fromkeys(ids) if i in defs]
            primary = min(ps, key=len)
            side = sides.pop() if len(sides) == 1 else "both"
            p["side"] = side
            p["branchIds"] = ids
            p["branchId"] = primary[:2] if len(primary) >= 2 else ("paternal" if primary[0] == "F" else "maternal")
            p["branchLabel"] = defs.get(p["branchId"], {}).get("label") or (
                "Father" if primary == "F" else "Mother" if primary == "M" else p["branchId"])
    elif len(roots) > 1:
        owner: dict[str, list[str]] = {}
        for i, rid in enumerate(roots, start=1):
            bid = f"line{i}"
            root = by_id[rid]
            surname = _surname_along(by_id, rid)
            side = root.get("side") if root.get("side") in ("paternal", "maternal") else "root"
            given = (root.get("given") or (root.get("name") or "").split(" ")[0] or "").strip()
            title = f"{given} {surname}".strip() if not root.get("living") else ""
            defs[bid] = {"id": bid, "side": side, "surname": surname,
                         "label": f"{title}'s line" if title else _label(f"Line {i}", surname)}
            queue2: deque[str] = deque([rid])
            seen2: set[str] = set()
            while queue2:
                pid = queue2.popleft()
                if pid in seen2:
                    continue
                seen2.add(pid)
                owner.setdefault(pid, []).append(bid)
                for key in ("fatherId", "motherId"):
                    if by_id.get(pid, {}).get(key) in by_id:
                        queue2.append(by_id[pid][key])
        for pid, bids in owner.items():
            p = by_id[pid]
            sides = {defs[b]["side"] for b in bids}
            p["branchIds"] = list(dict.fromkeys(bids))
            p["branchId"] = bids[0]
            p["branchLabel"] = defs[bids[0]]["label"]
            if not p.get("side") or p.get("side") not in ("paternal", "maternal"):
                p["side"] = sides.pop() if len(sides) == 1 else "both"
    for p in people:
        p.setdefault("branchId", None)
        p.setdefault("branchLabel", None)
        p.setdefault("side", p.get("side"))
    return list(defs.values())


def branch_summary(people: list[dict[str, Any]], defs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """[{id, label, side, surname, color, count}] for lines that have at least one mapped person."""
    counts: dict[str, int] = {}
    for p in people:
        for b in p.get("branchIds") or []:
            counts[b] = counts.get(b, 0) + 1
    order = {k: i for i, k in enumerate(BRANCH_ORDER)}
    out = []
    for i, d in enumerate(sorted(defs, key=lambda d: (order.get(d["id"], 50), d["id"]))):
        if not counts.get(d["id"]):
            continue
        color = BRANCH_COLORS.get(d["id"]) or LINE_COLORS[i % len(LINE_COLORS)]
        out.append({"id": d["id"], "label": d["label"], "side": d["side"], "surname": d.get("surname"),
                    "color": color, "count": counts[d["id"]]})
    return out


def apply_to_map(data: dict[str, Any], force: bool = False) -> dict[str, Any]:
    """Make sure a map JSON carries branch tags on people, markers and edges, plus `branches`.

    Uses tags already set before living people were removed (more accurate: links through a
    living parent are known then); otherwise tags from the parent links still in the map.
    """
    people = data.get("people") or []
    meta = data.get("meta") or {}
    root_ids = meta.get("rootIds") or ([meta["rootId"]] if meta.get("rootId") else [])
    pre = meta.get("branchDefs")
    if force or pre is None or any("branchIds" not in p for p in people):
        defs = tag_branches(people, root_ids)
    else:
        defs = pre
    by_id = {p.get("id"): p for p in people}

    def tags(pid: str | None) -> dict[str, Any]:
        p = by_id.get(pid) or {}
        return {"side": p.get("side"), "branchId": p.get("branchId"), "branchIds": list(p.get("branchIds") or [])}

    for m in data.get("markers") or []:
        m.update(tags(m.get("personId")))
    for e in data.get("edges") or []:
        e.update(tags(e.get("personId") if e.get("kind") == "life" else e.get("parentId")))
    data["branches"] = branch_summary([p for p in people if not p.get("isRootAnchor")], defs)
    meta.pop("branchDefs", None)
    return data
