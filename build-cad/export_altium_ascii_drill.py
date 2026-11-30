#!/usr/bin/env python3
"""Export deterministic Excellon drill files from an Altium ASCII PcbDoc."""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path


MIL_TO_MM = Decimal("0.0254")
LAYER_NUMBER = {
    "TOP": 1,
    "MID1": 2,
    "MID5": 3,
    "MID6": 4,
    "MID2": 5,
    "MID3": 6,
    "MID7": 7,
    "MID8": 8,
    "MID4": 9,
    "BOTTOM": 10,
}


@dataclass(frozen=True)
class Hole:
    x_mm: Decimal
    y_mm: Decimal
    diameter_mm: Decimal
    start_layer: str
    end_layer: str
    slot_length_mm: Decimal | None = None
    rotation_deg: Decimal = Decimal("0")


def parse_fields(line: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for item in line.strip().strip("|").split("|"):
        if "=" in item:
            key, value = item.split("=", 1)
            fields[key] = value
    return fields


def mil_value(value: str) -> Decimal:
    match = re.fullmatch(r"\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)mil\s*", value)
    if not match:
        raise ValueError(f"Expected mil value, got {value!r}")
    return Decimal(match.group(1)) * MIL_TO_MM


def decimal_value(value: str | None) -> Decimal:
    return Decimal((value or "0").strip())


def parse_holes(path: Path) -> list[Hole]:
    holes: list[Hole] = []
    with path.open("r", encoding="latin1", newline="") as handle:
        for line in handle:
            if line.startswith("|RECORD=Via|"):
                fields = parse_fields(line)
                holes.append(
                    Hole(
                        x_mm=mil_value(fields["X"]),
                        y_mm=mil_value(fields["Y"]),
                        diameter_mm=mil_value(fields["HOLESIZE"]),
                        start_layer=fields["STARTLAYER"],
                        end_layer=fields["ENDLAYER"],
                    )
                )
            elif line.startswith("|RECORD=Pad|"):
                fields = parse_fields(line)
                if fields.get("HOLESIZE", "0mil") == "0mil":
                    continue
                if fields.get("PLATED", "TRUE") != "TRUE":
                    raise ValueError("Non-plated holes require a separate audited export path")
                hole_type = fields.get("HOLETYPE", "0")
                slot_length = None
                if hole_type == "2":
                    slot_length = mil_value(fields["HOLEWIDTH"])
                elif hole_type != "0":
                    raise ValueError(f"Unsupported pad hole type {hole_type}")
                holes.append(
                    Hole(
                        x_mm=mil_value(fields["X"]),
                        y_mm=mil_value(fields["Y"]),
                        diameter_mm=mil_value(fields["HOLESIZE"]),
                        start_layer="TOP",
                        end_layer="BOTTOM",
                        slot_length_mm=slot_length,
                        rotation_deg=decimal_value(fields.get("HOLEROTATION")),
                    )
                )
    return holes


def coordinate(value_mm: Decimal) -> str:
    scaled = int((value_mm * Decimal("10000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    digits = f"{scaled:08d}".rstrip("0")
    return digits or "0"


def tool_table(holes: list[Hole]) -> dict[Decimal, int]:
    sizes = sorted({hole.diameter_mm.quantize(Decimal("0.0001")) for hole in holes})
    return {size: index for index, size in enumerate(sizes, start=1)}


def write_round_file(path: Path, holes: list[Hole], pair_label: str) -> None:
    tools = tool_table(holes)
    lines = [
        "M48",
        f";Layer_Pair={pair_label}",
        ";FILE_FORMAT=4:4",
        "METRIC,LZ",
        ";TYPE=PLATED",
    ]
    for size, tool in tools.items():
        lines.append(f"T{tool:02d}F00S00C{size:.4f}")
    lines.append("%")
    for size, tool in tools.items():
        lines.append(f"T{tool:02d}")
        for hole in sorted(
            (item for item in holes if item.diameter_mm.quantize(Decimal("0.0001")) == size),
            key=lambda item: (item.x_mm, item.y_mm),
        ):
            lines.append(f"X{coordinate(hole.x_mm)}Y{coordinate(hole.y_mm)}")
    lines.append("M30")
    path.write_text("\r\n".join(lines) + "\r\n", encoding="ascii")


def slot_endpoints(hole: Hole) -> tuple[tuple[Decimal, Decimal], tuple[Decimal, Decimal]]:
    if hole.slot_length_mm is None:
        raise ValueError("Slot length is missing")
    travel = hole.slot_length_mm - hole.diameter_mm
    if travel < 0:
        raise ValueError("Slot length is smaller than tool diameter")
    half = travel / 2
    rotation = int(hole.rotation_deg % 360)
    if rotation in (0, 180):
        return (hole.x_mm, hole.y_mm - half), (hole.x_mm, hole.y_mm + half)
    if rotation in (90, 270):
        return (hole.x_mm + half, hole.y_mm), (hole.x_mm - half, hole.y_mm)
    raise ValueError(f"Unsupported slot rotation {hole.rotation_deg}")


def write_slot_file(path: Path, holes: list[Hole]) -> None:
    tools = tool_table(holes)
    lines = [
        "M48",
        ";Layer_Pair=L1_TOP-L10_BOTTOM",
        ";FILE_FORMAT=4:4",
        "METRIC,LZ",
        ";TYPE=PLATED",
    ]
    for size, tool in tools.items():
        lines.append(f"T{tool:02d}F00S00C{size:.4f}")
    lines.extend(["%", "G90", "G05"])
    for size, tool in tools.items():
        lines.append(f"T{tool:02d}")
        for hole in sorted(
            (item for item in holes if item.diameter_mm.quantize(Decimal("0.0001")) == size),
            key=lambda item: (item.x_mm, item.y_mm),
        ):
            start, end = slot_endpoints(hole)
            lines.extend(
                [
                    f"G00X{coordinate(start[0])}Y{coordinate(start[1])}",
                    "M15",
                    f"G01X{coordinate(end[0])}Y{coordinate(end[1])}",
                    "M16",
                ]
            )
    lines.extend(["M17", "M30"])
    path.write_text("\r\n".join(lines) + "\r\n", encoding="ascii")


def pair_name(start: str, end: str) -> str:
    try:
        start_number = LAYER_NUMBER[start]
        end_number = LAYER_NUMBER[end]
    except KeyError as error:
        raise ValueError(f"Unsupported copper layer {error.args[0]}") from error
    return f"L{start_number}_{start}-L{end_number}_{end}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--prefix", default="DRILL")
    args = parser.parse_args()

    holes = parse_holes(args.source)
    args.output.mkdir(parents=True, exist_ok=True)

    groups: dict[tuple[str, str], list[Hole]] = defaultdict(list)
    slots: list[Hole] = []
    for hole in holes:
        if hole.slot_length_mm is None:
            groups[(hole.start_layer, hole.end_layer)].append(hole)
        else:
            slots.append(hole)

    generated: list[dict[str, object]] = []
    for (start, end), group in sorted(
        groups.items(), key=lambda item: (LAYER_NUMBER[item[0][0]], LAYER_NUMBER[item[0][1]])
    ):
        label = pair_name(start, end)
        destination = args.output / f"{args.prefix}_{label}_PLATED_ROUND.TXT"
        write_round_file(destination, group, label)
        generated.append(
            {
                "file": destination.name,
                "start_layer": start,
                "start_layer_number": LAYER_NUMBER[start],
                "end_layer": end,
                "end_layer_number": LAYER_NUMBER[end],
                "hole_count": len(group),
                "tool_diameters_mm": [str(size) for size in tool_table(group)],
            }
        )

    if slots:
        destination = args.output / f"{args.prefix}_L1_TOP-L10_BOTTOM_PLATED_SLOTS.TXT"
        write_slot_file(destination, slots)
        generated.append(
            {
                "file": destination.name,
                "start_layer": "TOP",
                "start_layer_number": 1,
                "end_layer": "BOTTOM",
                "end_layer_number": 10,
                "slot_count": len(slots),
                "tool_diameters_mm": [str(size) for size in tool_table(slots)],
            }
        )

    report = {
        "schema": "ALTIUM-ASCII-EXCELLON-EXPORT-001",
        "source": str(args.source),
        "source_revision": args.prefix,
        "coordinate_format": "metric 4:4, trailing zero suppressed",
        "plated_round_hole_count": sum(len(group) for group in groups.values()),
        "plated_slot_count": len(slots),
        "layer_pair_count": len(groups),
        "generated": generated,
        "status": "PASS_STATIC_EXPORT",
        "limitation": "Factory CAM import and written approval remain required before manufacturing release.",
    }
    (args.output / f"{args.prefix}_DRILL_EXPORT_REPORT.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
