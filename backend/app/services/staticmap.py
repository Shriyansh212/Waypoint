"""Static map images for the PDF: OpenStreetMap tiles stitched with Pillow, no browser.

`render_map` always returns a PNG. Tiles come from an injectable `Fetcher`; a tile that cannot
be fetched is left as a plain background, so with no network at all the map degrades to the
route and numbered markers on a blank canvas instead of failing the export.
"""

import asyncio
import io
import math
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFont

Fetcher = Callable[[str], Awaitable[bytes | None]]

TILE = 256
TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
MAX_ZOOM = 16
MIN_ZOOM = 2
PAD = 36  # pixels kept clear around the outermost point
BACKGROUND = (233, 236, 239)
ROUTE = (37, 99, 235)
HOTEL = (17, 24, 39)
STOP = (220, 38, 38)
ATTRIBUTION = "© OpenStreetMap contributors"


@dataclass(frozen=True)
class Marker:
    lat: float
    lon: float
    label: str = ""  # "" draws a plain dot; "H" draws the hotel square
    kind: str = "stop"  # "stop" or "hotel"


def _world(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    size = TILE * 2**zoom
    lat = max(-85.0511, min(85.0511, lat))
    x = (lon + 180.0) / 360.0 * size
    y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * size
    return x, y


def _font(size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # very old Pillow: fixed-size bitmap font
        return ImageFont.load_default()


def _zoom_for(points: Sequence[tuple[float, float]], width: int, height: int) -> int:
    """The largest zoom at which every point fits inside the canvas with padding."""
    for zoom in range(MAX_ZOOM, MIN_ZOOM - 1, -1):
        xs, ys = zip(*(_world(lat, lon, zoom) for lat, lon in points), strict=True)
        if max(xs) - min(xs) <= width - 2 * PAD and max(ys) - min(ys) <= height - 2 * PAD:
            return zoom
    return MIN_ZOOM


def _sample(coords: Sequence[tuple[float, float]], limit: int = 400) -> list[tuple[float, float]]:
    if len(coords) <= limit:
        return list(coords)
    step = len(coords) / limit
    return [coords[int(i * step)] for i in range(limit)] + [coords[-1]]


async def _tiles(
    fetch: Fetcher, zoom: int, x0: int, y0: int, x1: int, y1: int
) -> dict[tuple[int, int], Image.Image]:
    wrap = 2**zoom
    wanted = [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1) if 0 <= y < wrap]

    async def one(x: int, y: int) -> Image.Image | None:
        data = await fetch(TILE_URL.format(z=zoom, x=x % wrap, y=y))
        if not data:
            return None
        try:
            return Image.open(io.BytesIO(data)).convert("RGB")
        except Exception:  # a broken tile must not break the export
            return None

    images = await asyncio.gather(*(one(x, y) for x, y in wanted))
    return {xy: img for xy, img in zip(wanted, images, strict=True) if img is not None}


def _draw(
    canvas: Image.Image,
    markers: Sequence[Marker],
    route: Sequence[tuple[float, float]],
    project: Callable[[float, float], tuple[float, float]],
) -> None:
    draw = ImageDraw.Draw(canvas)
    if len(route) >= 2:
        draw.line([project(lat, lon) for lat, lon in route], fill=ROUTE, width=4, joint="curve")
    label_font = _font(14)
    for m in markers:
        x, y = project(m.lat, m.lon)
        if m.kind == "hotel":
            draw.rectangle((x - 9, y - 9, x + 9, y + 9), fill=HOTEL, outline="white", width=2)
            draw.text((x, y), "H", fill="white", font=label_font, anchor="mm")
        elif m.label:
            draw.ellipse((x - 11, y - 11, x + 11, y + 11), fill=STOP, outline="white", width=2)
            draw.text((x, y), m.label, fill="white", font=label_font, anchor="mm")
        else:
            draw.ellipse((x - 5, y - 5, x + 5, y + 5), fill=STOP, outline="white", width=1)


def _attribute(canvas: Image.Image) -> None:
    draw = ImageDraw.Draw(canvas)
    font = _font(11)
    width, height = canvas.size
    box = draw.textbbox((0, 0), ATTRIBUTION, font=font)
    w, h = box[2] - box[0], box[3] - box[1]
    draw.rectangle((width - w - 10, height - h - 8, width, height), fill=(255, 255, 255))
    draw.text((width - w - 5, height - h - 5), ATTRIBUTION, fill=(60, 60, 60), font=font)


async def render_map(
    markers: Sequence[Marker],
    route: Sequence[tuple[float, float]] = (),
    *,
    fetch: Fetcher,
    width: int = 760,
    height: int = 380,
) -> bytes:
    """A PNG of the markers (and route) on OpenStreetMap tiles. Never raises for a fetch failure."""
    points = [(m.lat, m.lon) for m in markers] + list(route)
    canvas = Image.new("RGB", (width, height), BACKGROUND)
    if not points:
        _attribute(canvas)
        return _png(canvas)
    path = _sample(route)
    zoom = _zoom_for(points, width, height)
    wx = [_world(lat, lon, zoom)[0] for lat, lon in points]
    wy = [_world(lat, lon, zoom)[1] for lat, lon in points]
    left = (min(wx) + max(wx)) / 2 - width / 2  # world pixel at the canvas's left edge
    top = (min(wy) + max(wy)) / 2 - height / 2
    tiles = await _tiles(
        fetch,
        zoom,
        math.floor(left / TILE),
        math.floor(top / TILE),
        math.floor((left + width) / TILE),
        math.floor((top + height) / TILE),
    )
    for (tx, ty), tile in tiles.items():
        canvas.paste(tile, (round(tx * TILE - left), round(ty * TILE - top)))

    def project(lat: float, lon: float) -> tuple[float, float]:
        x, y = _world(lat, lon, zoom)
        return x - left, y - top

    _draw(canvas, markers, path, project)
    _attribute(canvas)
    return _png(canvas)


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    return out.getvalue()
