import contextlib
import http.client
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/ask-unicolorado/scripts"))
import ask


def frame(name, payload):
    return f"event: {name}\ndata: {json.dumps(payload)}\n\n".encode()


START = frame("status", {"conversationId": "sample"})
PART = frame("delta", {"t": "Incomplete price"})
DONE = frame("done", {"actions": [{"label": "Pricing", "href": "/pricing/"}]})


class AskTests(unittest.TestCase):
    def run_client(self, stream):
        output = io.StringIO()
        with patch.object(sys, "argv", ["ask.py", "A question", "--json"]), \
                patch.object(ask.urllib.request, "urlopen", return_value=stream), \
                contextlib.redirect_stdout(output):
            code = ask.main()
        result = json.loads(output.getvalue())
        self.assertEqual(result["conversationId"], "sample")
        return code, result

    def test_only_final_answer_survives_reset(self):
        code, result = self.run_client(io.BytesIO(
            START + PART + frame("reset", {}) + frame("delta", {"t": "Answer"}) + DONE
        ))
        self.assertEqual(code, 0)
        self.assertEqual(result["answer"], "Answer")
        self.assertEqual(result["actions"][0]["url"], "https://unicolorado.com/pricing/")

    def test_never_returns_an_incomplete_answer(self):
        for body in (PART, PART + frame("error", {"message": "Failed"}),
                     PART + b"event: delta\ndata: {\n\n" + DONE,
                     PART + frame("reset", {}) + DONE, DONE):
            with self.subTest(body=body):
                code, result = self.run_client(io.BytesIO(START + body))
                self.assertEqual(code, 1)
                self.assertTrue(result["error"])
                self.assertEqual(result["answer"], "")
                self.assertEqual(result["actions"], [])

    def test_socket_closed_mid_answer(self):
        class Broken(io.BytesIO):
            def __iter__(self):
                yield from (START + PART).splitlines(keepends=True)
                raise http.client.IncompleteRead(b"")

        code, result = self.run_client(Broken())
        self.assertEqual(code, 1)
        self.assertEqual(result["answer"], "")
    def test_http_failures_keep_json_and_retry_delay(self):
        for status, delay, expected in [(400, None, 1), (413, None, 1), (429, "57", 2),
                                        (503, None, 2), (502, "invalid", 1)]:
            with self.subTest(status=status):
                headers = {"Retry-After": delay} if delay else {}
                error = ask.urllib.error.HTTPError(
                    ask.ENDPOINT, status, "failure", headers, io.BytesIO(b"private server body")
                )
                out = io.StringIO()
                with patch.object(sys, "argv", ["ask.py", "question", "--conversation", "sample", "--json"]), \
                        patch.object(ask.urllib.request, "urlopen", side_effect=error), \
                        contextlib.redirect_stdout(out):
                    self.assertEqual(ask.main(), expected)
                self.assertNotIn("private server body", out.getvalue())
                result = json.loads(out.getvalue())
                self.assertEqual(result["httpStatus"], status)
                self.assertEqual(result["retryAfterSeconds"], 57 if status == 429 else None)
                self.assertEqual(result["conversationId"], "sample")
                self.assertEqual(result["actions"], [])
                self.assertEqual(result["answer"], "")
                self.assertTrue(result["error"])

    def test_network_and_bad_link_errors_are_json(self):
        for flags in ([], ["--estimate-link", "https://example.test/private"]):
            out = io.StringIO()
            with patch.object(sys, "argv", ["ask.py", "question", "--json", *flags]), \
                    patch.object(ask.urllib.request, "urlopen", side_effect=TimeoutError()) as send, \
                    contextlib.redirect_stdout(out):
                self.assertEqual(ask.main(), 1)
            self.assertNotIn("private", out.getvalue())
            self.assertIsNone(json.loads(out.getvalue())["httpStatus"])
            self.assertEqual(send.call_count, 0 if flags else 1)

    def test_conflicting_or_ambiguous_estimate_context_stays_local(self):
        for flags in (
            ["--conversation", "sample", "--estimate-link", "/ask/?t=example-a"],
            ["--estimate-link", "/ask/?t=example-a&t=example-b"],
            ["--estimate-link", "/ask/?t=%20"],
            ["--estimate-link", "  "],
            ["--estimate-link", ""],
        ):
            with self.subTest(flags=flags):
                out = io.StringIO()
                with patch.object(sys, "argv", ["ask.py", "question", "--json", *flags]), \
                        patch.object(ask.urllib.request, "urlopen", return_value=io.BytesIO(START + PART + DONE)) as send, \
                        contextlib.redirect_stdout(out):
                    code = ask.main()
                send.assert_not_called()
                self.assertEqual(code, 1)
                result = json.loads(out.getvalue())
                self.assertTrue(result["error"])
                self.assertEqual(result["answer"], "")
                self.assertNotIn("example-", out.getvalue())

    def test_estimate_first_turn_and_followup_send_one_context_each(self):
        for flags, expected in (
            (["--estimate-link", "https://unicolorado.com/ask/?t=example-a&ref=pdf"], {"t": "example-a"}),
            (["--estimate-link", "example-a"], {"t": "example-a"}),
            (["--conversation", "sample"], {"conversationId": "sample"}),
        ):
            with self.subTest(flags=flags):
                out = io.StringIO()
                with patch.object(sys, "argv", ["ask.py", "question", "--json", *flags]), \
                        patch.object(ask.urllib.request, "urlopen", return_value=io.BytesIO(START + PART + DONE)) as send, \
                        contextlib.redirect_stdout(out):
                    self.assertEqual(ask.main(), 0)
                body = json.loads(send.call_args.args[0].data)
                self.assertEqual({k: body[k] for k in ("t", "conversationId") if k in body}, expected)
                self.assertNotIn("example-a", out.getvalue())
