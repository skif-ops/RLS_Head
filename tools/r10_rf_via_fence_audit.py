#!/usr/bin/env python3
"""Audit the TI_TX1 ground-via fence along the R10 smooth S-bend."""

from __future__ import annotations

import argparse
import itertools
import json
import math
from pathlib import Path

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pcb", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--step-mm", type=float, default=0.02)
    parser.add_argument("--maximum-pitch-mm", type=float, default=0.70)
    parser.add_argument("--minimum-offset-mm", type=float, default=0.48)
    parser.add_argument("--maximum-offset-mm", type=float, default=0.90)
    return parser.parse_args()


def parse_record(line: str) -> dict[str, str]:
    result = {}
    for token in line.split("|")[1:]:
        if "=" in token:
            key, value = token.split("=", 1)
            result[key] = value
    return result


def to_mm(value: str) -> float:
    if value.endswith("mil"):
        return float(value[:-3]) * 0.0254
    if value.endswith("mm"):
        return float(value[:-2])
    return float(value)


def point(record: dict[str, str], end: int) -> tuple[float, float]:
    return to_mm(record[f"X{end}"]), to_mm(record[f"Y{end}"])


def add(first: tuple[float, float], second: tuple[float, float]) -> tuple[float, float]:
    return first[0] + second[0], first[1] + second[1]


def subtract(first: tuple[float, float], second: tuple[float, float]) -> tuple[float, float]:
    return first[0] - second[0], first[1] - second[1]


def scale(vector: tuple[float, float], factor: float) -> tuple[float, float]:
    return vector[0] * factor, vector[1] * factor


def norm(vector: tuple[float, float]) -> float:
    return math.hypot(vector[0], vector[1])


def decode_ascii_name(value: str) -> str:
    return "".join(chr(int(code)) for code in value.split(",") if code)


def polygon_vertices(record: dict[str, str]) -> list[tuple[float, float]]:
    vertices = []
    index = 0
    while f"VX{index}" in record and f"VY{index}" in record:
        vertices.append((to_mm(record[f"VX{index}"]), to_mm(record[f"VY{index}"])))
        index += 1
    return vertices


def point_in_polygon(
    point: tuple[float, float], vertices: list[tuple[float, float]]
) -> bool:
    x, y = point
    inside = False
    previous = vertices[-1]
    for current in vertices:
        x1, y1 = previous
        x2, y2 = current
        if (y1 > y) != (y2 > y):
            crossing_x = x1 + (x2 - x1) * (y - y1) / (y2 - y1)
            if x < crossing_x:
                inside = not inside
        previous = current
    return inside


def point_segment_distance(
    point: tuple[float, float],
    start: tuple[float, float],
    end: tuple[float, float],
) -> float:
    segment = subtract(end, start)
    length_squared = segment[0] ** 2 + segment[1] ** 2
    if length_squared == 0.0:
        return norm(subtract(point, start))
    offset = subtract(point, start)
    fraction = max(
        0.0,
        min(1.0, (offset[0] * segment[0] + offset[1] * segment[1]) / length_squared),
    )
    projection = add(start, scale(segment, fraction))
    return norm(subtract(point, projection))


def pad_touches_polygon(
    point: tuple[float, float],
    pad_radius_mm: float,
    vertices: list[tuple[float, float]],
) -> bool:
    if point_in_polygon(point, vertices):
        return True
    edges = zip(vertices, vertices[1:] + vertices[:1])
    return min(point_segment_distance(point, start, end) for start, end in edges) <= pad_radius_mm


def dot(first: tuple[float, float], second: tuple[float, float]) -> float:
    return first[0] * second[0] + first[1] * second[1]


def sample_track(
    record: dict[str, str], step: float
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    first = point(record, 1)
    second = point(record, 2)
    delta = subtract(second, first)
    length = norm(delta)
    count = max(2, int(math.ceil(length / step)) + 1)
    points = [add(first, scale(delta, index / (count - 1))) for index in range(count)]
    tangent = scale(delta, 1.0 / length)
    tangents = [tangent] * count
    return points, tangents


def sample_arc(
    record: dict[str, str], step: float
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    center = to_mm(record["LOCATION.X"]), to_mm(record["LOCATION.Y"])
    radius = to_mm(record["RADIUS"])
    start = float(record["STARTANGLE"])
    end = float(record["ENDANGLE"])
    sweep = (end - start) % 360.0
    if sweep > 180.0:
        start, end = end, start
        sweep = (end - start) % 360.0
    count = max(3, int(math.ceil(radius * math.radians(sweep) / step)) + 1)
    angles = [math.radians(start + sweep * index / (count - 1)) for index in range(count)]
    points = [add(center, (radius * math.cos(angle), radius * math.sin(angle))) for angle in angles]
    tangents = [(-math.sin(angle), math.cos(angle)) for angle in angles]
    return points, tangents


def orient_sections(
    sections: list[tuple[list[tuple[float, float]], list[tuple[float, float]]]]
) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    candidates = []
    for order in itertools.permutations(range(len(sections))):
        for reversals in itertools.product((False, True), repeat=len(sections)):
            ordered = []
            for index, reverse in zip(order, reversals):
                section_points, section_tangents = sections[index]
                if reverse:
                    section_points = section_points[::-1]
                    section_tangents = [scale(tangent, -1.0) for tangent in section_tangents[::-1]]
                ordered.append((section_points, section_tangents))
            gaps = [
                norm(subtract(first[0][-1], second[0][0]))
                for first, second in zip(ordered, ordered[1:])
            ]
            candidates.append((max(gaps), sum(gaps), ordered))
    maximum_gap, _, ordered = min(candidates, key=lambda item: (item[0], item[1]))
    if maximum_gap > 0.03:
        raise RuntimeError(f"TI_TX1 S-bend section gap is {maximum_gap:.4f} mm")
    points = list(ordered[0][0])
    tangents = list(ordered[0][1])
    for section_points, section_tangents in ordered[1:]:
        points.extend(section_points[1:])
        tangents.extend(section_tangents[1:])
    return points, tangents


def cumulative_distance(points: list[tuple[float, float]]) -> list[float]:
    result = [0.0]
    for first, second in zip(points, points[1:]):
        result.append(result[-1] + norm(subtract(second, first)))
    return result


def main() -> int:
    args = parse_args()
    records = [
        parse_record(line)
        for line in args.pcb.read_text(encoding="latin1").splitlines()
        if line.startswith("|RECORD=")
    ]
    net_names = {
        int(record["ID"]): record["NAME"]
        for record in records
        if record["RECORD"] == "Net"
    }
    tx1_id = next(str(net_id) for net_id, name in net_names.items() if name == "TI_TX1")
    gnd_id = next(str(net_id) for net_id, name in net_names.items() if name == "GND")
    coplanar_polygon = next(
        record
        for record in records
        if record["RECORD"] == "Polygon"
        and record.get("NET") == gnd_id
        and record.get("LAYER") == "TOP"
        and decode_ascii_name(record.get("NAME", "")) == "GND_COPLANAR_FEED_REFERENCE"
    )
    coplanar_vertices = polygon_vertices(coplanar_polygon)
    sections = []
    for record in records:
        index = int(record.get("INDEXFORSAVE", "-1"))
        if record.get("NET") != tx1_id:
            continue
        if record["RECORD"] == "Track" and index == 8458:
            sections.append(sample_track(record, args.step_mm))
        elif record["RECORD"] == "Arc" and index in {1, 242}:
            sections.append(sample_arc(record, args.step_mm))
    if len(sections) != 3:
        raise RuntimeError(f"Expected three TI_TX1 S-bend sections, found {len(sections)}")
    path, tangents = orient_sections(sections)
    distance = cumulative_distance(path)
    normals = [(-tangent[1], tangent[0]) for tangent in tangents]

    vias = []
    for record in records:
        if record["RECORD"] != "Via" or record.get("NET") != gnd_id:
            continue
        if record.get("STARTLAYER") != "TOP" or record.get("ENDLAYER") in {None, "TOP"}:
            continue
        location = to_mm(record["X"]), to_mm(record["Y"])
        deltas = [subtract(location, path_point) for path_point in path]
        nearest = min(range(len(deltas)), key=lambda index: norm(deltas[index]))
        nearest_distance = norm(deltas[nearest])
        signed_offset = dot(deltas[nearest], normals[nearest])
        absolute_offset = abs(signed_offset)
        if (
            args.minimum_offset_mm <= absolute_offset <= args.maximum_offset_mm
            and nearest_distance <= args.maximum_offset_mm
        ):
            vias.append(
                {
                    "index": int(record["INDEXFORSAVE"]),
                    "x_mm": float(location[0]),
                    "y_mm": float(location[1]),
                    "side": "left" if signed_offset > 0.0 else "right",
                    "path_mm": float(distance[nearest]),
                    "offset_mm": absolute_offset,
                    "distance_mm": nearest_distance,
                }
            )

    side_results = {}
    failures = []
    nominal_offset_mm = 0.62
    via_pad_radius_mm = 13.77 * 0.0254 / 2.0
    for side in ("left", "right"):
        sign = 1.0 if side == "left" else -1.0
        active_positions = [
            path_mm
            for path_mm, path_point, normal in zip(distance, path, normals)
            if pad_touches_polygon(
                add(path_point, scale(normal, sign * nominal_offset_mm)),
                via_pad_radius_mm,
                coplanar_vertices,
            )
        ]
        if not active_positions:
            failures.append(f"{side} fence has no coplanar-ground interval")
            side_results[side] = {
                "via_count": 0,
                "active_copper_range_mm": [],
                "maximum_pitch_mm": float(distance[-1]),
                "vias": [],
            }
            continue
        active_start = min(active_positions)
        active_end = max(active_positions)
        side_vias = sorted((via for via in vias if via["side"] == side), key=lambda via: via["path_mm"])
        active_vias = [
            via for via in side_vias
            if active_start - args.maximum_pitch_mm <= via["path_mm"] <= active_end + args.maximum_pitch_mm
        ]
        positions = [active_start] + [via["path_mm"] for via in active_vias] + [active_end]
        positions = sorted(set(positions))
        gaps = [second - first for first, second in zip(positions, positions[1:])]
        maximum_gap = max(gaps) if gaps else active_end - active_start
        side_results[side] = {
            "via_count": len(side_vias),
            "active_copper_range_mm": [active_start, active_end],
            "maximum_pitch_mm": maximum_gap,
            "vias": side_vias,
        }
        if maximum_gap > args.maximum_pitch_mm:
            failures.append(f"{side} fence gap {maximum_gap:.3f} mm exceeds {args.maximum_pitch_mm:.3f} mm")

    report = {
        "schema": "R10-RF-VIA-FENCE-AUDIT-001",
        "pcb": str(args.pcb.resolve()),
        "net": "TI_TX1",
        "path_length_mm": float(distance[-1]),
        "maximum_allowed_pitch_mm": args.maximum_pitch_mm,
        "accepted_offset_range_mm": [args.minimum_offset_mm, args.maximum_offset_mm],
        "accepted_via_span": "TOP_CROSSING_RF_GND",
        "required_new_via_span": "TOP_TO_RF_GND_MID1",
        "top_copper_reference": "GND_COPLANAR_FEED_REFERENCE",
        "sides": side_results,
        "status": "PASS" if not failures else "FAIL",
        "failures": failures,
        "production_authority": "NOT_AUTHORIZED",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not failures else 2


if __name__ == "__main__":
    raise SystemExit(main())
