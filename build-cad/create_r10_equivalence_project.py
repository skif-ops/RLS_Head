from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
R9_SCHEMATIC = (
    ROOT
    / "hardware/radar/altium/RADAR_D79_v0.8.0_R9/02_Схема_Altium"
)
SOURCE = R9_SCHEMATIC / "RADAR_D79_24V_R9.PrjPcb"
OUTPUT = R9_SCHEMATIC / "RADAR_D79_24V_R10_3_66_EQUIVALENCE.PrjPcb"
R9_PCB_NAME = "RADAR_D79_POWER_24V_v0.8.0_R9_NATIVE.PcbDoc"
R10_PCB_NAME = "RADAR_D79_POWER_24V_v0.9.3.66_R10_3_66_RO3003G2_DK_CONTRACT_NATIVE.PcbDoc"
R10_PCB = (
    ROOT
    / "hardware/radar/altium/RADAR_D79_v0.9.0_R10_ENGINEERING_REWORK/01_Исходник_Altium"
    / R10_PCB_NAME
)


def main() -> int:
    if not R10_PCB.is_file():
        raise FileNotFoundError(R10_PCB)
    value = SOURCE.read_text(encoding="utf-8-sig")
    old_relative = f"..\\01_Исходник_Altium\\{R9_PCB_NAME}"
    new_relative = (
        "..\\..\\RADAR_D79_v0.9.0_R10_ENGINEERING_REWORK"
        f"\\01_Исходник_Altium\\{R10_PCB_NAME}"
    )
    value = value.replace(old_relative, new_relative)
    value = value.replace(
        str((R9_SCHEMATIC.parent / "01_Исходник_Altium" / R9_PCB_NAME).resolve()),
        str(R10_PCB.resolve()),
    )
    if R9_PCB_NAME in value:
        raise RuntimeError("R9 PCB reference remains in generated project")
    if value.count(R10_PCB_NAME) < 1:
        raise RuntimeError("R10 PCB reference was not inserted")
    OUTPUT.write_text(value, encoding="utf-8-sig")
    print(OUTPUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
