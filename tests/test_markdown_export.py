"""Tests for Markdown to native Word (.docx), vector PDF (.pdf), and HTML export."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from docx import Document
import pymupdf as fitz

from markdown_to_handwrite.markdown_export import (
    MarkdownExportService,
    format_latex_readable,
    normalize_ai_markdown,
)


SAMPLE_AI_MARKDOWN = r"""# 线性回归与最小二乘法总结

这是一段从 AI 对话复制过来的内容，包含 **加粗**、*斜体*、`行内代码` 以及行内公式 \( y = wx + b \)。

## 1. 目标函数

最小二乘法的损失函数可以写作：

\[
L(w, b) = \frac{1}{n}\sum_{i=1}^{n}(y_i - wx_i - b)^2
\]

## 2. 常见参数说明

| 参数 | 含义 | 备注 |
| --- | --- | --- |
| $w$ | 权重系数 | 决定斜率 |
| $b$ | 偏置项 | 决定截距 |

> 注意：当特征维度较高时，建议配合正则化项避免过拟合。

```python
def predict(x, w, b):
    return w * x + b
```
"""


class MarkdownExportTests(unittest.TestCase):
    def test_normalize_ai_markdown_and_latex_formatting(self):
        normalized = normalize_ai_markdown("行内 \\( a^2 + b^2 = c^2 \\) 和块级：\n\\[\n\\frac{1}{2}\\pi r^2\n\\]")
        self.assertIn("$a^2 + b^2 = c^2$", normalized)
        self.assertIn("$$\n\\frac{1}{2}\\pi r^2\n$$", normalized)
        readable = format_latex_readable(r"\frac{1}{n}\sum_{i=1}^{n} \alpha_i \times x^2")
        self.assertIn("1/n", readable)
        self.assertIn("∑", readable)
        self.assertIn("α", readable)
        self.assertIn("×", readable)

    def test_export_docx_pdf_and_html(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            svc = MarkdownExportService(root)

            docx_res = svc.export(SAMPLE_AI_MARKDOWN, "docx")
            self.assertEqual(docx_res["format"], "docx")
            docx_path = root / docx_res["jobId"] / docx_res["filename"]
            self.assertTrue(docx_path.is_file())
            doc = Document(str(docx_path))
            full_text = "\n".join(p.text for p in doc.paragraphs)
            self.assertIn("线性回归与最小二乘法总结", full_text)
            self.assertIn("∑", full_text)
            self.assertEqual(len(doc.tables), 1)
            self.assertEqual(len(doc.tables[0].rows), 3)

            pdf_res = svc.export(SAMPLE_AI_MARKDOWN, "pdf")
            self.assertEqual(pdf_res["format"], "pdf")
            pdf_path = root / pdf_res["jobId"] / pdf_res["filename"]
            self.assertTrue(pdf_path.is_file())
            with fitz.open(str(pdf_path)) as pdf_doc:
                self.assertGreaterEqual(pdf_doc.page_count, 1)
                extracted = "".join(page.get_text() for page in pdf_doc)
                self.assertIn("线性回归与最小二乘法总结", extracted)
                self.assertIn("最小二乘法", extracted)

            html_res = svc.export(SAMPLE_AI_MARKDOWN, "html")
            html_path = root / html_res["jobId"] / html_res["filename"]
            self.assertTrue(html_path.is_file())
            html_text = html_path.read_text(encoding="utf-8")
            self.assertIn("<table>", html_text)
            self.assertIn("<sup>2</sup>", html_text)

    def test_rejects_empty_and_invalid_format(self):
        with TemporaryDirectory() as tmp:
            svc = MarkdownExportService(Path(tmp))
            with self.assertRaises(ValueError):
                svc.export("   ", "docx")
            with self.assertRaises(ValueError):
                svc.export("# test", "exe")


if __name__ == "__main__":
    unittest.main()
