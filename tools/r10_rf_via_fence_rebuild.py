#!/usr/bin/env python3
"""Rebuild the TI_TX1 ground-via fence outside the controlled RF corridor."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from r10_rf_via_fence_audit import (
    add,
    cumulative_distance,
    decode_ascii_name,
    norm,
    orient_sections,
    pad_touches_polygon,
    parse_record,
    polygon_vertices,
    sample_arc,
    sample_track,
    scale,
    subtract,
    to_mm,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--revision", default="R10_3_70")
    parser.add_argument("--version", default="v0.9.3.70")
    parser.add_argument("--pitch-mm", type=float, default=0.60)
    parser.add_argument("--offset-mm", type=float, default=0.62)
    parser.add_argument("--maximum-offset-mm", type=float, default=0.90)
    parser.add_argument("--reuse-radius-mm", type=float, default=0.28)
    parser.add_argument("--rf-clearance-mm", type=float, default=0.254)
    parser.add_argument("--hole-clearance-mm", type=float, default=0.20)
    return parser.parse_args()


def mil(value_mm: float) -> str:
    return f"{value_mm / 0.0254:.4f}mil"


def interpolate_path(
    path: list[tuple[float, float]],
    tangents: list[tuple[float, float]],
    distance: list[float],
    station: float,
) -> tuple[tuple[float, float], tuple[float, float]]:
    if station <= 0.0:
        return path[0], tangents[0]
    if station >= distance[-1]:
        return path[-1], tangents[-1]
    upper = next(index for index, value in enumerate(distance) if value >= station)
    lower = upper - 1
    span = distance[upper] - distance[lower]
    fraction = (station - distance[lower]) / span
    location = add(path[lower], scale(subtract(path[upper], path[lower]), fraction))
    tangent = add(scale(tangents[lower], 1.0 - fraction), scale(tangents[upper], fraction))
    tangent = scale(tangent, 1.0 / norm(tangent))
    return location, tangent


def via_line(template: dict[str, str], index: int, location: tuple[float, float]) -> str:
    data = dict(template)
    data["INDEXFORSAVE"] = str(index)
    data["LOCKED"] = "TRUE"
    data["X"] = mil(location[0])
    data["Y"] = mil(location[1])
    data["STARTLAYER"] = "TOP"
    data["ENDLAYER"] = "MID1"
    fields = [f"{key}={value}" for key, value in data.items()]
    return "|" + "|".join(fields)


def main() -> int:
    args = parse_args()
    lines = args.input.read_text(encoding="latin1").splitlines()
    records = [
        (line_index, parse_record(line))
        for line_index, line in enumerate(lines)
        if line.startswith("|RECORD=")
    ]
    net_names = {
        int(record["ID"]): record["NAME"]
        for _, record in records
        if record["RECORD"] == "Net"
    }
    tx1_id = next(str(net_id) for net_id, name in net_names.items() if name == "TI_TX1")
    gnd_id = next(str(net_id) for net_id, name in net_names.items() if name == "GND")
    coplanar_polygon = next(
        record
        for _, record in records
        if record["RECORD"] == "Polygon"
        and record.get("NET") == gnd_id
        and record.get("LAYER") == "TOP"
        and decode_ascii_name(record.get("NAME", "")) == "GND_COPLANAR_FEED_REFERENCE"
    )
    coplanar_vertices = polygon_vertices(coplanar_polygon)
    sections = []
    for _, record in records:
        index = int(record.get("INDEXFORSAVE", "-1"))
        if record.get("NET") != tx1_id:
            continue
        if record["RECORD"] == "Track" and index == 8458:
            sections.append(sample_track(record, 0.01))
        elif record["RECORD"] == "Arc" and index in {1, 242}:
            sections.append(sample_arc(record, 0.01))
    if len(sections) != 3:
        raise RuntimeError(f"Expected three TI_TX1 S-bend sections, found {len(sections)}")
    path, tangents = orient_sections(sections)
    distance = cumulative_distance(path)

    existing_gnd = [
        (to_mm(record["X"]), to_mm(record["Y"]))
        for _, record in records
        if record["RECORD"] == "Via" and record.get("NET") == gnd_id
        and record.get("STARTLAYER") == "TOP"
        and record.get("ENDLAYER") not in {None, "TOP"}
    ]
    existing_holes = [
        (
            (to_mm(record["X"]), to_mm(record["Y"])),
            to_mm(record["HOLESIZE"]) / 2.0,
        )
        for _, record in records
        if record["RECORD"] == "Via" and "HOLESIZE" in record
    ]
    template = next(
        record
        for _, record in records
        if record["RECORD"] == "Via"
        and record.get("NET") == gnd_id
        and record.get("DIAMETER") == "13.77mil"
        and record.get("HOLESIZE") == "5.9mil"
        and record.get("STARTLAYER") == "TOP"
        and record.get("ENDLAYER") == "MID5"
    )
    maximum_index = max(
        int(record["INDEXFORSAVE"])
        for _, record in records
        if record["RECORD"] == "Via"
    )
    next_index = maximum_index + 1
    stations = [0.0]
    while stations[-1] + args.pitch_mm < distance[-1]:
        stations.append(stations[-1] + args.pitch_mm)
    if distance[-1] - stations[-1] > args.pitch_mm / 2.0:
        stations.append(distance[-1])
    else:
        stations[-1] = distance[-1]

    trace_half_width_mm = 8.4016 * 0.0254 / 2.0
    via_radius_mm = 13.77 * 0.0254 / 2.0
    via_hole_radius_mm = 5.9 * 0.0254 / 2.0
    minimum_rf_center_distance_mm = (
        trace_half_width_mm + via_radius_mm + args.rf_clearance_mm
    )
    new_vias = []
    reused = []
    accepted_locations = list(existing_gnd)
    accepted_holes = list(existing_holes)
    for side, sign in (("left", 1.0), ("right", -1.0)):
        for station in stations:
            location, tangent = interpolate_path(path, tangents, distance, station)
            normal = -tangent[1], tangent[0]
            candidate = add(location, scale(normal, sign * args.offset_mm))
            nearest = min(
                (norm(subtract(candidate, via)) for via in accepted_locations),
                default=float("inf"),
            )
            if nearest <= args.reuse_radius_mm:
                reused.append({"side": side, "station_mm": station, "nearest_via_mm": nearest})
                continue

            selected = None
            trial_offset = args.offset_mm
            while trial_offset <= args.maximum_offset_mm + 1e-9:
                trial = add(location, scale(normal, sign * trial_offset))
                trial_rf_distance = min(
                    norm(subtract(trial, path_point)) for path_point in path
                )
                hole_clearances = [
                    norm(subtract(trial, hole_location))
                    - via_hole_radius_mm
                    - hole_radius
                    for hole_location, hole_radius in accepted_holes
                ]
                trial_hole_clearance = min(hole_clearances, default=float("inf"))
                if (
                    trial_rf_distance >= minimum_rf_center_distance_mm
                    and trial_hole_clearance >= args.hole_clearance_mm
                    and pad_touches_polygon(trial, via_radius_mm, coplanar_vertices)
                ):
                    selected = trial, trial_offset, trial_rf_distance, trial_hole_clearance
                    break
                trial_offset += 0.02
            if selected is None:
                reused.append(
                    {
                        "side": side,
                        "station_mm": station,
                        "nearest_via_mm": nearest,
                        "reason": "geometry_conflict_skipped",
                    }
                )
                continue
            candidate, selected_offset, nearest_rf_center_distance, nearest_hole_clearance = selected
            new_vias.append(
                {
                    "index": next_index,
                    "side": side,
                    "station_mm": station,
                    "x_mm": candidate[0],
                    "y_mm": candidate[1],
                    "offset_mm": selected_offset,
                    "rf_center_distance_mm": nearest_rf_center_distance,
                    "rf_edge_clearance_mm": nearest_rf_center_distance
                    - trace_half_width_mm
                    - via_radius_mm,
                    "hole_clearance_mm": nearest_hole_clearance,
                }
            )
            accepted_locations.append(candidate)
            accepted_holes.append((candidate, via_hole_radius_mm))
            next_index += 1

    last_via_line = max(line_index for line_index, record in records if record["RECORD"] == "Via")
    output_lines = []
    for line_index, line in enumerate(lines):
        output_lines.append(
            line.replace("R10_3_69", args.revision).replace("v0.9.3.69", args.version)
        )
        if line_index == last_via_line:
            output_lines.extend(
                via_line(template, item["index"], (item["x_mm"], item["y_mm"]))
                for item in new_vias
            )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("\r\n".join(output_lines) + "\r\n", encoding="latin1")

    report = {
        "schema": "R10-RF-VIA-FENCE-REBUILD-001",
        "revision": args.revision,
        "version": args.version,
        "input": str(args.input.resolve()),
        "output": str(args.output.resolve()),
        "net": "TI_TX1",
        "path_length_mm": distance[-1],
        "pitch_mm": args.pitch_mm,
        "offset_mm": args.offset_mm,
        "maximum_offset_mm": args.maximum_offset_mm,
        "new_via_span": "TOP_TO_RF_GND_MID1",
        "reusable_existing_via_span": "TOP_CROSSING_RF_GND",
        "calculated_rf_edge_to_via_edge_gap_mm": args.offset_mm
        - trace_half_width_mm
        - via_radius_mm,
        "required_rf_edge_to_via_edge_gap_mm": args.rf_clearance_mm,
        "required_hole_to_hole_clearance_mm": args.hole_clearance_mm,
        "top_copper_reference": "GND_COPLANAR_FEED_REFERENCE",
        "new_via_count": len(new_vias),
        "reused_station_count": len(reused),
        "new_vias": new_vias,
        "reused_stations": reused,
        "status": "CANDIDATE_REQUIRES_NATIVE_DRC_AND_EM",
        "production_authority": "NOT_AUTHORIZED",
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
