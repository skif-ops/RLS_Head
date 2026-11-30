#!/usr/bin/env python3
"""Audit DOCX files against the project typography and indentation contract."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH


def effective(value, style_value, normal_value):
    return value if value is not None else style_value if style_value is not None else normal_value


def font_properties(run, paragraph, normal):
    size = effective(run.font.size, paragraph.style.font.size, normal.font.size)
    name = effective(run.font.name, paragraph.style.font.name, normal.font.name)
    return name, None if size is None else round(size.pt, 3)


def paragraph_properties(paragraph, normal):
    style = paragraph.style.paragraph_format
    direct = paragraph.paragraph_format
    indent = effective(direct.first_line_indent, style.first_line_indent, normal.paragraph_format.first_line_indent)
    alignment = effective(paragraph.alignment, style.alignment, normal.paragraph_format.alignment)
    before = effective(direct.space_before, style.space_before, normal.paragraph_format.space_before)
    after = effective(direct.space_after, style.space_after, normal.paragraph_format.space_after)
    spacing = effective(direct.line_spacing, style.line_spacing, normal.paragraph_format.line_spacing)
    return {
        "indent_cm": None if indent is None else round(indent.cm, 4),
        "alignment": alignment,
        "space_before_pt": 0.0 if before is None else round(before.pt, 3),
        "space_after_pt": 0.0 if after is None else round(after.pt, 3),
        "line_spacing": spacing,
    }


def close(value: float | None, expected: float, tolerance: float = 0.02) -> bool:
    return value is not None and abs(value - expected) <= tolerance


def audit_document(path: Path, root: Path) -> dict[str, object]:
    document = Document(path)
    normal = document.styles["Normal"]
    issues: list[str] = []
    counts = {"body_paragraphs": 0, "table_paragraphs": 0, "header_footer_paragraphs": 0}
    collected_text: list[str] = []

    for paragraph in document.paragraphs:
        if not paragraph.text.strip():
            continue
        counts["body_paragraphs"] += 1
        collected_text.append(paragraph.text)
        properties = paragraph_properties(paragraph, normal)
        if not close(properties["indent_cm"], 1.25):
            issues.append("body_first_line_indent")
        if properties["alignment"] != WD_ALIGN_PARAGRAPH.JUSTIFY:
            issues.append("body_alignment")
        if properties["space_before_pt"] != 0 or properties["space_after_pt"] != 0:
            issues.append("body_paragraph_spacing")
        if properties["line_spacing"] != 1.0:
            issues.append("body_line_spacing")
        for run in paragraph.runs:
            if not run.text.strip():
                continue
            name, size = font_properties(run, paragraph, normal)
            if name != "Times New Roman" or not close(size, 14.0, 0.1):
                issues.append("body_font")
            color = run.font.color.rgb
            if color is not None and str(color) != "000000":
                issues.append("colored_text_outside_table")

    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    counts["table_paragraphs"] += 1
                    collected_text.append(paragraph.text)
                    indent = paragraph.paragraph_format.first_line_indent
                    if indent is None or abs(indent.cm) > 0.001:
                        issues.append("table_first_line_indent")
                    properties = paragraph_properties(paragraph, normal)
                    if properties["space_before_pt"] != 0 or properties["space_after_pt"] != 0:
                        issues.append("table_paragraph_spacing")
                    if properties["line_spacing"] != 1.0:
                        issues.append("table_line_spacing")
                    for run in paragraph.runs:
                        if not run.text.strip():
                            continue
                        name, size = font_properties(run, paragraph, normal)
                        if name != "Times New Roman" or not close(size, 12.0, 0.1):
                            issues.append("table_font")

    for section in document.sections:
        for paragraph in list(section.header.paragraphs) + list(section.footer.paragraphs):
            counts["header_footer_paragraphs"] += 1
            collected_text.append(paragraph.text)
            indent = paragraph.paragraph_format.first_line_indent
            if indent is None or abs(indent.cm) > 0.001:
                issues.append("header_footer_first_line_indent")
            if paragraph.alignment != WD_ALIGN_PARAGRAPH.CENTER:
                issues.append("header_footer_alignment")
            properties = paragraph_properties(paragraph, normal)
            if properties["space_before_pt"] != 0 or properties["space_after_pt"] != 0:
                issues.append("header_footer_paragraph_spacing")
            if properties["line_spacing"] != 1.0:
                issues.append("header_footer_line_spacing")
            for run in paragraph.runs:
                if not run.text.strip():
                    continue
                name, size = font_properties(run, paragraph, normal)
                if name != "Times New Roman" or not close(size, 12.0, 0.1):
                    issues.append("header_footer_font")

    text = "\n".join(collected_text)
    if "–" in text or "—" in text:
        issues.append("forbidden_dash")
    unique_issues = sorted(set(issues))
    return {
        "file": path.relative_to(root).as_posix(),
        "counts": counts,
        "issues": unique_issues,
        "status": "PASS" if not unique_issues else "FAIL",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    files = sorted(args.root.rglob("*.docx"))
    documents = [audit_document(path, args.root) for path in files]
    report = {
        "schema": "PROJECT-DOCX-TEMPLATE-AUDIT-001",
        "requirements": {
            "body_and_headings": "Times New Roman 14 pt, single spacing, justified, first-line indent 1.25 cm, zero before and after",
            "tables": "Times New Roman 12 pt, single spacing, no first-line indent, zero before and after",
            "headers_and_footers": "Times New Roman 12 pt, centered, no first-line indent",
            "forbidden": "en dash, em dash and colored text outside tables",
        },
        "document_count": len(documents),
        "pass_count": sum(item["status"] == "PASS" for item in documents),
        "fail_count": sum(item["status"] == "FAIL" for item in documents),
        "documents": documents,
        "status": "PASS" if all(item["status"] == "PASS" for item in documents) else "FAIL",
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("document_count", "pass_count", "fail_count", "status")}, ensure_ascii=False))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
