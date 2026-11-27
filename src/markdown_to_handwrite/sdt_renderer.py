from __future__ import annotations

import io
import math
import threading
import zipfile
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont


BUNDLED_TRAJECTORIES = Path(__file__).resolve().parent / "assets" / "sdt_trajectories.zip"
_FIT_CACHE_LIMIT = 16 * 1024 * 1024
_fit_cache: OrderedDict[tuple, tuple[tuple[np.ndarray, ...], int]] = OrderedDict()
_fit_cache_size = 0
_fit_cache_lock = threading.Lock()


@dataclass(frozen=True)
class TrajectoryStyle:
    rotation_sigma_deg: float = 0.45
    coordinate_jitter: float = 0.6
    jitter_correlation: float = 10.0
    width_jitter: float = 0.10
    taper: float = 0.22
    supersample: int = 3


class SdtTrajectoryStore:
    """Read SDT ``coords/*.npy`` data from a directory or a compact zip asset."""

    def __init__(self, source: str | Path | None = None, project_root: Path | None = None):
        self.path = _resolve_source(source, project_root)
        self._archive: zipfile.ZipFile | None = None
        self._names: set[str] = set()
        if self.path is None:
            return
        if self.path.is_file() and self.path.suffix.lower() == ".zip":
            self._archive = zipfile.ZipFile(self.path)
            self._names = set(self._archive.namelist())

    @property
    def available(self) -> bool:
        return self.path is not None

    def contains(self, char: str) -> bool:
        if not self.available or len(char) != 1:
            return False
        name = f"{ord(char):04x}.npy"
        if self._archive is not None:
            return name in self._names or f"coords/{name}" in self._names
        return self._coordinate_path(name).is_file()

    @lru_cache(maxsize=2048)
    def load(self, char: str) -> tuple[np.ndarray, ...] | None:
        if not self.contains(char):
            return None
        name = f"{ord(char):04x}.npy"
        if self._archive is not None:
            archive_name = name if name in self._names else f"coords/{name}"
            with self._archive.open(archive_name) as source:
                coordinates = np.load(io.BytesIO(source.read()), allow_pickle=False)
        else:
            coordinates = np.load(self._coordinate_path(name), allow_pickle=False)
        return coordinates_to_strokes(coordinates)

    def _coordinate_path(self, name: str) -> Path:
        assert self.path is not None
        coords = self.path / "coords"
        return (coords if coords.is_dir() else self.path) / name


def _resolve_source(source: str | Path | None, project_root: Path | None) -> Path | None:
    if source:
        candidate = Path(source).expanduser()
        candidates = [candidate]
        if not candidate.is_absolute() and project_root is not None:
            candidates.insert(0, project_root / candidate)
        for item in candidates:
            if item.is_file() or item.is_dir():
                return item.resolve()
        return None
    return BUNDLED_TRAJECTORIES if BUNDLED_TRAJECTORIES.is_file() else None


def coordinates_to_strokes(coordinates: np.ndarray) -> tuple[np.ndarray, ...]:
    """Convert SDT relative x/y and pen-state columns into absolute polylines."""
    values = np.asarray(coordinates, dtype=np.float32)
    if values.ndim != 2 or values.shape[1] < 4 or len(values) == 0:
        raise ValueError("Invalid SDT trajectory array.")
    values = values.copy()
    values[:, :2] = np.cumsum(values[:, :2], axis=0)
    if values.shape[1] >= 5:
        endings = np.flatnonzero(values[:, 4] == 1)
        if len(endings):
            values = values[: endings[0]]
    if len(values) == 0:
        return ()
    breaks = np.flatnonzero(values[:, 3] == 1) + 1
    strokes = np.split(values[:, :2], breaks)
    return tuple(stroke.copy() for stroke in strokes if len(stroke))


def render_strokes(
    strokes: tuple[np.ndarray, ...],
    width: int,
    height: int,
    stroke_width: float,
    ink: tuple[int, ...],
    rng: np.random.Generator,
    style: TrajectoryStyle,
    em_size: int | None = None,
) -> Image.Image:
    """Render vector strokes with smooth, reproducible position and pressure noise."""
    width = max(1, int(width))
    height = max(1, int(height))
    if not strokes:
        return Image.new("RGBA", (width, height), (0, 0, 0, 0))
    child_seeds = rng.integers(0, np.iinfo(np.int64).max, size=2, dtype=np.int64)
    geometry_rng = np.random.default_rng(int(child_seeds[0]))
    ink_rng = np.random.default_rng(int(child_seeds[1]))
    supersample = max(1, int(style.supersample))
    em_size = max(1, int(em_size if em_size is not None else min(width, height)))
    sample_spacing = max(0.5, em_size / 80.0)
    fitted = _cached_fitted_strokes(strokes, width, height, sample_spacing)
    center = np.array([width / 2.0, height / 2.0], dtype=np.float32)
    angle = math.radians(float(geometry_rng.normal(0.0, max(0.0, style.rotation_sigma_deg))))
    rotation = np.array(
        [[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]],
        dtype=np.float32,
    )
    jitter_scale = em_size / 256.0
    varied_strokes: list[np.ndarray] = []
    varied_widths: list[np.ndarray] = []
    for stroke in fitted:
        xy = (stroke - center) @ rotation.T + center
        xy += _smooth_noise(
            geometry_rng,
            len(stroke),
            max(0.0, style.coordinate_jitter) * jitter_scale,
            max(1.0, style.jitter_correlation),
            dimensions=2,
        )
        pressure = 1.0 + _smooth_noise(
            ink_rng,
            len(stroke),
            max(0.0, style.width_jitter),
            max(1.0, style.jitter_correlation),
        )
        pressure *= min(1.18, max(0.82, float(ink_rng.normal(1.0, style.width_jitter * 0.45))))
        if len(stroke) >= 4 and style.taper > 0:
            edge = max(2, min(len(stroke) // 3, math.ceil(len(stroke) * 0.16)))
            ramp = np.linspace(1.0 - min(0.8, style.taper), 1.0, edge)
            pressure[:edge] *= ramp
            pressure[-edge:] *= ramp[::-1]
        varied_strokes.append(xy)
        varied_widths.append(max(0.35, stroke_width) * np.clip(pressure, 0.62, 1.38))

    # OpenCV LINE_AA with 4-bit subpixel precision and round endcaps renders
    # smooth tapered polylines without per-vertex disc calls; 2x supersampling
    # provides half-pixel width steps at a fraction of Pillow's 3x cost.
    scale = 2 if supersample > 1 else 1
    shift = 4
    coord_scale = scale * (1 << shift)
    canvas = np.zeros((height * scale, width * scale), dtype=np.uint8)
    for stroke, widths in zip(varied_strokes, varied_widths):
        fixed_pts = np.rint(stroke * coord_scale).astype(np.int32)
        pen_widths = np.maximum(1, np.rint(widths * scale).astype(np.int32))
        if len(fixed_pts) == 1:
            radius = max(1, int(round(int(pen_widths[0]) * (1 << shift) / 2.0)))
            cv2.circle(
                canvas,
                (int(fixed_pts[0, 0]), int(fixed_pts[0, 1])),
                radius,
                255,
                thickness=-1,
                lineType=cv2.LINE_AA,
                shift=shift,
            )
            continue
        seg_widths = np.maximum(1, (pen_widths[:-1] + pen_widths[1:] + 1) // 2)
        run_start = 0
        seg_count = len(seg_widths)
        while run_start < seg_count:
            run_width = int(seg_widths[run_start])
            run_end = run_start + 1
            while run_end < seg_count and int(seg_widths[run_end]) == run_width:
                run_end += 1
            segment_poly = fixed_pts[run_start : run_end + 1]
            cv2.polylines(
                canvas,
                [segment_poly],
                isClosed=False,
                color=255,
                thickness=run_width,
                lineType=cv2.LINE_AA,
                shift=shift,
            )
            run_start = run_end
    if scale > 1:
        canvas = cv2.resize(canvas, (width, height), interpolation=cv2.INTER_AREA)
    mask = Image.fromarray(canvas, mode="L")
    result = Image.new("RGBA", (width, height), ink)
    result.putalpha(mask)
    return result


def _fit_strokes(
    strokes: tuple[np.ndarray, ...],
    width: int,
    height: int,
    padding_ratio: float,
) -> tuple[np.ndarray, ...]:
    points = np.concatenate(strokes, axis=0)
    minimum = points.min(axis=0)
    maximum = points.max(axis=0)
    extent = np.maximum(maximum - minimum, 1e-4)
    pad_x = max(0.5, width * padding_ratio)
    pad_y = max(0.5, height * padding_ratio)
    scale = min(max(1.0, width - 2 * pad_x) / extent[0], max(1.0, height - 2 * pad_y) / extent[1])
    used = extent * scale
    offset = np.array([(width - used[0]) / 2.0, (height - used[1]) / 2.0], dtype=np.float32)
    return tuple((stroke - minimum) * scale + offset for stroke in strokes)


def _cached_fitted_strokes(
    strokes: tuple[np.ndarray, ...], width: int, height: int, spacing: float,
) -> tuple[np.ndarray, ...]:
    """Reuse only deterministic geometry; per-glyph randomness remains independent."""
    global _fit_cache_size
    raw_bytes = sum(stroke.nbytes for stroke in strokes)
    if raw_bytes > _FIT_CACHE_LIMIT // 4:
        return tuple(_resample_stroke(stroke, spacing) for stroke in _fit_strokes(strokes, width, height, 0.045))
    key = (width, height, spacing, tuple((stroke.dtype.str, stroke.shape, stroke.tobytes()) for stroke in strokes))
    with _fit_cache_lock:
        cached = _fit_cache.get(key)
        if cached is not None:
            _fit_cache.move_to_end(key)
            return cached[0]
    fitted = tuple(_resample_stroke(stroke, spacing) for stroke in _fit_strokes(strokes, width, height, 0.045))
    cost = raw_bytes + sum(stroke.nbytes for stroke in fitted)
    if cost <= _FIT_CACHE_LIMIT:
        with _fit_cache_lock:
            previous = _fit_cache.pop(key, None)
            if previous is not None:
                _fit_cache_size -= previous[1]
            while _fit_cache and _fit_cache_size + cost > _FIT_CACHE_LIMIT:
                _, (_, evicted_cost) = _fit_cache.popitem(last=False)
                _fit_cache_size -= evicted_cost
            _fit_cache[key] = (fitted, cost)
            _fit_cache_size += cost
    return fitted


def _resample_stroke(stroke: np.ndarray, spacing: float) -> np.ndarray:
    """Normalize point density so noise parameters behave alike for every source."""
    points = np.asarray(stroke, dtype=np.float32)
    if len(points) <= 1:
        return points.copy()
    segment_lengths = np.linalg.norm(np.diff(points, axis=0), axis=1)
    keep = np.concatenate(([True], segment_lengths > 1e-5))
    points = points[keep]
    if len(points) <= 1:
        return points.copy()
    distances = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))))
    total = float(distances[-1])
    if total <= 1e-5:
        return points[:1].copy()
    samples = np.arange(0.0, total, max(0.1, spacing), dtype=np.float32)
    if len(samples) == 0 or samples[-1] < total:
        samples = np.append(samples, total)
    return np.stack(
        (
            np.interp(samples, distances, points[:, 0]),
            np.interp(samples, distances, points[:, 1]),
        ),
        axis=1,
    ).astype(np.float32)


@lru_cache(maxsize=1024)
def _noise_grid(count: int, knot_count: int) -> tuple[np.ndarray, np.ndarray]:
    # Reuse deterministic interpolation coordinates, never random samples.
    knots = np.linspace(0, max(count - 1, 1), knot_count)
    samples = np.arange(count)
    knots.flags.writeable = samples.flags.writeable = False
    return knots, samples


def _smooth_noise(
    rng: np.random.Generator,
    count: int,
    sigma: float,
    correlation: float,
    dimensions: int = 1,
) -> np.ndarray:
    if count <= 0 or sigma <= 0:
        shape = (count, dimensions) if dimensions > 1 else (count,)
        return np.zeros(shape, dtype=np.float32)
    knot_count = max(3, math.ceil(max(count - 1, 1) / correlation) + 1)
    knot_x, sample_x = _noise_grid(count, knot_count)
    values = rng.normal(0.0, sigma, size=(knot_count, dimensions))
    if dimensions == 1:
        return np.interp(sample_x, knot_x, values[:, 0])
    result = np.stack(
        [np.interp(sample_x, knot_x, values[:, axis]) for axis in range(dimensions)],
        axis=1,
    )
    return result if dimensions > 1 else result[:, 0]


@lru_cache(maxsize=1024)
def font_glyph_strokes(font_path: str, char: str) -> tuple[np.ndarray, ...]:
    """Derive centerline trajectories for symbols absent from the SDT charset."""
    if not char or char.isspace():
        return ()
    font = ImageFont.truetype(font_path, 192)
    bbox = font.getbbox(char)
    if bbox is None or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
        return ()
    pad = 8
    mask = Image.new("L", (bbox[2] - bbox[0] + 2 * pad, bbox[3] - bbox[1] + 2 * pad), 0)
    draw = ImageDraw.Draw(mask)
    draw.text((pad - bbox[0], pad - bbox[1]), char, fill=255, font=font)
    skeleton = _zhang_suen(np.asarray(mask) >= 64)
    return _trace_skeleton(skeleton)


def _zhang_suen(source: np.ndarray) -> np.ndarray:
    image = np.pad(source.astype(np.uint8), 1)
    for _ in range(96):
        changed = False
        for first_pass in (True, False):
            center = image[1:-1, 1:-1]
            p2 = image[:-2, 1:-1]
            p3 = image[:-2, 2:]
            p4 = image[1:-1, 2:]
            p5 = image[2:, 2:]
            p6 = image[2:, 1:-1]
            p7 = image[2:, :-2]
            p8 = image[1:-1, :-2]
            p9 = image[:-2, :-2]
            neighbors = (p2, p3, p4, p5, p6, p7, p8, p9)
            count = sum(neighbors)
            transitions = sum((left == 0) & (right == 1) for left, right in zip(neighbors, (*neighbors[1:], neighbors[0])))
            removable = (center == 1) & (count >= 2) & (count <= 6) & (transitions == 1)
            if first_pass:
                removable &= (p2 * p4 * p6 == 0) & (p4 * p6 * p8 == 0)
            else:
                removable &= (p2 * p4 * p8 == 0) & (p2 * p6 * p8 == 0)
            if np.any(removable):
                center[removable] = 0
                changed = True
        if not changed:
            break
    return image[1:-1, 1:-1].astype(bool)


def _trace_skeleton(skeleton: np.ndarray) -> tuple[np.ndarray, ...]:
    pixels = {tuple(point) for point in np.argwhere(skeleton)}
    if not pixels:
        return ()

    def neighbors(point: tuple[int, int]) -> list[tuple[int, int]]:
        y, x = point
        return [
            (y + dy, x + dx)
            for dy in (-1, 0, 1)
            for dx in (-1, 0, 1)
            if (dy or dx) and (y + dy, x + dx) in pixels
        ]

    adjacency = {point: neighbors(point) for point in pixels}
    used: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    paths: list[np.ndarray] = []

    def edge(a: tuple[int, int], b: tuple[int, int]):
        return (a, b) if a <= b else (b, a)

    def walk(start: tuple[int, int], following: tuple[int, int]) -> list[tuple[int, int]]:
        path = [start, following]
        used.add(edge(start, following))
        previous, current = start, following
        while len(adjacency[current]) == 2:
            choices = [item for item in adjacency[current] if item != previous]
            if not choices or edge(current, choices[0]) in used:
                break
            following = choices[0]
            used.add(edge(current, following))
            path.append(following)
            previous, current = current, following
        return path

    starts = sorted(point for point, items in adjacency.items() if len(items) != 2)
    for start in starts:
        if not adjacency[start]:
            paths.append(np.array([[start[1], start[0]]], dtype=np.float32))
        for following in adjacency[start]:
            if edge(start, following) not in used:
                points = walk(start, following)
                paths.append(_simplify_path(points))
    for start, items in adjacency.items():
        for following in items:
            if edge(start, following) not in used:
                paths.append(_simplify_path(walk(start, following)))
    return tuple(path for path in paths if len(path))


def _simplify_path(points: list[tuple[int, int]]) -> np.ndarray:
    xy = np.array([(x, y) for y, x in points], dtype=np.float32)
    if len(xy) <= 2:
        return xy
    return _rdp(xy, tolerance=1.15)


def _rdp(points: np.ndarray, tolerance: float) -> np.ndarray:
    if len(points) <= 2:
        return points
    start, end = points[0], points[-1]
    segment = end - start
    length = float(np.linalg.norm(segment))
    if length <= 1e-6:
        distances = np.linalg.norm(points - start, axis=1)
    else:
        offsets = points - start
        distances = np.abs(segment[0] * offsets[:, 1] - segment[1] * offsets[:, 0]) / length
    index = int(np.argmax(distances))
    if distances[index] <= tolerance:
        return np.stack((start, end))
    return np.concatenate((_rdp(points[: index + 1], tolerance)[:-1], _rdp(points[index:], tolerance)))
