"""Hand-drawn ruler-and-pen charts, function plots, and flowcharts.

Renders Markdown ``chart`` / ``plot`` / ``flowchart`` / ``mermaid`` code blocks
using the project's own HandwritingEngine and ink/stroke-width conventions so
diagrams blend seamlessly into handwritten lab reports.
"""
from __future__ import annotations

import ast
import hashlib
import math
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
from PIL import Image

from .handwriting import HandwritingEngine, color


CHART_LANGUAGES = frozenset({"chart", "plot", "sketch-chart"})
FLOWCHART_LANGUAGES = frozenset({"flowchart", "mermaid"})

_SAFE_MATH_FUNCS: dict[str, Any] = {
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "sinh": math.sinh,
    "cosh": math.cosh,
    "tanh": math.tanh,
    "exp": math.exp,
    "log": math.log,
    "log10": math.log10,
    "sqrt": math.sqrt,
    "abs": abs,
    "floor": math.floor,
    "ceil": math.ceil,
}
_SAFE_MATH_CONSTS: dict[str, float] = {
    "pi": math.pi,
    "e": math.e,
}


def is_sketch_code_block(language: str) -> bool:
    lang = (language or "").strip().lower().split()[0] if (language or "").strip() else ""
    return lang in CHART_LANGUAGES or lang in FLOWCHART_LANGUAGES


def _rng_for(seed: int | str | None, tag: str) -> np.random.Generator:
    digest = hashlib.sha256(f"{seed!r}:{tag}".encode("utf-8")).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "big"))


def _safe_eval_math(expr: str, x_val: float) -> float:
    """Safely evaluate a single-variable math expression f(x) using AST."""
    normalized = expr.strip()
    if re.match(r"^(?:y|[a-zA-Z]\s*\(\s*x\s*\))\s*=", normalized, flags=re.IGNORECASE):
        normalized = normalized.split("=", 1)[1].strip()
    normalized = normalized.replace("^", "**")
    tree = ast.parse(normalized, mode="eval")

    def _eval(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name):
            if node.id == "x":
                return x_val
            if node.id in _SAFE_MATH_CONSTS:
                return _SAFE_MATH_CONSTS[node.id]
            raise ValueError(f"Unknown identifier: {node.id}")
        if isinstance(node, ast.UnaryOp):
            operand = _eval(node.operand)
            if isinstance(node.op, ast.UAdd):
                return +operand
            if isinstance(node.op, ast.USub):
                return -operand
            raise ValueError("Unsupported unary op")
        if isinstance(node, ast.BinOp):
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return left / right
            if isinstance(node.op, ast.Pow):
                return left ** right
            raise ValueError("Unsupported binary op")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            func = _SAFE_MATH_FUNCS.get(node.func.id)
            if func is None or len(node.args) != 1 or node.keywords:
                raise ValueError(f"Unsupported function: {node.func.id}")
            return float(func(_eval(node.args[0])))
        raise ValueError("Unsupported expression")

    return _eval(tree)


def _draw_hand_polyline(
    canvas: np.ndarray,
    points: list[tuple[float, float]],
    rgba: tuple[int, int, int, int],
    thickness: float,
    rng: np.random.Generator,
    *,
    wobble: float = 1.1,
    double_pass: bool = False,
) -> None:
    """Draw a gently jittered ruler/hand polyline onto an RGBA numpy canvas."""
    if len(points) < 2:
        return
    h, w = canvas.shape[:2]
    mask = np.zeros((h, w), dtype=np.uint8)
    passes = 2 if double_pass else 1
    for p_idx in range(passes):
        sub_pts: list[tuple[float, float]] = []
        for i in range(len(points) - 1):
            x0, y0 = points[i]
            x1, y1 = points[i + 1]
            dist = math.hypot(x1 - x0, y1 - y0)
            steps = max(2, min(40, int(dist / 14) + 1))
            dx, dy = (x1 - x0), (y1 - y0)
            nx, ny = (-dy / max(dist, 1e-4)), (dx / max(dist, 1e-4))
            # Smooth low-frequency bow + endpoint slight overshoot
            bow = float(rng.normal(0.0, wobble * 0.55))
            phase = float(rng.uniform(0.0, math.pi))
            for s in range(steps + (1 if i == len(points) - 2 else 0)):
                t = s / steps
                # Taper jitter near corners so vertices stay neat
                envelope = math.sin(math.pi * t)
                offset = (bow * envelope + wobble * 0.35 * math.sin(2.0 * math.pi * t + phase) * envelope)
                jitter = float(rng.normal(0.0, wobble * 0.16)) * envelope
                px = x0 + dx * t + nx * (offset + jitter)
                py = y0 + dy * t + ny * (offset + jitter)
                if p_idx == 1:
                    px += float(rng.normal(0.0, wobble * 0.35))
                    py += float(rng.normal(0.0, wobble * 0.35))
                sub_pts.append((px, py))
        arr = np.round(np.array(sub_pts, dtype=np.float32) * 16.0).astype(np.int32).reshape(-1, 1, 2)
        thick_px = max(1, int(round(thickness * (0.72 if p_idx == 1 else 1.0))))
        cv2.polylines(mask, [arr], False, 255 if p_idx == 0 else 155, thick_px, cv2.LINE_AA, shift=4)

    alpha = (mask.astype(np.float32) / 255.0) * (rgba[3] / 255.0)
    inv = 1.0 - alpha
    for c in range(3):
        canvas[:, :, c] = canvas[:, :, c] * inv + rgba[c] * alpha
    canvas[:, :, 3] = np.clip(canvas[:, :, 3] + (255.0 - canvas[:, :, 3]) * alpha, 0.0, 255.0)


def _draw_hand_arrow(
    canvas: np.ndarray,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    rgba: tuple[int, int, int, int],
    thickness: float,
    rng: np.random.Generator,
    head_len: float = 10.0,
    wobble: float = 0.9,
) -> None:
    _draw_hand_polyline(canvas, [(x0, y0), (x1, y1)], rgba, thickness, rng, wobble=wobble)
    angle = math.atan2(y1 - y0, x1 - x0)
    spread = 0.44
    lx = x1 - head_len * math.cos(angle - spread)
    ly = y1 - head_len * math.sin(angle - spread)
    rx = x1 - head_len * math.cos(angle + spread)
    ry = y1 - head_len * math.sin(angle + spread)
    _draw_hand_polyline(canvas, [(lx, ly), (x1, y1)], rgba, thickness, rng, wobble=wobble * 0.5)
    _draw_hand_polyline(canvas, [(rx, ry), (x1, y1)], rgba, thickness, rng, wobble=wobble * 0.5)


def _draw_hand_rect(
    canvas: np.ndarray,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    rgba: tuple[int, int, int, int],
    thickness: float,
    rng: np.random.Generator,
    *,
    rounded: bool = False,
    hatch: bool = False,
    hatch_rgba: tuple[int, int, int, int] | None = None,
) -> None:
    if hatch:
        step = max(7.0, thickness * 4.5)
        h_color = hatch_rgba or (rgba[0], rgba[1], rgba[2], min(130, rgba[3]))
        width = x1 - x0
        height = y1 - y0
        d = -height
        while d < width:
            # Line y - y0 = (x - x0) - d  -> clipped to [x0, x1] x [y0, y1]
            sx0 = max(x0, x0 + d)
            sy0 = y0 + (sx0 - x0 - d)
            sx1 = min(x1, x0 + d + height)
            sy1 = y0 + (sx1 - x0 - d)
            if sx1 > sx0 + 1 and sy1 > sy0 + 1:
                _draw_hand_polyline(
                    canvas,
                    [(sx0, sy0), (sx1, sy1)],
                    h_color,
                    max(1.0, thickness * 0.65),
                    rng,
                    wobble=0.65,
                )
            d += step

    if rounded:
        r = min(14.0, (x1 - x0) * 0.2, (y1 - y0) * 0.25)
        pts: list[tuple[float, float]] = []
        corners = [
            (x1 - r, y0 + r, -math.pi / 2, 0.0),
            (x1 - r, y1 - r, 0.0, math.pi / 2),
            (x0 + r, y1 - r, math.pi / 2, math.pi),
            (x0 + r, y0 + r, math.pi, 1.5 * math.pi),
        ]
        for cx, cy, a0, a1 in corners:
            for k in range(5):
                ang = a0 + (a1 - a0) * (k / 4.0)
                pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
        pts.append(pts[0])
        _draw_hand_polyline(canvas, pts, rgba, thickness, rng, wobble=0.85, double_pass=True)
    else:
        for seg in (
            [(x0, y0), (x1, y0)],
            [(x1, y0), (x1, y1)],
            [(x1, y1), (x0, y1)],
            [(x0, y1), (x0, y0)],
        ):
            _draw_hand_polyline(canvas, seg, rgba, thickness, rng, wobble=0.95, double_pass=True)


def _draw_hand_diamond(
    canvas: np.ndarray,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    rgba: tuple[int, int, int, int],
    thickness: float,
    rng: np.random.Generator,
) -> None:
    mx, my = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    verts = [(mx, y0), (x1, my), (mx, y1), (x0, my)]
    for i in range(4):
        _draw_hand_polyline(canvas, [verts[i], verts[(i + 1) % 4]], rgba, thickness, rng, wobble=0.95, double_pass=True)


def _draw_hand_circle(
    canvas: np.ndarray,
    cx: float,
    cy: float,
    radius: float,
    rgba: tuple[int, int, int, int],
    thickness: float,
    rng: np.random.Generator,
) -> None:
    pts = []
    for k in range(15):
        ang = (k / 14.0) * 2.0 * math.pi
        rr = radius + float(rng.normal(0.0, max(0.3, radius * 0.08)))
        pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
    _draw_hand_polyline(canvas, pts, rgba, thickness, rng, wobble=0.35)


def _paste_label(
    page: Image.Image,
    engine: HandwritingEngine,
    text: str,
    x: int,
    y: int,
    size_px: int,
    max_width: int,
    *,
    align: str = "center",
    valign: str = "center",
    seed_extra: str = "",
) -> None:
    if not text.strip():
        return
    img = engine.render_line(text.strip(), size_px, max(40, max_width), seed_extra=seed_extra)
    if img.width > max_width and max_width > 20:
        scale = max_width / img.width
        img = img.resize((max_width, max(1, round(img.height * scale))), Image.Resampling.LANCZOS)
    px = x
    if align == "center":
        px = x - img.width // 2
    elif align == "right":
        px = x - img.width
    py = y
    if valign == "center":
        py = y - img.height // 2
    elif valign == "bottom":
        py = y - img.height
    px = max(0, min(page.width - img.width, px))
    py = max(0, min(page.height - img.height, py))
    page.alpha_composite(img, (px, py))


@dataclass
class ChartSeries:
    label: str = ""
    xs: list[float] = field(default_factory=list)
    ys: list[float] = field(default_factory=list)
    expr: str | None = None


@dataclass
class ChartSpec:
    kind: str = "line"  # line | scatter | bar | func
    title: str = ""
    xlabel: str = ""
    ylabel: str = ""
    grid: bool = True
    xlim: tuple[float, float] | None = None
    ylim: tuple[float, float] | None = None
    categories: list[str] = field(default_factory=list)
    series: list[ChartSeries] = field(default_factory=list)


def _parse_float_list(raw: str) -> list[float]:
    return [float(tok.strip()) for tok in re.split(r"[,;\s]+", raw.strip().strip("[]()")) if tok.strip()]


def parse_chart_spec(text: str) -> ChartSpec:
    spec = ChartSpec()
    shared_x: list[float] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        if ":" not in line:
            # Allow bare function expressions like "y = sin(x)"
            if "=" in line or any(fn in line for fn in ("sin(", "cos(", "x")):
                spec.kind = "func"
                spec.series.append(ChartSeries(label=line, expr=line))
            continue
        key, value = (part.strip() for part in line.split(":", 1))
        k = key.lower()
        if k == "type":
            v = value.lower()
            if v in {"line", "scatter", "bar", "func", "function"}:
                spec.kind = "func" if v == "function" else v
        elif k == "title":
            spec.title = value
        elif k in {"xlabel", "x_label"}:
            spec.xlabel = value
        elif k in {"ylabel", "y_label"}:
            spec.ylabel = value
        elif k == "grid":
            spec.grid = value.lower() not in {"false", "0", "no", "off"}
        elif k == "xlim":
            vals = _parse_float_list(value)
            if len(vals) == 2 and vals[1] > vals[0]:
                spec.xlim = (vals[0], vals[1])
        elif k == "ylim":
            vals = _parse_float_list(value)
            if len(vals) == 2 and vals[1] > vals[0]:
                spec.ylim = (vals[0], vals[1])
        elif k in {"x", "xs", "labels", "categories"}:
            tokens = [tok.strip() for tok in re.split(r"[,;]+", value.strip().strip("[]")) if tok.strip()]
            try:
                shared_x = [float(tok) for tok in tokens]
            except ValueError:
                spec.categories = tokens
                shared_x = [float(i) for i in range(len(tokens))]
        elif k in {"y", "ys", "values", "data"} or k.startswith("series"):
            label = ""
            payload = value
            if "|" in value:
                label, payload = (part.strip() for part in value.split("|", 1))
            ys = _parse_float_list(payload)
            xs = list(shared_x[:len(ys)]) if len(shared_x) >= len(ys) else [float(i) for i in range(len(ys))]
            spec.series.append(ChartSeries(label=label, xs=xs, ys=ys))
        elif k in {"func", "function", "f"}:
            label = value
            expr = value
            if "|" in value:
                label, expr = (part.strip() for part in value.split("|", 1))
            spec.kind = "func"
            spec.series.append(ChartSeries(label=label, expr=expr))

    if not spec.series:
        raise ValueError("Chart block has no plottable data or function.")

    # Sample function series
    if spec.kind == "func":
        x0, x1 = spec.xlim if spec.xlim is not None else (-3.14, 3.14)
        sample_xs = np.linspace(x0, x1, 140)
        for s in spec.series:
            if s.expr:
                xs: list[float] = []
                ys: list[float] = []
                for xv in sample_xs:
                    try:
                        yv = _safe_eval_math(s.expr, float(xv))
                        if math.isfinite(yv):
                            xs.append(float(xv))
                            ys.append(yv)
                    except Exception:
                        continue
                s.xs, s.ys = xs, ys
        if not any(len(s.xs) >= 2 for s in spec.series):
            raise ValueError("Function expression produced no finite points.")
    return spec


def _format_tick(val: float) -> str:
    if abs(val) < 1e-9:
        return "0"
    if abs(val - round(val)) < 1e-6 and abs(val) < 1e5:
        return str(int(round(val)))
    return f"{val:.2g}"


def render_sketch_chart(
    text: str,
    width_px: int,
    height_px: int,
    engine: HandwritingEngine,
    *,
    ink_color: str = "#17233b",
    base_font_px: int = 36,
    seed: int | str | None = 2026,
) -> Image.Image:
    """Render a hand-drawn line/scatter/bar/function chart as an RGBA PIL Image."""
    spec = parse_chart_spec(text)
    rng = _rng_for(seed, f"chart:{text[:80]}")
    canvas = np.zeros((height_px, width_px, 4), dtype=np.float32)

    ink_main = color(ink_color, 235)
    ink_soft = color(ink_color, 130)
    ink_grid = color(ink_color, 46)
    series_palette = [
        ink_main,
        (36, 92, 168, 225),
        (168, 56, 52, 225),
        (42, 128, 84, 225),
    ]
    stroke_w = max(1.6, base_font_px * 0.062)
    label_size = max(16, round(base_font_px * 0.72))
    title_size = max(18, round(base_font_px * 0.86))

    pad_left = max(56, round(width_px * 0.115))
    pad_right = max(32, round(width_px * 0.055))
    pad_top = max(44, round(height_px * (0.14 if spec.title else 0.08)))
    pad_bottom = max(50, round(height_px * (0.16 if spec.xlabel else 0.12)))
    plot_x0, plot_x1 = float(pad_left), float(width_px - pad_right)
    plot_y0, plot_y1 = float(pad_top), float(height_px - pad_bottom)
    plot_w = max(40.0, plot_x1 - plot_x0)
    plot_h = max(40.0, plot_y1 - plot_y0)

    all_xs = [x for s in spec.series for x in s.xs]
    all_ys = [y for s in spec.series for y in s.ys]
    x_min, x_max = spec.xlim if spec.xlim else (min(all_xs), max(all_xs))
    y_min, y_max = spec.ylim if spec.ylim else (min(all_ys), max(all_ys))
    if spec.kind == "bar":
        y_min = min(0.0, y_min)
        x_min = -0.6
        x_max = max(len(all_xs) - 0.4, 0.6)
    if abs(x_max - x_min) < 1e-9:
        x_min, x_max = x_min - 1.0, x_max + 1.0
    if abs(y_max - y_min) < 1e-9:
        y_min, y_max = y_min - 1.0, y_max + 1.0
    if spec.ylim is None:
        y_pad = (y_max - y_min) * 0.10
        y_min = 0.0 if y_min >= 0 else y_min - y_pad
        y_max = y_max + y_pad

    def map_x(val: float) -> float:
        return plot_x0 + ((val - x_min) / (x_max - x_min)) * plot_w

    def map_y(val: float) -> float:
        return plot_y1 - ((val - y_min) / (y_max - y_min)) * plot_h

    # 1. Soft ruler grid lines
    n_ticks = 5
    if spec.grid:
        for i in range(1, n_ticks):
            gy = plot_y1 - plot_h * (i / n_ticks)
            _draw_hand_polyline(canvas, [(plot_x0, gy), (plot_x1, gy)], ink_grid, max(1.0, stroke_w * 0.55), rng, wobble=0.55)
            if spec.kind != "bar":
                gx = plot_x0 + plot_w * (i / n_ticks)
                _draw_hand_polyline(canvas, [(gx, plot_y0), (gx, plot_y1)], ink_grid, max(1.0, stroke_w * 0.55), rng, wobble=0.55)

    # 2. Axes with hand-drawn arrows
    arrow_len = max(8.0, stroke_w * 4.2)
    _draw_hand_arrow(canvas, plot_x0, plot_y1, plot_x1 + arrow_len * 0.8, plot_y1, ink_main, stroke_w * 1.05, rng, head_len=arrow_len)
    _draw_hand_arrow(canvas, plot_x0, plot_y1, plot_x0, plot_y0 - arrow_len * 0.8, ink_main, stroke_w * 1.05, rng, head_len=arrow_len)

    # Zero axis for function curves when 0 is inside range
    if spec.kind == "func" and y_min < 0.0 < y_max:
        zy = map_y(0.0)
        _draw_hand_polyline(canvas, [(plot_x0, zy), (plot_x1, zy)], ink_soft, max(1.0, stroke_w * 0.65), rng, wobble=0.6)

    # 3. Series rendering
    for s_idx, series in enumerate(spec.series):
        s_color = series_palette[s_idx % len(series_palette)]
        if spec.kind == "bar":
            n_bars = max(1, len(series.ys))
            bar_w = (plot_w / max(n_bars + 0.5, 1.5)) * 0.56
            for i, yv in enumerate(series.ys):
                cx = map_x(series.xs[i] if i < len(series.xs) else float(i))
                top_y = map_y(yv)
                base_y = map_y(0.0)
                _draw_hand_rect(
                    canvas,
                    cx - bar_w / 2.0,
                    min(top_y, base_y),
                    cx + bar_w / 2.0,
                    max(top_y, base_y),
                    s_color,
                    stroke_w,
                    rng,
                    hatch=True,
                )
        elif spec.kind == "scatter":
            for xv, yv in zip(series.xs, series.ys):
                _draw_hand_circle(canvas, map_x(xv), map_y(yv), max(3.5, stroke_w * 2.0), s_color, stroke_w, rng)
        else:
            pts = [(map_x(xv), map_y(yv)) for xv, yv in zip(series.xs, series.ys)]
            _draw_hand_polyline(canvas, pts, s_color, stroke_w * 1.15, rng, wobble=0.85)
            if spec.kind == "line" and len(pts) <= 18:
                for px, py in pts:
                    _draw_hand_circle(canvas, px, py, max(3.0, stroke_w * 1.6), s_color, stroke_w * 0.9, rng)

    # 4. Tick marks on axes
    tick_len = max(4.0, stroke_w * 2.2)
    y_ticks: list[tuple[float, str]] = []
    for i in range(n_ticks + 1):
        val = y_min + (y_max - y_min) * (i / n_ticks)
        py = map_y(val)
        _draw_hand_polyline(canvas, [(plot_x0 - tick_len, py), (plot_x0, py)], ink_main, stroke_w * 0.85, rng, wobble=0.3)
        y_ticks.append((py, _format_tick(val)))

    x_ticks: list[tuple[float, str]] = []
    if spec.categories:
        for i, cat in enumerate(spec.categories):
            px = map_x(float(i))
            _draw_hand_polyline(canvas, [(px, plot_y1), (px, plot_y1 + tick_len)], ink_main, stroke_w * 0.85, rng, wobble=0.3)
            x_ticks.append((px, cat))
    else:
        for i in range(n_ticks + 1):
            val = x_min + (x_max - x_min) * (i / n_ticks)
            px = map_x(val)
            _draw_hand_polyline(canvas, [(px, plot_y1), (px, plot_y1 + tick_len)], ink_main, stroke_w * 0.85, rng, wobble=0.3)
            x_ticks.append((px, _format_tick(val)))

    page = Image.fromarray(np.clip(np.rint(canvas), 0, 255).astype(np.uint8), mode="RGBA")

    # 5. Handwritten ticks, axis titles, chart title, and legend
    for idx, (py, lbl) in enumerate(y_ticks):
        _paste_label(page, engine, lbl, int(plot_x0 - tick_len - 6), int(py), int(label_size * 0.88), pad_left - 12, align="right", seed_extra=f"yt:{idx}")
    for idx, (px, lbl) in enumerate(x_ticks):
        _paste_label(page, engine, lbl, int(px), int(plot_y1 + tick_len + label_size * 0.6), int(label_size * 0.88), int(plot_w / max(2, len(x_ticks))), align="center", seed_extra=f"xt:{idx}")

    if spec.title:
        _paste_label(page, engine, spec.title, width_px // 2, int(pad_top * 0.45), title_size, width_px - 32, align="center", seed_extra="title")
    if spec.xlabel:
        _paste_label(page, engine, spec.xlabel, int((plot_x0 + plot_x1) / 2), int(height_px - label_size * 0.65), label_size, int(plot_w), align="center", seed_extra="xlabel")
    if spec.ylabel:
        _paste_label(page, engine, spec.ylabel, int(plot_x0 + 8), int(plot_y0 - label_size * 0.7), label_size, int(plot_w * 0.5), align="left", seed_extra="ylabel")

    # Legend for multi-series charts
    labeled = [(i, s.label) for i, s in enumerate(spec.series) if s.label]
    if len(labeled) >= 2:
        leg_y = int(plot_y0 + 10)
        for idx, (s_idx, lbl) in enumerate(labeled):
            ly = leg_y + idx * int(label_size * 1.15)
            lx = int(plot_x1 - 12)
            _paste_label(page, engine, lbl, lx, ly, int(label_size * 0.85), int(plot_w * 0.42), align="right", valign="center", seed_extra=f"leg:{idx}")

    return page


@dataclass
class FlowNode:
    node_id: str
    label: str
    shape: str = "rect"  # rect | rounded | diamond


@dataclass
class FlowEdge:
    src: str
    dst: str
    label: str = ""


@dataclass
class FlowchartSpec:
    direction: str = "TD"  # TD | LR
    nodes: dict[str, FlowNode] = field(default_factory=dict)
    edges: list[FlowEdge] = field(default_factory=list)


_NODE_TOKEN_RE = re.compile(
    r"^(?P<id>[A-Za-z0-9_\u4e00-\u9fff]+)\s*(?:"
    r"\[(?P<rect>[^\]]+)\]"
    r"|\((?P<round>[^)]+)\)"
    r"|\{(?P<diamond>[^}]+)\}"
    r")?$"
)


def _register_node(nodes: dict[str, FlowNode], raw: str) -> str:
    token = raw.strip()
    m = _NODE_TOKEN_RE.match(token)
    if not m:
        node_id = token
        if node_id not in nodes:
            nodes[node_id] = FlowNode(node_id=node_id, label=node_id, shape="rect")
        return node_id
    node_id = m.group("id")
    if m.group("rect") is not None:
        nodes[node_id] = FlowNode(node_id=node_id, label=m.group("rect").strip(), shape="rect")
    elif m.group("round") is not None:
        nodes[node_id] = FlowNode(node_id=node_id, label=m.group("round").strip(), shape="rounded")
    elif m.group("diamond") is not None:
        nodes[node_id] = FlowNode(node_id=node_id, label=m.group("diamond").strip(), shape="diamond")
    elif node_id not in nodes:
        nodes[node_id] = FlowNode(node_id=node_id, label=node_id, shape="rect")
    return node_id


def parse_flowchart_spec(text: str) -> FlowchartSpec:
    spec = FlowchartSpec()
    edge_re = re.compile(r"(.+?)\s*(?:-->|->)\s*(?:\|([^|]+)\|\s*)?(.+)")
    for raw_line in text.splitlines():
        line = raw_line.strip().rstrip(";")
        if not line or line.startswith("%%") or line.startswith("#"):
            continue
        header_match = re.match(r"^(?:flowchart|graph)\s+(TD|TB|LR)$", line, flags=re.IGNORECASE)
        if header_match:
            d = header_match.group(1).upper()
            spec.direction = "LR" if d == "LR" else "TD"
            continue
        em = edge_re.match(line)
        if em:
            src_id = _register_node(spec.nodes, em.group(1))
            lbl = (em.group(2) or "").strip()
            dst_id = _register_node(spec.nodes, em.group(3))
            spec.edges.append(FlowEdge(src=src_id, dst=dst_id, label=lbl))
        else:
            _register_node(spec.nodes, line)
    if not spec.nodes:
        raise ValueError("Flowchart block has no nodes.")
    return spec


def _assign_layers(spec: FlowchartSpec) -> list[list[str]]:
    order = list(spec.nodes.keys())
    indeg = {nid: 0 for nid in order}
    adj: dict[str, list[str]] = {nid: [] for nid in order}
    for edge in spec.edges:
        if edge.src in adj and edge.dst in indeg and edge.src != edge.dst:
            adj[edge.src].append(edge.dst)
            indeg[edge.dst] += 1

    layer_of: dict[str, int] = {}
    q: deque[str] = deque([nid for nid in order if indeg[nid] == 0] or [order[0]])
    for nid in q:
        layer_of[nid] = 0
    while q:
        curr = q.popleft()
        for nxt in adj[curr]:
            cand = layer_of[curr] + 1
            if nxt not in layer_of or cand > layer_of[nxt]:
                layer_of[nxt] = min(cand, len(order))
                q.append(nxt)
    for nid in order:
        layer_of.setdefault(nid, 0)

    max_layer = max(layer_of.values(), default=0)
    layers: list[list[str]] = [[] for _ in range(max_layer + 1)]
    for nid in order:
        layers[layer_of[nid]].append(nid)
    return [layer for layer in layers if layer]


def render_sketch_flowchart(
    text: str,
    width_px: int,
    engine: HandwritingEngine,
    *,
    ink_color: str = "#17233b",
    base_font_px: int = 36,
    seed: int | str | None = 2026,
) -> Image.Image:
    """Render a hand-drawn flowchart as an RGBA PIL Image."""
    spec = parse_flowchart_spec(text)
    layers = _assign_layers(spec)
    rng = _rng_for(seed, f"flow:{text[:80]}")

    ink_main = color(ink_color, 235)
    stroke_w = max(1.6, base_font_px * 0.062)
    label_size = max(16, round(base_font_px * 0.78))
    pad = max(24, round(base_font_px * 0.75))

    n_layers = len(layers)
    max_in_layer = max(len(layer) for layer in layers)

    if spec.direction == "LR":
        col_w = (width_px - 2 * pad) / max(1, n_layers)
        box_w = min(col_w * 0.68, max(90.0, base_font_px * 5.2))
        box_h = max(48.0, base_font_px * 1.95)
        row_h = box_h * 1.65
        height_px = max(int(row_h * max_in_layer + 2 * pad), int(box_h * 2.2))
    else:
        col_w = (width_px - 2 * pad) / max(1, max_in_layer)
        box_w = min(col_w * 0.74, max(120.0, base_font_px * 6.5))
        box_h = max(48.0, base_font_px * 1.95)
        row_h = box_h * 1.85
        height_px = max(int(row_h * n_layers + 2 * pad), int(box_h * 2.2))

    canvas = np.zeros((height_px, width_px, 4), dtype=np.float32)
    rects: dict[str, tuple[float, float, float, float]] = {}

    for l_idx, layer in enumerate(layers):
        count = len(layer)
        for i_idx, nid in enumerate(layer):
            if spec.direction == "LR":
                cx = pad + col_w * (l_idx + 0.5)
                cy = (height_px / (count + 1)) * (i_idx + 1)
            else:
                cx = (width_px / (count + 1)) * (i_idx + 1)
                cy = pad + row_h * (l_idx + 0.5)
            x0, y0 = cx - box_w / 2.0, cy - box_h / 2.0
            x1, y1 = cx + box_w / 2.0, cy + box_h / 2.0
            rects[nid] = (x0, y0, x1, y1)
            node = spec.nodes[nid]
            if node.shape == "diamond":
                _draw_hand_diamond(canvas, x0, y0, x1, y1, ink_main, stroke_w, rng)
            else:
                _draw_hand_rect(canvas, x0, y0, x1, y1, ink_main, stroke_w, rng, rounded=(node.shape == "rounded"))

    arrow_len = max(9.0, stroke_w * 4.5)
    edge_labels: list[tuple[int, int, str, str]] = []
    for edge in spec.edges:
        if edge.src not in rects or edge.dst not in rects:
            continue
        sx0, sy0, sx1, sy1 = rects[edge.src]
        dx0, dy0, dx1, dy1 = rects[edge.dst]
        scx, scy = (sx0 + sx1) / 2.0, (sy0 + sy1) / 2.0
        dcx, dcy = (dx0 + dx1) / 2.0, (dy0 + dy1) / 2.0
        if spec.direction == "LR":
            p0 = (sx1 + 2, scy) if dcx >= scx else (sx0 - 2, scy)
            p1 = (dx0 - 2, dcy) if dcx >= scx else (dx1 + 2, dcy)
        else:
            p0 = (scx, sy1 + 2) if dcy >= sy1 else (scx, sy0 - 2)
            p1 = (dcx, dy0 - 2) if dcy >= sy1 else (dcx, dy1 + 2)
        _draw_hand_arrow(canvas, p0[0], p0[1], p1[0], p1[1], ink_main, stroke_w, rng, head_len=arrow_len)
        if edge.label:
            if spec.direction == "LR":
                edge_labels.append((int((p0[0] + p1[0]) / 2.0), int((p0[1] + p1[1]) / 2.0 - label_size * 0.72), edge.label, "center"))
            else:
                edge_labels.append((int((p0[0] + p1[0]) / 2.0 + 10), int((p0[1] + p1[1]) / 2.0), edge.label, "left"))

    page = Image.fromarray(np.clip(np.rint(canvas), 0, 255).astype(np.uint8), mode="RGBA")
    for idx, (nid, (x0, y0, x1, y1)) in enumerate(rects.items()):
        node = spec.nodes[nid]
        _paste_label(
            page,
            engine,
            node.label,
            int((x0 + x1) / 2.0),
            int((y0 + y1) / 2.0),
            label_size,
            int((x1 - x0) * 0.86),
            align="center",
            valign="center",
            seed_extra=f"fn:{idx}",
        )
    for idx, (lx, ly, lbl, l_align) in enumerate(edge_labels):
        _paste_label(
            page,
            engine,
            lbl,
            lx,
            ly,
            int(label_size * 0.82),
            int(box_w * 0.8),
            align=l_align,
            valign="center",
            seed_extra=f"fe:{idx}",
        )
    return page


def render_sketch_block(
    language: str,
    text: str,
    width_px: int,
    engine: HandwritingEngine,
    *,
    ink_color: str = "#17233b",
    base_font_px: int = 36,
    seed: int | str | None = 2026,
) -> Image.Image:
    lang = (language or "").strip().lower().split()[0]
    if lang in FLOWCHART_LANGUAGES:
        return render_sketch_flowchart(text, width_px, engine, ink_color=ink_color, base_font_px=base_font_px, seed=seed)
    chart_h = max(240, min(round(width_px * 0.62), round(base_font_px * 14.0)))
    return render_sketch_chart(text, width_px, chart_h, engine, ink_color=ink_color, base_font_px=base_font_px, seed=seed)
