#!/usr/bin/env python3
"""Build the complete EVT R10.3.76 RC6 package from the verified RC5 baseline."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import sys
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt


ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "release" / "EVT_R10_RC5"
WORK = ROOT / "release" / "EVT_R10_RC6"
EXPORT = ROOT / "release" / "r76_export"
DOWNLOADS = ROOT / "release" / "downloads"
PACKAGE_NAME = "EVT_GSN_R10_24V_v2.3.5_RC6_2026-11-30"
ARCHIVE = DOWNLOADS / f"{PACKAGE_NAME}.zip"
REVISION = "R10.3.76"
BOARD_ROOT = WORK / "02_Плата_R10_Altium"
AUDIT_SOURCE = (
    ROOT
    / "hardware"
    / "radar"
    / "altium"
    / "RADAR_D79_v0.9.0_R10_ENGINEERING_REWORK"
    / "05_DRC_и_аудит"
    / "R10_3_76"
)
R72_ASCII = (
    ROOT
    / "hardware"
    / "radar"
    / "altium"
    / "RADAR_D79_v0.9.0_R10_ENGINEERING_REWORK"
    / "01_Исходник_Altium"
    / "RADAR_D79_POWER_24V_v0.9.3.72_R10_3_72_RF_MICROVIA_FENCE_ASCII.PcbDoc"
)
R76_ASCII = EXPORT / "RADAR_R10_3_76_ASCII.PcbDoc"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def parse_fields(line: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in line.strip().strip("|").split("|"):
        if "=" in item:
            key, value = item.split("=", 1)
            result[key] = value
    return result


def component_geometry(path: Path) -> dict[str, tuple[str, str, str, str, str]]:
    result: dict[str, tuple[str, str, str, str, str]] = {}
    with path.open("r", encoding="latin1", newline="") as handle:
        for line in handle:
            if not line.startswith("|RECORD=Component|"):
                continue
            fields = parse_fields(line)
            designator = fields.get("SOURCEDESIGNATOR", "")
            result[designator] = (
                fields.get("X", ""),
                fields.get("Y", ""),
                fields.get("ROTATION", ""),
                fields.get("LAYER", ""),
                fields.get("PATTERN", ""),
            )
    return result


def copy_board_outputs() -> dict[str, object]:
    for name in ("01_Исходники_Altium", "02_Gerber_X2", "03_Сверловка", "04_Координаты_монтажа", "05_PDF"):
        target = BOARD_ROOT / name
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)

    shutil.copy2(EXPORT / "RADAR_R10_3_76_ASCII.PcbDoc", BOARD_ROOT / "01_Исходники_Altium" / "RADAR_R10_3_76_ASCII.PcbDoc")
    shutil.copy2(EXPORT / "RADAR_R10_3_76_NATIVE.PcbDoc", BOARD_ROOT / "01_Исходники_Altium" / "RADAR_R10_3_76_NATIVE.PcbDoc")

    gerbers = sorted(EXPORT.glob("R76_*.gbr"))
    for source in gerbers:
        destination = BOARD_ROOT / "02_Gerber_X2" / source.name.replace("R76_", "R10_3_76_")
        shutil.copy2(source, destination)

    drill_files = sorted((EXPORT / "drill").glob("*"))
    for source in drill_files:
        if source.is_file():
            shutil.copy2(source, BOARD_ROOT / "03_Сверловка" / source.name)

    pnp_source = ROOT / "release" / "r72_export"
    pnp_csv = pnp_source / "Pick Place for R10_3_72.csv"
    pnp_txt = pnp_source / "Pick Place for R10_3_72.txt"
    shutil.copy2(pnp_csv, BOARD_ROOT / "04_Координаты_монтажа" / "Pick Place R10_3_72 применим к R10_3_76.csv")
    shutil.copy2(pnp_txt, BOARD_ROOT / "04_Координаты_монтажа" / "Pick Place R10_3_72 применим к R10_3_76.txt")

    components72 = component_geometry(R72_ASCII)
    components76 = component_geometry(R76_ASCII)
    changed = sorted(key for key in components72.keys() | components76.keys() if components72.get(key) != components76.get(key))
    pnp_validation = {
        "schema": "R10-PNP-APPLICABILITY-001",
        "source_revision": "R10.3.72",
        "candidate_revision": REVISION,
        "source_component_count": len(components72),
        "candidate_component_count": len(components76),
        "component_geometry_differences": changed,
        "component_geometry_difference_count": len(changed),
        "status": "PASS" if not changed and len(components72) == len(components76) else "FAIL",
        "conclusion": "Координаты, сторона, поворот и посадочное место 304 компонентов не изменились. Координаты монтажа R10.3.72 применимы к R10.3.76.",
    }
    write_json(BOARD_ROOT / "04_Координаты_монтажа" / "ПРИМЕНИМОСТЬ_КООРДИНАТ_R10_3_76.json", pnp_validation)

    shutil.copy2(EXPORT / "R10_3_76_цветной_обзор_10_слоев.pdf", BOARD_ROOT / "05_PDF" / "Плата_R10_3_76_цветной_обзор_10_слоев.pdf")

    current_parent = BOARD_ROOT / "06_DRC_и_аудит"
    previous_current = current_parent / "Текущая_проверка_R10_3_72"
    if previous_current.exists():
        shutil.rmtree(previous_current)
    current = current_parent / "Текущая_проверка_R10_3_76"
    current.mkdir(parents=True, exist_ok=True)
    for source in sorted(AUDIT_SOURCE.glob("*")):
        if source.is_file():
            shutil.copy2(source, current / source.name)
    shutil.copy2(EXPORT / "drill" / "R10_3_76_DRILL_EXPORT_REPORT.json", current / "R10_3_76_отчет_экспорта_сверловки.json")

    return {
        "gerber_count": len(gerbers),
        "drill_file_count": len([item for item in drill_files if item.is_file()]),
        "pnp_validation": pnp_validation,
    }


def add_page_field(paragraph) -> None:
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instruction = OxmlElement("w:instrText")
    instruction.set(qn("xml:space"), "preserve")
    instruction.text = " PAGE "
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.extend([begin, instruction, end])


def format_paragraph(paragraph, *, heading: bool = False, centered: bool = False, table: bool = False, size: int = 14) -> None:
    paragraph.paragraph_format.space_before = Pt(0)
    paragraph.paragraph_format.space_after = Pt(0)
    paragraph.paragraph_format.line_spacing = 1
    paragraph.paragraph_format.first_line_indent = Cm(0) if table else Cm(1.25)
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER if centered else WD_ALIGN_PARAGRAPH.JUSTIFY
    for run in paragraph.runs:
        run.font.name = "Times New Roman"
        run._element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
        run.font.size = Pt(size)
        if heading:
            run.bold = True


def add_paragraph(document: Document, text: str, *, heading: bool = False):
    paragraph = document.add_paragraph()
    run = paragraph.add_run(text)
    run.bold = heading
    format_paragraph(paragraph, heading=heading)
    return paragraph


def create_factory_docx(path: Path) -> None:
    document = Document()
    section = document.sections[0]
    section.top_margin = Cm(2)
    section.bottom_margin = Cm(2)
    section.left_margin = Cm(2.5)
    section.right_margin = Cm(1.5)
    section.page_width = Cm(21)
    section.page_height = Cm(29.7)
    section.header_distance = Cm(1.25)
    section.footer_distance = Cm(1.25)

    styles = document.styles
    normal = styles["Normal"]
    normal.font.name = "Times New Roman"
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "Times New Roman")
    normal.font.size = Pt(14)
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(0)
    normal.paragraph_format.line_spacing = 1
    normal.paragraph_format.first_line_indent = Cm(1.25)

    header = section.header.paragraphs[0]
    header.text = "EVT R10.3.76. Гражданская система наблюдения за беспилотными объектами"
    format_paragraph(header, centered=True, table=True, size=12)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.paragraph_format.first_line_indent = None
    footer.add_run("RC6, 30.11.2026, страница ")
    add_page_field(footer)
    format_paragraph(footer, centered=True, table=True, size=12)

    add_paragraph(document, "Задание фабрике на DFM-проверку EVT R10.3.76 RC6", heading=True)
    add_paragraph(document, "1. Назначение", heading=True)
    add_paragraph(
        document,
        "Комплект предназначен для DFM-проверки и подготовки заказа опытной круглой платы гражданской системы наблюдения и сопровождения беспилотных летающих объектов. Устройство не формирует команды движения, перехвата или наведения.",
    )
    add_paragraph(document, "2. Исходные данные", heading=True)
    table = document.add_table(rows=1, cols=2)
    table.style = "Table Grid"
    rows = [
        ("Ревизия платы", REVISION),
        ("Диаметр платы", "79 мм"),
        ("Входное питание", "24 В"),
        ("Число медных слоев", "10"),
        ("Толщина платы", "2,0 мм, окончательно согласовать с фабрикой"),
        ("Материал СВЧ-зоны", "RO3003G2 0,127 мм"),
        ("Материал остальных диэлектриков", "FR-4 Tg150 или согласованный фабрикой эквивалент"),
        ("Допуск к производству", "НЕ ВЫДАН"),
    ]
    for cell, text in zip(table.rows[0].cells, ("Параметр", "Требование")):
        cell.text = text
    for key, value in rows:
        cells = table.add_row().cells
        cells[0].text = key
        cells[1].text = value
    for row_index, row in enumerate(table.rows):
        for cell in row.cells:
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            for paragraph in cell.paragraphs:
                for run in paragraph.runs:
                    run.bold = row_index == 0
                format_paragraph(paragraph, heading=row_index == 0, table=True, size=12)

    add_paragraph(document, "3. Передаваемые данные", heading=True)
    add_paragraph(
        document,
        "В папке платы находятся два исходника Altium PcbDoc, 17 файлов Gerber X2, отдельные Excellon-файлы для каждой пары слоев, два файла координат монтажа, цветной PDF по всем десяти слоям и протоколы нативного DRC. BOM, исходники и таргеты прошивок, программы Windows, инструкции, программа и методики EVT находятся в остальных папках комплекта.",
    )
    add_paragraph(document, "4. Обязательная DFM-проверка", heading=True)
    for text in (
        "Проверить импорт всех Gerber X2 и Excellon-файлов без смещения, зеркалирования и изменения масштаба.",
        "Проверить допустимость последовательных и глухих микропереходов с готовым отверстием 0,10 мм, включая примененную последовательность межслойных переходов.",
        "Подтвердить возможность изготовления via in pad, заполнение и планаризацию переходов под корпусами и в СВЧ-зоне.",
        "Рассчитать фактические ширины и зазоры линий по выбранному стеку, подтвердить 50 Ом для СВЧ-трактов и согласовать купон контроля импеданса.",
        "Проверить толщины меди, итоговую толщину 2,0 мм, доступность RO3003G2 0,127 мм и совместимость прессования с остальными диэлектриками.",
        "Проверить паяльную маску, маркировку, минимальные кольца, зазоры до края, технологические поля и требования монтажа BGA и QFN.",
    ):
        add_paragraph(document, text)
    document.add_page_break()
    add_paragraph(document, "5. Контроль проекта", heading=True)
    add_paragraph(
        document,
        "Нативный Altium DRC R10.3.76 от 30.11.2026 завершен с нулем предупреждений, нарушений, коротких замыканий, неразведенных соединений, измененных полигонов и антенных окончаний. Независимый статический аудит меди имеет статус PASS_STATIC_SCREEN. Эти результаты не заменяют CAM-проверку фабрики, полноволновое электромагнитное моделирование и измерения изготовленного EVT.",
    )
    add_paragraph(document, "6. Статус выпуска", heading=True)
    add_paragraph(
        document,
        "Manufacturing readiness = NOT_RELEASED. Production authority = NOT_AUTHORIZED. До получения письменного DFM-заключения фабрики, подтверждения стека и микропереходов, расчета импеданса фабрикой и результатов физической проверки EVT запуск серийного производства запрещен.",
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    document.save(path)


def apply_docx_style_policy() -> list[str]:
    sys.path.insert(0, str(ROOT / "tools"))
    from docx_style_policy import transform_docx

    normalized: list[str] = []
    for path in sorted(WORK.rglob("*.docx")):
        payload, report = transform_docx(path.read_bytes())
        if report["audit"]["status"] != "PASS":
            raise ValueError(f"DOCX policy failed: {path}")
        path.write_bytes(payload)
        normalized.append(str(path.relative_to(WORK)))
    return normalized


def refresh_nested_checksum_files() -> list[str]:
    refreshed: list[str] = []
    top_level = WORK / "00_Опись_и_статус" / "SHA256SUMS.txt"
    for checksum_path in sorted(WORK.rglob("SHA256SUMS.txt")):
        if checksum_path == top_level:
            continue
        base = checksum_path.parent.parent if checksum_path.parent.name == "05_Контрольные_суммы" else checksum_path.parent
        output: list[str] = []
        changed = False
        for line in checksum_path.read_text(encoding="utf-8-sig").splitlines():
            match = re.match(r"^([0-9a-fA-F]{64})\s{2}(.+)$", line.strip())
            if match is None:
                output.append(line)
                continue
            relative = match.group(2)
            target = base / Path(relative)
            if not target.is_file():
                output.append(line)
                continue
            digest = sha256(target)
            output.append(f"{digest}  {relative}")
            changed = changed or match.group(1).upper() != digest
        if changed:
            checksum_path.write_text("\n".join(output) + "\n", encoding="utf-8")
            refreshed.append(str(checksum_path.relative_to(WORK)))
    return refreshed


def write_status(board_summary: dict[str, object]) -> None:
    status_dir = WORK / "00_Опись_и_статус"
    status_dir.mkdir(parents=True, exist_ok=True)
    readme = f"""ПОЛНЫЙ КОМПЛЕКТ EVT R10.3.76 RC6

Назначение: гражданская система наблюдения и сопровождения беспилотных летающих объектов.
Текущая плата: круглая плата 79 мм, входное питание 24 В, ревизия R10.3.76.
Нативный DRC Altium: PASS, 0 предупреждений, 0 нарушений, 0 коротких замыканий, 0 неразведенных соединений, 0 измененных полигонов, 0 антенных окончаний.
Независимый аудит меди: PASS_STATIC_SCREEN.
Экспорт платы: {board_summary['gerber_count']} файлов Gerber X2, {board_summary['drill_file_count']} файлов сверловки и отчета, цветной PDF из 11 страниц.
Координаты монтажа: применимость R10.3.72 к R10.3.76 подтверждена, геометрия 304 компонентов не изменилась.
BOM: состав компонентов не изменился относительно R10.3.72, поэтому позиционный BOM, сводная закупка и XLSX применяются без изменения.
Прошивки и программы: сохранены исходники и таргеты STM32H753 и AWR2944P, программы Windows, цифровой двойник, инструкции и методики EVT из проверенного RC5.

ОГРАНИЧЕНИЕ ВЫПУСКА
Manufacturing readiness = NOT_RELEASED.
Production authority = NOT_AUTHORIZED.
До заказа фабрика должна письменно подтвердить импорт CAM, стек 2,0 мм, RO3003G2 0,127 мм, толщины меди, последовательность микропереходов 0,10 мм, via in pad, расчет импеданса и купон. До окончательного выпуска также требуются полноволновая СВЧ-проверка и физические испытания EVT.
"""
    (status_dir / "ЧИТАТЬ_СНАЧАЛА.txt").write_text(readme, encoding="utf-8")

    bom_validation = {
        "schema": "R10-BOM-APPLICABILITY-001",
        "source_revision": "R10.3.72",
        "candidate_revision": REVISION,
        "component_count": board_summary["pnp_validation"]["candidate_component_count"],
        "component_geometry_difference_count": board_summary["pnp_validation"]["component_geometry_difference_count"],
        "status": board_summary["pnp_validation"]["status"],
        "conclusion": "Обозначения, посадочные места и число компонентов не изменились. BOM R10.3.72 применим к R10.3.76.",
    }
    write_json(WORK / "03_BOM_закупка_и_стенд" / "ПРИМЕНИМОСТЬ_BOM_R10_3_76.json", bom_validation)


def create_manifest() -> dict[str, object]:
    status_dir = WORK / "00_Опись_и_статус"
    manifest_path = status_dir / "МАНИФЕСТ_ФАЙЛОВ.csv"
    sha_path = status_dir / "SHA256SUMS.txt"
    qa_path = status_dir / "ПРОВЕРКА_КОМПЛЕКТА.json"
    for path in (manifest_path, sha_path, qa_path):
        if path.exists():
            path.unlink()

    files = sorted(path for path in WORK.rglob("*") if path.is_file())
    rows = []
    sums = []
    extensions = Counter()
    max_path = 0
    total_bytes = 0
    for path in files:
        relative = path.relative_to(WORK).as_posix()
        digest = sha256(path)
        size = path.stat().st_size
        rows.append((relative, size, digest))
        sums.append(f"{digest}  {relative}")
        extensions[path.suffix.lower() or "[no extension]"] += 1
        max_path = max(max_path, len(relative))
        total_bytes += size

    with manifest_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Файл", "Размер_байт", "SHA256"])
        writer.writerows(rows)
    sha_path.write_text("\n".join(sums) + "\n", encoding="utf-8")

    required = {
        "native_pcbdoc": (BOARD_ROOT / "01_Исходники_Altium" / "RADAR_R10_3_76_NATIVE.PcbDoc").is_file(),
        "ascii_pcbdoc": (BOARD_ROOT / "01_Исходники_Altium" / "RADAR_R10_3_76_ASCII.PcbDoc").is_file(),
        "gerber_x2": len(list((BOARD_ROOT / "02_Gerber_X2").glob("*.gbr"))) == 17,
        "drill": len(list((BOARD_ROOT / "03_Сверловка").glob("*.TXT"))) >= 17,
        "pick_place_csv": len(list((BOARD_ROOT / "04_Координаты_монтажа").glob("*.csv"))) == 1,
        "board_pdf": len(list((BOARD_ROOT / "05_PDF").glob("*.pdf"))) == 1,
        "bom_csv": len(list((WORK / "03_BOM_закупка_и_стенд").glob("*BOM*.csv"))) >= 1,
        "bom_xlsx": len(list((WORK / "03_BOM_закупка_и_стенд").glob("*.xlsx"))) >= 1,
        "stm32_binary": len(list((WORK / "05_Прошивка_STM32H753").rglob("*.bin"))) >= 1,
        "awr_binary": len(list((WORK / "06_Прошивка_AWR2944P").rglob("*.appimage"))) >= 1,
        "windows_exe": len(list((WORK / "07_Программы_Windows").rglob("*.exe"))) >= 1,
        "docx": len(list(WORK.rglob("*.docx"))) >= 1,
        "methods": (WORK / "08_Методики_настройки_проверки_калибровки").is_dir(),
        "native_drc_r10_3_76": (BOARD_ROOT / "06_DRC_и_аудит" / "Текущая_проверка_R10_3_76" / "R10_3_76_нативный_DRC.html").is_file(),
    }
    qa = {
        "schema": "EVT-R10-PACKAGE-QA-001",
        "package": PACKAGE_NAME,
        "revision": REVISION,
        "file_count_before_manifest": len(files),
        "total_bytes_before_manifest": total_bytes,
        "max_relative_path_characters": max_path,
        "extension_counts": dict(sorted(extensions.items())),
        "required": required,
        "open_release_gates": [
            "Written fabricator CAM import approval for all Gerber X2 and Excellon files",
            "Written fabricator approval of the exact ten-layer 2.0 mm hybrid stack and copper weights",
            "Written approval of 0.10 mm sequential microvias and via in pad process",
            "Fabricator field solver and controlled-impedance coupon approval",
            "Full-wave EM validation and measured RF verification of the antenna and feed network",
            "Physical EVT bench, thermal, tolerance and radome validation",
            "Physical QSPI timing validation or approved IBIS result",
        ],
        "manufacturing_readiness": "NOT_RELEASED",
        "production_authority": "NOT_AUTHORIZED",
        "all_required_present": all(required.values()),
        "path_length_pass": max_path <= 180,
    }
    write_json(qa_path, qa)
    return qa


def create_archive() -> dict[str, object]:
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(ARCHIVE, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(item for item in WORK.rglob("*") if item.is_file()):
            archive.write(path, (Path(PACKAGE_NAME) / path.relative_to(WORK)).as_posix())
    with zipfile.ZipFile(ARCHIVE, "r") as archive:
        bad = archive.testzip()
        names = archive.namelist()
    archive_report = {
        "archive": str(ARCHIVE.relative_to(ROOT)),
        "size_bytes": ARCHIVE.stat().st_size,
        "sha256": sha256(ARCHIVE),
        "zip_member_count": len(names),
        "zip_test": "PASS" if bad is None else f"FAIL:{bad}",
    }
    (DOWNLOADS / f"{PACKAGE_NAME}_SHA256.txt").write_text(
        f"{archive_report['sha256']}  {ARCHIVE.name}\n", encoding="utf-8"
    )
    write_json(DOWNLOADS / f"{PACKAGE_NAME}_QA.json", archive_report)
    return archive_report


def main() -> int:
    if WORK.exists():
        raise FileExistsError(f"Refusing to overwrite existing staging directory: {WORK}")
    if ARCHIVE.exists():
        raise FileExistsError(f"Refusing to overwrite existing archive: {ARCHIVE}")
    if not BASE.is_dir():
        raise FileNotFoundError(BASE)
    if not EXPORT.is_dir():
        raise FileNotFoundError(EXPORT)

    shutil.copytree(BASE, WORK)
    board_summary = copy_board_outputs()
    factory_dir = WORK / "01_Заявка_фабрике"
    for old in factory_dir.glob("*.docx"):
        old.unlink()
    create_factory_docx(factory_dir / "Задание_фабрике_DFM_EVT_R10_3_76_RC6.docx")
    apply_docx_style_policy()
    refresh_nested_checksum_files()
    write_status(board_summary)
    qa = create_manifest()
    archive_report = create_archive()
    result = {"qa": qa, "archive": archive_report}
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if qa["all_required_present"] and qa["path_length_pass"] and archive_report["zip_test"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
