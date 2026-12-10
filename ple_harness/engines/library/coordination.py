"""Document coordination checks: revised schedules, tag cross-references and DXF revisions."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from ..cad import parse_dxf
from ..core import I, R, calc, need

D = "cad"


@calc("schedule_diff", D, "Compare two revisions of a schedule or table",
      "Rows added, removed and changed between two revisions, matched on a key column.",
      "match rows by key; compare every other column as trimmed text, numbers by value",
      [I("before", "list", "-", "list of row objects from the older revision"),
       I("after", "list", "-", "list of row objects from the newer revision"),
       I("key", "str", "-", "column that identifies a row, e.g. tag or mark")],
      "differences", "Set comparison", "drawing, door, equipment and panel schedule revisions",
      "only compares what you extracted; duplicate keys are rejected", ("revision", "schedule", "diff", "compare", "changes"))
def schedule_diff(before: list, after: list, key: str) -> dict:
    def index(rows, name):
        out = {}
        for row in rows:
            need(isinstance(row, dict) and key in row, f"every {name} row needs the key column {key!r}")
            k = str(row[key]).strip()
            need(k not in out, f"duplicate key {k!r} in {name}")
            out[k] = row
        return out

    def norm(v):
        s = str(v).strip()
        try:
            return float(s.replace(",", ""))
        except ValueError:
            return s

    a, b = index(before, "before"), index(after, "after")
    added = [k for k in b if k not in a]
    removed = [k for k in a if k not in b]
    changed = [{"key": k, "column": c, "before": a[k].get(c), "after": b[k].get(c)}
               for k in a if k in b for c in sorted(set(a[k]) | set(b[k])) if c != key
               and norm(a[k].get(c, "")) != norm(b[k].get(c, ""))]
    tr = [f"added: {added}", f"removed: {removed}"] + [f"{d['key']}.{d['column']}: {d['before']!r} -> {d['after']!r}" for d in changed]
    return R(len(added) + len(removed) + len(changed), "differences", tr, added=added, removed=removed, changed=changed)


@calc("tag_crosscheck", D, "Cross-check tags between drawings and a schedule",
      "Tags referenced but not scheduled, scheduled but never shown, and tags listed twice.",
      "set differences after removing case, spaces, hyphens and underscores",
      [I("drawing_tags", "list", "-", "tags as they appear on drawings (repeats are fine)"),
       I("schedule_tags", "list", "-", "tags as listed in the schedule")],
      "problems", "Set comparison", "equipment, door, panel and detail-callout coordination",
      "loose matching can merge tags that differ only in punctuation: spelling variants are reported",
      ("tag", "cross reference", "coordination", "missing", "callout"))
def tag_crosscheck(drawing_tags: list, schedule_tags: list) -> dict:
    def norm(t):
        return "".join(ch for ch in str(t).upper() if ch not in " -_")

    shown, listed = {}, {}
    for t in drawing_tags:
        shown.setdefault(norm(t), set()).add(str(t))
    for t in schedule_tags:
        listed.setdefault(norm(t), set()).add(str(t))
    counts = Counter(norm(t) for t in schedule_tags)
    unscheduled = sorted(min(shown[k]) for k in shown if k not in listed)
    unused = sorted(min(listed[k]) for k in listed if k not in shown)
    dup = sorted(min(listed[k]) for k, c in counts.items() if c > 1)
    variants = sorted(sorted(shown[k] | listed[k]) for k in shown if k in listed and len(shown[k] | listed[k]) > 1)
    tr = [f"on drawings, not scheduled: {unscheduled}", f"scheduled, not on drawings: {unused}",
          f"listed twice in schedule: {dup}", f"spelling variants: {variants}"]
    return R(len(unscheduled) + len(unused) + len(dup), "problems", tr, unscheduled=unscheduled, unused=unused,
             duplicates=dup, variants=variants)


def _signature(e: dict, nd: int) -> tuple:
    def r(seq):
        return tuple(round(float(v), nd) + 0.0 for v in seq)

    t = e["type"]
    if t == "LINE":
        geo = tuple(sorted((r(e["start"]), r(e["end"]))))
    elif t in ("CIRCLE", "ARC"):
        geo = (r(e["center"]), r([e["radius"], e.get("a0", 0), e.get("a1", 0)]))
    elif t in ("LWPOLYLINE", "POLYLINE"):
        geo = (tuple(r(p) for p in e["points"]), e["closed"])
    elif t in ("TEXT", "MTEXT"):
        geo = (r(e["insert"]), e["text"])
    elif t == "INSERT":
        geo = (r(e["insert"]), e["block"], r(e["scale"]), r([e["rotation"]]))
    elif t == "DIMENSION":
        geo = (r(e["def_point"]), r([e["measurement"]]), e["text"])
    else:
        geo = tuple(sorted((c, v) for c, v in e["data"] if c not in (5, 330)))
    return (t, e["layer"], geo)


@calc("dxf_diff", D, "Entity-level difference between two DXF revisions",
      "Entities added and removed between two ASCII DXF files; a moved or edited entity shows as one of each.",
      "multiset difference of (type, layer, rounded geometry or text)",
      [I("path_a", "file", "-", "older .dxf"), I("path_b", "file", "-", "newer .dxf"),
       I("decimals", "int", "-", "coordinate rounding in drawing units", 3, lo=0, hi=8)],
      "differences", "DXF reference (ASCII)", "checking that a drawing revision changed only what was asked",
      "block definitions are not expanded; a reversed polyline counts as a change", ("revision", "dxf", "diff", "drawing", "compare"))
def dxf_diff(path_a: str, path_b: str, decimals: int) -> dict:
    a, b = (Counter(_signature(e, decimals) for e in parse_dxf(Path(p).read_text(errors="replace"))["entities"])
            for p in (path_a, path_b))
    removed, added = list((a - b).elements()), list((b - a).elements())
    show = lambda rows: [{"type": t, "layer": ly, "geometry": repr(g)[:120]} for t, ly, g in rows[:30]]
    tr = [f"unchanged: {sum((a & b).values())}", f"removed: {len(removed)}", f"added: {len(added)}"]
    return R(len(removed) + len(added), "differences", tr, removed=show(removed), added=show(added),
             unchanged=sum((a & b).values()))
