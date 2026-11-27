from __future__ import annotations

import argparse
import base64
import binascii
import io
import ipaddress
import json
import logging
import math
import mimetypes
import os
import re
import secrets
import shutil
import threading
import tempfile
import time
import webbrowser
import sys
import zipfile
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse, urlsplit

from PIL import Image, ImageColor

from .config import ReportConfig, config_from_dict, validate_layout_options
from .docx_importer import import_docx_bytes
from .docx_exporter import export_pages_as_docx
from .markdown_parser import parse_markdown
from .page_edits import apply_page_edits, comment_image, normalize_page_edits, save_pages_pdf
from .page_store import DiskPages
from .renderer import PROJECT_ROOT, ReportRenderer
from .scanner import MAX_SCAN_BYTES, ScanService, validate_scan_id
from .markdown_export import MarkdownExportService
from .web_schema import (  # noqa: F401 - re-exported for existing callers of web.py
    CONFIG_SECTIONS,
    INTERNAL_CONFIG_PATHS,
    STYLE_PRESETS,
    _DEFAULT_HANDWRITING,
    _config_paths,
    schema_paths,
)


STATIC_ROOT = Path(__file__).resolve().parent / "webui"
OUTPUT_ROOT = PROJECT_ROOT / "output" / "webui"
LOCAL_FONT_DIR = Path.home() / "妙笔工坊" / "fonts"
MAX_REQUEST_BYTES = 8 * 1024 * 1024
MAX_DOCX_BYTES = 5 * 1024 * 1024
MAX_SCAN_REQUEST_BYTES = (MAX_SCAN_BYTES * 4 // 3) + (256 * 1024)
MAX_HTTP_CONNECTIONS = 24
MAX_BACKGROUND_BYTES = 5 * 1024 * 1024
MAX_BACKGROUND_PIXELS = 40_000_000
CLIENT_ERRORS: tuple[type[BaseException], ...] = (TypeError, ValueError, KeyError, OSError)

logger = logging.getLogger(__name__)

# GET paths that serve a single bundled asset: path -> (project-relative file, content type, 404 message).
BUNDLED_FILES: dict[str, tuple[str, str, str]] = {
    "/paper/red-lined.png": ("background/提取的红线纸.png", "image/png", "横线纸背景不存在。"),
    "/paper/green-lined.png": ("background/提取的绿线纸.png", "image/png", "绿线纸背景不存在。"),
    "/handwriting-font.ttf": ("font/1_SDT.ttf", "font/ttf", "字体不存在。"),
}


@dataclass(frozen=True)
class PostRoute:
    """A JSON POST endpoint handled by ``Handler.<handler>(path)``.

    ``failure_message`` is the user-facing 500 message; ``None`` lets unexpected
    errors propagate (the connection is dropped) instead of being reported.
    """

    handler: str
    failure_message: str | None
    client_errors: tuple[type[BaseException], ...] = CLIENT_ERRORS
    client_fallback: str = ""


POST_ROUTES: dict[str, PostRoute] = {
    "/api/background/upload": PostRoute(
        "_post_background_upload",
        None,
        client_errors=(ValueError, TypeError, OSError, binascii.Error, Image.DecompressionBombError),
        client_fallback="背景图片无法读取。",
    ),
    "/api/scan/upload": PostRoute("_post_scan_upload", "图片扫描失败，请检查图片后重试。"),
    "/api/scan/process": PostRoute("_post_scan_process", "图片增强失败，请调整扫描选项后重试。"),
    "/api/scan/filter-preview": PostRoute("_post_scan_process", "图片增强失败，请调整扫描选项后重试。"),
    "/api/scan/restore-preview": PostRoute("_post_scan_restore_preview", "恢复预览失败，请稍后重试。"),
    "/api/scan/export": PostRoute("_post_scan_export", "扫描文件导出失败，请稍后重试。"),
    "/api/import-docx": PostRoute("_post_import_docx", "Word 文档导入失败，请确认文件没有损坏。"),
    "/api/edit": PostRoute("_post_edit", "页面编辑失败，请重新生成手稿后重试。"),
    "/api/render": PostRoute("_post_render", "生成失败，请检查内容、字体和背景配置。"),
    "/api/history": PostRoute("_post_history_add", "导出记录保存失败，请稍后重试。"),
    "/api/history/delete": PostRoute("_post_history_delete", "删除导出记录失败，请稍后重试。"),
    "/api/markdown/export": PostRoute("_post_markdown_export", "Markdown 文档导出失败，请检查内容后重试。"),
}


class LimitedHTTPServer(ThreadingHTTPServer):
    """Bound the number of request threads, including slow clients."""

    def __init__(self, *args: Any, max_connections: int = MAX_HTTP_CONNECTIONS, **kwargs: Any):
        if max_connections < 1:
            raise ValueError("并发连接数必须大于 0。")
        self._connection_slots = threading.BoundedSemaphore(max_connections)
        super().__init__(*args, **kwargs)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._connection_slots.acquire(blocking=False):
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._connection_slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_slots.release()


def available_assets() -> dict[str, list[dict[str, str]]]:
    fonts = []
    seen_fonts: set[Path] = set()
    for root, directory in ((Path.cwd(), Path.cwd() / "font"), (PROJECT_ROOT, PROJECT_ROOT / "font"),
                            (PROJECT_ROOT, LOCAL_FONT_DIR)):
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*")):
            resolved = path.resolve()
            if not path.is_file() or path.suffix.lower() not in {".ttf", ".otf", ".ttc"} or resolved in seen_fonts:
                continue
            seen_fonts.add(resolved)
            try:
                value = path.relative_to(root).as_posix()
            except ValueError:
                value = str(resolved)
            fonts.append({"label": path.name, "value": value})

    backgrounds = []
    candidates = list((PROJECT_ROOT / "background").glob("*"))
    candidates.extend(path for path in PROJECT_ROOT.iterdir() if path.is_file())
    for path in sorted(set(candidates)):
        if path.suffix.lower() in {".pdf", ".png", ".jpg", ".jpeg", ".webp", ".bmp"}:
            backgrounds.append({"label": path.name, "value": path.relative_to(PROJECT_ROOT).as_posix()})
    return {"fonts": fonts, "backgrounds": backgrounds}


def available_examples() -> list[dict[str, str]]:
    examples = []
    for path in sorted((PROJECT_ROOT / "examples").glob("*.md")):
        examples.append({"label": path.stem, "value": path.name})
    return examples


def _font_presets() -> dict[str, dict[str, Any]]:
    presets = {name: dict(values) for name, values in STYLE_PRESETS.items()}
    path = PROJECT_ROOT / "configs" / "personal_v6_test.json"
    if path.is_file() and (PROJECT_ROOT / "font_library/personal_v6/trajectories.zip").is_file():
        handwriting = json.loads(path.read_text(encoding="utf-8"))["handwriting"]
        presets["personal_v6"] = {f"handwriting.{key}": value for key, value in handwriting.items()}
        for key in handwriting:
            presets["formal"].setdefault(f"handwriting.{key}", getattr(_DEFAULT_HANDWRITING, key))
    font_path = "font/AnJingChenYingBiXingShu-2.ttf"
    if (PROJECT_ROOT / font_path).is_file():
        # Each font preset owns these fields so switching away restores the
        # appropriate renderer instead of inheriting a previous font's settings.
        font_fields = {
            "font_path": font_path,
            "latin_font_path": "font/Latin-Caveat-Regular.ttf",
            "math_font_path": "font/Latin-Caveat-Regular.ttf",
            "math_wrap_long": True,
            "math_match_body_ink": True,
            "math_character_rotation_deg": 1.3,
            "math_font_pt": 20.0,
            "math_display_left_aligned": True,
            "math_inline_scale": 1.15,
            "math_stroke_weight_scale": 1.0,
            "math_jitter_scale": 0.55,
            "fallback_font_path": None,
            "sdt_trajectory_enabled": False,
            "sdt_trajectory_path": None,
            "reference_glyph_path": None,
            "uniform_ink_enabled": True,
            "uniform_table_ink": True,
            "handwritten_digit_one": True,
            "handwritten_punctuation": True,
            "preserve_chinese_punctuation": True,
            "correction_probability": 0.0,
        }
        presets["anjingchen"] = {
            **{key: getattr(_DEFAULT_HANDWRITING, key.split(".", 1)[1])
               for key in presets.get("personal_v6", {})},
            **STYLE_PRESETS["formal"],
            **{f"handwriting.{key}": value for key, value in font_fields.items()},
        }
        for name in ("formal", "personal_v6"):
            if name in presets:
                for key in font_fields:
                    presets[name].setdefault(f"handwriting.{key}", getattr(_DEFAULT_HANDWRITING, key))
    shaohua_path = "font/PingFangShaoHuaTi-2.ttf"
    if (PROJECT_ROOT / shaohua_path).is_file():
        # Start from a complete font preset so switching fonts also resets
        # formula and trajectory settings inherited from the previous choice.
        fields = dict(presets.get("anjingchen", presets["formal"]))
        fields.update({
            "handwriting.font_path": shaohua_path,
            "handwriting.latin_font_path": "font/Latin-Caveat-Regular.ttf",
            "handwriting.math_font_path": "font/Latin-Caveat-Regular.ttf",
            "handwriting.math_wrap_long": True,
            "handwriting.math_match_body_ink": False,
            "handwriting.math_character_rotation_deg": 0.0,
            "handwriting.math_font_pt": 18.0,
            "handwriting.math_display_left_aligned": False,
            "handwriting.math_inline_scale": 1.1,
            "handwriting.math_stroke_weight_scale": 1.0,
            "handwriting.fallback_font_path": None,
            "handwriting.sdt_trajectory_enabled": False,
            "handwriting.sdt_trajectory_path": None,
            "handwriting.reference_glyph_path": None,
            "handwriting.uniform_ink_enabled": True,
            "handwriting.handwritten_digit_one": True,
            "handwriting.legible_decimal_point": True,
            "handwriting.uniform_table_ink": True,
            "handwriting.ink_density_jitter": 0.0,
            "handwriting.dry_brush_probability": 0.0,
            "handwriting.stroke_weight_variation_sigma_ratio": 0.0,
            "handwriting.handwritten_punctuation": False,
            "handwriting.preserve_chinese_punctuation": True,
        })
        presets["shaohua"] = fields
        for name, preset in presets.items():
            if name != "shaohua":
                for key in fields:
                    preset.setdefault(key, getattr(_DEFAULT_HANDWRITING, key.split(".", 1)[1]))
    for preset_name, english_path in (("caveat", "font/Latin-Caveat-Regular.ttf"),
                                      ("kalam", "font/Latin-Kalam-Regular.ttf")):
        if not (PROJECT_ROOT / english_path).is_file():
            continue
        # An English-first preset uses the same face for body and math, with
        # a bundled CJK font available when mixed-language text is supplied.
        fields = dict(presets.get("shaohua", presets.get("anjingchen", presets["formal"])))
        fields.update({
            "handwriting.font_path": english_path,
            "handwriting.latin_font_path": english_path,
            "handwriting.math_font_path": english_path,
            "handwriting.fallback_font_path": "font/1_SDT.ttf",
            "handwriting.latin_upright_correction_deg": 0.0,
            "handwriting.sdt_trajectory_enabled": False,
            "handwriting.sdt_trajectory_path": None,
            "handwriting.reference_glyph_path": None,
            "handwriting.uniform_ink_enabled": False,
            "handwriting.uniform_table_ink": True,
            "handwriting.handwritten_digit_one": True,
            "handwriting.latin_word_corrections": True,
            "handwriting.legible_decimal_point": True,
            "handwriting.handwritten_punctuation": False,
            "handwriting.preserve_chinese_punctuation": True,
            "handwriting.second_layer_enabled": False,
            "handwriting.correction_probability": 0.0,
            "handwriting.math_wrap_long": True,
            "handwriting.math_match_body_ink": True,
            "handwriting.math_character_rotation_deg": 0.0,
            "handwriting.math_font_pt": 18.0,
            "handwriting.math_display_left_aligned": False,
            "handwriting.math_inline_scale": 1.1,
            "handwriting.math_stroke_weight_scale": 1.0,
        })
        if preset_name == "caveat":
            fields["handwriting.math_stroke_weight_scale"] = 1.25
        presets[preset_name] = fields
        for name, preset in presets.items():
            if name != preset_name:
                for key in fields:
                    preset.setdefault(key, getattr(_DEFAULT_HANDWRITING, key.split(".", 1)[1]))
    return presets


def build_bootstrap() -> dict[str, Any]:
    return {
        "scanCapabilities": {"invert": True},
        "config": asdict(ReportConfig()),
        "sections": CONFIG_SECTIONS,
        "presets": _font_presets(),
        "assets": available_assets(),
        "examples": available_examples(),
    }


def validate_config(config: ReportConfig) -> None:
    validate_layout_options(config)
    if not 0.0 <= config.handwriting.latin_upright_correction_deg <= 10.0:
        raise ValueError("英文倾斜回正必须在 0 到 10 度之间。")
    if not 0.0 <= config.handwriting.cjk_latin_spacing_em <= 0.25:
        raise ValueError("中英文衔接留白必须在 0 到 0.25 em 之间。")
    if not 4.0 <= config.handwriting.sdt_stroke_width <= 32.0:
        raise ValueError("SDT 统一笔画粗细必须在 4 到 32 之间。")
    if not 1 <= config.handwriting.sdt_supersample <= 8:
        raise ValueError("SDT 抗锯齿采样必须在 1 到 8 之间。")
    if not 0.25 <= config.handwriting.stroke_weight_base_scale <= 3.0:
        raise ValueError("基础字重倍率必须在 0.25 到 3.0 之间。")
    if not 0.0 <= config.handwriting.stroke_weight_variation_sigma_ratio <= 0.1:
        raise ValueError("整体粗细扰动 σ 必须在 0 到 0.1 em 之间。")
    if not 0.0 <= config.handwriting.math_perturb_y_sigma_ratio <= 0.25:
        raise ValueError("公式字符垂直偏移 σ 必须在 0 到 0.25 em 之间。")
    if not 0.0 <= config.handwriting.math_jitter_scale <= 1.0:
        raise ValueError("公式扰动强度必须在 0 到 1 之间。")
    if not 72 <= config.page.dpi <= 1200:
        raise ValueError("DPI 必须在 72 到 1200 之间。")
    if config.page.width_mm <= 0 or config.page.height_mm <= 0:
        raise ValueError("页面宽高必须大于 0。")
    if config.page.margin_left_mm + config.page.margin_right_mm >= config.page.width_mm:
        raise ValueError("左右边距之和不能超过页面宽度。")
    if config.page.margin_top_mm + config.page.margin_bottom_mm >= config.page.height_mm:
        raise ValueError("上下边距之和不能超过页面高度。")
    if config.background.style not in {"plain", "lined", "grid", "dot", "image"}:
        raise ValueError("不支持的背景样式。")
    if config.background.photo_simulation not in {"off", "scan", "photo"}:
        raise ValueError("不支持的实拍质感模式。")
    for value in (
        config.background.paper_color,
        config.background.line_color,
        config.background.margin_line_color,
        config.handwriting.ink_color,
    ):
        ImageColor.getrgb(value)
    for path in _config_paths(config):
        section_name, field_name = path.split(".", 1)
        value = getattr(getattr(config, section_name), field_name)
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"参数 {path} 不是有限数值。")


class RenderBusyError(RuntimeError):
    pass


def _save_page_images(pages: list[Image.Image], output: Path, *, page_pngs: list[bytes] | None = None) -> Path:
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for index, page in enumerate(pages, start=1):
            name = f"handwritten-page-{index:03d}.png"
            if page_pngs is None:
                with archive.open(zipfile.ZipInfo(name), "w") as target, page.convert("RGB") as rgb:
                    rgb.save(target, format="PNG", compress_level=3)
            else:
                archive.writestr(name, page_pngs[index - 1], compress_type=zipfile.ZIP_STORED)
    return output


def _formula_warnings(markdown: str, warning: dict[str, str]) -> list[dict[str, Any]]:
    formula = warning["formula"]
    error = warning["error"]
    target = formula.strip()
    positions: list[int] = []
    if target:
        offset = 0
        while (position := markdown.find(target, offset)) >= 0:
            positions.append(position)
            offset = position + len(target)
    lines = list(dict.fromkeys(markdown.count("\n", 0, position) + 1 for position in positions)) or [None]
    unsupported = re.match(r"Unsupported command: (\\[A-Za-z]+)", error)
    if unsupported:
        detail = f"公式不支持命令 {unsupported.group(1)}"
    else:
        detail = f"公式无法完整渲染：{error}"
    return [
        {
            "line": line,
            "formula": formula,
            "message": f"第 {line} 行{detail}。" if line is not None else f"{detail}。",
        }
        for line in lines
    ]


class RenderService:
    def __init__(self, output_root: Path = OUTPUT_ROOT):
        self.output_root = output_root
        self.lock = threading.Lock()

    def render(self, markdown: str, config_data: dict[str, Any]) -> dict[str, Any]:
        if not self.lock.acquire(blocking=False):
            raise RenderBusyError("已有文档正在生成，请稍候。")
        created_job_root = None
        page_temp = None
        try:
            config = config_from_dict(config_data)
            validate_config(config)
            blocks = parse_markdown(markdown)
            page_temp = tempfile.TemporaryDirectory(prefix="miaobi-pages-")
            renderer = ReportRenderer(config, base_dir=PROJECT_ROOT, page_store_dir=Path(page_temp.name))
            pages = renderer.render(blocks)
            warnings = [
                item
                for warning in renderer.warnings
                for item in _formula_warnings(markdown, warning)
            ]

            job_id = secrets.token_hex(8)
            job_root = self.output_root / job_id
            job_root.mkdir(parents=True, exist_ok=False)
            created_job_root = job_root
            image_path = _save_page_images(pages, job_root / "handwritten-pages.zip")
            pdf_path = renderer.save_pdf(job_root / "markdown-to-handwrite.pdf", page_png_archive=image_path)
            docx_path = export_pages_as_docx(
                pages,
                job_root / "markdown-to-handwrite.docx",
                config.page.width_mm,
                config.page.height_mm,
                page_png_archive=image_path,
            )
            (job_root / "metadata.json").write_text(
                json.dumps({
                    "page_width_mm": config.page.width_mm,
                    "page_height_mm": config.page.height_mm,
                    "page_count": len(pages),
                    "paper_color": config.background.paper_color,
                    "handwriting": asdict(config.handwriting),
                }, ensure_ascii=False),
                encoding="utf-8",
            )
            preview_urls = []
            for index, page in enumerate(pages, start=1):
                preview = page.convert("RGB")
                preview.thumbnail((1280, 1810), resample=Image.Resampling.LANCZOS)
                preview_name = f"page-{index}.webp"
                preview.save(job_root / preview_name, "WEBP", quality=90, method=4)
                preview_urls.append(f"/output/{job_id}/{preview_name}")
            return {
                "jobId": job_id,
                "pageCount": len(pages),
                "pages": preview_urls,
                "pdf": f"/output/{job_id}/{pdf_path.name}",
                "docx": f"/output/{job_id}/{docx_path.name}",
                "image": f"/output/{job_id}/{image_path.name}",
                "warnings": warnings,
            }
        except Exception:
            if created_job_root is not None:
                shutil.rmtree(created_job_root, ignore_errors=True)
            raise
        finally:
            try:
                if page_temp is not None:
                    page_temp.cleanup()
            finally:
                self.lock.release()

    def edit_pages(self, job_id: str, edit_data: Any) -> dict[str, Any]:
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{16}", job_id):
            raise ValueError("手稿任务不存在，请重新生成页面。")
        if not self.lock.acquire(blocking=False):
            raise RenderBusyError("已有文档正在生成，请稍候。")
        page_temp = None
        try:
            job_root = _safe_child(self.output_root, job_id)
            if job_root is None or not job_root.is_dir():
                raise ValueError("手稿任务不存在，请重新生成页面。")
            metadata_path = job_root / "metadata.json"
            source_docx = job_root / "markdown-to-handwrite.docx"
            if not metadata_path.is_file() or not source_docx.is_file():
                raise ValueError("手稿原始页面不存在，请重新生成页面。")
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            page_count = int(metadata["page_count"])
            edits = normalize_page_edits(edit_data, page_count)

            edit_config = config_from_dict({"handwriting": metadata.get("handwriting", {})})
            handwriting = edit_config.handwriting
            page_temp = tempfile.TemporaryDirectory(prefix="miaobi-edits-")
            pages = DiskPages(Path(page_temp.name))
            revision = secrets.token_hex(4)
            page_urls = []
            export_page_urls = []
            comment_images = []
            with zipfile.ZipFile(source_docx) as package:
                for index, item in enumerate(edits, start=1):
                    try:
                        with package.open(f"word/media/page-{index}.png") as image:
                            source = Image.open(image).convert("RGB")
                    except (KeyError, OSError, zipfile.BadZipFile) as error:
                        raise ValueError("手稿原始页面无法读取，请重新生成页面。") from error
                    page = apply_page_edits(source, item, handwriting)
                    preview = apply_page_edits(source, {**item, "marks": []}, handwriting)
                    preview.thumbnail((1280, 1810), resample=Image.Resampling.LANCZOS)
                    preview_name = f"page-{index}-preview.webp"
                    preview.save(job_root / preview_name, "WEBP", quality=90, method=4)
                    page_urls.append(f"/output/{job_id}/{preview_name}?v={revision}")
                    export_preview = page.copy()
                    export_preview.thumbnail((1280, 1810), resample=Image.Resampling.LANCZOS)
                    export_name = f"page-{index}-export.webp"
                    export_preview.save(job_root / export_name, "WEBP", quality=90, method=4)
                    export_page_urls.append(f"/output/{job_id}/{export_name}?v={revision}")
                    entries = {}
                    for mark_index, mark in enumerate(item["marks"]):
                        if mark["kind"] == "comment":
                            bitmap = comment_image(source, mark, handwriting)
                            buffer = io.BytesIO()
                            bitmap.save(buffer, format="PNG")
                            entries[str(mark_index)] = {
                                "url": "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii"),
                                "width": bitmap.width / source.width, "height": bitmap.height / source.height,
                            }
                    comment_images.append(entries)
                    pages.append(page)
                    pages.spill()
                    source.close()
                    preview.close()
                    export_preview.close()
            width_mm = float(metadata["page_width_mm"])
            height_mm = float(metadata["page_height_mm"])
            image_path = _save_page_images(pages, job_root / "handwritten-pages.zip")
            pdf_path = save_pages_pdf(pages, job_root / "markdown-to-handwrite.pdf", width_mm, height_mm,
                                      page_png_archive=image_path)
            is_edited = any(item["rotation"] or item["crop"] is not None or item["marks"] for item in edits)
            edited_docx = job_root / "markdown-to-handwrite-edited.docx"
            if is_edited:
                docx_path = export_pages_as_docx(pages, edited_docx, width_mm, height_mm, page_png_archive=image_path)
            else:
                # Keep any previously exported edited DOCX on disk so earlier history links stay valid.
                docx_path = source_docx
            return {
                "jobId": job_id,
                "pageCount": page_count,
                "commentImages": comment_images,
                "pages": page_urls,
                "exportPages": export_page_urls,
                "pdf": f"/output/{job_id}/{pdf_path.name}?v={revision}",
                "docx": f"/output/{job_id}/{docx_path.name}?v={revision}",
                "image": f"/output/{job_id}/{image_path.name}?v={revision}",
            }
        finally:
            try:
                if page_temp is not None:
                    page_temp.cleanup()
            finally:
                self.lock.release()


def _safe_child(root: Path, relative: str) -> Path | None:
    try:
        candidate = (root / relative).resolve()
        candidate.relative_to(root.resolve())
        return candidate
    except (OSError, ValueError):
        return None


MAX_HISTORY_RECORDS = 500


class ExportHistoryStore:
    """Thread-safe persistent export history stored alongside generated outputs."""

    def __init__(self, output_root: Path = OUTPUT_ROOT):
        self.output_root = output_root
        self.store_path = output_root / "export-history.json"
        self.lock = threading.Lock()

    def _read_unlocked(self) -> list[dict[str, Any]]:
        if not self.store_path.is_file():
            return []
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(data, list):
            return []
        return [item for item in data if isinstance(item, dict)]

    def _write_unlocked(self, records: list[dict[str, Any]]) -> None:
        self.output_root.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.output_root,
                prefix=".export-history-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temporary = Path(handle.name)
                json.dump(records, handle, ensure_ascii=False, indent=2)
            os.replace(temporary, self.store_path)
            temporary = None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _output_file_for_url(self, url: str) -> Path | None:
        if not isinstance(url, str):
            return None
        parsed = urlsplit(url)
        if parsed.scheme or parsed.netloc or not parsed.path.startswith("/output/"):
            return None
        relative = unquote(parsed.path.removeprefix("/output/"))
        if not relative:
            return None
        return _safe_child(self.output_root, relative)

    def _with_availability(self, record: dict[str, Any]) -> dict[str, Any]:
        target = self._output_file_for_url(record.get("url", ""))
        return {**record, "available": bool(target is not None and target.is_file())}

    def list_records(self) -> list[dict[str, Any]]:
        with self.lock:
            records = self._read_unlocked()
        return [self._with_availability(item) for item in records]

    def add_record(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("导出文件名不能为空。")
        clean_name = Path(name.strip()).name[:200]
        if not clean_name:
            raise ValueError("导出文件名无效。")

        url = payload.get("url")
        if not isinstance(url, str) or self._output_file_for_url(url) is None:
            raise ValueError("导出文件地址无效。")

        source = payload.get("source")
        if source not in {"text", "scan", "markdown"}:
            raise ValueError("导出记录来源无效。")

        raw_pages = payload.get("pages", 1)
        if isinstance(raw_pages, bool) or not isinstance(raw_pages, int) or raw_pages < 1 or raw_pages > 10000:
            raise ValueError("导出页数无效。")

        raw_time = payload.get("time")
        if raw_time is None:
            timestamp = int(time.time() * 1000)
        elif isinstance(raw_time, bool) or not isinstance(raw_time, (int, float)) or not math.isfinite(raw_time) or raw_time < 0:
            raise ValueError("导出时间无效。")
        else:
            timestamp = int(raw_time)

        raw_id = payload.get("id")
        if isinstance(raw_id, str) and raw_id.strip() and len(raw_id.strip()) <= 64:
            record_id = raw_id.strip()
        else:
            record_id = f"{timestamp}-{secrets.token_hex(6)}"

        record = {
            "id": record_id,
            "name": clean_name,
            "url": url,
            "source": source,
            "pages": raw_pages,
            "time": timestamp,
        }
        with self.lock:
            records = self._read_unlocked()
            if not any(item.get("id") == record_id for item in records):
                records.insert(0, record)
                records.sort(key=lambda item: item.get("time", 0), reverse=True)
                del records[MAX_HISTORY_RECORDS:]
                self._write_unlocked(records)
        return self._with_availability(record)

    def delete_record(self, record_id: Any) -> bool:
        if not isinstance(record_id, str) or not record_id.strip():
            raise ValueError("导出记录编号无效。")
        target_id = record_id.strip()
        with self.lock:
            records = self._read_unlocked()
            filtered = [item for item in records if item.get("id") != target_id]
            deleted = len(filtered) != len(records)
            if deleted:
                self._write_unlocked(filtered)
        return deleted


class WebApp:
    def __init__(self, output_root: Path = OUTPUT_ROOT):
        self.csrf_token = secrets.token_urlsafe(32)
        self.render_service = RenderService(output_root)
        self.scan_service = ScanService(output_root / "scans")
        self.markdown_export_service = MarkdownExportService(output_root)
        self.history_store = ExportHistoryStore(output_root)

    def handler_class(self) -> type[BaseHTTPRequestHandler]:
        app = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "HandwrittenReport/0.2"

            def setup(self) -> None:
                super().setup()
                self.connection.settimeout(30)

            def do_GET(self) -> None:  # noqa: N802
                if not self._valid_request():
                    return
                parsed = urlparse(self.path)
                path = unquote(parsed.path)
                if path == "/api/health":
                    self._send_json({"status": "ok"})
                elif path == "/api/bootstrap":
                    self._send_json({**build_bootstrap(), "csrfToken": app.csrf_token})
                elif path == "/api/history":
                    self._send_json({"records": app.history_store.list_records()})
                elif path.startswith("/api/examples/"):
                    self._serve_example(path.removeprefix("/api/examples/"))
                elif path.startswith("/output/"):
                    self._serve_output(path.removeprefix("/output/"))
                elif path in BUNDLED_FILES:
                    relative, content_type, missing_message = BUNDLED_FILES[path]
                    bundled = PROJECT_ROOT / relative
                    if bundled.is_file():
                        self._send_bytes(bundled.read_bytes(), content_type)
                    else:
                        self._send_json({"error": missing_message}, HTTPStatus.NOT_FOUND)
                else:
                    self._serve_static("index.html" if path in {"/", ""} else path.lstrip("/"))

            def do_POST(self) -> None:  # noqa: N802
                if not self._valid_request():
                    return
                token = self.headers.get("X-Miaobi-Token", "")
                if not token.isascii() or not secrets.compare_digest(token, app.csrf_token):
                    self._send_json({"error": "会话已过期，请刷新页面。"}, HTTPStatus.FORBIDDEN)
                    return
                if self.headers.get_content_type() != "application/json":
                    self._send_json({"error": "请求必须使用 JSON 格式。"}, HTTPStatus.UNSUPPORTED_MEDIA_TYPE)
                    return
                path = urlparse(self.path).path
                route = POST_ROUTES.get(path)
                if route is None:
                    self._send_json({"error": "接口不存在。"}, HTTPStatus.NOT_FOUND)
                    return
                handler = getattr(self, route.handler)
                try:
                    self._send_json(handler(path))
                except RenderBusyError as error:
                    self._send_json({"error": str(error)}, HTTPStatus.CONFLICT)
                except route.client_errors as error:
                    self._send_json({"error": str(error) or route.client_fallback}, HTTPStatus.BAD_REQUEST)
                except Exception as error:  # pragma: no cover - final HTTP boundary
                    if route.failure_message is None:
                        raise
                    logger.exception("POST %s failed: %s", path, error)
                    self._send_json({"error": route.failure_message}, HTTPStatus.INTERNAL_SERVER_ERROR)

            # ---- POST handlers: each returns the JSON payload for a successful request.

            def _decode_base64(self, encoded: str, message: str) -> bytes:
                try:
                    return base64.b64decode(encoded, validate=True)
                except (binascii.Error, ValueError) as error:
                    raise ValueError(message) from error

            def _post_background_upload(self, _path: str) -> dict[str, Any]:
                payload = self._read_json()
                encoded = payload.get("data")
                if not isinstance(encoded, str) or not encoded:
                    raise ValueError("请选择背景图片。")
                data = base64.b64decode(encoded, validate=True)
                if len(data) > MAX_BACKGROUND_BYTES:
                    raise ValueError("背景图片不能超过 5 MB。")
                with Image.open(io.BytesIO(data)) as source:
                    if source.format not in {"PNG", "JPEG", "WEBP"} or source.width * source.height > MAX_BACKGROUND_PIXELS:
                        raise ValueError("请选择不超过 4000 万像素的 PNG、JPG 或 WebP 图片。")
                    image = source.convert("RGBA")
                    canvas_image = Image.new("RGBA", image.size, "white")
                    canvas_image.alpha_composite(image)
                    folder = app.render_service.output_root / "backgrounds"
                    folder.mkdir(parents=True, exist_ok=True)
                    target = folder / f"{secrets.token_hex(12)}.png"
                    canvas_image.convert("RGB").save(target, "PNG")
                return {"path": str(target.resolve()), "url": f"/output/backgrounds/{target.name}"}

            def _post_scan_upload(self, _path: str) -> dict[str, Any]:
                payload = self._read_json(MAX_SCAN_REQUEST_BYTES)
                filename = payload.get("filename", "")
                encoded = payload.get("data", "")
                if not isinstance(filename, str) or not isinstance(encoded, str) or not encoded:
                    raise ValueError("没有收到图片内容。")
                image_data = self._decode_base64(encoded, "图片数据无法读取。")
                if len(image_data) > MAX_SCAN_BYTES:
                    raise ValueError("单张图片不能超过 18 MB。")
                return app.scan_service.upload(filename, image_data)

            def _post_scan_process(self, path: str) -> dict[str, Any]:
                payload = self._read_json()
                scan_id = validate_scan_id(payload.get("scanId", ""))
                options = {
                    "mode": payload.get("mode", "smart"),
                    "orientation": payload.get("orientation", "auto"),
                    "rotation": payload.get("rotation", 0),
                    "crop": payload.get("crop"),
                    "corners": payload.get("corners"),
                }
                if path == "/api/scan/filter-preview":
                    return app.scan_service.filter_preview(scan_id, options)
                return app.scan_service.process(scan_id, options)

            def _post_scan_restore_preview(self, _path: str) -> dict[str, Any]:
                payload = self._read_json()
                return app.scan_service.restoration_preview(payload.get("scanId", ""), payload.get("marks", []))

            def _post_scan_export(self, _path: str) -> dict[str, Any]:
                payload = self._read_json()
                return app.scan_service.export(payload.get("scanIds"), payload.get("format", "pdf"), payload.get("edits"))

            def _post_import_docx(self, _path: str) -> dict[str, Any]:
                payload = self._read_json()
                filename = payload.get("filename", "")
                encoded = payload.get("data", "")
                if not isinstance(filename, str) or not filename.lower().endswith(".docx"):
                    raise ValueError("请选择 DOCX 格式的 Word 文档。")
                if not isinstance(encoded, str) or not encoded:
                    raise ValueError("没有收到 DOCX 文件内容。")
                data = self._decode_base64(encoded, "DOCX 文件数据无法读取。")
                if len(data) > MAX_DOCX_BYTES:
                    raise ValueError("DOCX 文件不能超过 5 MB。")
                imported = import_docx_bytes(data)
                return {"markdown": imported.markdown, "warnings": imported.warnings}

            def _post_edit(self, _path: str) -> dict[str, Any]:
                payload = self._read_json()
                return app.render_service.edit_pages(payload.get("jobId", ""), payload.get("edits"))

            def _post_render(self, _path: str) -> dict[str, Any]:
                payload = self._read_json()
                markdown = payload.get("markdown", "")
                if not isinstance(markdown, str) or not markdown.strip():
                    raise ValueError("请输入要生成的 Markdown 内容。")
                return app.render_service.render(markdown, payload.get("config", {}))

            def _post_history_add(self, _path: str) -> dict[str, Any]:
                payload = self._read_json()
                return {"record": app.history_store.add_record(payload)}

            def _post_history_delete(self, _path: str) -> dict[str, Any]:
                payload = self._read_json()
                return {"deleted": app.history_store.delete_record(payload.get("id"))}

            def _post_markdown_export(self, _path: str) -> dict[str, Any]:
                payload = self._read_json()
                return app.markdown_export_service.export(
                    payload.get("markdown", ""),
                    payload.get("format", "docx"),
                    title=str(payload.get("title", "") or ""),
                    normalize_ai=bool(payload.get("normalizeAi", True)),
                )

            def _read_json(self, maximum_bytes: int = MAX_REQUEST_BYTES) -> dict[str, Any]:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > maximum_bytes:
                    raise ValueError(f"请求内容为空或超过 {maximum_bytes // (1024 * 1024)} MB。")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("请求必须是 JSON 对象。")
                return payload

            def _valid_request(self) -> bool:
                host = self.headers.get("Host", "")
                address, port = self.server.server_address[:2]
                allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
                local_address = self.connection.getsockname()[0]
                allowed.add(f"{local_address}:{port}")
                if address not in {"0.0.0.0", "::"}:
                    allowed.add(f"{address}:{port}")
                origin = self.headers.get("Origin")
                if host.lower() not in allowed or (origin is not None and origin != f"http://{host}"):
                    self._send_json({"error": "请求来源无效。"}, HTTPStatus.FORBIDDEN)
                    return False
                return True

            def _serve_example(self, name: str) -> None:
                path = _safe_child(PROJECT_ROOT / "examples", name)
                if path is None or path.suffix.lower() != ".md" or not path.is_file():
                    self._send_json({"error": "示例不存在。"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_bytes(path.read_bytes(), "text/markdown; charset=utf-8")

            def _serve_output(self, relative: str) -> None:
                path = _safe_child(app.render_service.output_root, relative)
                if path is None or not path.is_file():
                    self._send_json({"error": "文件不存在。"}, HTTPStatus.NOT_FOUND)
                    return
                content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                headers = {}
                if path.suffix.lower() == ".pdf":
                    if relative.startswith("scans/exports/"):
                        headers["Content-Disposition"] = "attachment; filename=\"smart-scan-result.pdf\"; filename*=UTF-8''%E6%99%BA%E8%83%BD%E6%89%AB%E6%8F%8F%E7%BB%93%E6%9E%9C.pdf"
                    else:
                        headers["Content-Disposition"] = 'attachment; filename="markdown-to-handwrite.pdf"'
                elif path.suffix.lower() == ".docx":
                    content_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                    if relative.startswith("scans/exports/"):
                        headers["Content-Disposition"] = "attachment; filename=\"smart-scan-result.docx\"; filename*=UTF-8''%E6%99%BA%E8%83%BD%E6%89%AB%E6%8F%8F%E7%BB%93%E6%9E%9C.docx"
                    else:
                        headers["Content-Disposition"] = 'attachment; filename="markdown-to-handwrite.docx"'
                self._send_bytes(path.read_bytes(), content_type, headers)

            def _serve_static(self, relative: str) -> None:
                path = _safe_child(STATIC_ROOT, relative)
                if path is None or not path.is_file():
                    self._send_json({"error": "页面不存在。"}, HTTPStatus.NOT_FOUND)
                    return
                content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                self._send_bytes(path.read_bytes(), content_type)

            def _send_json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self._send_bytes(body, "application/json; charset=utf-8", status=status)

            def _send_bytes(
                self,
                body: bytes,
                content_type: str,
                headers: dict[str, str] | None = None,
                status: HTTPStatus = HTTPStatus.OK,
            ) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format_string: str, *args: object) -> None:
                if sys.stdout is not None:
                    print(f"[web] {self.address_string()} - {format_string % args}")

        return Handler


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Launch the MarkdownToHandwrite WebUI.")
    parser.add_argument("--host", default="127.0.0.1", help="Address to bind (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8765, help="Port to bind (default: 8765).")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the UI in the default browser.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        is_loopback = args.host == "localhost" or ipaddress.ip_address(args.host).is_loopback
    except ValueError:
        is_loopback = False
    if not is_loopback:
        raise SystemExit("为保护文稿和本机文件，服务仅允许监听本机地址。")
    OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
    app = WebApp()
    server = LimitedHTTPServer((args.host, args.port), app.handler_class())
    url = f"http://{args.host}:{server.server_port}"
    print(f"MarkdownToHandwrite WebUI: {url}")
    if not args.no_browser:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nWebUI stopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
