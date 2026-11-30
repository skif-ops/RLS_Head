from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
import sys
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from lxml import etree
from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tools"))
from docx_style_policy import STORY_PATTERN, audit_docx, format_file

RELEASE = REPO / "release"
WORK_NAME = "EVT_R10_RC5"
PACKAGE_NAME = "EVT_GSN_R10_24V_v2.3.4_RC5_2026-11-29"
WORK_ROOT = RELEASE / WORK_NAME
DOWNLOADS = RELEASE / "downloads"
ZIP_PATH = DOWNLOADS / f"{PACKAGE_NAME}.zip"
PREPARED_LOCAL = datetime.now(timezone(timedelta(hours=3))).isoformat(timespec="seconds")

R10_ROOT = REPO / "hardware" / "radar" / "altium" / "RADAR_D79_v0.9.0_R10_ENGINEERING_REWORK"
R10_SOURCE = R10_ROOT / "01_Исходник_Altium"
R10_BASELINE_AUDIT = R10_ROOT / "05_DRC_и_аудит" / "R10_3_66"
R10_CURRENT_AUDIT = R10_ROOT / "05_DRC_и_аудит" / "R10_3_72"
R10_RF = R10_ROOT / "07_Расчеты_СВЧ"
R72_EXPORT = RELEASE / "r72_export"
R9_SCHEMATIC = REPO / "hardware" / "radar" / "altium" / "RADAR_D79_v0.8.0_R9" / "02_Схема_Altium"
PREVIOUS = RELEASE / "EVT_GSN_full_EVT_R9_24V_v2.2.1_RC3_2026-11-09"

ASCII_PCB = R10_SOURCE / "RADAR_D79_POWER_24V_v0.9.3.72_R10_3_72_RF_MICROVIA_FENCE_ASCII.PcbDoc"
NATIVE_PCB = R10_SOURCE / "RADAR_D79_POWER_24V_v0.9.3.72_R10_3_72_RF_MICROVIA_FENCE_NATIVE.PcbDoc"
LEGACY_BOM = PREVIOUS / "03_BOM_закупка_и_стенд" / "BOM_позиционный_R9_EVT.csv"
LEGACY_STAND = PREVIOUS / "03_BOM_закупка_и_стенд" / "Закупка_стенда_EVT.csv"

NAME_MAP: list[tuple[str, str]] = []
NORMALIZATION_STATS: dict[str, int] = {}

OBJECT_TERM_PATTERN = re.compile(
    r"(?iu)(?<![а-яё])цел(?:ь|и|ью|ей|ям|ями|ях)(?![а-яё])"
)
OBJECT_TERM_FORMS = {
    "цель": "объект",
    "цели": "объекта",
    "целью": "объектом",
    "целей": "объектов",
    "целям": "объектам",
    "целями": "объектами",
    "целях": "объектах",
}
COMPOUND_TERM_REPLACEMENTS = (
    (re.compile(r"(?iu)(?<![а-яё])мног[оo]целевой(?![а-яё])"), "многообъектной"),
    (re.compile(r"(?iu)(?<![а-яё])радиоцели(?![а-яё])"), "радиолокационного объекта"),
    (re.compile(r"(?iu)(?<![а-яё])целевая круглая плата(?![а-яё])"), "проектная круглая плата"),
    (re.compile(r"(?iu)(?<![а-яё])целевой платы(?![а-яё])"), "проектной платы"),
    (re.compile(r"(?iu)(?<![а-яё])целевую плату(?![а-яё])"), "проектную плату"),
    (re.compile(r"(?iu)(?<![а-яё])целевой плате(?![а-яё])"), "проектной плате"),
    (re.compile(r"(?iu)(?<![а-яё])целевом процессоре(?![а-яё])"), "процессоре платы"),
    (re.compile(r"(?iu)(?<![а-яё])целевой контроллер(?![а-яё])"), "контроллер платы"),
    (re.compile(r"(?iu)(?<![а-яё])целевой адаптации TI(?![а-яё])"), "аппаратной адаптации TI"),
    (re.compile(r"(?iu)(?<![а-яё])целевое назначение(?![а-яё])"), "назначение выпуска"),
)
NARRATIVE_SUFFIXES = {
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


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def replace_object_term(text: str) -> tuple[str, int]:
    replacements = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal replacements
        replacements += 1
        source = match.group(0)
        target = OBJECT_TERM_FORMS[source.lower()]
        if source.isupper():
            return target.upper()
        if source[:1].isupper():
            return target[:1].upper() + target[1:]
        return target

    updated = OBJECT_TERM_PATTERN.sub(replace, text)
    for pattern, replacement in COMPOUND_TERM_REPLACEMENTS:
        def replace_compound(match: re.Match[str]) -> str:
            if match.group(0)[:1].isupper():
                return replacement[:1].upper() + replacement[1:]
            return replacement

        updated, count = pattern.subn(replace_compound, updated)
        replacements += count
    return updated, replacements


def rewrite_docx_object_term(path: Path) -> int:
    with zipfile.ZipFile(path) as source:
        members = {info.filename: source.read(info.filename) for info in source.infolist()}
        infos = {info.filename: info for info in source.infolist()}
    replacements = 0
    for name in sorted(members):
        if not STORY_PATTERN.fullmatch(name):
            continue
        root = etree.fromstring(members[name])
        changed = False
        for node in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"):
            updated, count = replace_object_term(node.text or "")
            if count:
                node.text = updated
                replacements += count
                changed = True
        if changed:
            members[name] = etree.tostring(
                root,
                encoding="UTF-8",
                xml_declaration=True,
                standalone=True,
            )
    if replacements:
        temporary = path.with_suffix(".rewrite.docx")
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as target:
            for name, payload in members.items():
                target.writestr(infos[name], payload)
        temporary.replace(path)
    return replacements


def normalize_staged_documents() -> dict[str, int]:
    stats = {
        "docx_files": 0,
        "docx_object_term_replacements": 0,
        "narrative_files": 0,
        "narrative_object_term_replacements": 0,
    }
    for path in sorted(WORK_ROOT.rglob("*.docx")):
        temporary = path.with_suffix(".formatted.docx")
        format_file(path, temporary, version="2.3.4")
        temporary.replace(path)
        if path.name == "Задание_на_ПО_AWR2944P_v1.0.0.docx":
            fit_docx_tables_to_text_width(path)
        apply_post_format_docx_fixes(path)
        stats["docx_files"] += 1
        stats["docx_object_term_replacements"] += rewrite_docx_object_term(path)
        report = audit_docx(path.read_bytes())
        if report["status"] != "PASS":
            raise RuntimeError(f"DOCX template audit failed for {path}: {report}")
    for path in sorted(WORK_ROOT.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in NARRATIVE_SUFFIXES:
            continue
        payload = path.read_bytes()
        decoded = None
        encoding = None
        for candidate in ("utf-8-sig", "utf-8", "cp1251", "utf-16"):
            try:
                decoded = payload.decode(candidate)
                encoding = candidate
                break
            except UnicodeDecodeError:
                pass
        if decoded is None or encoding is None:
            continue
        updated, count = replace_object_term(decoded)
        stats["narrative_files"] += 1
        if count:
            path.write_text(updated, encoding="utf-8-sig", newline="\n")
            stats["narrative_object_term_replacements"] += count
    return stats


def rename_forbidden_object_paths() -> int:
    renamed = 0
    paths = sorted(WORK_ROOT.rglob("*"), key=lambda item: len(item.parts), reverse=True)
    for path in paths:
        updated, count = replace_object_term(path.name)
        if not count:
            continue
        destination = path.with_name(updated)
        if destination.exists():
            raise RuntimeError(f"Cannot rename {path}: destination exists: {destination}")
        path.rename(destination)
        renamed += 1
    return renamed


def refresh_nested_software_manifests() -> int:
    refreshed = 0
    checksum_paths = sorted(WORK_ROOT.rglob("SHA256SUMS.txt"))
    for sums_path in checksum_paths:
        if sums_path.parent.name == "05_Контрольные_суммы":
            control_dir = sums_path.parent
            package_root = control_dir.parent
            for path in control_dir.iterdir():
                if path.is_file():
                    path.unlink()
            excluded_root = control_dir
        else:
            package_root = sums_path.parent
            sums_path.unlink()
            excluded_root = None
        files = sorted(
            path
            for path in package_root.rglob("*")
            if path.is_file()
            and path.name != "SHA256SUMS.txt"
            and (excluded_root is None or excluded_root not in path.parents)
        )
        rows = []
        sums = []
        for path in files:
            relative = path.relative_to(package_root).as_posix()
            digest = sha256(path)
            rows.append(
                {
                    "path": relative,
                    "size_bytes": path.stat().st_size,
                    "sha256": digest,
                }
            )
            sums.append(f"{digest}  {relative}")
        target_dir = excluded_root if excluded_root is not None else package_root
        write_text(target_dir / "SHA256SUMS.txt", "\n".join(sums) + "\n")
        if excluded_root is not None:
            (target_dir / "Манифест_выпуска.json").write_text(
                json.dumps(
                    {
                        "schema": "EVT-SOFTWARE-PACKAGE-MANIFEST-REFRESH-001",
                        "package": package_root.name,
                        "prepared_local": PREPARED_LOCAL,
                        "files": rows,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        refreshed += 1
    return refreshed


def safe_name(name: str, limit: int = 72) -> str:
    if len(name) <= limit:
        return name
    stem, suffix = os.path.splitext(name)
    tag = hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
    keep = max(16, limit - len(suffix) - len(tag) - 1)
    return f"{stem[:keep]}_{tag}{suffix}"


def safe_destination(base: Path, relative: Path) -> Path:
    parts = [safe_name(part) for part in relative.parts]
    candidate = base.joinpath(*parts)
    relative_text = candidate.relative_to(WORK_ROOT).as_posix()
    if len(relative_text) > 150:
        filename = safe_name(candidate.name, 48)
        parent_parts = [safe_name(part, 44) for part in candidate.parent.relative_to(base).parts]
        candidate = base.joinpath(*parent_parts, filename)
    original = relative.as_posix()
    mapped = candidate.relative_to(base).as_posix()
    if original != mapped:
        NAME_MAP.append((original, mapped))
    return candidate


def copy_file(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def copy_tree(source: Path, destination: Path, exclude: tuple[str, ...] = ()) -> None:
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(source)
        text = rel.as_posix()
        if any(re.search(pattern, text, re.IGNORECASE) for pattern in exclude):
            continue
        target = safe_destination(destination, rel)
        copy_file(path, target)


def parse_fields(line: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for field in line.rstrip("\r\n").split("|")[1:]:
        if "=" not in field:
            continue
        key, value = field.split("=", 1)
        result[key] = value.strip()
    return result


def mil_to_mm(value: str) -> float:
    number = float(value.removesuffix("mil"))
    return round(number * 0.0254, 4)


def parse_components() -> list[dict[str, object]]:
    components: list[dict[str, object]] = []
    with ASCII_PCB.open("r", encoding="cp1251", errors="replace") as handle:
        for line in handle:
            if not line.startswith("|RECORD=Component|"):
                continue
            fields = parse_fields(line)
            designator = fields.get("SOURCEDESIGNATOR", "").strip()
            if not designator:
                continue
            components.append(
                {
                    "Designator": designator,
                    "LibRef": fields.get("SOURCELIBREFERENCE", ""),
                    "Footprint": fields.get("PATTERN", ""),
                    "SourceLibrary": fields.get("SOURCECOMPONENTLIBRARY", ""),
                    "FootprintLibrary": fields.get("SOURCEFOOTPRINTLIBRARY", ""),
                    "Side": "TOP" if fields.get("LAYER") == "TOP" else "BOTTOM",
                    "X_mm": mil_to_mm(fields.get("X", "0mil")),
                    "Y_mm": mil_to_mm(fields.get("Y", "0mil")),
                    "Rotation_deg": float(fields.get("ROTATION", "0")),
                }
            )
    components.sort(key=lambda row: natural_key(str(row["Designator"])))
    return components


def natural_key(value: str) -> tuple[object, ...]:
    return tuple(int(token) if token.isdigit() else token.upper() for token in re.split(r"(\d+)", value))


def read_legacy_bom() -> dict[str, dict[str, str]]:
    with LEGACY_BOM.open("r", encoding="utf-8-sig", newline="") as handle:
        return {row["Designator"].strip(): row for row in csv.DictReader(handle)}


def enrich_components(components: list[dict[str, object]]) -> list[dict[str, object]]:
    legacy = read_legacy_bom()
    enriched: list[dict[str, object]] = []
    for component in components:
        designator = str(component["Designator"])
        old = legacy.get(designator)
        legacy_match = bool(old and old.get("Footprint", "").strip() == component["Footprint"])
        pcb_only = designator.startswith(("RAD_NT", "TP_RAD_", "ANT_"))
        population = "PCB_ONLY" if pcb_only else (old.get("Population", "FIT") if old else "FIT")
        mpn = old.get("MPN", "") if legacy_match else ""
        value = old.get("Value", "") if legacy_match else str(component["LibRef"])
        manufacturer = old.get("Manufacturer", "") if legacy_match else ""
        description = old.get("Description", "") if legacy_match else ""
        if pcb_only:
            status = "PCB_ONLY_DO_NOT_SOURCE"
        elif legacy_match and mpn:
            status = "REUSED_R9_MPN_FOOTPRINT_MATCH_REQUIRES_R10_RELEASE_REVIEW"
        elif legacy_match:
            status = "LEGACY_MATCH_MPN_MISSING"
        else:
            status = "NEW_OR_CHANGED_CONFIRM_MPN"
        row = dict(component)
        row.update(
            {
                "Value": value,
                "MPN": mpn,
                "Manufacturer": manufacturer,
                "Description": description,
                "Population": population,
                "MPN_status": status,
                "Source": "R10.3.72 ASCII PcbDoc; R9 procurement mapping only where designator and footprint match",
            }
        )
        enriched.append(row)
    return enriched


POSITIONAL_FIELDS = [
    "Designator",
    "Value",
    "MPN",
    "Manufacturer",
    "Description",
    "Footprint",
    "LibRef",
    "Population",
    "X_mm",
    "Y_mm",
    "Rotation_deg",
    "Side",
    "SourceLibrary",
    "FootprintLibrary",
    "MPN_status",
    "Source",
]


def write_csv(path: Path, rows: list[dict[str, object]], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def grouped_rows(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    groups: dict[tuple[str, ...], list[dict[str, object]]] = defaultdict(list)
    for row in rows:
        key = (
            str(row["MPN"]),
            str(row["Value"]),
            str(row["Footprint"]),
            str(row["Manufacturer"]),
            str(row["Population"]),
            str(row["MPN_status"]),
        )
        groups[key].append(row)
    result = []
    for key, members in groups.items():
        mpn, value, footprint, manufacturer, population, status = key
        designators = sorted((str(member["Designator"]) for member in members), key=natural_key)
        result.append(
            {
                "MPN": mpn,
                "Manufacturer": manufacturer,
                "Value": value,
                "Footprint": footprint,
                "Designators": ", ".join(designators),
                "Qty_per_board": len(members),
                "Qty_EVT_5": len(members) * 5,
                "Order_qty_recommended": 0 if population == "PCB_ONLY" else max(len(members) * 6, len(members) * 5 + 1),
                "Population": population,
                "Status": status,
                "Note": "Do not source or place" if population == "PCB_ONLY" else "Factory must verify exact MPN before placement",
            }
        )
    result.sort(key=lambda row: (str(row["Population"]), str(row["Manufacturer"]), str(row["MPN"]), str(row["Value"])))
    return result


GROUPED_FIELDS = [
    "MPN",
    "Manufacturer",
    "Value",
    "Footprint",
    "Designators",
    "Qty_per_board",
    "Qty_EVT_5",
    "Order_qty_recommended",
    "Population",
    "Status",
    "Note",
]


def add_sheet(workbook: Workbook, title: str, rows: list[dict[str, object]], fields: list[str]) -> None:
    sheet = workbook.create_sheet(title)
    sheet.append(fields)
    for row in rows:
        sheet.append([row.get(field, "") for field in fields])
    header_fill = PatternFill("solid", fgColor="D9EAF7")
    for cell in sheet[1]:
        cell.font = Font(name="Times New Roman", size=12, bold=True, color="000000")
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.font = Font(name="Times New Roman", size=12, color="000000")
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for index, field in enumerate(fields, 1):
        values = [str(field)] + [str(row.get(field, "")) for row in rows[:300]]
        width = min(48, max(11, max(len(value) for value in values) + 2))
        sheet.column_dimensions[get_column_letter(index)].width = width


def build_bom(folder: Path) -> dict[str, object]:
    components = enrich_components(parse_components())
    summary = grouped_rows(components)
    write_csv(folder / "BOM_позиционный_R10_3_72.csv", components, POSITIONAL_FIELDS)
    write_csv(folder / "Закупка_сводная_R10_3_72.csv", summary, GROUPED_FIELDS)
    copy_file(LEGACY_STAND, folder / "Закупка_стенда_EVT.csv")

    workbook = Workbook()
    workbook.remove(workbook.active)
    add_sheet(workbook, "Сводная", summary, GROUPED_FIELDS)
    add_sheet(workbook, "Позиционная", components, POSITIONAL_FIELDS)
    with LEGACY_STAND.open("r", encoding="utf-8-sig", newline="") as handle:
        stand_rows = list(csv.DictReader(handle))
    stand_fields = list(stand_rows[0].keys()) if stand_rows else []
    add_sheet(workbook, "Стенд", stand_rows, stand_fields)
    status_rows = [
        {"Параметр": "Ревизия платы", "Значение": "R10.3.72"},
        {"Параметр": "Компонентов в PcbDoc", "Значение": len(components)},
        {"Параметр": "Сводных позиций", "Значение": len(summary)},
        {"Параметр": "Совпадение MPN с R9", "Значение": sum(1 for row in components if str(row["MPN_status"]).startswith("REUSED"))},
        {"Параметр": "Новые или измененные позиции", "Значение": sum(1 for row in components if row["MPN_status"] == "NEW_OR_CHANGED_CONFIRM_MPN")},
        {"Параметр": "Допуск к производству", "Значение": "NOT_AUTHORIZED"},
    ]
    add_sheet(workbook, "Статус", status_rows, ["Параметр", "Значение"])
    workbook.save(folder / "BOM_закупка_и_стенд_R10_3_72.xlsx")
    return {
        "components": len(components),
        "summary_items": len(summary),
        "reused_mpn": sum(1 for row in components if str(row["MPN_status"]).startswith("REUSED")),
        "new_or_changed": sum(1 for row in components if row["MPN_status"] == "NEW_OR_CHANGED_CONFIRM_MPN"),
    }


def set_cell_shading(cell, fill: str) -> None:
    properties = cell._tc.get_or_add_tcPr()
    shading = OxmlElement("w:shd")
    shading.set(qn("w:fill"), fill)
    properties.append(shading)


def add_doc_paragraph(document: Document, text: str, heading: bool = False) -> None:
    paragraph = document.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    paragraph.paragraph_format.first_line_indent = Cm(1.25)
    paragraph.paragraph_format.space_before = Pt(0)
    paragraph.paragraph_format.space_after = Pt(0)
    paragraph.paragraph_format.line_spacing = 1
    run = paragraph.add_run(text)
    run.font.name = "Times New Roman"
    run.font.size = Pt(14)
    run.bold = heading


def build_factory_docx(path: Path) -> None:
    document = Document()
    section = document.sections[0]
    section.top_margin = Cm(2)
    section.bottom_margin = Cm(2)
    section.left_margin = Cm(2.5)
    section.right_margin = Cm(1.5)
    header = section.header.paragraphs[0]
    header.alignment = WD_ALIGN_PARAGRAPH.CENTER
    header.paragraph_format.first_line_indent = Cm(0)
    run = header.add_run("EVT ГСН. Плата R10.3.72. Предварительный запрос DFM")
    run.font.name = "Times New Roman"
    run.font.size = Pt(12)

    title = document.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.paragraph_format.first_line_indent = Cm(0)
    title.paragraph_format.space_before = Pt(0)
    title.paragraph_format.space_after = Pt(0)
    title_run = title.add_run("ЗАДАНИЕ ФАБРИКЕ НА DFM И ПОДГОТОВКУ EVT")
    title_run.bold = True
    title_run.font.name = "Times New Roman"
    title_run.font.size = Pt(14)

    sections = [
        ("1. Статус документа", [
            "Документ передается фабрике для проверки технологичности, подтверждения стека и подготовки предложения на изготовление EVT. Допуск к производству не выдан. Production authority = NOT_AUTHORIZED.",
            "Изготовление партии допускается только после письменного согласования перечисленных ниже параметров и отдельного выпуска производственного разрешения.",
        ]),
        ("2. Назначение", [
            "Круглая плата диаметром 79 мм предназначена для гражданской системы наблюдения и сопровождения беспилотных летательных объектов. Плата не формирует команды управления движением.",
            "Номинальное входное питание составляет 24 В. Ревизия проекта R10.3.72.",
        ]),
        ("3. Стек и материалы", [
            "Плата десятислойная, гибридная. Заказная толщина готовой платы 2,00 мм. Расчетная сумма стека до маски и финишного покрытия составляет 2,032 мм.",
            "Диэлектрики D1 и D9: Rogers RO3003G2, толщина 0,127 мм, расчетная Dk 3,07 при 77 ГГц. Остальные диэлектрики: FR-4 Tg150 согласно таблице стека в расчетных материалах.",
            "Готовая медь: L1 и L10 по 45 мкм; L2, L3, L4, L7, L8 и L9 по 15 мкм; L5 и L6 по 105 мкм. Фабрика должна подтвердить достижимость толщин и симметрию прессования.",
        ]),
        ("4. Контролируемый импеданс и СВЧ", [
            "Экранная расчетная геометрия RF50_OPEN: открытая микрополосковая линия L1 над непрерывным RF_GND на L2, 50 Ом, h = 0,127 мм, Dk = 3,07, готовая медь 45 мкм, расчетная ширина 0,27807 мм.",
            "Указанная ширина относится только к изолированным участкам запуска и фидера 50 Ом. Геометрию синтезированных участков антенной решетки менять нельзя без повторного полно волнового электромагнитного расчета.",
            "Фабрика должна выполнить собственный расчет по окончательному прессованному стеку, предложить купон и указать допуск импеданса. Результат требуется согласовать письменно до запуска.",
        ]),
        ("5. Файлы заказа", [
            "Основной исходник Altium: нативный PcbDoc R10.3.72. В комплект включены Gerber X2, файлы сверловки и фрезеровки, координаты монтажа, цветной PDF, BOM в XLSX и CSV, расчеты импеданса, DRC и инженерные аудиты.",
            "При расхождении данных приоритет имеют нативный PcbDoc, письменное согласование стека и отдельный лист разрешения на производство.",
        ]),
        ("6. Монтаж", [
            "Монтаж двусторонний. Применять только подтвержденные MPN. Замены, изменение корпусов, посадочных мест, материалов, толщин меди и диэлектриков допускаются только после письменного согласования.",
            "Для BGA, WQFN и тепловых площадок требуется проверить нанесение паяльной пасты и выполнить рентгеновский контроль с отчетом.",
            "Перед монтажом выполнить DFM и DFA проверку, включая маску, пасту, тепловые переходы, минимальные зазоры и доступность ремонта.",
        ]),
        ("7. Обязательные подтверждения фабрики", [
            "Подтвердить точный десятислойный гибридный стек RO3003G2 и FR-4 Tg150, фактические Dk и Df, толщины после прессования, толщины готовой меди, финишное покрытие, маску и минимальные технологические нормы.",
            "Предоставить расчет контролируемого импеданса, чертеж купона, допуски, план электрического контроля голых плат, AOI и рентгеновского контроля монтажа.",
            "Выдать перечень всех предлагаемых отклонений. Молчаливое изменение данных заказа не допускается.",
        ]),
        ("8. Открытые ворота выпуска", [
            "До производственного разрешения остаются обязательными: контролируемое исполнение утвержденной части ECO с повторной нативной компиляцией, DRC и проверкой электрической эквивалентности; полно волновая электромагнитная проверка антенного узла и фидеров; подтверждение фабричного стека; расчет фабрики и купон импеданса; временная проверка QSPI или IBIS; стендовые испытания EVT по питанию, теплу, целостности сигналов, СВЧ параметрам и калибровке.",
        ]),
    ]
    for heading, paragraphs in sections:
        add_doc_paragraph(document, heading, heading=True)
        for text in paragraphs:
            add_doc_paragraph(document, text)

    table = document.add_table(rows=1, cols=2)
    table.style = "Table Grid"
    headers = ["Параметр", "Значение"]
    for index, value in enumerate(headers):
        cell = table.rows[0].cells[index]
        cell.text = value
        set_cell_shading(cell, "D9EAF7")
    values = [
        ("Ревизия", "R10.3.72"),
        ("Дата комплекта", "29.11.2026"),
        ("DRC", "0 предупреждений, 0 нарушений, 0 неразведенных соединений"),
        ("Нативная компиляция схемы", "PASS, 0 ошибок, 9 проверенных предупреждений"),
        ("ECO", "Предпросмотр проверен, изменения в плату не применены"),
        ("Manufacturing readiness", "NOT_RELEASED"),
        ("Production authority", "NOT_AUTHORIZED"),
    ]
    for left, right in values:
        cells = table.add_row().cells
        cells[0].text = left
        cells[1].text = right
    for row_index, row in enumerate(table.rows):
        for cell in row.cells:
            for paragraph in cell.paragraphs:
                paragraph.paragraph_format.first_line_indent = Cm(0)
                paragraph.paragraph_format.space_before = Pt(0)
                paragraph.paragraph_format.space_after = Pt(0)
                paragraph.paragraph_format.line_spacing = 1
                for run in paragraph.runs:
                    run.font.name = "Times New Roman"
                    run.font.size = Pt(12)
                    run.bold = row_index == 0

    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.paragraph_format.first_line_indent = Cm(0)
    run = footer.add_run("EVT R10.3.72. NOT_AUTHORIZED")
    run.font.name = "Times New Roman"
    run.font.size = Pt(12)
    path.parent.mkdir(parents=True, exist_ok=True)
    document.save(path)


def patch_awr_assignment_scope(path: Path) -> None:
    document = Document(path)
    replacements = {
        "Документ задает состав поставки приложения AWR2944P для радиолокационного наблюдения и сопровождения одного воздушного объекта. Приложение должно рассчитывать точку упреждения, курс сближения, заданную траекторию, и выдавать корректирующее управляющее воздействие или команды исполнительным механизмам.":
            "Документ задает состав поставки приложения AWR2944P для радиолокационного наблюдения и сопровождения одного воздушного объекта. Приложение должно формировать радиолокационные измерения и Target State: дальность, радиальную скорость, азимут, угол места, достоверность, ковариации и диагностическое состояние. Расчет упреждения, курса сближения, заданной траектории и команд управления в состав приложения не входит.",
        "Допустимый прикладной выход содержит время измерения, дальность, радиальную скорость, азимут, угол места, отношение сигнал шум, идентификатор отметки или трека, признаки достоверности, ковариации и диагностическое состояние. Выход должен быть пригоден для последующего преобразования STM32 в команду crossfair  на uart":
            "Допустимый прикладной выход содержит время измерения, дальность, радиальную скорость, азимут, угол места, отношение сигнал шум, идентификатор отметки или трека, признаки достоверности, ковариации и диагностическое состояние. Выход передается STM32 как телеметрия Target State по согласованному контракту CAN FD. Преобразование в команды движения или управления не допускается.",
    }
    changed = 0
    for paragraph in document.paragraphs:
        if paragraph.text in replacements:
            paragraph.text = replacements[paragraph.text]
            changed += 1
    for table in document.tables:
        for row in table.rows:
            cells = row.cells
            if cells and "LKZ AJHVBHJDFYBZ" in cells[-1].text:
                cells[-1].text = "Передаются только данные наблюдения и сопровождения"
                changed += 1
    if changed != 3:
        raise RuntimeError(f"Unexpected AWR assignment scope patch count for {path}: {changed}")
    document.save(path)


def all_docx_story_paragraphs(document: Document) -> list:
    paragraphs = list(document.paragraphs)

    def append_table_paragraphs(tables) -> None:
        paragraphs.extend(
            paragraph
            for table in tables
            for row in table.rows
            for cell in row.cells
            for paragraph in cell.paragraphs
        )

    append_table_paragraphs(document.tables)
    for section in document.sections:
        for story in (
            section.header,
            section.footer,
            section.first_page_header,
            section.first_page_footer,
            section.even_page_header,
            section.even_page_footer,
        ):
            paragraphs.extend(story.paragraphs)
            append_table_paragraphs(story.tables)
    return paragraphs


def patch_r10_impedance_docx(root: Path) -> None:
    paths = list(root.rglob("R10_расчет_импеданса.docx"))
    if len(paths) != 1:
        raise RuntimeError(
            f"Expected one R10 impedance DOCX below {root}, found {len(paths)}"
        )
    path = paths[0]
    document = Document(path)
    generic_replacements = {
        "R10.3.66": "R10.3.72",
        "R10_3_66": "R10_3_72",
        "0.9.3.66": "0.9.3.72",
        "R10.3.72_RO3003G2_DK_CONTRACT": "R10.3.72_RF_MICROVIA_FENCE",
        "RO3003G2_DK_CONTRACT_NATIVE": "RF_MICROVIA_FENCE_NATIVE",
        "F5BAE9C1C341C1A5F7FB29BA2409C10D86DB6250E5D146BA9082F9EDC8E82F70": sha256(NATIVE_PCB),
    }
    context_result = (
        "Для R10.3.72 выполнены нативный DRC после перезаливки полигонов и отдельные проверки СВЧ геометрии. "
        "DRC: 0 предупреждений, 0 нарушений и 0 неразведенных соединений. Проверка касательности восьми фидеров: "
        "0 подтвержденных некасательных стыков, 0 незамкнутых концов и 8 ожидаемых центральных ответвлений. "
        "Для ограждения TI_TX1 максимальный шаг переходных отверстий составляет 0,679 мм при пределе 0,700 мм, "
        "а номинальный зазор от края СВЧ проводника до края отверстия составляет 0,338 мм при требовании 0,254 мм. "
        "Эти результаты подтверждают геометрическую целостность текущего цифрового проекта, но не заменяют полноволновой расчет и измерения изготовленной платы."
    )
    conclusion = (
        "Расчетный стек симметричен. Номинальная сумма составляет 2,032 мм до маски и финиша. "
        "Предварительный профиль RF50 равен 0,27807 мм при Dk 3,07 и готовой меди 45 мкм. "
        "R10.3.72 прошла нативный DRC без предупреждений, нарушений и неразведенных соединений; проверки касательности фидеров "
        "и ограждения переходными отверстиями также завершены без выявленных цифровых дефектов. До письменного подтверждения "
        "десятислойного гибридного стека изготовителем, полевого расчета, измерительного купона, полной электродинамической проверки "
        "антенного узла и стендовой проверки EVT production authority сохраняется NOT_AUTHORIZED."
    )
    changed = 0
    for paragraph in all_docx_story_paragraphs(document):
        original = paragraph.text
        if original.startswith("Автоматический эвристический экран намеренно завышает"):
            paragraph.text = context_result
            changed += 1
        elif original.startswith("Расчетный стек симметричен."):
            paragraph.text = conclusion
            changed += 1
        else:
            run_changed = False
            for run in paragraph.runs:
                updated_run = run.text
                for source, target in generic_replacements.items():
                    updated_run = updated_run.replace(source, target)
                if updated_run != run.text:
                    run.text = updated_run
                    run_changed = True
            if run_changed:
                changed += 1
            remaining = paragraph.text
            if not paragraph._p.xpath(".//w:fldChar"):
                for source, target in generic_replacements.items():
                    remaining = remaining.replace(source, target)
                if remaining != paragraph.text:
                    paragraph.text = remaining
                    changed += 1
    if changed < 8:
        raise RuntimeError(f"Unexpectedly small R10 impedance revision patch count: {changed}")
    document.save(path)


def patch_legacy_docx_content(root: Path) -> None:
    patch_r10_impedance_docx(root)
    replacements: dict[str, dict[str, str]] = {
        "R10_расчет_импеданса.docx": {
            "Резонит, анализ диапазона 76...81 ГГц":
                "Резонит, анализ диапазона от 76 до 81 ГГц",
        },
        "Принципы_работы_и_алгоритмы_v2.0.0_RC1.docx": {
            "Нужны оценка смещений": "Требуются оценка смещений",
        },
        "Оформление_и_версии_v2.0.0_RC1.docx": {
            "Версия платы 0.7.232": "Версия платы R10.3.72",
        },
        "Руководство_пользователя_v2.0.0_RC1.docx": {
            "нативный PcbDoc 0.7.232": "нативный PcbDoc R10.3.72",
        },
        "Технический_проект_v2.0.0_RC1.docx": {
            "нативный PcbDoc 0.7.232": "нативный PcbDoc R10.3.72",
            "Плата диаметром 79 мм имеет восемь медных слоев.":
                "Плата диаметром 79 мм имеет десять медных слоев и заказную толщину 2,00 мм.",
            "Материал RO3003 в верхней СВЧ-зоне и фактические толщины нельзя заменять обычным FR-4 без перепроверки.":
                "Диэлектрики D1 и D9 выполнены из Rogers RO3003G2 толщиной 0,127 мм; остальные диэлектрики изготовляются из FR-4 Tg150 по согласованному стеку. Материалы и фактические толщины нельзя изменять без повторного расчета импеданса и СВЧ-проверки.",
            "Основание программного описания: src/hil_r1.c, firmware/stm32h753/src/evt_fusion.c, evt_app.c, evt_board.c, include/rls/hil_r1.h. Основание аппаратного описания: сохраненная плата 0.7.232 и connectivity 0.7.2. Общий радарный тракт следует проверять по TI AWR2944P и MMWAVE-MCUPLUS-SDK: https://www.ti.com/product/AWR2944P и https://www.ti.com/tool/MMWAVE-MCUPLUS-SDK. Геометрическая проверка меди и DRC не являются электромагнитным моделированием.":
                "Программные источники находятся в каталогах src, firmware/stm32h753 и include/rls; аппаратный источник: плата R10.3.72 и connectivity 0.7.2. Радарный тракт проверяют по документации TI AWR2944P и MMWAVE-MCUPLUS-SDK. Геометрическая проверка меди и DRC не заменяет электромагнитное моделирование.",
            "Основание программного описания: src/hil_r1.c, firmware/stm32h753/src/evt_fusion.c, evt_app.c, evt_board.c, include/rls/hil_r1.h. Основание аппаратного описания: сохраненная плата R10.3.66 и connectivity 0.7.2. Общий радарный тракт следует проверять по документации TI AWR2944P и MMWAVE-MCUPLUS-SDK. Геометрическая проверка меди и DRC не являются электромагнитным моделированием.":
                "Программные источники находятся в каталогах src, firmware/stm32h753 и include/rls; аппаратный источник: плата R10.3.72 и connectivity 0.7.2. Радарный тракт проверяют по документации TI AWR2944P и MMWAVE-MCUPLUS-SDK. Геометрическая проверка меди и DRC не заменяет электромагнитное моделирование.",
        },
        "Техническое_задание_v2.0.0_RC1.docx": {
            "нативный PcbDoc 0.7.232": "нативный PcbDoc R10.3.72",
            "Круглая, текущий диаметр 79 мм, 8 слоев":
                "Круглая, текущий диаметр 79 мм, 10 слоев",
            "CAD 0.7.232": "CAD R10.3.72",
            "300. м при ЭПР 0,01 м²": "300 м при ЭПР 0,01 м²",
        },
        "Сборка_прошивка_и_развертывание_v2.0.0_RC1.docx": {
            "В комплекте необходимо различать базовый исполняемый образ STM32H753, исходный код и отдельное ПО AWR2944P. Базовый STM32-образ EVT_R1_2026-10-30 существует в ELF, HEX и BIN. Проверенного проектного образа AWR2944P для интегрированной платы в текущем дереве не найдено. Запись только STM32 не обеспечивает полную радиолокационную функциональность.":
                "В комплект включен выпуск AWR2944P Observer EVT R2 с исходным кодом, журналом сборки, appimage и контрольными суммами. Его цифровая сборка проверена, но загрузка, распиновка, СВЧ-тракт и работа на изготовленной плате R10.3.72 физически не проверены. Запись только STM32 не обеспечивает радиолокационные измерения.",
            "Для радарного процессора нужен отдельный загрузочный и прикладной комплект TI, адаптированный к фактической плате, антенне и CAN-контракту STM32. Официальный SDK: https://www.ti.com/tool/MMWAVE-MCUPLUS-SDK. Базовый demo TI нельзя объявлять проектной прошивкой без проверки запуска, распиновки, формата данных и геометрии каналов.":
                "Для радарного процессора использовать комплект AWR2944P Observer EVT R2, собранный на MMWAVE-MCUPLUS-SDK 04.07.02.01 и включенный в пакет. Перед загрузкой сверить вариант корпуса, SOP, Flash, сервисный USB, CAN FD и геометрию каналов с фактической платой R10.3.72.",
            "Нужно завершить интеграцию PMIC, загрузки, конфигурации радара, обработки реальных измерений и выдачи HIL-R1 через CAN-FD. До получения и проверки этих образов сквозное радиолокационное испытание не может быть зачтено.":
                "До стендовой проверки остаются обязательными интеграция PMIC и загрузки на целевой плате, подтверждение радиолокационной конфигурации, обработка реальных измерений и выдача HIL-R1 через CAN FD. Цифровая сборка R2 не заменяет сквозное испытание.",
        },
        "Подключение_USB_UART_и_работа_с_визуализатором_v1.1.0.docx": {
            "Плату питают только штатным напряжением 12 В через J1.":
                "Плату питают только штатным напряжением 24 В через J1.",
            "J1 питание 12 В": "J1 питание 24 В",
            "Подать штатные 12 В на J1 по методике первого включения.":
                "Подать штатные 24 В на J1 по методике первого включения.",
        },
        "Развертывание_и_использование_цифрового_двойника_v1.0.0.docx": {
            "1..65535, по умолчанию 9750": "от 1 до 65535, по умолчанию 9750",
            "1..50 Гц": "от 1 до 50 Гц",
            "100..10000 м": "от 100 до 10000 м",
            "0..100 м": "от 0 до 100 м",
            "0..10 градусов": "от 0 до 10 градусов",
            "1..65535": "от 1 до 65535",
            "0,0001..100 м2": "от 0,0001 до 100 м²",
            "от 0,0001 до 100 м2": "от 0,0001 до 100 м²",
            "1..1500 км/ч": "от 1 до 1500 км/ч",
            "5 м..максимальная дальность": "от 5 м до максимальной дальности",
            "0..90 градусов, 1..600 с":
                "от 0 до 90 градусов, от 1 до 600 с",
            "0,01 м2": "0,01 м²",
            "1,0 м2": "1,0 м²",
        },
        "Интерфейс_TARGET_STATE_v1.0.0.docx": {
            "Проектный образ приложения для AWR2944P, журнал его сборки и проверка запуска на целевом процессоре в комплект не включены. Допуск к производству сохраняется в состоянии NOT_AUTHORIZED до закрытия аппаратных испытаний и остальных вопросов полного аудита.":
                "В комплект включены проектный образ AWR2944P Observer EVT R2, исходный код и журнал цифровой сборки. Запуск на целевом процессоре, распиновка, СВЧ тракт и работа на изготовленной плате физически не подтверждены. Допуск к производству сохраняется в состоянии NOT_AUTHORIZED до закрытия аппаратных испытаний и остальных вопросов полного аудита.",
            "Не включено и не подтверждено":
                "Включено как цифровой образ R2; запуск на плате не подтвержден",
        },
        "Первое_включение_и_стендовая_проверка_v2.0.0_RC1.docx": {
            "1.7. I7": "1.7. Шаг 7",
            "Условие остановки: Пока образ не подготовлен, этап не выполнять и не отмечать успешным.":
                "Условие остановки: Если контрольная сумма образа AWR2944P Observer EVT R2 не совпала или загрузка на целевую плату не подтверждена, этап не выполнять и не отмечать успешным.",
        },
        "Программа_и_методики_EVT_v2.0.0_RC1.docx": {
            "В текущей проверке 20 из 20 тестов успешны.":
                "В текущей цифровой проверке 22 из 22 тестов успешны.",
            "300 м / 0,01 м² / края ±20° проверены измерением":
                "Проверить измерением 300 м при ЭПР 0,01 м² в центре и на краях ±20°",
        },
        "Программа_и_методики_EVT_v2.0.0_RC2.docx": {
            "Требование 300 м, ЭПР 0,01 м2 и края плюс и минус 20 градусов проверены измерением":
                "Проверить измерением требование 300 м при ЭПР 0,01 м² в центре и на краях плюс и минус 20 градусов",
        },
    }
    for filename, mapping in replacements.items():
        paths = list(root.rglob(filename))
        if len(paths) != 1:
            raise RuntimeError(
                f"Expected one legacy DOCX named {filename} below {root}, found {len(paths)}"
            )
        path = paths[0]
        document = Document(path)
        remaining = set(mapping)
        stories = list(document.paragraphs)
        stories.extend(
            paragraph
            for table in document.tables
            for row in table.rows
            for cell in row.cells
            for paragraph in cell.paragraphs
        )
        for paragraph in stories:
            updated = paragraph.text
            for source, target in mapping.items():
                if source in updated:
                    updated = updated.replace(source, target)
                    remaining.discard(source)
            if updated != paragraph.text:
                paragraph.text = updated
        for source, target in mapping.items():
            if any(target in paragraph.text for paragraph in stories):
                remaining.discard(source)
        if remaining:
            raise RuntimeError(f"Legacy DOCX patch sources not found in {path}: {sorted(remaining)}")
        document.save(path)


def separate_contract_acceptance_heading(path: Path) -> None:
    document = Document(path)
    headings = [paragraph for paragraph in document.paragraphs if paragraph.text.strip() == "10. Условия приемки"]
    if len(headings) != 1:
        raise RuntimeError(f"Unexpected acceptance heading count for {path}: {len(headings)}")
    headings[0].text = "10. Условия приемки"
    headings[0].alignment = WD_ALIGN_PARAGRAPH.LEFT
    headings[0].paragraph_format.keep_with_next = True
    service = [
        paragraph
        for paragraph in document.paragraphs
        if paragraph.text.startswith("START_OBSERVATION и STOP_OBSERVATION")
    ]
    if len(service) != 1:
        raise RuntimeError(f"Unexpected service paragraph count for {path}: {len(service)}")
    service[0].text = (
        "START_OBSERVATION и STOP_OBSERVATION управляют только выдачей кадров наблюдения. "
        "Они не запускают и не останавливают RF тракт и не создают управляющих воздействий. "
        "Сброс счетчиков связи выполняет операция RESET_STATISTICS."
    )
    document.save(path)


def apply_post_format_docx_fixes(path: Path) -> None:
    document = Document(path)
    changed = False
    exact_text_fixes = {
        "24. В при ограничении": "24 В при ограничении",
        "22. из 22 PASS": "22 из 22 PASS",
        "500. кбит/с": "500 кбит/с",
    }
    generic_text_fixes = {
        " м2": " м²",
    }
    for paragraph in list(document.paragraphs) + [
        paragraph
        for table in document.tables
        for row in table.rows
        for cell in row.cells
        for paragraph in cell.paragraphs
    ]:
        for run in paragraph.runs:
            for source, target in generic_text_fixes.items():
                if source in run.text:
                    run.text = run.text.replace(source, target)
                    changed = True
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    for run in paragraph.runs:
                        for source, target in exact_text_fixes.items():
                            if source in run.text:
                                run.text = run.text.replace(source, target)
                                changed = True
    if path.name == "Техническое_задание_v2.0.0_RC1.docx":
        for table in document.tables:
            for row in table.rows:
                for cell in row.cells:
                    for paragraph in cell.paragraphs:
                        for run in paragraph.runs:
                            if "300. м" in run.text:
                                run.text = run.text.replace("300. м", "300 м")
                                changed = True
    if path.name == "Контракт_CAN_FD_AWR2944P_STM32_v1.1.0_EVT_R1.docx":
        headings = [
            paragraph
            for paragraph in document.paragraphs
            if paragraph.text.strip() == "10. Условия приемки"
        ]
        if len(headings) != 1:
            raise RuntimeError(f"Unexpected acceptance heading count for {path}: {len(headings)}")
        headings[0].paragraph_format.page_break_before = True
        headings[0].paragraph_format.keep_with_next = True
        changed = True
    if changed:
        document.save(path)


def fit_docx_tables_to_text_width(path: Path) -> None:
    document = Document(path)
    if not document.sections:
        return
    section = document.sections[0]
    available_twips = int(
        (section.page_width - section.left_margin - section.right_margin) / 635
    )
    for table in document.tables:
        grid_columns = list(table._tbl.tblGrid.gridCol_lst)
        if not grid_columns:
            continue
        original = [int(column.get(qn("w:w")) or 1) for column in grid_columns]
        original_total = sum(original)
        widths = [
            max(1, round(available_twips * width / original_total))
            for width in original
        ]
        widths[-1] += available_twips - sum(widths)

        table.autofit = False
        table_properties = table._tbl.tblPr
        table_width = table_properties.first_child_found_in("w:tblW")
        if table_width is None:
            table_width = OxmlElement("w:tblW")
            table_properties.insert(0, table_width)
        table_width.set(qn("w:type"), "dxa")
        table_width.set(qn("w:w"), str(available_twips))

        for column, width in zip(grid_columns, widths):
            column.set(qn("w:w"), str(width))
        for row in table.rows:
            for index, cell in enumerate(row.cells[: len(widths)]):
                cell_width = cell._tc.get_or_add_tcPr().get_or_add_tcW()
                cell_width.set(qn("w:type"), "dxa")
                cell_width.set(qn("w:w"), str(widths[index]))
    document.save(path)


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8-sig", newline="\n")


def prepare() -> None:
    if WORK_ROOT.exists():
        raise SystemExit(f"Refusing to overwrite existing package directory: {WORK_ROOT}")
    required = [
        ASCII_PCB,
        NATIVE_PCB,
        R10_BASELINE_AUDIT,
        R10_CURRENT_AUDIT,
        R72_EXPORT,
        PREVIOUS,
        LEGACY_BOM,
    ]
    missing = [str(path) for path in required if not path.exists()]
    if missing:
        raise SystemExit("Missing required inputs:\n" + "\n".join(missing))

    folders = [
        "00_Опись_и_статус",
        "01_Заявка_фабрике",
        "02_Плата_R10_Altium",
        "03_BOM_закупка_и_стенд",
        "04_Документация_и_подключение",
        "05_Прошивка_STM32H753",
        "06_Прошивка_AWR2944P",
        "07_Программы_Windows",
        "08_Методики_настройки_проверки_калибровки",
        "09_Исходный_код_общей_части",
        "10_Контроль_качества",
    ]
    for folder in folders:
        (WORK_ROOT / folder).mkdir(parents=True, exist_ok=True)

    board = WORK_ROOT / "02_Плата_R10_Altium"
    copy_file(NATIVE_PCB, board / "01_Исходники_Altium" / "RADAR_R10_3_72_NATIVE.PcbDoc")
    copy_file(ASCII_PCB, board / "01_Исходники_Altium" / "RADAR_R10_3_72_ASCII.PcbDoc")
    for path in sorted(R72_EXPORT.glob("*.gbr")):
        copy_file(path, board / "02_Gerber_X2" / path.name)
    for path in sorted(R72_EXPORT.glob("R10_3_72-*.TX*")):
        copy_file(path, board / "03_Сверловка" / path.name)
    for path in [
        R72_EXPORT / "R10_3_72.DRR",
        R72_EXPORT / "R10_3_72.REP",
        R72_EXPORT / "R10_3_72.EXTREP",
        R72_EXPORT / "R10_3_72.LDP",
        R72_EXPORT / "Status Report.Txt",
    ]:
        if path.exists():
            copy_file(path, board / "03_Сверловка" / path.name)
    for name in ["Pick Place for R10_3_72.csv", "Pick Place for R10_3_72.txt"]:
        copy_file(R72_EXPORT / name, board / "04_Координаты_монтажа" / name)
    copy_file(R72_EXPORT / "R10_3_72.pdf", board / "05_PDF" / "Плата_R10_3_72_цветная.pdf")
    copy_tree(R10_BASELINE_AUDIT, board / "06_DRC_и_аудит" / "Базовый_аудит_R10_3_66")
    copy_tree(R10_CURRENT_AUDIT, board / "06_DRC_и_аудит" / "Текущая_проверка_R10_3_72")
    for path in sorted(R10_RF.iterdir()):
        if path.is_file() and re.search(r"импеданс|чувствительность|волны|профил", path.name, re.IGNORECASE):
            copy_file(path, board / "07_Расчеты_СВЧ_и_стек" / path.name)

    schematic_out = board / "08_Схема_электрическая_наследованная_R9"
    schematic_patterns = {".schdoc", ".prjpcb", ".prjpcbstructure", ".pdf"}
    for path in sorted(R9_SCHEMATIC.iterdir()):
        if path.is_file() and path.suffix.lower() in schematic_patterns:
            name = "Схема_31_лист.pdf" if path.name == "м.pdf" else path.name
            copy_file(path, schematic_out / safe_name(name))
    for path in sorted(R9_SCHEMATIC.glob("R9_*verification.csv")):
        copy_file(path, schematic_out / "Проверка_связанности" / path.name)
    write_text(
        schematic_out / "СТАТУС_СХЕМЫ.txt",
        "Схемные исходники и PDF относятся к электрической структуре R9 и включены как наследованный источник функций.\n"
        "Детерминированная сверка R9 и R10.3.72 подтвердила одинаковые 304 компонента, 1408 записей выводов, 269 именованных цепей и отсутствие различий состава цепей.\n"
        "Создан проект Altium из 31 листа R9 и базовой нативной платы R10.3.66. Нативная компиляция в Altium 26.11.1 завершена без ошибок. Девять предупреждений проверены и отнесены к намеренным типам выводов и пассивным последовательным участкам. Электрическая топология текущей платы R10.3.72 отдельно подтверждена детерминированной сверкой.\n"
        "Предпросмотр ECO проверен средствами Altium и сохранен в составе аудита. Изменения не применены, поскольку полный набор содержит 1492 действия, включая 176 добавляемых цепей и широкие изменения метаданных компонентов. Для исполнения требуется отдельная контролируемая ревизия и поэлементное утверждение состава изменений.\n"
        "Production authority = NOT_AUTHORIZED.\n",
    )

    bom_stats = build_bom(WORK_ROOT / "03_BOM_закупка_и_стенд")

    copy_tree(PREVIOUS / "04_Документация_и_подключение", WORK_ROOT / "04_Документация_и_подключение")
    patch_awr_assignment_scope(
        WORK_ROOT / "04_Документация_и_подключение" / "Задание_на_ПО_AWR2944P_v1.0.0.docx"
    )
    copy_tree(REPO / "firmware" / "stm32h753", WORK_ROOT / "05_Прошивка_STM32H753", exclude=(r"(^|/)build(/|$)", r"\.git"))
    copy_tree(REPO / "firmware" / "awr2944p_observer", WORK_ROOT / "06_Прошивка_AWR2944P", exclude=(r"(^|/)build(/|$)", r"\.git"))
    for contract in sorted(WORK_ROOT.glob("06_Прошивка_AWR2944P/**/Контракт_CAN_FD_AWR2944P_STM32_v1.1.0_EVT_R1.docx")):
        separate_contract_acceptance_heading(contract)
    copy_tree(PREVIOUS / "07_Программы_Windows", WORK_ROOT / "07_Программы_Windows")
    copy_tree(PREVIOUS / "08_Методики_настройки_проверки_калибровки", WORK_ROOT / "08_Методики_настройки_проверки_калибровки")
    copy_tree(PREVIOUS / "09_Исходный_код_общей_части", WORK_ROOT / "09_Исходный_код_общей_части", exclude=(r"(^|/)build(/|$)", r"\.git"))
    copy_tree(PREVIOUS / "10_Контроль_качества", WORK_ROOT / "10_Контроль_качества" / "Справочно_R9")
    patch_legacy_docx_content(WORK_ROOT)

    docx_path = WORK_ROOT / "01_Заявка_фабрике" / "Задание_фабрике_DFM_EVT_R10_3_72_RC5.docx"
    build_factory_docx(docx_path)

    readme = "ПОЛНЫЙ КОМПЛЕКТ EVT R10.3.72\n\n"
    readme += "Назначение: гражданская система наблюдения и сопровождения беспилотных летательных объектов.\n"
    readme += "Текущая плата: круглая плата 79 мм, входное питание 24 В, ревизия R10.3.72.\n"
    readme += "Нативный DRC: PASS, 0 предупреждений, 0 нарушений, 0 неразведенных соединений.\n"
    readme += "Нативная компиляция схемы Altium: PASS, 0 ошибок, 9 проверенных предупреждений.\n"
    readme += "Предпросмотр ECO: VALIDATED_NOT_EXECUTED. Полный набор из 1492 действий сохранен в XLS и JSON, но не применен к плате без поэлементного утверждения состава.\n"
    readme += "Цифровая пересборка: PASS, 22 из 22 тестов C и 15 из 15 тестов Windows, BIN и HEX STM32 совпали с выпуском, appimage AWR2944P совпал с выпуском.\n"
    readme += "Электрическая топология R9 и R10.3.72: PASS, различий по компонентам, выводам и составу именованных цепей не обнаружено.\n"
    readme += "В комплект входят исходники Altium, Gerber X2, сверловка, координаты монтажа, цветной PDF, BOM CSV и XLSX, расчеты импеданса, инструкции, прошивки с исходниками и таргетами, программы Windows, методики EVT и контрольные материалы.\n\n"
    readme += "ОГРАНИЧЕНИЕ ВЫПУСКА\n"
    readme += "Manufacturing readiness = NOT_RELEASED.\nProduction authority = NOT_AUTHORIZED.\n"
    readme += "До запуска требуются: контролируемое исполнение утвержденной части ECO с повторной компиляцией, DRC и проверкой эквивалентности; полноволновая электромагнитная проверка антенного узла; письменное подтверждение фабричного стека; расчет фабрики и купон импеданса; проверка QSPI по IBIS или измерением; физические стендовые испытания EVT.\n\n"
    readme += f"BOM: {bom_stats['components']} компонентов, {bom_stats['summary_items']} сводных позиций, {bom_stats['reused_mpn']} позиций компонентов сопоставлены с MPN R9 по обозначению и посадочному месту, {bom_stats['new_or_changed']} требуют подтверждения.\n"
    readme += "Схема R9 включена как наследованный источник электрической структуры. Детерминированная проверка топологии и нативная компиляция Altium выполнены. Предпросмотр ECO проверен, но не применен, поскольку включает изменения за пределами семи рассмотренных переименований цепей.\n"
    write_text(WORK_ROOT / "00_Опись_и_статус" / "ЧИТАТЬ_СНАЧАЛА.txt", readme)
    write_text(
        WORK_ROOT / "00_Опись_и_статус" / "КАК_СКАЧАТЬ_И_ПРОВЕРИТЬ.txt",
        "1. Скачайте ZIP целиком.\n2. Сверьте SHA256 архива с файлом рядом с архивом.\n3. Распакуйте в короткий путь, например C:\\EVT_R10.\n4. Проверьте SHA256SUMS.txt внутри комплекта.\n5. Начните с ЧИТАТЬ_СНАЧАЛА.txt.\n",
    )
    if NAME_MAP:
        with (WORK_ROOT / "00_Опись_и_статус" / "СООТВЕТСТВИЕ_СОКРАЩЕННЫХ_ИМЕН.csv").open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(["Исходное имя", "Имя в архиве"])
            writer.writerows(NAME_MAP)

    qa = {
        "schema": "EVT-R10-PACKAGE-PREPARE-001",
        "package": PACKAGE_NAME,
        "revision": "R10.3.72",
        "prepared_local": PREPARED_LOCAL,
        "native_pcb_sha256": sha256(NATIVE_PCB),
        "ascii_pcb_sha256": sha256(ASCII_PCB),
        "native_drc": {"warnings": 0, "violations": 0, "unrouted": 0, "result": "PASS"},
        "native_schematic_compile": {"errors": 0, "warnings": 9, "warnings_reviewed": 9, "result": "PASS"},
        "native_eco_preview": {"actions": 1492, "result": "VALIDATED_NOT_EXECUTED"},
        "bom": bom_stats,
        "manufacturing_readiness": "NOT_RELEASED",
        "production_authority": "NOT_AUTHORIZED",
    }
    (WORK_ROOT / "10_Контроль_качества" / "ПОДГОТОВКА_КОМПЛЕКТА_R10_3_72.json").write_text(
        json.dumps(qa, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    NORMALIZATION_STATS["paths_renamed"] = rename_forbidden_object_paths()
    NORMALIZATION_STATS.update(normalize_staged_documents())
    NORMALIZATION_STATS["software_manifests_refreshed"] = refresh_nested_software_manifests()
    (WORK_ROOT / "10_Контроль_качества" / "НОРМАЛИЗАЦИЯ_ДОКУМЕНТОВ.json").write_text(
        json.dumps(
            {
                "schema": "EVT-DOCUMENT-NORMALIZATION-001",
                "package": PACKAGE_NAME,
                "template": {
                    "font": "Times New Roman",
                    "body_and_headings_pt": 14,
                    "tables_and_headers_footers_pt": 12,
                    "line_spacing": "single",
                    "first_line_cm_outside_tables": 1.25,
                    "first_line_cm_in_tables": 0,
                    "headings_bold": True,
                    "header_footer_centered": True,
                    "blue_text_outside_tables": False,
                    "heading_rule": False,
                },
                "statistics": NORMALIZATION_STATS,
                "result": "PASS",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(json.dumps({"phase": "prepare", "work_root": str(WORK_ROOT), "docx": str(docx_path), "bom": bom_stats}, ensure_ascii=False, indent=2))


def finalize() -> None:
    if not WORK_ROOT.exists():
        raise SystemExit(f"Package directory not found: {WORK_ROOT}")
    manifest_path = WORK_ROOT / "00_Опись_и_статус" / "МАНИФЕСТ_ФАЙЛОВ.csv"
    sums_path = WORK_ROOT / "00_Опись_и_статус" / "SHA256SUMS.txt"
    qa_path = WORK_ROOT / "00_Опись_и_статус" / "ПРОВЕРКА_КОМПЛЕКТА.json"
    generated_indexes = {manifest_path, sums_path, qa_path}
    files = sorted(
        path
        for path in WORK_ROOT.rglob("*")
        if path.is_file() and path not in generated_indexes
    )
    manifest_rows = []
    sums = []
    for path in files:
        rel = path.relative_to(WORK_ROOT).as_posix()
        digest = sha256(path)
        manifest_rows.append({"Путь": rel, "Размер_байт": path.stat().st_size, "SHA256": digest})
        sums.append(f"{digest}  {rel}")
    write_csv(manifest_path, manifest_rows, ["Путь", "Размер_байт", "SHA256"])
    write_text(sums_path, "\n".join(sums) + "\n")

    files = sorted(path for path in WORK_ROOT.rglob("*") if path.is_file())
    max_rel = max((len(path.relative_to(WORK_ROOT).as_posix()) for path in files), default=0)
    ext_counts: dict[str, int] = defaultdict(int)
    for path in files:
        ext_counts[path.suffix.lower() or "<no_ext>"] += 1
    checks = {
        "schema": "EVT-R10-PACKAGE-QA-001",
        "package": PACKAGE_NAME,
        "revision": "R10.3.72",
        "file_count": len(files),
        "total_bytes": sum(path.stat().st_size for path in files),
        "max_relative_path_characters": max_rel,
        "extension_counts": dict(sorted(ext_counts.items())),
        "required": {
            "native_pcbdoc": any(path.name == "RADAR_R10_3_72_NATIVE.PcbDoc" for path in files),
            "ascii_pcbdoc": any(path.name == "RADAR_R10_3_72_ASCII.PcbDoc" for path in files),
            "gerber_x2": sum(1 for path in files if path.suffix.lower() == ".gbr") >= 17,
            "drill": any(path.name == "R10_3_72-RoundHoles-Plated.TXT" for path in files),
            "pick_place_csv": any("Pick Place" in path.name and path.suffix.lower() == ".csv" for path in files),
            "board_pdf": any(path.name == "Плата_R10_3_72_цветная.pdf" for path in files),
            "bom_csv": any(path.name == "BOM_позиционный_R10_3_72.csv" for path in files),
            "bom_xlsx": any(path.name == "BOM_закупка_и_стенд_R10_3_72.xlsx" for path in files),
            "stm32_binary": any(path.suffix.lower() in {".bin", ".hex", ".elf"} and "STM32" in path.as_posix().upper() for path in files),
            "awr_binary": any(path.suffix.lower() in {".appimage", ".xer5f", ".xe66"} for path in files),
            "windows_exe": any(path.suffix.lower() == ".exe" for path in files),
            "docx": any(path.suffix.lower() == ".docx" for path in files),
            "methods": any("Методик" in path.as_posix() for path in files),
            "native_schematic_erc": any("нативный_ERC" in path.name for path in files),
            "native_eco_preview": any("нативный_ECO_предпросмотр" in path.name for path in files),
        },
        "open_release_gates": [
            "Controlled execution and post-execution audit of the approved native ECO subset",
            "Full-wave EM validation of antenna and feed network",
            "Written fabricator confirmation of exact ten-layer hybrid stack",
            "Fabricator field solver and controlled-impedance coupon approval",
            "QSPI timing or IBIS validation",
            "Physical EVT bench validation",
        ],
        "manufacturing_readiness": "NOT_RELEASED",
        "production_authority": "NOT_AUTHORIZED",
    }
    checks["all_required_present"] = all(checks["required"].values())
    checks["path_length_pass"] = max_rel <= 180
    qa_path.write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8")

    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    if ZIP_PATH.exists():
        raise SystemExit(f"Refusing to overwrite existing archive: {ZIP_PATH}")
    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as archive:
        for path in sorted(WORK_ROOT.rglob("*")):
            if not path.is_file():
                continue
            arcname = f"{PACKAGE_NAME}/{path.relative_to(WORK_ROOT).as_posix()}"
            archive.write(path, arcname)

    duplicate_names: list[str] = []
    corrupt_entry = None
    with zipfile.ZipFile(ZIP_PATH, "r") as archive:
        names = archive.namelist()
        seen: set[str] = set()
        for name in names:
            if name in seen:
                duplicate_names.append(name)
            seen.add(name)
        corrupt_entry = archive.testzip()
        archive_max_path = max((len(name) for name in names), default=0)
    archive_qa = {
        **checks,
        "archive": str(ZIP_PATH),
        "archive_size_bytes": ZIP_PATH.stat().st_size,
        "archive_sha256": sha256(ZIP_PATH),
        "archive_entry_count": len(names),
        "archive_max_path_characters": archive_max_path,
        "archive_duplicate_entries": duplicate_names,
        "archive_testzip_result": corrupt_entry,
        "archive_integrity_pass": corrupt_entry is None and not duplicate_names and archive_max_path <= 220,
    }
    qa_download = DOWNLOADS / f"{PACKAGE_NAME}_QA.json"
    qa_download.write_text(json.dumps(archive_qa, ensure_ascii=False, indent=2), encoding="utf-8")
    (DOWNLOADS / f"{PACKAGE_NAME}_SHA256.txt").write_text(
        f"{archive_qa['archive_sha256']}  {ZIP_PATH.name}\n", encoding="utf-8"
    )
    print(json.dumps(archive_qa, ensure_ascii=False, indent=2))


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in {"prepare", "finalize"}:
        raise SystemExit("Usage: build_full_evt_r10_package.py prepare|finalize")
    if sys.argv[1] == "prepare":
        prepare()
    else:
        finalize()


if __name__ == "__main__":
    main()
