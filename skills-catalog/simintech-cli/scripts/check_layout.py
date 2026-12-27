"""Check saved SimInTech XPRT geometry without opening or modifying the project."""

import argparse
import math
import re
import sys
from collections import defaultdict
from itertools import combinations, pairwise
from pathlib import Path
from xml.etree import ElementTree as ET

Point = tuple[float, float]
Box = tuple[float, float, float, float]


def value(obj: ET.Element, key: str) -> str:
    return obj.findtext(key, "").strip().strip("`")


def is_label(obj: ET.Element) -> bool:
    return (
        value(obj, "obj_type") in {"29", "108"}
        or value(obj, "class_name") in {"RotatedText", "constLabel"}
    )


def points(obj: ET.Element, key: str) -> list[Point]:
    raw = value(obj, f"{key}/value")
    match = re.fullmatch(r"\[\s*\((.*?)\)\s*\]", raw, re.DOTALL)
    if not match:
        raise ValueError(f"missing or invalid {key}")
    result = []
    for pair in re.split(r"\)\s*,\s*\(", match[1]):
        x, y = map(float, pair.split(","))
        if not math.isfinite(x) or not math.isfinite(y):
            raise ValueError(f"non-finite {key}")
        result.append((x, y))
    return result


def block_box(obj: ET.Element) -> Box:
    if float(value(obj, "angle") or 0) != 0:
        raise ValueError("unsupported block rotation")
    x, y = points(obj, "points")[0]
    w, h = float(value(obj, "width")) / 2, float(value(obj, "height")) / 2
    if w <= 0 or h <= 0 or not math.isfinite(w + h):
        raise ValueError("invalid block size")
    return x - w, y - h, x + w, y + h


def enters_box(start: Point, end: Point, box: Box) -> bool:
    # Clip the segment to the open rectangle. Touching a port or edge is fine.
    low, high = 0.0, 1.0
    for a, b, left, right in zip(start, end, box[:2], box[2:]):
        if a == b:
            if not left < a < right:
                return False
        else:
            t1, t2 = (left - a) / (b - a), (right - a) / (b - a)
            low, high = max(low, min(t1, t2)), min(high, max(t1, t2))
    return low < high


def check_page(page: ET.Element, path: str) -> tuple[int, int, int]:
    objects = page.findall("object")
    boxes: dict[int, Box] = {}
    wires: dict[int, list[Point]] = {}
    branches = {}
    for i, obj in enumerate(objects):
        kind = value(obj, "obj_type")
        if is_label(obj):
            continue
        try:
            if kind == "101" or value(obj, "class_name") == "Математическая":
                route = points(obj, "base_points")
                if len(set(route)) < 2:
                    raise ValueError("wire has no segment")
                wires[i] = route
                parent = int(value(obj, "parent_wire_index") or -1)
                node = int(value(obj, "parentwirenode") or -1)
                if parent != -1 or node != -1:
                    branches[i] = parent, node
            elif kind in {"100", "102", "103", "104", "105", "106"} or (
                not kind and obj.find("width") is not None
            ):
                boxes[i] = block_box(obj)
            else:
                raise ValueError(f"unsupported object type {kind!r}")
        except ValueError as exc:
            raise ValueError(f"page={path} object={i} {exc}") from exc

    issues = 0
    for i, j in combinations(boxes, 2):
        x, y, right, bottom = boxes[i]
        a, b, c, d = boxes[j]
        if x < c and a < right and y < d and b < bottom:
            print(f"page={path} object={i} block-overlap other={j}")
            issues += 1
    for i, (parent, node) in branches.items():
        # Node zero is the first *interior* point of the parent wire.
        route = wires.get(parent, [])
        if (
            parent == i
            or not 0 <= node < len(route) - 2
            or route[node + 1] != wires[i][0]
        ):
            print(f"page={path} object={i} disconnected-tap "
                  f"parent={parent} node={node}")
            issues += 1
    lines = defaultdict(list)
    for i, route in wires.items():
        for segment, (start, end) in enumerate(pairwise(route)):
            if start == end:
                continue
            where = f"page={path} object={i} segment={segment}"
            if start[0] != end[0] and start[1] != end[1]:
                print(f"{where} diagonal")
                issues += 1
            else:
                # Only compare intervals on the same row or column.
                axis = 0 if start[0] == end[0] else 1
                line = lines[axis, start[axis]]
                lo, hi = sorted((start[1 - axis], end[1 - axis]))
                for a, b, j in line:
                    if lo < b and a < hi:
                        print(f"{where} wire-overlap other={j}")
                        issues += 1
                line.append((lo, hi, i))
            for j, box in boxes.items():
                if enters_box(start, end, box):
                    print(f"{where} through-block block={j}")
                    issues += 1
    return len(boxes), len(wires), issues


def check_model(model: Path) -> tuple[int, int, int, int]:
    root = ET.parse(model).getroot()
    pages = [(str(i), p) for i, p in enumerate(root.findall("project/page"))]
    blocks = wires = issues = 0
    for path, page in pages:
        b, w, n = check_page(page, path)
        blocks += b
        wires += w
        issues += n
        # Only submodel pages, never blockimage/page or other decoration.
        for i, obj in enumerate(page.findall("object")):
            if is_label(obj):
                continue
            for j, child in enumerate(obj.findall("page")):
                pages.append((f"{path}/{i}.{j}", child))
    if not blocks and not wires:
        raise ValueError("empty or unsupported XPRT model")
    return len(pages), blocks, wires, issues


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path, metavar="MODEL.xprt")
    args = parser.parse_args()
    try:
        pages, blocks, wires, issues = check_model(args.model)
    except (OSError, ET.ParseError, LookupError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"pages={pages} blocks={blocks} wires={wires} issues={issues}")
    return int(issues != 0)


if __name__ == "__main__":
    sys.exit(main())
