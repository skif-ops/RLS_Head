#!/usr/bin/env python3
"""Verify that an Excellon export preserves every hole from an Altium ASCII PcbDoc."""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from export_altium_ascii_drill import Hole, pair_name, parse_holes


def coordinate(value: str) -> Decimal:
    sign = Decimal("-1") if value.startswith("-") else Decimal("1")
    digits = value.lstrip("+-").ljust(8, "0")
    return sign * Decimal(int(digits)) / Decimal("10000")


def rounded(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def parse_round_file(path: Path) -> Counter[tuple[Decimal, Decimal, Decimal]]:
    tools: dict[str, Decimal] = {}
    active_tool: str | None = None
    points: Counter[tuple[Decimal, Decimal, Decimal]] = Counter()
    for raw in path.read_text(encoding="ascii", errors="strict").splitlines():
        line = raw.strip()
        tool_definition = re.fullmatch(r"T(\d+)F\d+S\d+C([0-9.]+)", line)
        if tool_definition:
            tools[tool_definition.group(1)] = Decimal(tool_definition.group(2))
            continue
        tool_selection = re.fullmatch(r"T(\d+)", line)
        if tool_selection:
            active_tool = tool_selection.group(1)
            continue
        point = re.fullmatch(r"X([+-]?\d+)Y([+-]?\d+)", line)
        if point and active_tool is not None:
            points[(coordinate(point.group(1)), coordinate(point.group(2)), tools[active_tool])] += 1
    return points


def expected_points(holes: list[Hole]) -> Counter[tuple[Decimal, Decimal, Decimal]]:
    return Counter((rounded(hole.x_mm), rounded(hole.y_mm), rounded(hole.diameter_mm)) for hole in holes)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("drill_directory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--prefix", required=True)
    args = parser.parse_args()

    groups: dict[tuple[str, str], list[Hole]] = defaultdict(list)
    slots: list[Hole] = []
    for hole in parse_holes(args.source):
        if hole.slot_length_mm is None:
            groups[(hole.start_layer, hole.end_layer)].append(hole)
        else:
            slots.append(hole)

    results = []
    for (start, end), holes in sorted(groups.items()):
        name = f"{args.prefix}_{pair_name(start, end)}_PLATED_ROUND.TXT"
        path = args.drill_directory / name
        expected = expected_points(holes)
        actual = parse_round_file(path) if path.is_file() else Counter()
        missing = expected - actual
        extra = actual - expected
        results.append(
            {
                "file": name,
                "source_hole_count": sum(expected.values()),
                "exported_hole_count": sum(actual.values()),
                "missing_hole_count": sum(missing.values()),
                "extra_hole_count": sum(extra.values()),
                "status": "PASS" if not missing and not extra else "FAIL",
            }
        )

    slot_name = f"{args.prefix}_L1_TOP-L10_BOTTOM_PLATED_SLOTS.TXT"
    slot_path = args.drill_directory / slot_name
    slot_lines = slot_path.read_text(encoding="ascii").splitlines() if slot_path.is_file() else []
    exported_slots = sum(1 for line in slot_lines if line.startswith("G01X"))
    slot_result = {
        "file": slot_name,
        "source_slot_count": len(slots),
        "exported_slot_count": exported_slots,
        "status": "PASS" if exported_slots == len(slots) else "FAIL",
    }

    passed = all(item["status"] == "PASS" for item in results) and slot_result["status"] == "PASS"
    report = {
        "schema": "ALTIUM-ASCII-EXCELLON-ROUNDTRIP-001",
        "source": str(args.source),
        "coordinate_resolution_mm": "0.0001",
        "round_hole_layer_pair_count": len(groups),
        "source_round_hole_count": sum(len(holes) for holes in groups.values()),
        "exported_round_hole_count": sum(item["exported_hole_count"] for item in results),
        "source_slot_count": len(slots),
        "exported_slot_count": exported_slots,
        "layer_pairs": results,
        "slots": slot_result,
        "status": "PASS" if passed else "FAIL",
        "limitation": "Проверка подтверждает сохранение геометрии исходного PcbDoc. CAM-проверка фабрики остается обязательной.",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
