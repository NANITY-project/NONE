"""Failure databases for the RAW division: known ways engineering and CAD work goes wrong.

RAW has no engines and no critic, so this is all the help it gets besides the model. Two databases:
  general   engineering (units, sources, codes, loads, margins, selection, deliverable format)
  cad       CAD and design (drawing units, clearances, geometry validity, mesh checks, annotation)

RAW retrieves only the entries that match the step it is working on (`retrieve`), so a step about a spreadsheet
does not carry CAD warnings. Each entry says what goes wrong and the check that catches it. Entries are generic:
none names a task, a standard edition or a file. Add an entry when a dev-set failure shows a new pattern.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Failure:
    id: str
    title: str
    text: str                      # what goes wrong, and the check that catches it
    tags: tuple[str, ...]          # words in a step that make this entry relevant


GENERAL: list[Failure] = [
    Failure("G-units", "Unit slips",
            "mm vs m, N vs kN, Pa vs kPa, kW vs W, psf vs kPa, gpm vs L/s, per-1000-ft vs per-km. Write the unit beside "
            "every number, convert once at the boundary, then check the magnitude of the result against a rough hand estimate.",
            ("unit", "units", "convert", "conversion", "mm", "metre", "meter", "kn", "kpa", "psi", "psf", "gpm", "imperial", "si",
             "dimension", "length", "pressure", "flow", "power", "load")),
    Failure("G-superseded", "Superseded or conflicting documents",
            "When the files hold several revisions, addenda or conflicting statements, the latest governing one wins. Check "
            "dates, revision letters and words such as 'supersedes', 'replaces', 'addendum', 'RFI'. Record which one you used and why.",
            ("revision", "rev", "superseded", "addendum", "specification", "spec", "standard", "code", "document", "drawing",
             "requirement", "criteria", "governing", "conflict", "conflicting")),
    Failure("G-table", "Table values taken from memory or picked badly",
            "Take factors and table values from the files supplied, not from memory. Interpolate between rows instead of taking "
            "the nearest. When selecting a standard size, round UP to the next size that meets the requirement, never to the nearest.",
            ("table", "factor", "coefficient", "select", "size", "standard", "lookup", "interpolate", "ampacity", "pipe", "conductor",
             "breaker", "member", "section", "rating")),
    Failure("G-combo", "Load combinations",
            "Use the combinations the task names (strength or allowable-stress), include every load type that applies, and do not "
            "mix allowable-stress capacities with factored loads. State the governing combination and its number.",
            ("load", "combination", "combinations", "dead", "live", "wind", "seismic", "snow", "factored", "lrfd", "asd", "demand",
             "structural", "beam", "column", "foundation", "footing")),
    Failure("G-margin", "Margin direction and pass/fail",
            "Report capacity against demand in the stated direction (capacity/demand or demand/capacity) and name the limiting case. "
            "A pass or fail statement shows the two numbers behind it.",
            ("margin", "capacity", "demand", "utilisation", "utilization", "pass", "fail", "adequate", "adequacy", "compliance")),
    Failure("G-derate", "Derating and adjustment factors",
            "Temperature, grouping, altitude and similar factors multiply together and belong on the capacity side. Apply each once, "
            "from the source the task names, and show the product.",
            ("derate", "derating", "temperature", "ambient", "grouping", "adjustment", "correction", "altitude", "ampacity", "capacity")),
    Failure("G-defaults", "Silent defaults",
            "An efficiency, power factor, roughness, soil value, temperature or similar number with no source in the files is an "
            "assumption. Write it down as one, say why it is reasonable, and say how the result moves if it is wrong.",
            ("assume", "assumption", "assumptions", "default", "efficiency", "power", "factor", "roughness", "soil", "unspecified")),
    Failure("G-rounding", "Rounding too early",
            "Carry full precision through the chain and round only the reported value. Rounding an intermediate up or down can "
            "flip a pass/fail near the limit.",
            ("round", "rounding", "precision", "digits", "significant", "intermediate", "tolerance")),
    Failure("G-consistent", "Same quantity, different values",
            "A quantity that appears in several files, tables or the final message must carry one value everywhere. Generate every "
            "occurrence from one stored number instead of retyping it.",
            ("report", "summary", "schedule", "memo", "consistent", "consistency", "duplicate", "narrative", "calculations")),
    Failure("G-format", "Deliverable names and structure",
            "Use the exact file names, extensions and folder or zip layout the task states. Put files at the archive root unless a "
            "folder is asked for. Reopen each file after writing it to confirm it opens.",
            ("deliverable", "deliverables", "zip", "archive", "named", "format", "submit", "submission", "package", "xlsx", "pdf", "docx",
             "folder")),
    Failure("G-formulas", "Spreadsheet formulas never calculated",
            "A workbook written by a library holds formulas without stored results; a reader that loads stored values sees empty "
            "cells. Write the computed values, or recalculate (for example headless LibreOffice) and reopen to confirm numbers appear.",
            ("spreadsheet", "workbook", "excel", "xlsx", "sheet", "formula", "formulas", "cell", "cells", "schedule", "table")),
    Failure("G-complete", "Skipped parts of the request",
            "Tick off every file, section, table and question the task lists. Re-read the task's last paragraph: requirements often "
            "hide there. Nothing requested is left out, and nothing is left as a placeholder.",
            ("complete", "completeness", "requirement", "requirements", "section", "sections", "question", "questions", "checklist",
             "deliverable", "report")),
    Failure("G-sign", "Sign and datum conventions",
            "Check the sign convention (tension, moment, elevation, depth) and the datum before combining numbers from different "
            "files. A sign slip is invisible in a magnitude check.",
            ("sign", "elevation", "depth", "datum", "tension", "compression", "moment", "invert", "slope", "level", "settlement")),
    Failure("G-imports", "Libraries that are not installed",
            "Importing pandas, pypdf, ifcopenshell or any module the container lacks wastes steps and tempts a fallback that "
            "guesses. Use only the modules the environment note lists as installed, or the standard library; do not pip install.",
            ("import", "library", "module", "python", "script", "pandas", "pypdf", "ifcopenshell", "install", "read", "parse")),
    Failure("G-placeholder", "Placeholder or thin deliverable",
            "A file that says placeholder, dummy, sample, approximated or TODO, or that is a few lines long beside a task that "
            "describes a full package, scores as missing. Write the real content. If something cannot be computed, say so in the "
            "document and give the best supported value with its basis, never a stand-in.",
            ("placeholder", "dummy", "stub", "todo", "calculations", "report", "basis", "memo", "deliverable", "write", "document",
             "package", "complete")),
    Failure("G-guessed", "Dimensions guessed instead of measured",
            "Never take a size from a quick look at raw text (counting lines, reading the first coordinates). Measure it from the "
            "files with a reader, then check two sources against each other (model, drawing, scan). When the task says the "
            "as-built condition differs from the drawings, the as-built source governs and the difference is itself a finding.",
            ("geometry", "footprint", "dimension", "dimensions", "extent", "extents", "as-built", "ifc", "model", "scan", "point",
             "cloud", "drawing", "height", "parapet", "pier", "piers", "wall", "walls", "door")),
    Failure("G-asserted", "Result stated without computing it",
            "Every result carries a basis: the calculation you ran or the place you read it. A statement such as 'all rows are "
            "valid' or 'precision 1.0' with nothing behind it is a claim, not a result: compute it (count the rows you checked) or "
            "leave it out.",
            ("result", "results", "check", "verify", "register", "valid", "precision", "pass", "summary", "agree", "agreement")),
    Failure("G-paths", "Retyped or misspelled file names",
            "Copy a path from the output of ls or find instead of typing it again. A one-letter slip reads as a missing file and "
            "can lead to inventing the content.",
            ("file", "files", "path", "read", "open", "input", "load", "model", "folder", "directory")),
    Failure("G-archive", "Archive layout and exact file list",
            "Build the archive with the packer or zipfile using base names at the root, then list it and compare it with the task's "
            "list: no extra files, no folder level, none missing, names spelled exactly. A scratch file left in the folder ships.",
            ("zip", "archive", "submission", "package", "exactly", "files", "deliverable", "deliverables", "pack")),
]

CAD: list[Failure] = [
    Failure("C-units", "Drawing and model units",
            "Check the file's declared units (for DXF, $INSUNITS) and the scale before trusting any extent. Millimetre, metre and "
            "inch drawings look alike until the bounding box is checked against a known dimension.",
            ("dxf", "dwg", "drawing", "cad", "units", "scale", "extent", "model", "geometry", "plan", "draw", "layout")),
    Failure("C-clearance", "Clearance measured the wrong way",
            "Clearance is surface to surface, not centre to centre. For pipes and ducts add the insulation and use the radius, not the "
            "diameter. Check the gap with a geometry routine, not by eye.",
            ("clearance", "clash", "gap", "pipe", "duct", "cable", "tray", "route", "routing", "separation", "interference", "distance")),
    Failure("C-diameter", "Radius or diameter",
            "Confusing radius with diameter doubles or halves a size. Confirm which one every input and every calculator expects.",
            ("radius", "diameter", "pipe", "cylinder", "circle", "bore", "hole", "round", "od", "id")),
    Failure("C-closed", "Open or self-crossing polygons",
            "Close each outline and check that it does not cross itself before computing an area or testing containment. A reversed "
            "vertex order gives a negative area; report the magnitude and keep the orientation consistent.",
            ("polygon", "area", "outline", "boundary", "perimeter", "contour", "footprint", "inside", "containment", "room", "zone")),
    Failure("C-mesh", "Invalid meshes",
            "A mesh must be watertight, with outward normals and non-zero volume. STL has no units: state the assumed unit and check "
            "the bounding box against a known size.",
            ("stl", "mesh", "volume", "solid", "3d", "watertight", "printing", "model", "step", "triangle")),
    Failure("C-tolerance", "Signed deviation and tolerance stacks",
            "Report the signed deviation from the required dimension (a 1 mm miss shows as 1 mm), compare it with the tolerance in "
            "the right direction, and use worst-case or root-sum-square exactly as the task states.",
            ("tolerance", "tolerances", "deviation", "dimension", "dimensions", "fit", "stack", "allowance", "clearance", "limit")),
    Failure("C-edge", "Hole spacing and edge distance",
            "Check whether the rule measures from the hole's centre or its edge. Use the task's own definition and say which one you used.",
            ("hole", "holes", "bolt", "edge", "spacing", "pitch", "plate", "connection", "fastener", "flange")),
    Failure("C-layers", "Layers, names and annotation",
            "Put entities on the layers the task requires and generate dimension text from the same numbers that drew the geometry, "
            "so label and geometry cannot disagree.",
            ("layer", "layers", "annotation", "dimension", "label", "text", "note", "title", "block", "drawing", "dxf")),
    Failure("C-axes", "Axes, origin and handedness",
            "Confirm which axis is up, where the origin is and whether geometry is mirrored. Z-up and Y-up files differ, and a "
            "mirrored part passes every size check.",
            ("axis", "axes", "origin", "coordinate", "coordinates", "orientation", "mirror", "rotate", "position", "location", "grid")),
    Failure("C-bbox", "Bounding-box shortcuts",
            "A bounding-box clash test flags parts that only share an empty corner. Use it to screen, then confirm with real geometry "
            "or say that the result is a bounding-box result.",
            ("bounding", "box", "clash", "interference", "collision", "overlap", "fit", "assembly", "model", "mesh")),
    Failure("C-ezdxf", "ezdxf calls that do not exist",
            "In ezdxf, add_text takes the string and height, not insert=; place a text afterwards with text.set_placement((x, y)); "
            "Text has no set_pos. Declare a layer with doc.layers.add(name, color=...) before using it, set doc.units, and reopen "
            "the saved file to count the entities. The helper write_dxf does all of this.",
            ("ezdxf", "dxf", "text", "layer", "layers", "drawing", "annotation", "label", "layout", "cad", "draw", "units")),
]

FAILURE_DBS: dict[str, list[Failure]] = {"general": GENERAL, "cad": CAD}


def _words(text: str) -> set[str]:
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.split(r"[^a-z0-9]+", text.lower()) if w}


def retrieve(step_text: str, dbs: dict[str, list[Failure]] | None = None, k: int = 4, min_score: int = 4) -> list[Failure]:
    """The entries that match this step, best first. Tags count double; at most k; none when nothing matches well enough."""
    words = _words(step_text)
    scored = []
    for entries in (dbs or FAILURE_DBS).values():
        for f in entries:
            tags = _words(" ".join(f.tags))
            score = 2 * len(words & tags) + len(words & _words(f.title))
            if score >= min_score:
                scored.append((score, f.id, f))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [f for _, _, f in scored[:k]]


def render(entries: list[Failure]) -> str:
    return "\n".join(f"- [{f.id}] {f.title}: {f.text}" for f in entries)
