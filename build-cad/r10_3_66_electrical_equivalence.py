from __future__ import annotations

import argparse
import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
R9 = REPO / "hardware" / "radar" / "altium" / "RADAR_D79_v0.8.0_R9" / "01_Исходник_Altium" / "RADAR_D79_POWER_24V_v0.8.0_R9_ASCII.PcbDoc"
R10 = REPO / "hardware" / "radar" / "altium" / "RADAR_D79_v0.9.0_R10_ENGINEERING_REWORK" / "01_Исходник_Altium" / "RADAR_D79_POWER_24V_v0.9.3.66_R10_3_66_RO3003G2_DK_CONTRACT_ASCII.PcbDoc"
OUT = REPO / "hardware" / "radar" / "altium" / "RADAR_D79_v0.9.0_R10_ENGINEERING_REWORK" / "05_DRC_и_аудит" / "R10_3_66" / "digital_closure"


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest().upper()


def fields(line: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in line.rstrip("\r\n").split("|")[1:]:
        if "=" in item:
            key, value = item.split("=", 1)
            result[key] = value.strip()
    return result


def parse_board(path: Path) -> dict[str, object]:
    nets: dict[int, str] = {}
    components_by_index: dict[int, dict[str, str]] = {}
    pad_rows: list[dict[str, str]] = []
    with path.open("r", encoding="cp1251", errors="replace") as handle:
        for line in handle:
            if line.startswith("|RECORD=Net|"):
                row = fields(line)
                nets[int(row["ID"])] = row.get("NAME", "")
            elif line.startswith("|RECORD=Component|"):
                row = fields(line)
                components_by_index[int(row["INDEXFORSAVE"])] = {
                    "designator": row.get("SOURCEDESIGNATOR", ""),
                    "footprint": row.get("PATTERN", ""),
                    "libref": row.get("SOURCELIBREFERENCE", ""),
                }
            elif line.startswith("|RECORD=Pad|"):
                pad_rows.append(fields(line))

    components = {row["designator"]: row for row in components_by_index.values() if row["designator"]}
    pad_map: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in pad_rows:
        component_index = row.get("COMPONENT")
        if component_index is None:
            continue
        component = components_by_index.get(int(component_index))
        if not component or not component["designator"]:
            continue
        net_name = nets.get(int(row["NET"])) if "NET" in row else "<NO_NET>"
        pad_map[(component["designator"], row.get("NAME", ""))].add(net_name or "<NO_NET>")

    net_endpoints: dict[str, set[str]] = defaultdict(set)
    for (designator, pad), names in pad_map.items():
        for name in names:
            net_endpoints[name].add(f"{designator}.{pad}")
    return {
        "nets": nets,
        "components": components,
        "pad_map": pad_map,
        "net_endpoints": net_endpoints,
        "pad_record_count": len(pad_rows),
    }


def sorted_rows(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    return sorted(rows, key=lambda row: tuple(str(value) for value in row.values()))


def write_csv(path: Path, rows: list[dict[str, object]], columns: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--r10", type=Path, default=R10)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--revision", default="R10.3.66")
    parser.add_argument("--date", default="2026-11-28")
    parser.add_argument("--stem", default="R10_3_66")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    r10_path = args.r10 if args.r10.is_absolute() else REPO / args.r10
    out_path = args.out if args.out.is_absolute() else REPO / args.out
    out_path.mkdir(parents=True, exist_ok=True)
    r9 = parse_board(R9)
    r10 = parse_board(r10_path)

    r9_components = r9["components"]
    r10_components = r10["components"]
    component_diffs: list[dict[str, object]] = []
    for designator in sorted(set(r9_components) | set(r10_components)):
        old = r9_components.get(designator)
        new = r10_components.get(designator)
        if old == new:
            continue
        component_diffs.append(
            {
                "Designator": designator,
                "R9_footprint": old["footprint"] if old else "<MISSING>",
                "R10_footprint": new["footprint"] if new else "<MISSING>",
                "R9_libref": old["libref"] if old else "<MISSING>",
                "R10_libref": new["libref"] if new else "<MISSING>",
            }
        )

    r9_pads = r9["pad_map"]
    r10_pads = r10["pad_map"]
    pad_diffs: list[dict[str, object]] = []
    for key in sorted(set(r9_pads) | set(r10_pads)):
        old = sorted(r9_pads.get(key, {"<MISSING>"}))
        new = sorted(r10_pads.get(key, {"<MISSING>"}))
        if old == new:
            continue
        pad_diffs.append(
            {
                "Designator": key[0],
                "Pad": key[1],
                "R9_net": ";".join(old),
                "R10_net": ";".join(new),
            }
        )

    r9_net_endpoints = r9["net_endpoints"]
    r10_net_endpoints = r10["net_endpoints"]
    net_diffs: list[dict[str, object]] = []
    for name in sorted(set(r9_net_endpoints) | set(r10_net_endpoints)):
        old = r9_net_endpoints.get(name, set())
        new = r10_net_endpoints.get(name, set())
        if old == new:
            continue
        net_diffs.append(
            {
                "Net": name,
                "R9_endpoint_count": len(old),
                "R10_endpoint_count": len(new),
                "Removed_endpoints": ";".join(sorted(old - new)),
                "Added_endpoints": ";".join(sorted(new - old)),
            }
        )

    r9_named_nets = set(r9_net_endpoints) - {"<NO_NET>"}
    r10_named_nets = set(r10_net_endpoints) - {"<NO_NET>"}
    result = {
        "schema": "R10-ELECTRICAL-TOPOLOGY-EQUIVALENCE-001",
        "revision": args.revision,
        "date": args.date,
        "method": f"Deterministic comparison of R9 and {args.revision} Altium ASCII PcbDoc component identities, footprints, pad numbers, assigned net names and complete net endpoint sets.",
        "sources": {
            "r9_ascii_pcbdoc": {"path": str(R9.relative_to(REPO)).replace("\\", "/"), "sha256": digest(R9), "size_bytes": R9.stat().st_size},
            "r10_ascii_pcbdoc": {"path": str(r10_path.relative_to(REPO)).replace("\\", "/"), "sha256": digest(r10_path), "size_bytes": r10_path.stat().st_size},
        },
        "counts": {
            "r9_components": len(r9_components),
            "r10_components": len(r10_components),
            "r9_pad_records": r9["pad_record_count"],
            "r10_pad_records": r10["pad_record_count"],
            "r9_component_pad_keys": len(r9_pads),
            "r10_component_pad_keys": len(r10_pads),
            "r9_named_nets": len(r9_named_nets),
            "r10_named_nets": len(r10_named_nets),
        },
        "differences": {
            "component_identity_or_footprint": len(component_diffs),
            "component_pad_net": len(pad_diffs),
            "net_endpoint_set": len(net_diffs),
            "nets_removed": sorted(r9_named_nets - r10_named_nets),
            "nets_added": sorted(r10_named_nets - r9_named_nets),
        },
        "checks": {
            "component_designators_and_footprints_identical": len(component_diffs) == 0,
            "all_component_pad_net_assignments_identical": len(pad_diffs) == 0,
            "all_named_net_endpoint_sets_identical": len(net_diffs) == 0,
        },
        "result": "PASS" if not component_diffs and not pad_diffs and not net_diffs else "FAIL",
        "interpretation": f"PASS proves that {args.revision} preserves the complete component-pad-net electrical topology of the R9 board baseline. It does not replace compilation of the 31-sheet schematic or physical EVT validation.",
        "production_authority": "NOT_AUTHORIZED",
    }
    write_csv(out_path / f"{args.stem}_различия_компонентов.csv", sorted_rows(component_diffs), ["Designator", "R9_footprint", "R10_footprint", "R9_libref", "R10_libref"])
    write_csv(out_path / f"{args.stem}_различия_выводов_и_цепей.csv", sorted_rows(pad_diffs), ["Designator", "Pad", "R9_net", "R10_net"])
    write_csv(out_path / f"{args.stem}_различия_состава_цепей.csv", sorted_rows(net_diffs), ["Net", "R9_endpoint_count", "R10_endpoint_count", "Removed_endpoints", "Added_endpoints"])
    (out_path / f"{args.stem}_электрическая_эквивалентность_R9.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
