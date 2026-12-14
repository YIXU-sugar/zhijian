"""临时数据库与模拟模型回归测试，不污染用户数据。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import pymupdf as fitz
from fastapi.testclient import TestClient

from zhijian import babel_engine, models, store
from zhijian.app import app


class Tests(unittest.TestCase):
    def test_glm_request(self):
        captured = {}

        class Client:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def post(self, url, headers, json):
                captured.update(url=url, body=json)
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                        "usage": {"total_tokens": 10},
                    },
                )

        with (
            patch("zhijian.models.secret", return_value="test"),
            patch("zhijian.models.httpx.Client", Client),
        ):
            result = models.complete([{"role": "user", "content": "test"}], "glm", thinking=False)
        self.assertEqual(result["model"], "glm-5.3-flash")
        self.assertEqual(captured["body"]["thinking"], {"type": "enabled"})
        self.assertNotIn("enable_thinking", captured["body"])
        self.assertFalse(captured["body"]["stream"])
        self.assertEqual(captured["url"], "https://open.bigmodel.cn/api/paas/v4/chat/completions")

    def test_single_user_workflow(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            uploads = root / "uploads"
            uploads.mkdir()
            jid = "a" * 32
            p = uploads / jid
            p.mkdir()
            doc = fitz.open()
            page = doc.new_page()
            page.insert_text((50, 60), "Population dynamics and pest control model.")
            page.insert_text((50, 120), "S = beta I.")
            doc.save(p / "source.pdf")
            doc.close()
            state = {
                "id": jid,
                "engine": "babeldoc",
                "status": "done",
                "title": "test",
                "total": 1,
                "pages": [],
            }
            (p / "state.json").write_text(json.dumps(state))
            with patch("zhijian.store.DB", root / "test.db"), patch("zhijian.jobs.ROOT", uploads):
                store.init()
                store.put_state(jid, state)
                c = TestClient(app)
                self.assertEqual(c.get("/api/jobs").status_code, 200)
                self.assertEqual(c.get("/api/auth/me").status_code, 404)
                item = c.get("/api/jobs/" + jid + "/evidence").json()["items"][0]
                with patch(
                    "zhijian.jobs.complete",
                    return_value={
                        "content": "Answer [" + item["id"] + "]",
                        "model": "mock",
                        "seconds": 0,
                        "usage": {},
                    },
                ) as model:
                    for q in ["explain this", "follow up"]:
                        r = c.post(
                            "/api/jobs/" + jid + "/ask",
                            json={"question": q, "selected_ids": [item["id"]]},
                        )
                        self.assertEqual(r.status_code, 200, r.text)
                    self.assertTrue(
                        any(m["content"] == "explain this" for m in model.call_args.args[0])
                    )
                    self.assertEqual(model.call_args.args[1], "deepseek")
                    self.assertEqual(len(c.get("/api/jobs/" + jid + "/chat").json()["messages"]), 4)
                    self.assertEqual(
                        c.post(
                            "/api/jobs/" + jid + "/ask",
                            json={"question": "describe image", "mode": "vision"},
                        ).status_code,
                        200,
                    )
                    self.assertEqual(model.call_args.args[1], "glm")
                self.assertEqual(c.get("/api/jobs/" + jid + "/render/1").status_code, 200)
                c.post("/api/jobs/" + jid + "/retry")
                self.assertEqual(store.claim(), jid)
                self.assertIsNone(store.claim())
                self.assertEqual(c.delete("/api/jobs/" + jid).status_code, 409)
                with store.connect() as db:
                    db.execute("UPDATE queue SET status='failed',lease=0 WHERE job=?", (jid,))
                self.assertEqual(c.delete("/api/jobs/" + jid).status_code, 200)
                self.assertEqual(c.get("/api/jobs").json()["items"], [])
                self.assertTrue((p / "source.pdf").exists())

    def test_ocr(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.pdf"
            doc = fitz.open()
            page = doc.new_page()
            pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 300))
            pix.clear_with(220)
            page.insert_image(page.rect, pixmap=pix)
            doc.save(source)
            doc.close()

            def result(box):
                return {
                    "content": json.dumps(
                        {
                            "blocks": [
                                {
                                    "type": "text",
                                    "text": "Scientific evidence and population dynamics. " * 4,
                                    "bbox": box,
                                }
                            ]
                        }
                    ),
                    "finish_reason": "stop",
                    "model": "glm-5.3-flash",
                    "seconds": 0,
                    "usage": {},
                }

            with (
                patch("zhijian.store.DB", root / "test.db"),
                patch("zhijian.babel_engine.OCR_CACHE", root / "cache"),
            ):
                store.init()
                with patch("zhijian.babel_engine.complete", return_value=result([0, 0, 2000, 50])):
                    with self.assertRaises(ValueError):
                        babel_engine.prepare_glm_ocr(source)
                with patch(
                    "zhijian.babel_engine.complete", return_value=result([100, 100, 900, 150])
                ) as model:
                    babel_engine.prepare_glm_ocr(source)
                    self.assertEqual(model.call_args.args[1], "glm")
                self.assertTrue((root / "source.original.pdf").exists())
                self.assertTrue((root / "glm-ocr-report.json").exists())
                with patch(
                    "zhijian.babel_engine.complete", side_effect=AssertionError("cache missed")
                ):
                    babel_engine.prepare_glm_ocr(source)
                with fitz.open(source) as doc:
                    self.assertGreater(len(doc[0].get_text()), 100)

    def test_parallel_ocr_cache_retry(self):
        import shutil
        import threading
        import time

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "first"
            second = root / "second"
            first.mkdir()
            second.mkdir()
            doc = fitz.open()
            for i in range(6):
                page = doc.new_page()
                pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 300))
                pix.clear_with(220)
                page.insert_image(page.rect, pixmap=pix)
            doc.save(first / "source.pdf")
            doc.close()
            shutil.copyfile(first / "source.pdf", second / "source.pdf")
            guard = threading.Lock()
            barrier = threading.Barrier(3)
            active = 0
            peak = 0
            calls = 0

            def fake(*args, **kwargs):
                nonlocal active, peak, calls
                with guard:
                    active += 1
                    peak = max(peak, active)
                    calls += 1
                    number = calls
                try:
                    if number <= 3:
                        barrier.wait(timeout=10)
                    time.sleep(0.08)
                    if number == 1:
                        raise ValueError("simulated temporary failure")
                    return {
                        "content": json.dumps(
                            {
                                "blocks": [
                                    {
                                        "type": "text",
                                        "text": "Scientific evidence and population dynamics. " * 4,
                                        "bbox": [100, 100, 900, 150],
                                    }
                                ]
                            }
                        ),
                        "finish_reason": "stop",
                        "model": "glm-5.3-flash",
                        "seconds": 0.08,
                        "usage": {},
                    }
                finally:
                    with guard:
                        active -= 1

            with (
                patch("zhijian.store.DB", root / "test.db"),
                patch("zhijian.babel_engine.OCR_CACHE", root / "cache"),
            ):
                store.init()
                with patch("zhijian.babel_engine.complete", side_effect=fake):
                    with self.assertRaises(ValueError):
                        babel_engine.prepare_glm_ocr(first / "source.pdf")
                    self.assertEqual(calls, 6)
                    self.assertEqual(peak, 3)
                    result = babel_engine.prepare_glm_ocr(second / "source.pdf")
                    self.assertEqual(calls, 7)
                    self.assertEqual(result["cached_pages"], 5)
                    self.assertEqual(result["new_pages"], 1)
                    pages = json.loads(
                        (second / "glm-ocr-report.json").read_text(encoding="utf-8")
                    )["pages"]
                    self.assertEqual([item["page"] for item in pages], list(range(1, 7)))

    def test_general_and_web_routing(self):
        from types import SimpleNamespace

        from zhijian import chat_engine

        task = SimpleNamespace(question="1+1等于多少", mode="auto", selected_ids=[], page=1)
        calls = []

        def model(messages, *args, **kwargs):
            calls.append(messages)
            return {"content": "2", "model": "deepseek-flash", "seconds": 0, "usage": {}}

        with (
            patch(
                "zhijian.chat_engine.search_web", side_effect=AssertionError("unexpected search")
            ),
            patch(
                "zhijian.chat_engine.evidence.retrieve",
                side_effect=AssertionError("unexpected retrieval"),
            ),
        ):
            result = chat_engine.answer("unused", Path("."), task, [], model)
        self.assertEqual(result["source_mode"], "general")
        self.assertEqual(result["content"], "2")
        self.assertEqual(len(calls), 1)
        task.question = "请联网搜索最新论文"
        task.mode = "web"
        with patch("zhijian.chat_engine.search_web", side_effect=ValueError("search unavailable")):
            result = chat_engine.answer("unused", Path("."), task, [], model)
        self.assertEqual(result["source_mode"], "web_failed")
        self.assertEqual(result["sources"], [])
        self.assertIn("未获得联网结果", result["content"])
        source = {
            "id": "W1",
            "title": "Official research",
            "url": "https://example.org/paper",
            "date": "2026-10-30",
            "summary": "evidence",
        }
        with patch(
            "zhijian.chat_engine.search_web",
            return_value={"sources": [source], "searched_at": "2026-10-30", "query": "test"},
        ):
            result = chat_engine.answer("unused", Path("."), task, [], model)
        self.assertEqual(result["source_mode"], "web")
        self.assertEqual(result["sources"][0]["id"], "W1")
        self.assertTrue(any("Official research" in str(m["content"]) for m in calls[-1]))
        task.mode = "auto"
        task.question = "它有什么局限？"
        with patch("zhijian.chat_engine.complete", create=True):

            def classifier(messages, **kwargs):
                return {"content": '{"route":"paper","query":"previous paper limitations"}'}

            decision = chat_engine.decide(
                task, [{"role": "user", "content": "这篇论文的模型是什么？"}], classifier
            )
        self.assertEqual(decision["route"], "paper")


if __name__ == "__main__":
    unittest.main(verbosity=2)
