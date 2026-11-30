#!/usr/bin/env python3
"""Audit RF centreline junctions for tangent continuity and dangling ends."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path

try:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except ModuleNotFoundError:
    plt = None


RF_NAMES = (
    "TI_RX1",
    "TI_RX2",
    "TI_RX3",
    "TI_RX4",
    "TI_TX1",
    "TI_TX2",
    "TI_TX3",
    "TI_TX4",
)


@dataclass
class Endpoint:
    net: str
    primitive_type: str
    primitive_index: int
    end: str
    point: tuple[float, float]
    away: tuple[float, float]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pcb", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--revision", default="R10.3.66")
    parser.add_argument("--junction-tolerance-mm", type=float, default=0.04)
    parser.add_argument("--maximum-tangent-error-deg", type=float, default=10.0)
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


def add(
    first: tuple[float, float], second: tuple[float, float]
) -> tuple[float, float]:
    return first[0] + second[0], first[1] + second[1]


def subtract(
    first: tuple[float, float], second: tuple[float, float]
) -> tuple[float, float]:
    return first[0] - second[0], first[1] - second[1]


def scale(vector: tuple[float, float], factor: float) -> tuple[float, float]:
    return vector[0] * factor, vector[1] * factor


def norm(vector: tuple[float, float]) -> float:
    return math.hypot(vector[0], vector[1])


def dot(first: tuple[float, float], second: tuple[float, float]) -> float:
    return first[0] * second[0] + first[1] * second[1]


def unit(vector: tuple[float, float]) -> tuple[float, float]:
    length = norm(vector)
    if length <= 1e-12:
        raise ValueError("Zero-length RF primitive")
    return scale(vector, 1.0 / length)


def arc_points(
    record: dict[str, str], samples: int = 33
) -> list[tuple[float, float]]:
    center = to_mm(record["LOCATION.X"]), to_mm(record["LOCATION.Y"])
    radius = to_mm(record["RADIUS"])
    start = float(record["STARTANGLE"])
    end = float(record["ENDANGLE"])
    sweep = (end - start) % 360.0
    if sweep == 0.0:
        sweep = 360.0
    angles = [
        math.radians(start + sweep * index / (samples - 1))
        for index in range(samples)
    ]
    return [
        add(center, (radius * math.cos(angle), radius * math.sin(angle)))
        for angle in angles
    ]


def primitive_endpoints(net: str, record: dict[str, str]) -> list[Endpoint]:
    index = int(record.get("INDEXFORSAVE", -1))
    if record["RECORD"] == "Track":
        first = to_mm(record["X1"]), to_mm(record["Y1"])
        second = to_mm(record["X2"]), to_mm(record["Y2"])
        return [
            Endpoint(net, "Track", index, "start", first, unit(subtract(second, first))),
            Endpoint(net, "Track", index, "end", second, unit(subtract(first, second))),
        ]
    points = arc_points(record)
    return [
        Endpoint(
            net,
            "Arc",
            index,
            "start",
            points[0],
            unit(subtract(points[1], points[0])),
        ),
        Endpoint(
            net,
            "Arc",
            index,
            "end",
            points[-1],
            unit(subtract(points[-2], points[-1])),
        ),
    ]


def tangent_error(first: Endpoint, second: Endpoint) -> float:
    cosine = max(-1.0, min(1.0, dot(first.away, second.away)))
    included_angle = math.degrees(math.acos(cosine))
    return abs(180.0 - included_angle)


def point_segment_distance(
    point: tuple[float, float],
    first: tuple[float, float],
    second: tuple[float, float],
) -> float:
    delta = subtract(second, first)
    denominator = dot(delta, delta)
    if denominator == 0.0:
        return norm(subtract(point, first))
    ratio = max(0.0, min(1.0, dot(subtract(point, first), delta) / denominator))
    return norm(subtract(point, add(first, scale(delta, ratio))))


def point_on_record(
    point: tuple[float, float], record: dict[str, str], tolerance: float
) -> bool:
    kind = record["RECORD"]
    if kind == "Track":
        first = to_mm(record["X1"]), to_mm(record["Y1"])
        second = to_mm(record["X2"]), to_mm(record["Y2"])
        return point_segment_distance(point, first, second) <= tolerance
    if kind == "Arc":
        points = arc_points(record, samples=129)
        return any(
            point_segment_distance(point, first, second) <= tolerance
            for first, second in zip(points[:-1], points[1:])
        )
    if kind == "Fill":
        x1, x2 = sorted((to_mm(record["X1"]), to_mm(record["X2"])))
        y1, y2 = sorted((to_mm(record["Y1"]), to_mm(record["Y2"])))
        return x1 - tolerance <= point[0] <= x2 + tolerance and y1 - tolerance <= point[1] <= y2 + tolerance
    if kind == "Pad":
        center = to_mm(record["X"]), to_mm(record["Y"])
        radius = max(to_mm(record["XSIZE"]), to_mm(record["YSIZE"])) / 2.0
        return norm(subtract(point, center)) <= radius + tolerance
    return False


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    args = parse_args()
    args.pcb = args.pcb.resolve()
    args.output_dir = args.output_dir.resolve()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    file_prefix = args.revision.replace(".", "_")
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

    net_records: dict[str, list[dict[str, str]]] = {}
    for name in RF_NAMES:
        ids = {net_id for net_id, net_name in net_names.items() if net_name == name}
        if len(ids) != 1:
            raise RuntimeError(f"Expected one net named {name}")
        net_id = next(iter(ids))
        net_records[name] = [
            record
            for record in records
            if record.get("NET") == str(net_id)
            and record.get("LAYER") == "TOP"
            and record["RECORD"] in {"Track", "Arc", "Fill", "Pad"}
        ]

    all_endpoints: list[Endpoint] = []
    for name, primitives in net_records.items():
        for record in primitives:
            if record["RECORD"] in {"Track", "Arc"}:
                all_endpoints.extend(primitive_endpoints(name, record))

    groups: list[list[Endpoint]] = []
    unused = set(range(len(all_endpoints)))
    while unused:
        seed = unused.pop()
        group_indices = {seed}
        changed = True
        while changed:
            changed = False
            for candidate in list(unused):
                if any(
                    all_endpoints[candidate].net == all_endpoints[index].net
                    and norm(
                        subtract(
                            all_endpoints[candidate].point,
                            all_endpoints[index].point,
                        )
                    )
                    <= args.junction_tolerance_mm
                    for index in group_indices
                ):
                    group_indices.add(candidate)
                    unused.remove(candidate)
                    changed = True
        groups.append([all_endpoints[index] for index in group_indices])

    junction_rows = []
    confirmed_errors = []
    branch_reviews = []
    dangling = []
    for group_index, group in enumerate(groups, start=1):
        point = (
            sum(endpoint.point[0] for endpoint in group) / len(group),
            sum(endpoint.point[1] for endpoint in group) / len(group),
        )
        if len(group) == 2:
            error = tangent_error(group[0], group[1])
            status = "PASS" if error <= args.maximum_tangent_error_deg else "FAIL_TANGENT"
            row = {
                "group": group_index,
                "net": group[0].net,
                "x_mm": round(float(point[0]), 6),
                "y_mm": round(float(point[1]), 6),
                "incident_count": 2,
                "tangent_error_deg": round(error, 4),
                "status": status,
                "primitives": ";".join(
                    f"{endpoint.primitive_type}:{endpoint.primitive_index}:{endpoint.end}"
                    for endpoint in group
                ),
            }
            junction_rows.append(row)
            if status != "PASS":
                confirmed_errors.append(row)
            continue
        if len(group) > 2:
            row = {
                "group": group_index,
                "net": group[0].net,
                "x_mm": round(float(point[0]), 6),
                "y_mm": round(float(point[1]), 6),
                "incident_count": len(group),
                "tangent_error_deg": "",
                "status": "REVIEW_BRANCH",
                "primitives": ";".join(
                    f"{endpoint.primitive_type}:{endpoint.primitive_index}:{endpoint.end}"
                    for endpoint in group
                ),
            }
            junction_rows.append(row)
            branch_reviews.append(row)
            continue

        endpoint = group[0]
        connected_elsewhere = False
        for record in net_records[endpoint.net]:
            if (
                record["RECORD"] in {"Track", "Arc"}
                and int(record.get("INDEXFORSAVE", -1)) == endpoint.primitive_index
            ):
                continue
            if point_on_record(endpoint.point, record, args.junction_tolerance_mm):
                connected_elsewhere = True
                break
        row = {
            "group": group_index,
            "net": endpoint.net,
            "x_mm": round(float(endpoint.point[0]), 6),
            "y_mm": round(float(endpoint.point[1]), 6),
            "incident_count": 1,
            "tangent_error_deg": "",
            "status": "PASS_TO_PAD_OR_FILL" if connected_elsewhere else "FAIL_DANGLING",
            "primitives": f"{endpoint.primitive_type}:{endpoint.primitive_index}:{endpoint.end}",
        }
        junction_rows.append(row)
        if not connected_elsewhere:
            dangling.append(row)

    csv_path = args.output_dir / f"{file_prefix}_стыки_фидеров.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=junction_rows[0].keys())
        writer.writeheader()
        writer.writerows(junction_rows)

    plot_status = "SKIPPED_MATPLOTLIB_NOT_INSTALLED"
    if plt is not None:
        figure, axis = plt.subplots(figsize=(13, 10), constrained_layout=True)
        for index, (name, primitives) in enumerate(net_records.items()):
            color = plt.get_cmap("tab10")(index)
            for record in primitives:
                if record["RECORD"] == "Track":
                    axis.plot(
                        [to_mm(record["X1"]), to_mm(record["X2"])],
                        [to_mm(record["Y1"]), to_mm(record["Y2"])],
                        color=color,
                        linewidth=max(0.8, to_mm(record["WIDTH"]) * 4.0),
                    )
                elif record["RECORD"] == "Arc":
                    points = arc_points(record, 65)
                    axis.plot(
                        [point[0] for point in points],
                        [point[1] for point in points],
                        color=color,
                        linewidth=1.0,
                    )
            axis.plot([], [], color=color, label=name)
        for row in confirmed_errors:
            axis.scatter(
                row["x_mm"], row["y_mm"], c="red", marker="x", s=80, linewidths=2
            )
        for row in dangling:
            axis.scatter(
                row["x_mm"],
                row["y_mm"],
                facecolors="none",
                edgecolors="magenta",
                s=60,
            )
        for row in branch_reviews:
            axis.scatter(row["x_mm"], row["y_mm"], c="orange", marker="s", s=45)
        axis.set_aspect("equal", adjustable="box")
        axis.set_xlabel("X, mm")
        axis.set_ylabel("Y, mm")
        axis.grid(True, linewidth=0.25, alpha=0.35)
        axis.legend(ncol=4, fontsize=8)
        figure.savefig(args.output_dir / f"{file_prefix}_аудит_стыков.png", dpi=220)
        plt.close(figure)
        plot_status = "CREATED"

    result = {
        "schema": "R10-RF-TANGENT-AUDIT-001",
        "revision": args.revision,
        "source": {"path": str(args.pcb), "sha256": sha256(args.pcb)},
        "criteria": {
            "junction_tolerance_mm": args.junction_tolerance_mm,
            "maximum_tangent_error_deg": args.maximum_tangent_error_deg,
        },
        "counts": {
            "rf_nets": len(net_records),
            "track_arc_endpoints": len(all_endpoints),
            "junction_groups": len(groups),
            "confirmed_non_tangent_junctions": len(confirmed_errors),
            "branch_junctions_for_review": len(branch_reviews),
            "dangling_endpoints": len(dangling),
        },
        "plot_status": plot_status,
        "confirmed_non_tangent_junctions": confirmed_errors,
        "branch_junctions_for_review": branch_reviews,
        "dangling_endpoints": dangling,
        "status": "PASS" if not confirmed_errors and not dangling else "FAIL",
        "production_authority": "NOT_AUTHORIZED",
    }
    (args.output_dir / f"{file_prefix}_аудит_касательных.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
