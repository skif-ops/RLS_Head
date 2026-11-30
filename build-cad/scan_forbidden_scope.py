from __future__ import annotations

import argparse
import pathlib
import re
import zipfile

from docx import Document


PATTERNS = [
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"(?<!пред)упрежд",
        r"сближен",
        r"управляющ.{0,50}(?:воздейств|команд|движ|механизм|систем|данн)",
        r"команд.{0,80}(?:движ|механизм|систем|управл)",
        r"наведен",
        r"перехват",
        r"поражен",
        r"(?<![а-яё])цел(?:ь|и|ью|ей|ям|ями|ях)(?![а-яё])",
    )
]

EXCLUSION_CONTEXT = re.compile(
    r"(?:"
    r"\bне\b.{0,180}(?:рассчитыва|вычисля|формиру|выда|содерж|вход|созда|допуска|поддерж|преобраз|явля)"
    r"|\bне\b.{0,40}(?:упрежд|сближен|управляющ|команд|наведен|перехват|поражен)"
    r"|(?:исключ|запрет|запрещ|отсутств|\bбез\b)\w*.{0,180}(?:упрежд|сближен|управляющ|команд|наведен|перехват|поражен)"
    r"|(?:упрежд|сближен|управляющ|команд|наведен|перехват|поражен).{0,180}(?:не входит|исключ|запрещ|не допуска|отсутств)"
    r")",
    re.IGNORECASE,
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
    ".ini",
    ".svg",
}


def readable_texts(path: pathlib.Path) -> list[str]:
    if path.suffix.lower() == ".docx":
        document = Document(path)
        text = [paragraph.text for paragraph in document.paragraphs]
        for table in document.tables:
            for row in table.rows:
                text.extend(cell.text for cell in row.cells)
        for section in document.sections:
            text.extend(paragraph.text for paragraph in section.header.paragraphs)
            text.extend(paragraph.text for paragraph in section.footer.paragraphs)
        return text
    if path.suffix.lower() in TEXT_SUFFIXES:
        return [path.read_text("utf-8-sig", errors="ignore")]
    return []


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=pathlib.Path)
    args = parser.parse_args()
    findings = []
    for path in sorted(args.root.rglob("*")):
        if not path.is_file():
            continue
        try:
            text = " ".join(readable_texts(path))
        except (OSError, zipfile.BadZipFile):
            continue
        matches = set()
        for pattern in PATTERNS:
            for match in pattern.finditer(text):
                left = max(text.rfind(".", 0, match.start()), text.rfind("\n", 0, match.start()))
                right_candidates = [
                    position
                    for position in (text.find(".", match.end()), text.find("\n", match.end()))
                    if position >= 0
                ]
                right = min(right_candidates) if right_candidates else min(len(text), match.end() + 220)
                sentence = re.sub(r"\s+", " ", text[left + 1 : right + 1]).strip()
                if pattern.pattern != r"(?<![а-яё])цел(?:ь|и|ью|ей|ям|ями|ях)(?![а-яё])" and EXCLUSION_CONTEXT.search(sentence):
                    continue
                matches.add(sentence)
        matches = sorted(matches)
        if matches:
            findings.append((path.relative_to(args.root), matches))
    for path, matches in findings:
        print(f"{path} :: {', '.join(matches[:12])}")
    raise SystemExit(1 if findings else 0)


if __name__ == "__main__":
    main()
