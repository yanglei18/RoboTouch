"""Render recorded RGB observations. Never request a new camera frame."""

from __future__ import annotations

import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

import numpy as np

# Optional imports stay off the standard evaluation path.
try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except ImportError as exc:
    raise ValueError("Recording requires Pillow. Install 'robotouch[preview]' or Pillow >= 10.") from exc

_WIDTH, _HEIGHT = 384, 256
_INK, _AQUA, _AMBER = "#142b37", "#087465", "#ac481b"


@lru_cache(maxsize=2)
def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow 10.0 only provides a bitmap default.
        return ImageFont.load_default()


def _tile(canvas, draw, x, y, label, rgb, *, color=_INK, absent="No sample"):
    draw.rectangle((x, y, x + _WIDTH - 1, y + 29), fill=color)
    draw.text((x + 12, y + 5), label, fill="white", font=_font(17))
    if rgb is None or rgb.ndim != 3 or rgb.shape[-1] != 3 or rgb.dtype != np.uint8:
        text = absent if rgb is None else "Unsupported RGB format"
        draw.text((x + 98, y + 142), text, font=_font(17), fill="#b8cdd1")
        return
    # Keep aspect ratio, RGB order and brightness. Do not normalize each frame.
    tile = ImageOps.contain(Image.fromarray(rgb), (_WIDTH, _HEIGHT), Image.Resampling.BILINEAR)
    canvas.paste(tile, (x + (_WIDTH - tile.width) // 2, y + 30 + (_HEIGHT - tile.height) // 2))


def save_frame(path, vision, clean, delivered, frame, title):
    """One portable contact sheet per observation, using the original sensor slots."""
    row = _HEIGHT + 30
    canvas = Image.new("RGB", (_WIDTH * 3, 44 + row * 2), "#07141a")
    draw = ImageDraw.Draw(canvas)
    timing = f"Step {frame['step']}    {frame['t']:.3f} s"
    if frame["query"] is not None:
        timing += f"    Query {frame['query']}"
    if frame["action"] is not None:
        timing += f"    Action {frame['action']}"
    draw.text((12, 10), title, fill="white", font=_font(18))
    draw.text((_WIDTH * 3 - 12, 10), timing, fill="#a4ebda", font=_font(18), anchor="ra")

    for i, (camera, label) in enumerate((("top", "Head"), ("wrist_l", "Wrist"))):
        _tile(canvas, draw, 0, 44 + i * row, label, vision.get(camera),
              absent="Camera unavailable")
    for i, side in enumerate(("left", "right"), 1):
        x = _WIDTH * i
        _tile(canvas, draw, x, 44, f"{side.title()}  /  Clean", clean[side])
        source = frame["source"][side]
        label = f"{side.title()}  /  Delivered"
        if source is not None:
            label += f"     Source {frame['route'][side]} {source}"
        color = _AMBER if side in frame["changed_slots"] else _AQUA
        _tile(canvas, draw, x, 44 + row, label, delivered[side], color=color)
    with path.open("xb") as handle:
        canvas.save(handle, format="JPEG", quality=94, subsampling=0)


def encoder() -> str | None:
    binary = shutil.which("ffmpeg")
    if binary:
        return binary
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError, OSError):
        return None


def make_video(directory: Path, frames: list[dict], binary: str) -> bool:
    """Encode a constant-rate stream only when the sensor clock supports it."""
    intervals = np.diff([f["t"] for f in frames])
    if not len(intervals) or intervals[0] <= 0 or not np.allclose(intervals, intervals[0]):
        return False
    output = directory / "replay.mp4"
    subprocess.run(
        [binary, "-nostdin", "-loglevel", "error", "-n", "-framerate",
         f"{1.0 / intervals[0]:.8f}", "-i", str(directory / "%06d.jpg"),
         "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-crf", "17",
         "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(output)],
        stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True, timeout=600,
    )
    return True
