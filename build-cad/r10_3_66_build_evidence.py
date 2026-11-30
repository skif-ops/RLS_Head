from __future__ import annotations

import hashlib
import json
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
OUT = (
    REPO
    / "hardware"
    / "radar"
    / "altium"
    / "RADAR_D79_v0.9.0_R10_ENGINEERING_REWORK"
    / "05_DRC_и_аудит"
    / "R10_3_66"
    / "digital_closure"
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def artifact(path: Path) -> dict[str, object]:
    return {
        "path": path.relative_to(REPO).as_posix(),
        "size_bytes": path.stat().st_size,
        "sha256": sha256(path),
    }


def matching_pair(built: Path, released: Path) -> dict[str, object]:
    built_record = artifact(built)
    released_record = artifact(released)
    return {
        "built": built_record,
        "released": released_record,
        "size_match": built_record["size_bytes"] == released_record["size_bytes"],
        "sha256_match": built_record["sha256"] == released_record["sha256"],
    }


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)

    ctest_candidates = list(
        (REPO / ".work" / "r10_3_66_digital_closure" / "host_tests").rglob(
            "C_тесты_2026-11-28.xml"
        )
    )
    if len(ctest_candidates) != 1:
        raise SystemExit(f"Expected one CTest XML, found {len(ctest_candidates)}")
    ctest_source = ctest_candidates[0]
    ctest_copy = OUT / ctest_source.name
    shutil.copy2(ctest_source, ctest_copy)
    ctest_root = ET.parse(ctest_copy).getroot()
    ctest_total = int(ctest_root.attrib["tests"])
    ctest_failures = int(ctest_root.attrib["failures"])
    ctest_skipped = int(ctest_root.attrib.get("skipped", "0"))

    python_tests_path = OUT / "Windows_ПО_тесты_2026-11-28.json"
    python_tests = json.loads(python_tests_path.read_text(encoding="utf-8"))
    profile_path = OUT / "AWR2944P_аудит_профилей_2026-11-28.json"
    profile_audit = json.loads(profile_path.read_text(encoding="utf-8"))
    operational_profile = profile_audit["reports"][0]

    stm_built = REPO / ".work" / "r10_3_66_digital_closure" / "stm32_firmware_xpack"
    stm_release = (
        REPO
        / "firmware"
        / "stm32h753"
        / "release"
        / "EVT_R2_2026-11-08"
    )
    stm_pairs = {
        suffix: matching_pair(
            stm_built / f"EVT_SYS_CARRIER_STM32H753_R2.{suffix}",
            stm_release / f"EVT_SYS_CARRIER_STM32H753_R2.{suffix}",
        )
        for suffix in ("bin", "hex", "elf", "map")
    }

    awr_built = REPO / ".work" / "awr2944p_observer_target" / "mmw_tdm"
    awr_release = (
        REPO
        / "firmware"
        / "awr2944p_observer"
        / "release"
        / "EVT_OBSERVER_R2_2026-11-09"
        / "Таргет"
    )
    awr_pairs = {
        "appimage": matching_pair(
            awr_built / "awr2x44P_mmw_demoTDM.appimage",
            awr_release / "AWR2944P_OBSERVER_EVT_R2.appimage",
        ),
        "mss_xer5f": matching_pair(
            awr_built / "awr2x44P_mmw_demo_mssTDM.xer5f",
            awr_release / "AWR2944P_OBSERVER_EVT_R2_MSS.xer5f",
        ),
        "dss_xe66": matching_pair(
            awr_built / "awr2x44P_mmw_demo_dssTDM.xe66",
            awr_release / "AWR2944P_OBSERVER_EVT_R2_DSS.xe66",
        ),
    }

    gates = {
        "c_host_tests": ctest_total == 22
        and ctest_failures == 0
        and ctest_skipped == 0,
        "windows_python_tests": python_tests["counts"]
        == {"total": 15, "passed": 15, "failed": 0},
        "stm32_bin_reproducible": stm_pairs["bin"]["sha256_match"],
        "stm32_hex_reproducible": stm_pairs["hex"]["sha256_match"],
        "awr2944p_appimage_reproducible": awr_pairs["appimage"]["sha256_match"],
        "operational_profile_300m_calculated_gate": operational_profile[
            "requirements"
        ]["calculated_range_gate"]
        == "PASS",
        "operational_profile_velocity_unwrap_calculated_gate": operational_profile[
            "requirements"
        ]["calculated_three_prf_unwrap_gate"]
        == "PASS"
        and operational_profile["velocity_sweep"]["failure_count"] == 0,
    }
    result = "PASS_DIGITAL_REBUILD" if all(gates.values()) else "FAIL"
    evidence = {
        "schema": "R10-DIGITAL-REBUILD-EVIDENCE-001",
        "revision": "R10.3.66",
        "date": "2026-11-28",
        "scope": "Проверки и воспроизводимые сборки, не требующие физической платы",
        "result": result,
        "gates": gates,
        "c_host_tests": {
            "evidence": artifact(ctest_copy),
            "total": ctest_total,
            "failures": ctest_failures,
            "skipped": ctest_skipped,
        },
        "windows_python_tests": {
            "evidence": artifact(python_tests_path),
            "counts": python_tests["counts"],
        },
        "stm32h753": {
            "toolchain": "xPack GNU Arm Embedded GCC 14.2.1-1.1",
            "pairs": stm_pairs,
            "note": (
                "BIN и HEX совпадают с выпуском побайтно. ELF и MAP имеют одинаковое "
                "назначение и близкий размер, но не используются как критерий "
                "воспроизводимости из-за метаданных сборки."
            ),
        },
        "awr2944p": {
            "sdk": "MMWAVE-MCUPLUS-SDK 04.07.02.01",
            "pairs": awr_pairs,
            "note": (
                "Неподписанный appimage совпадает с выпуском побайтно. Дополнительный "
                "образ high-security не сформирован, потому что OpenSSL отсутствует; "
                "это не изменяет неподписанный отладочный образ."
            ),
        },
        "operational_profile": {
            "evidence": artifact(profile_path),
            "name": operational_profile["profile"],
            "range_resolution_m": operational_profile["profiles"][0][
                "range_resolution_m"
            ],
            "calculated_range_gate": operational_profile["requirements"][
                "calculated_range_gate"
            ],
            "calculated_velocity_unwrap_gate": operational_profile["requirements"][
                "calculated_three_prf_unwrap_gate"
            ],
            "velocity_sweep_failures": operational_profile["velocity_sweep"][
                "failure_count"
            ],
            "hardware_validation": "NOT_RUN",
        },
        "calibration_profile": {
            "name": profile_audit["reports"][1]["profile"],
            "status": "CALIBRATION_ONLY_NOT_AN_OPERATIONAL_300M_PROFILE",
        },
        "remaining_physical_or_external_gates": [
            "Нативная компиляция и ECO-сверка проекта R10.3.66 в Altium",
            "Полноволновая электромагнитная проверка антенно-фидерного узла",
            "Подтверждение фабрикой точного стека и импедансный купон",
            "Проверка временных параметров QSPI по IBIS или измерением",
            "Стендовые испытания и калибровка на физическом образце",
        ],
        "manufacturing_readiness": "NOT_RELEASED",
        "production_authority": "NOT_AUTHORIZED",
    }
    output = OUT / "R10_3_66_протокол_цифровой_пересборки_2026-11-28.json"
    output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    if result != "PASS_DIGITAL_REBUILD":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
