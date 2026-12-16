"""Tests for streaming CLI output (CodeBuddy stream-json deltas, progress text, normalization)."""
import json
import tempfile
import unittest
from pathlib import Path

from clients import ProgressExtractor, _pump_stdout
from events import normalize


def ev(obj):
    return json.dumps(obj, ensure_ascii=False)


def stream_delta(dtype, key, text):
    return ev({"type": "stream_event", "event": {"type": "content_block_delta",
                                                 "delta": {"type": dtype, key: text}}})


class StreamingTest(unittest.TestCase):
    def test_progress_extractor_codebuddy_deltas(self):
        lines = [
            ev({"type": "system", "subtype": "init"}),
            ev({"type": "stream_event", "event": {"type": "content_block_start",
                                                  "content_block": {"type": "thinking", "thinking": ""}}}),
            stream_delta("thinking_delta", "thinking", "先想一下"),
            stream_delta("thinking_delta", "thinking", "再算"),
            ev({"type": "stream_event", "event": {"type": "content_block_start",
                                                  "content_block": {"type": "text"}}}),
            stream_delta("text_delta", "text", "PO"),
            stream_delta("text_delta", "text", "NG"),
            ev({"type": "assistant", "message": {"content": [{"type": "text", "text": "PONG"}]}}),
            ev({"type": "result", "subtype": "success", "result": "PONG",
                "usage": {"input_tokens": 100, "output_tokens": 20,
                          "cache_read_input_tokens": 10, "cache_creation_input_tokens": 0}}),
        ]
        pe = ProgressExtractor()
        out = "".join(pe.feed(l) for l in lines)
        self.assertIn("〔思考〕", out)
        self.assertIn("先想一下再算", out)
        self.assertIn("PONG", out)
        self.assertEqual(out.count("PONG"), 1)  # assistant/result duplicates not re-appended
        self.assertLess(out.index("〔思考〕"), out.index("PONG"))

    def test_progress_extractor_dsh_events(self):
        pe = ProgressExtractor()
        out = "".join(pe.feed(l) for l in [
            ev({"type": "session", "sessionId": "s"}),
            ev({"type": "thinking", "text": "推理内容"}),
            ev({"type": "text", "text": "最终答案"}),
            ev({"type": "final", "text": "最终答案"}),
        ])
        self.assertIn("〔思考〕推理内容", out)
        self.assertIn("最终答案", out)
        self.assertEqual(out.count("最终答案"), 1)

    def test_pump_stdout_writes_live_text_and_raw(self):
        raw = (stream_delta("text_delta", "text", "PO") + "\n"
               + stream_delta("text_delta", "text", "NG") + "\n").encode("utf-8")

        class FakeStream:
            def __init__(self, data):
                self.data = data

            def read(self, n):
                chunk = self.data[:n]
                self.data = self.data[n:]
                return chunk

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            chunks = []
            _pump_stdout(FakeStream(raw), chunks, d / "live.stdout.txt", d / "live.text.txt")
            self.assertEqual((d / "live.text.txt").read_text(encoding="utf-8"), "PONG")
            self.assertEqual((d / "live.stdout.txt").read_bytes(), raw)
            self.assertEqual(b"".join(chunks), raw)

    def test_normalize_dsh_usage_without_cache_fields(self):
        out = "\n".join([
            ev({"type": "final", "text": "PONG"}),
            ev({"type": "status", "phase": "step_end", "turn": 1, "step": 1,
                "usage": {"inputTokens": 2191, "outputTokens": 40912, "totalTokens": 43103}}),
        ]) + "\n"
        rec = normalize({"agent": "dsh", "code": 0, "seconds": 1.0,
                         "start": "2026-12-16T00:00:00+09:00", "end": "2026-12-16T00:00:01+09:00"}, out, "")
        self.assertEqual(rec["kind"], "candidate")
        self.assertEqual(rec["answer"], "PONG")
        self.assertEqual(rec["input"], 2191)
        self.assertEqual(rec["output"], 40912)
        self.assertEqual(rec["cached"], 0)

    def test_normalize_codebuddy_stream_json_keeps_answer_and_usage(self):
        out = "\n".join([
            ev({"type": "system", "subtype": "init"}),
            stream_delta("thinking_delta", "thinking", "t"),
            stream_delta("text_delta", "text", "PONG"),
            ev({"type": "assistant", "message": {"content": [{"type": "text", "text": "PONG"}]}}),
            ev({"type": "result", "subtype": "success", "result": "PONG",
                "usage": {"input_tokens": 100, "output_tokens": 20,
                          "cache_read_input_tokens": 10, "cache_creation_input_tokens": 0}}),
        ]) + "\n"
        rec = normalize({"agent": "codebuddy", "code": 0, "seconds": 1.0,
                         "start": "2026-12-16T00:00:00+09:00", "end": "2026-12-16T00:00:01+09:00"}, out, "")
        self.assertEqual(rec["kind"], "candidate")
        self.assertEqual(rec["answer"], "PONG")
        self.assertEqual(rec["input"], 110)
        self.assertEqual(rec["cached"], 10)
        self.assertEqual(rec["output"], 20)


if __name__ == "__main__":
    unittest.main()
