import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from markdown_to_handwrite.scanner import ScanService
from markdown_to_handwrite.web import ExportHistoryStore, RenderService, WebApp

DESKTOP_DIR = Path(__file__).resolve().parents[1] / "desktop"
if str(DESKTOP_DIR) not in sys.path:
    sys.path.insert(0, str(DESKTOP_DIR))
import launcher  # noqa: E402


class ExportHistoryAndLifecycleTests(unittest.TestCase):
    def test_history_persists_across_restarts_and_tracks_file_availability(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "job1" / "markdown-to-handwrite.pdf"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"%PDF-1.4 test")

            store = ExportHistoryStore(root)
            created = store.add_record({
                "name": "期末报告.pdf",
                "url": "/output/job1/markdown-to-handwrite.pdf",
                "source": "text",
                "pages": 3,
            })
            self.assertTrue(created["available"])

            # Simulate restarting the app with a fresh store instance.
            restarted = ExportHistoryStore(root)
            records = restarted.list_records()
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["name"], "期末报告.pdf")
            self.assertTrue(records[0]["available"])

            # Once the file is removed from disk, availability flips to False.
            target.unlink()
            records_after_delete = restarted.list_records()
            self.assertEqual(len(records_after_delete), 1)
            self.assertFalse(records_after_delete[0]["available"])

            # Deleting the history entry removes it cleanly.
            self.assertTrue(restarted.delete_record(created["id"]))
            self.assertEqual(restarted.list_records(), [])

    def test_history_http_endpoints_enforce_validation_and_csrf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sample = root / "abc" / "handwritten-pages.zip"
            sample.parent.mkdir(parents=True)
            sample.write_bytes(b"PK\x05\x06" + b"\x00" * 18)

            app = WebApp(root)
            server = ThreadingHTTPServer(("127.0.0.1", 0), app.handler_class())
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            port = server.server_port
            try:
                def call(method, path, body=None, token=app.csrf_token):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    headers = {}
                    if body is not None:
                        headers["Content-Type"] = "application/json"
                    if token is not None:
                        headers["X-Miaobi-Token"] = token
                    try:
                        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
                        response = conn.getresponse()
                        return response.status, json.loads(response.read().decode("utf-8"))
                    finally:
                        conn.close()

                status, data = call("GET", "/api/history", token=None)
                self.assertEqual(status, 200)
                self.assertEqual(data["records"], [])

                # Missing CSRF token is rejected.
                status, _ = call("POST", "/api/history", {
                    "name": "a.zip", "url": "/output/abc/handwritten-pages.zip", "source": "text", "pages": 1,
                }, token=None)
                self.assertEqual(status, 403)

                # Invalid URL is rejected.
                status, _ = call("POST", "/api/history", {
                    "name": "a.zip", "url": "https://evil.example/a.zip", "source": "text", "pages": 1,
                })
                self.assertEqual(status, 400)

                # Valid add -> list -> delete.
                status, added = call("POST", "/api/history", {
                    "name": "手写文稿图片.zip", "url": "/output/abc/handwritten-pages.zip", "source": "text", "pages": 2,
                })
                self.assertEqual(status, 200)
                self.assertTrue(added["record"]["available"])

                status, listed = call("GET", "/api/history", token=None)
                self.assertEqual(status, 200)
                self.assertEqual(len(listed["records"]), 1)

                status, deleted = call("POST", "/api/history/delete", {"id": added["record"]["id"]})
                self.assertEqual(status, 200)
                self.assertTrue(deleted["deleted"])

                status, listed = call("GET", "/api/history", token=None)
                self.assertEqual(listed["records"], [])
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

    def test_resetting_page_edits_keeps_previously_exported_edited_docx(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = RenderService(root)
            rendered = service.render("第一页内容", {"page": {"dpi": 96}})
            job_id = rendered["jobId"]
            mark = {"kind": "comment", "text": "批注", "width": 0.03, "color": "#123456", "points": [[0.2, 0.2]]}
            service.edit_pages(job_id, [{"rotation": 0, "crop": None, "marks": [mark]}])
            edited_docx = root / job_id / "markdown-to-handwrite-edited.docx"
            self.assertTrue(edited_docx.is_file())

            # Reverting edits should not delete previously exported edited DOCX.
            service.edit_pages(job_id, [{"rotation": 0, "crop": None, "marks": []}])
            self.assertTrue(edited_docx.is_file())

    def test_scan_single_image_export_uses_friendly_filename(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            service = ScanService(root)
            image = Image.new("RGB", (120, 160), "white")
            import io
            buf = io.BytesIO()
            image.save(buf, format="PNG")
            uploaded = service.upload("photo.png", buf.getvalue())
            service.process(uploaded["scanId"], {"mode": "original"})
            exported = service.export([uploaded["scanId"]], "jpg")
            self.assertEqual(exported["filename"], "智能扫描结果.jpg")

    def test_desktop_save_export_appends_missing_extension(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "job1" / "markdown-to-handwrite.pdf"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"%PDF-1.4 ok")
            dest = root / "saved" / "作业1.pdf"
            dest.parent.mkdir(parents=True)

            exporter = launcher.DesktopExport(root)
            exporter.window = MagicMock()
            exporter.window.create_file_dialog.return_value = str(dest)

            fake_webview = MagicMock()
            fake_webview.FileDialog.SAVE = 20
            with patch.dict(sys.modules, {"webview": fake_webview}):
                result = exporter.save_export("/output/job1/markdown-to-handwrite.pdf", "作业1")

            self.assertEqual(result, {"name": "作业1.pdf"})
            exporter.window.create_file_dialog.assert_called_once_with(20, save_filename="作业1.pdf")
            self.assertEqual(dest.read_bytes(), b"%PDF-1.4 ok")


if __name__ == "__main__":
    unittest.main()
