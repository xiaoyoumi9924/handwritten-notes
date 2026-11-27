"""Lightweight physical paper, ink-bleed, and natural ambient-shadow simulation."""
from __future__ import annotations

import hashlib
import numpy as np
import cv2
from PIL import Image


PHOTO_SIMULATION_MODES = ("off", "scan", "photo")


def _page_rng(seed: int | str | None, page_index: int, salt: str) -> np.random.Generator:
    digest = hashlib.sha256(f"{seed!r}:{page_index}:{salt}".encode("utf-8")).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "big"))


def _doc_rng(seed: int | str | None, salt: str) -> np.random.Generator:
    digest = hashlib.sha256(f"{seed!r}:{salt}".encode("utf-8")).digest()
    return np.random.default_rng(int.from_bytes(digest[:8], "big"))


def _fine_paper_grain(height: int, width: int, rng: np.random.Generator) -> np.ndarray:
    """Micro-scale cellulose grain only (no blotchy coarse noise)."""
    fine = rng.normal(0.0, 1.0, (height, width)).astype(np.float32)
    fine = cv2.GaussianBlur(fine, (3, 3), 0.65)
    return 1.0 + 0.0038 * fine


def _apply_ink_absorption(rgb: np.ndarray, mode: str) -> np.ndarray:
    """Blend digital ink gently into paper fibers with subtle sub-pixel ink bleed."""
    work = rgb.astype(np.float32)
    luma = 0.299 * work[:, :, 0] + 0.587 * work[:, :, 1] + 0.114 * work[:, :, 2]
    paper_level = float(np.percentile(luma, 92))
    ink_strength = np.clip((paper_level - luma) / max(40.0, paper_level * 0.75), 0.0, 1.0)
    sigma = 0.36 if mode == "scan" else 0.45
    bled = cv2.GaussianBlur(work, (3, 3), sigma)
    blend = (0.22 if mode == "scan" else 0.30) * ink_strength[:, :, None]
    return work * (1.0 - blend) + bled * blend


def _build_natural_shadow_field(
    height: int,
    width: int,
    doc_rng: np.random.Generator,
    page_rng: np.random.Generator,
    mode: str,
) -> np.ndarray:
    """Build a smooth, asymmetric desk/window illumination & localized cast-shadow field.

    Computed at low resolution and smoothly upsampled so there is zero blotchy
    uniform noise across the page.
    """
    field_h = max(48, min(140, height // 16))
    field_w = max(36, min(100, width // 16))
    yy, xx = np.mgrid[0:field_h, 0:field_w].astype(np.float32)
    nx = (xx / max(1, field_w - 1)) * 2.0 - 1.0
    ny = (yy / max(1, field_h - 1)) * 2.0 - 1.0

    # 1. Off-center primary light source (window or desk lamp) shared across pages.
    # Place the light outside one upper/side edge so illumination falls off naturally across the sheet.
    light_angle = float(doc_rng.uniform(-0.85 * np.pi, -0.15 * np.pi)) + float(page_rng.normal(0.0, 0.10))
    light_dist = float(doc_rng.uniform(1.35, 1.85))
    lx = light_dist * float(np.cos(light_angle))
    ly = light_dist * float(np.sin(light_angle))
    dist_sq = (nx - lx) ** 2 + (ny - ly) ** 2
    falloff = 1.0 / (1.0 + 0.16 * dist_sq)
    # Normalize so the brightest region stays clean (~1.01) while the far side dims naturally.
    falloff = (falloff - float(falloff.min())) / max(1e-5, float(falloff.max() - falloff.min()))
    primary_span = 0.065 if mode == "scan" else 0.095
    luma_gain = 1.008 - primary_span * (1.0 - falloff)

    # 2. Localized asymmetric cast shadow (e.g. phone, hand, or nearby desk object)
    # encroaching softly from one edge/corner on the side opposite the primary light.
    shadow_angle = light_angle + np.pi + float(page_rng.uniform(-0.55, 0.55))
    sdx, sdy = float(np.cos(shadow_angle)), float(np.sin(shadow_angle))
    # Add a subtle curved edge to the cast shadow boundary so it doesn't look ruler-straight.
    perp = -nx * sdy + ny * sdx
    curve_offset = float(page_rng.uniform(-0.18, 0.18)) * (perp ** 2)
    proj = nx * sdx + ny * sdy + curve_offset
    # Threshold placed near the far edge/corner (0.35..0.85) so only a localized part of the page gets shaded.
    threshold = float(page_rng.uniform(0.32, 0.78))
    softness = float(page_rng.uniform(0.45, 0.75))
    shadow_mask = 1.0 / (1.0 + np.exp(-(proj - threshold) / softness))
    shadow_depth = float(page_rng.uniform(0.055, 0.090)) if mode == "scan" else float(page_rng.uniform(0.085, 0.130))
    luma_gain *= 1.0 - shadow_depth * shadow_mask

    # 3. One gentle page-scale curvature shading (single broad fold/arch, not tiled blotches).
    bend_angle = float(page_rng.uniform(0.0, np.pi))
    bend_coord = nx * float(np.cos(bend_angle)) + ny * float(np.sin(bend_angle))
    bend_phase = float(page_rng.uniform(-0.6, 0.6))
    bend_amp = 0.011 if mode == "scan" else 0.016
    luma_gain *= 1.0 + bend_amp * np.sin(1.35 * bend_coord + bend_phase)

    # 4. Subtle physical color temperature shift: slightly warmer in highlights, cooler in shadow.
    shadow_factor = np.clip((1.0 - luma_gain) / 0.14, 0.0, 1.0)
    r_gain = luma_gain * (1.004 - 0.008 * shadow_factor)
    g_gain = luma_gain * (1.001 - 0.002 * shadow_factor)
    b_gain = luma_gain * (0.996 + 0.010 * shadow_factor)
    color_gain = np.stack((r_gain, g_gain, b_gain), axis=2).astype(np.float32)

    return cv2.resize(color_gain, (width, height), interpolation=cv2.INTER_CUBIC)


def _apply_desk_perspective(rgb: np.ndarray, page_rng: np.random.Generator) -> np.ndarray:
    """Place the page onto a subtle matte desk backdrop with gentle handheld tilt."""
    height, width = rgb.shape[:2]
    pad_x = max(12, round(width * 0.022))
    pad_y = max(12, round(height * 0.018))
    out_w = width + 2 * pad_x
    out_h = height + 2 * pad_y

    base_tone = page_rng.uniform(202.0, 218.0)
    desk = np.empty((out_h, out_w, 3), dtype=np.float32)
    desk[:, :, 0] = base_tone + 3.0
    desk[:, :, 1] = base_tone
    desk[:, :, 2] = base_tone - 5.0
    desk_grain = cv2.resize(
        page_rng.normal(0.0, 2.2, (max(16, out_h // 12), max(16, out_w // 12))).astype(np.float32),
        (out_w, out_h),
        interpolation=cv2.INTER_CUBIC,
    )
    desk = np.clip(desk + desk_grain[:, :, None], 0.0, 255.0)

    src = np.array(
        [[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]],
        dtype=np.float32,
    )
    taper_top = float(page_rng.uniform(0.004, 0.013)) * width
    taper_side = float(page_rng.uniform(-0.005, 0.005)) * width
    skew_y = float(page_rng.uniform(-0.006, 0.006)) * height
    dst = np.array(
        [
            [pad_x + taper_top + taper_side, pad_y + max(0.0, skew_y)],
            [pad_x + width - 1 - taper_top + taper_side, pad_y + max(0.0, -skew_y)],
            [pad_x + width - 1 - taper_side, pad_y + height - 1 - max(0.0, skew_y)],
            [pad_x - taper_side, pad_y + height - 1 - max(0.0, -skew_y)],
        ],
        dtype=np.float32,
    )

    matrix = cv2.getPerspectiveTransform(src, dst)
    warped_page = cv2.warpPerspective(
        rgb,
        matrix,
        (out_w, out_h),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    )
    page_mask = np.full((height, width), 255, dtype=np.uint8)
    warped_mask = cv2.warpPerspective(
        page_mask,
        matrix,
        (out_w, out_h),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )

    shadow_shift_x = max(2, round(pad_x * 0.25))
    shadow_shift_y = max(2, round(pad_y * 0.30))
    shadow_mask = np.zeros_like(warped_mask)
    shadow_mask[shadow_shift_y:, shadow_shift_x:] = warped_mask[:-shadow_shift_y, :-shadow_shift_x]
    blur_k = max(5, (round(pad_x * 0.9) | 1))
    shadow_soft = cv2.GaussianBlur(shadow_mask.astype(np.float32) / 255.0, (blur_k, blur_k), 0)
    desk *= 1.0 - 0.24 * shadow_soft[:, :, None]

    alpha = (warped_mask.astype(np.float32) / 255.0)[:, :, None]
    composited = warped_page * alpha + desk * (1.0 - alpha)
    return cv2.resize(composited, (width, height), interpolation=cv2.INTER_AREA)


def simulate_photo_page(
    page: Image.Image,
    mode: str,
    *,
    seed: int | str | None = 2026,
    page_index: int = 0,
    is_photo_background: bool = False,
) -> Image.Image:
    """Apply reproducible physical paper/lighting realism to a rendered page."""
    if mode not in PHOTO_SIMULATION_MODES or mode == "off":
        return page
    had_alpha = page.mode == "RGBA"
    rgb = np.asarray(page.convert("RGB"), dtype=np.float32)
    doc_rng = _doc_rng(seed, "photo-doc")
    page_rng = _page_rng(seed, page_index, f"photo-{mode}")

    # 1. Subtle ink-to-paper absorption (always) and micro fiber grain (procedural paper only).
    work = _apply_ink_absorption(rgb, mode)
    if not is_photo_background:
        grain = _fine_paper_grain(work.shape[0], work.shape[1], page_rng)
        work = np.clip(work * grain[:, :, None], 0.0, 255.0)

    # 2. Natural asymmetric ambient lighting and soft localized cast shadow.
    lighting = _build_natural_shadow_field(work.shape[0], work.shape[1], doc_rng, page_rng, mode)
    work = np.clip(work * lighting, 0.0, 255.0)

    # 3. Handheld perspective + desk backdrop + fine sensor grain for photo mode.
    if mode == "photo":
        work = _apply_desk_perspective(work, page_rng)
        sensor_luma = page_rng.normal(0.0, 1.4, work.shape[:2]).astype(np.float32)
        work = np.clip(work + sensor_luma[:, :, None], 0.0, 255.0)
        work = cv2.GaussianBlur(work, (3, 3), 0.30)

    out = Image.fromarray(np.rint(work).astype(np.uint8), mode="RGB")
    return out.convert("RGBA") if had_alpha else out
