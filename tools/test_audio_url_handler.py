# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""audio_url_handler のリンクの検査と通知の文面のテスト。NotebookLM には接続しない。

実行: uv run --quiet --script tools/test_audio_url_handler.py
"""

import base64
import json
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import audio_url_handler as h


def link(url: str) -> str:
    return "notebooklm-audio:" + base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")


class UrlFromArgs(unittest.TestCase):
    def test_accepts_page_urls(self):
        for url in (
            "https://hn-summary.k-ui.jp/items/51125724",
            "http://example.com/a?b=c&d=%E3%81%82#x",
            "https://example.com/??>>~~",
        ):
            with self.subTest(url):
                self.assertEqual(h.url_from_args([link(url)]), url)

    def test_rejects_bad_links(self):
        good = link("https://example.com/")
        cases = {
            "no argument": [],
            "extra argument": [good, "--spec"],
            "other scheme": [good.replace("notebooklm-audio", "other")],
            "text before": ["x" + good],
            "text after": [good + '" --spec'],
            "trailing newline": [good + "\n"],
            "empty": ["notebooklm-audio:"],
            "impossible length": ["notebooklm-audio:aaaaa"],
            "not ascii": [link("https://example.com/あ")],
            "file url": [link("file:///C:/Windows/win.ini")],
            "file url with host": [link("file://server/share/x")],
            "ftp url": [link("ftp://example.com/x")],
            "javascript url": [link("javascript:alert(1)")],
            "no host": [link("https:///path")],
            "two urls": [link("https://example.com/ https://example.org/")],
            "control character": [link("https://example.com/\x07")],
            "option": [link("--adopt")],
            "too long": [link("https://example.com/" + "a" * 8000)],
        }
        for name, args in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                h.url_from_args(args)


class Summarize(unittest.TestCase):
    def job(self, **kw):
        return h.summarize({"jobs": [{"notebook_title": "題", "notebook_url": "https://nb/1", **kw}], "fatal": None})

    def test_started_and_deferred(self):
        self.assertEqual(self.job(outcome="started"), ("音声概要の生成を始めました", "題", "https://nb/1"))
        self.assertIn("予約", self.job(outcome="started", deferred=True)[0])

    def test_waiting_tells_reason_and_how_to_resume(self):
        for outcome, reason in (("waiting_quota", "使用量"), ("waiting_notebook_slot", "ノートブック数")):
            title, body, _ = self.job(outcome=outcome)
            self.assertIn("保留", title)
            self.assertIn(reason, body)
            self.assertIn("キューを処理して", body)

    def test_failures(self):
        title, body, _ = self.job(outcome="failed", error="no ready sources")
        self.assertIn("作れませんでした", title)
        self.assertIn("no ready sources", body)
        self.assertNotIn("キューを処理して", body)
        for outcome in ("error", "not_processed"):
            self.assertIn("キューを処理して", self.job(outcome=outcome)[1])

    def test_fatal_without_jobs(self):
        title, body, url = h.summarize({"fatal": "login failed"})
        self.assertIn("作れませんでした", title)
        self.assertIn("login failed", body)
        self.assertIsNone(url)

    def test_notes(self):
        body = self.job(
            outcome="started",
            source_report={"failed": [1], "add_errors": [1], "warning": [1]},
            deleted_notebooks=[1, 2, 3],
        )[1]
        for text in ("ソース 2 件", "本文が薄い", "3 件削除"):
            self.assertIn(text, body)
        noted = {"jobs": [{"outcome": "started"}], "expanded": [{"note": "x"}]}
        self.assertIn("元記事", h.summarize(noted)[1])
        self.assertNotIn("元記事", h.summarize({**noted, "expanded": [{"page": "x"}]})[1])


class CreateOverview(unittest.TestCase):
    def run_with(self, returncode: int, stdout: str, stderr: str = "") -> dict:
        done = subprocess.CompletedProcess([], returncode, stdout.encode(), stderr.encode())
        with (
            tempfile.TemporaryDirectory() as d,
            mock.patch.object(h, "LOG_PATH", Path(d) / "log"),
            mock.patch.object(h.subprocess, "run", return_value=done),
        ):
            return h.create_overview("https://example.com/")

    def test_reads_titles_with_unicode_line_separators(self):
        out = {"jobs": [{"notebook_title": "a\u2028b\u0085c"}]}
        self.assertEqual(self.run_with(0, json.dumps(out, ensure_ascii=False) + "\r\n"), out)

    def test_reports_stderr_or_exit_code_without_json(self):
        self.assertEqual(self.run_with(2, "", "boom"), {"fatal": "boom"})
        self.assertIn("2", self.run_with(2, "")["fatal"])


class Toast(unittest.TestCase):
    def test_escapes_text_and_url(self):
        root = ET.fromstring(h.toast_xml("<a>&", '"b"</text>', 'https://e/?a=1&b="2"'))
        self.assertEqual([t.text for t in root.iter("text")], ["<a>&", '"b"</text>'])
        self.assertEqual(root.get("launch"), 'https://e/?a=1&b="2"')
        self.assertEqual(root.get("activationType"), "protocol")

    def test_drops_characters_xml_cannot_hold(self):
        root = ET.fromstring(h.toast_xml("\x00題", "\x1b[31merror\x1b[0m\t\n\ufffe\ud800😀", None))
        self.assertEqual([t.text for t in root.iter("text")], ["題", "[31merror[0m\t\n😀"])

    def test_without_url_is_not_clickable(self):
        self.assertIsNone(ET.fromstring(h.toast_xml("a", "b", None)).get("launch"))


if __name__ == "__main__":
    unittest.main()
