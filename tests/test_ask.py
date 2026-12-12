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
