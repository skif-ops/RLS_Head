#!/usr/bin/env python3
"""Render a multilayer board overview PDF from an Altium ASCII PcbDoc."""

from __future__ import annotations

import argparse
import math
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


LAYER_ORDER = ["TOP", "MID1", "MID5", "MID6", "MID2", "MID3", "MID7", "MID8", "MID4", "BOTTOM"]
LAYER_LABEL = {
    "TOP": "L1 Top Layer",
    "MID1": "L2 RF_GND",
    "MID5": "L3 SIG_A0",
    "MID6": "L4 SIG_A1",
    "MID2": "L5 PWR_A",
    "MID3": "L6 PWR_B",
    "MID7": "L7 SIG_B1",
    "MID8": "L8 SIG_B0",
    "MID4": "L9 DIGITAL_GND",
    "BOTTOM": "L10 Bottom Layer",
}
LAYER_COLOR = {
    "TOP": (239, 83, 80, 230),
    "MID1": (255, 193, 7, 210),
    "MID5": (0, 188, 212, 210),
    "MID6": (76, 175, 80, 210),
    "MID2": (156, 39, 176, 210),
    "MID3": (255, 112, 67, 210),
    "MID7": (41, 182, 246, 210),
    "MID8": (124, 179, 66, 210),
    "MID4": (255, 235, 59, 210),
    "BOTTOM": (66, 165, 245, 230),
}
MIL_TO_MM = 0.0254


def parse_fields(line: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in line.strip().strip("|").split("|"):
        if "=" in item:
            key, value = item.split("=", 1)
            result[key] = value
    return result


def mm(value: str) -> float:
    stripped = value.strip()
    if stripped.endswith("mil"):
        return float(stripped.removesuffix("mil")) * MIL_TO_MM
    if stripped.endswith("mm"):
        return float(stripped.removesuffix("mm"))
    raise ValueError(f"Unsupported length unit: {value!r}")


def number(value: str | None) -> float:
    return float((value or "0").strip())


class Renderer:
    def __init__(self, size: int = 1800, margin: int = 120) -> None:
        self.size = size
        self.margin = margin
        self.board_min = 9.5
        self.board_max = 90.5
        self.scale = (size - margin * 2) / (self.board_max - self.board_min)

    def point(self, x_mm: float, y_mm: float) -> tuple[int, int]:
        x = self.margin + (x_mm - self.board_min) * self.scale
        y = self.size - self.margin - (y_mm - self.board_min) * self.scale
        return round(x), round(y)

    def width(self, width_mm: float) -> int:
        return max(1, round(width_mm * self.scale))

    def board_circle(self) -> tuple[int, int, int, int]:
        left, top = self.point(10.5, 89.5)
        right, bottom = self.point(89.5, 10.5)
        return left, top, right, bottom


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = Path(r"C:\Windows\Fonts\timesbd.ttf" if bold else r"C:\Windows\Fonts\times.ttf")
    if path.exists():
        return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


def layer_span(fields: dict[str, str], layer: str) -> bool:
    if fields.get("RECORD") == "Pad" and fields.get("LAYER") == "MULTILAYER":
        return True
    start = fields.get("STARTLAYER")
    end = fields.get("ENDLAYER")
    if start not in LAYER_ORDER or end not in LAYER_ORDER:
        return fields.get("LAYER") == layer
    first = LAYER_ORDER.index(start)
    last = LAYER_ORDER.index(end)
    current = LAYER_ORDER.index(layer)
    return min(first, last) <= current <= max(first, last)


def polygon_points(fields: dict[str, str], renderer: Renderer) -> list[tuple[int, int]]:
    points: list[tuple[int, int]] = []
    index = 0
    while f"VX{index}" in fields and f"VY{index}" in fields:
        points.append(renderer.point(mm(fields[f"VX{index}"]), mm(fields[f"VY{index}"])))
        index += 1
    return points


def draw_primitive(
    draw: ImageDraw.ImageDraw,
    fields: dict[str, str],
    renderer: Renderer,
    layer: str,
    color: tuple[int, int, int, int],
) -> None:
    record = fields.get("RECORD")
    if record in {"Track", "Arc", "Fill", "Polygon"} and fields.get("LAYER") != layer:
        return
    if record in {"Pad", "Via"} and not layer_span(fields, layer):
        return
    if record == "Track":
        draw.line(
            [renderer.point(mm(fields["X1"]), mm(fields["Y1"])), renderer.point(mm(fields["X2"]), mm(fields["Y2"]))],
            fill=color,
            width=renderer.width(mm(fields["WIDTH"])),
            joint="curve",
        )
    elif record == "Arc":
        center_x = mm(fields["LOCATION.X"])
        center_y = mm(fields["LOCATION.Y"])
        radius = mm(fields["RADIUS"])
        left, top = renderer.point(center_x - radius, center_y + radius)
        right, bottom = renderer.point(center_x + radius, center_y - radius)
        start = -number(fields.get("ENDANGLE"))
        end = -number(fields.get("STARTANGLE"))
        draw.arc(
            (left, top, right, bottom),
            start=start,
            end=end,
            fill=color,
            width=renderer.width(mm(fields["WIDTH"])),
        )
    elif record == "Fill":
        x1, y1 = mm(fields["X1"]), mm(fields["Y1"])
        x2, y2 = mm(fields["X2"]), mm(fields["Y2"])
        rotation = math.radians(number(fields.get("ROTATION")))
        cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
        hx, hy = abs(x2 - x1) / 2, abs(y2 - y1) / 2
        corners = []
        for dx, dy in ((-hx, -hy), (-hx, hy), (hx, hy), (hx, -hy)):
            rx = cx + dx * math.cos(rotation) - dy * math.sin(rotation)
            ry = cy + dx * math.sin(rotation) + dy * math.cos(rotation)
            corners.append(renderer.point(rx, ry))
        draw.polygon(corners, fill=color)
    elif record == "Polygon":
        points = polygon_points(fields, renderer)
        if len(points) >= 3:
            outline = (*color[:3], min(255, color[3] + 20))
            draw.line(points, fill=outline, width=2, joint="curve")
    elif record in {"Pad", "Via"}:
        x, y = renderer.point(mm(fields["X"]), mm(fields["Y"]))
        if record == "Via":
            diameter = mm(fields.get("DIAMETER", fields["HOLESIZE"]))
            x_size = y_size = renderer.width(diameter)
        else:
            x_size = renderer.width(mm(fields.get("XSIZE", fields["HOLESIZE"])))
            y_size = renderer.width(mm(fields.get("YSIZE", fields["HOLESIZE"])))
        box = (x - x_size // 2, y - y_size // 2, x + x_size // 2, y + y_size // 2)
        shape = fields.get("SHAPE", "ROUND")
        if shape == "RECTANGLE":
            draw.rectangle(box, fill=color)
        else:
            draw.ellipse(box, fill=color)
        hole = mm(fields.get("HOLESIZE", "0mil"))
        if hole > 0:
            radius = renderer.width(hole) // 2
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(18, 25, 38, 255))


def title_page(renderer: Renderer, layer_images: list[tuple[str, Image.Image]]) -> Image.Image:
    base = Image.new("RGBA", (renderer.size, renderer.size), (245, 247, 250, 255))
    composite = Image.new("RGBA", (renderer.size, renderer.size), (18, 25, 38, 255))
    for _, layer_image in layer_images:
        composite = Image.alpha_composite(composite, layer_image)
    composite.thumbnail((1320, 1320))
    base.alpha_composite(composite, ((renderer.size - composite.width) // 2, 160))
    draw = ImageDraw.Draw(base)
    draw.text((80, 50), "RADAR R10.3.76. Цветной обзор десяти слоев", font=font(44, True), fill=(20, 30, 45, 255))
    draw.text((80, 1510), "Источник: Altium ASCII PcbDoc. Масштаб обзорный. Для производства использовать Gerber X2 и Excellon.", font=font(24), fill=(45, 55, 70, 255))
    for index, (layer, _) in enumerate(layer_images):
        column = index // 5
        row = index % 5
        x = 80 + column * 720
        y = 1570 + row * 36
        color = LAYER_COLOR[layer]
        draw.rectangle((x, y, x + 32, y + 22), fill=color)
        draw.text((x + 45, y - 4), LAYER_LABEL[layer], font=font(20), fill=(30, 40, 55, 255))
    return base.convert("RGB")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    primitives: list[dict[str, str]] = []
    with args.source.open("r", encoding="latin1", newline="") as handle:
        for line in handle:
            if line.startswith(("|RECORD=Track|", "|RECORD=Arc|", "|RECORD=Fill|", "|RECORD=Polygon|", "|RECORD=Pad|", "|RECORD=Via|")):
                primitives.append(parse_fields(line))

    renderer = Renderer()
    layer_images: list[tuple[str, Image.Image]] = []
    pages: list[Image.Image] = []
    for layer in LAYER_ORDER:
        transparent = Image.new("RGBA", (renderer.size, renderer.size), (0, 0, 0, 0))
        copper = ImageDraw.Draw(transparent)
        color = LAYER_COLOR[layer]
        for primitive in primitives:
            draw_primitive(copper, primitive, renderer, layer, color)
        layer_images.append((layer, transparent))

        page = Image.new("RGBA", (renderer.size, renderer.size), (245, 247, 250, 255))
        board = Image.new("RGBA", (renderer.size, renderer.size), (0, 0, 0, 0))
        board_draw = ImageDraw.Draw(board)
        board_draw.ellipse(renderer.board_circle(), fill=(18, 25, 38, 255), outline=(70, 80, 95, 255), width=4)
        board = Image.alpha_composite(board, transparent)
        page.alpha_composite(board)
        draw = ImageDraw.Draw(page)
        draw.rectangle((0, 0, renderer.size, 82), fill=(255, 255, 255, 245))
        draw.text((70, 20), f"RADAR R10.3.76. {LAYER_LABEL[layer]}", font=font(36, True), fill=(20, 30, 45, 255))
        pages.append(page.convert("RGB"))

    cover = title_page(renderer, layer_images)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    cover.save(args.output, "PDF", resolution=180.0, save_all=True, append_images=pages)
    print(f"Wrote {args.output} with {len(pages) + 1} pages")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
