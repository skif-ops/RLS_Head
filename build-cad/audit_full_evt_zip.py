from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import sys
import zipfile
from collections import Counter
from pathlib import Path, PurePosixPath

from lxml import etree


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
from docx_style_policy import NS, audit_docx  # noqa: E402


FORBIDDEN_OBJECT_WORD = re.compile(
    r"(?iu)(?<![а-яё])(?:"
    r"цел(?:ь|и|ью|ей|ям|ями|ях)|"
    r"мног[оo]цел[а-яё]*|"
    r"радиоцел[а-яё]*|"
    r"целев[а-яё]*"
    r")(?![а-яё])"
)
TEXT_SUFFIXES = {
    ".txt",
    ".md",
    ".csv",
    ".json",
    ".xml",
    ".html",
    ".htm",
    ".cfg",
    ".svg",
    ".ini",
}

OBSOLETE_DOCX_TEXT = (
    "0.7.232",
    "восемь медных слоев",
    "Проверенного проектного образа AWR2944P",
    "Нужны оценка",
    "выдавать корректирующее управляющее воздействие",
    "пригоден для последующего преобразования STM32 в команду",
    "LKZ AJHVBHJDFYBZ",
    "AJHVBHJDFYBZ",
    "Пока образ не подготовлен",
    "20 из 20 тестов",
    "Проектный образ приложения для AWR2944P, журнал его сборки и проверка запуска на целевом процессоре в комплект не включены",
)


def decode_text(payload: bytes) -> str | None:
    for encoding in ("utf-8-sig", "utf-8", "cp1251", "utf-16"):
        try:
            return payload.decode(encoding)
        except UnicodeDecodeError:
            pass
    return None


def docx_text(payload: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(payload)) as document:
        chunks: list[str] = []
        for name in document.namelist():
            if not re.fullmatch(
                r"word/(?:document|header\d+|footer\d+|footnotes|endnotes|comments)\.xml",
                name,
            ):
                continue
            root = etree.fromstring(document.read(name))
            chunks.extend(node.text or "" for node in root.findall(".//w:t", NS))
        return "\n".join(chunks)


def docx_table_numeric_artifacts(payload: bytes) -> list[str]:
    artifacts: list[str] = []
    with zipfile.ZipFile(io.BytesIO(payload)) as document:
        root = etree.fromstring(document.read("word/document.xml"))
        for paragraph in root.findall(".//w:tbl//w:p", NS):
            text = "".join(node.text or "" for node in paragraph.findall(".//w:t", NS))
            if re.match(r"^\s*\d+\.\s", text):
                artifacts.append(text[:160])
    return artifacts


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("archive", type=Path)
    parser.add_argument("--json", type=Path, required=True)
    args = parser.parse_args()

    failures: list[str] = []
    docx_reports: dict[str, dict] = {}
    forbidden_word_hits: list[str] = []
    exact_authorized_hits: list[str] = []
    decoded_texts: dict[str, str] = {}
    checksum_reports: dict[str, dict[str, object]] = {}
    obsolete_docx_hits: list[str] = []
    range_artifact_hits: list[str] = []
    table_numeric_artifact_hits: list[str] = []

    with zipfile.ZipFile(args.archive) as archive:
        infos = archive.infolist()
        names = [info.filename for info in infos]
        duplicates = sorted(name for name, count in Counter(names).items() if count > 1)
        corrupt = archive.testzip()
        root_names = {name.split("/", 1)[0] for name in names if "/" in name}
        max_path = max((len(name) for name in names), default=0)

        for info in infos:
            if info.is_dir():
                continue
            name = info.filename
            payload = archive.read(info)
            if FORBIDDEN_OBJECT_WORD.search(name):
                forbidden_word_hits.append(f"filename:{name}")
            suffix = Path(name).suffix.lower()
            if suffix == ".docx":
                report = audit_docx(payload)
                docx_reports[name] = report
                if report["status"] != "PASS":
                    failures.append(f"DOCX template failed: {name}")
                text = docx_text(payload)
                decoded_texts[name] = text
                if FORBIDDEN_OBJECT_WORD.search(text):
                    forbidden_word_hits.append(f"docx:{name}")
                for phrase in OBSOLETE_DOCX_TEXT:
                    if phrase in text:
                        obsolete_docx_hits.append(f"{name}:{phrase}")
                if re.search(r"\d\.\.\d", text):
                    range_artifact_hits.append(name)
                for artifact in docx_table_numeric_artifacts(payload):
                    table_numeric_artifact_hits.append(f"{name}:{artifact}")
            elif suffix in TEXT_SUFFIXES and len(payload) <= 20 * 1024 * 1024:
                text = decode_text(payload)
                if text is not None:
                    decoded_texts[name] = text
                    if FORBIDDEN_OBJECT_WORD.search(text):
                        forbidden_word_hits.append(f"text:{name}")

        for checksum_name in sorted(
            name for name in names if name.endswith("/SHA256SUMS.txt")
        ):
            checksum_path = PurePosixPath(checksum_name)
            if checksum_path.parent.name == "05_Контрольные_суммы":
                base = checksum_path.parent.parent
            elif checksum_path.parent.name == "00_Опись_и_статус":
                base = PurePosixPath(checksum_path.parts[0])
            else:
                base = checksum_path.parent
            content = decode_text(archive.read(checksum_name)) or ""
            checked = 0
            missing: list[str] = []
            mismatches: list[str] = []
            for line in content.splitlines():
                line = line.strip()
                if not line:
                    continue
                match = re.match(r"^([0-9a-fA-F]{64})\s{2}(.+)$", line)
                if match is None:
                    mismatches.append(f"malformed:{line[:120]}")
                    continue
                expected, relative = match.groups()
                member_name = (base / PurePosixPath(relative)).as_posix()
                if member_name not in names:
                    missing.append(member_name)
                    continue
                actual = hashlib.sha256(archive.read(member_name)).hexdigest()
                checked += 1
                if actual.lower() != expected.lower():
                    mismatches.append(member_name)
            checksum_reports[checksum_name] = {
                "base": base.as_posix(),
                "checked": checked,
                "missing": missing,
                "mismatches": mismatches,
                "status": "PASS" if not missing and not mismatches else "FAIL",
            }

        authorization_pattern = re.compile(
            r"(?im)^\s*(?:production[_ ]authority)\s*[:=]\s*AUTHORIZED\s*$"
        )
        for name, text in decoded_texts.items():
            if authorization_pattern.search(text):
                exact_authorized_hits.append(name)

        required = {
            "single_root": len(root_names) == 1,
            "native_pcbdoc": any(name.lower().endswith("native.pcbdoc") for name in names),
            "ascii_pcbdoc": any(name.lower().endswith("ascii.pcbdoc") for name in names),
            "altium_project": any(name.lower().endswith(".prjpcb") for name in names),
            "schematic_sources": sum(name.lower().endswith(".schdoc") for name in names)
            >= 31,
            "gerber_x2": sum(name.lower().endswith(".gbr") for name in names) >= 17,
            "drill": any(
                name.lower().endswith(".txt")
                and ("roundholes" in name.lower() or "_plated_round" in name.lower())
                for name in names
            ),
            "pick_place_csv": any("pick place" in name.lower() and name.lower().endswith(".csv") for name in names),
            "board_pdf": any(
                name.lower().endswith(".pdf")
                and "плата_r10_3_" in name.lower()
                and "цветн" in name.lower()
                for name in names
            ),
            "bom_csv": any("bom_позиционный_r10_3_72.csv" in name.lower() for name in names),
            "bom_xlsx": any("bom_закупка_и_стенд_r10_3_72.xlsx" in name.lower() for name in names),
            "stm32_target": all(any(name.lower().endswith(suffix) and "stm32" in name.lower() for name in names) for suffix in (".bin", ".hex", ".elf")),
            "awr_target": all(any(name.lower().endswith(suffix) for name in names) for suffix in (".appimage", ".xer5f", ".xe66")),
            "windows_exe": any(name.lower().endswith(".exe") for name in names),
            "methods": any("методик" in name.lower() for name in names),
            "digital_rebuild_evidence": any("протокол_цифровой_пересборки" in name.lower() for name in names),
            "electrical_equivalence_evidence": any("электрическая_эквивалентность" in name.lower() for name in names),
            "native_schematic_erc_evidence": any("нативный_erc" in name.lower() for name in names),
            "native_eco_preview_evidence": any("нативный_eco_предпросмотр" in name.lower() for name in names),
        }
        if duplicates:
            failures.append("Duplicate ZIP entries")
        if corrupt is not None:
            failures.append(f"Corrupt ZIP entry: {corrupt}")
        if max_path > 220:
            failures.append(f"Archive path exceeds 220 characters: {max_path}")
        if not all(required.values()):
            failures.append("One or more required package categories are absent")
        if forbidden_word_hits:
            failures.append("Forbidden object noun is present")
        if exact_authorized_hits:
            failures.append("Production authority was set to AUTHORIZED")
        if obsolete_docx_hits:
            failures.append("Obsolete text remains in one or more DOCX files")
        if range_artifact_hits:
            failures.append("Double-dot numeric range remains in one or more DOCX files")
        if table_numeric_artifact_hits:
            failures.append("Numeric table cell was formatted as a numbered heading")
        if any(report["status"] != "PASS" for report in checksum_reports.values()):
            failures.append("One or more SHA256SUMS files failed verification")

    result = {
        "schema": "EVT-FULL-ARCHIVE-AUDIT-002",
        "archive": str(args.archive.resolve()),
        "entries": len(names),
        "size_bytes": args.archive.stat().st_size,
        "single_root_names": sorted(root_names),
        "max_path_characters": max_path,
        "duplicates": duplicates,
        "testzip_result": corrupt,
        "required": required,
        "docx_count": len(docx_reports),
        "docx_template_pass": all(
            report["status"] == "PASS" for report in docx_reports.values()
        ),
        "docx_reports": docx_reports,
        "forbidden_object_word_hits": forbidden_word_hits,
        "unauthorized_authority_hits": exact_authorized_hits,
        "obsolete_docx_hits": obsolete_docx_hits,
        "range_artifact_hits": range_artifact_hits,
        "table_numeric_artifact_hits": table_numeric_artifact_hits,
        "checksum_reports": checksum_reports,
        "checksum_files_pass": all(
            report["status"] == "PASS" for report in checksum_reports.values()
        ),
        "failures": failures,
        "status": "PASS" if not failures else "FAIL",
    }
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
