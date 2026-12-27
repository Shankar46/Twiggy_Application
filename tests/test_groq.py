import asyncio
import os
import unittest
from unittest import mock

import httpx

from backend import genie


def fake_client(seen):
    def handler(request):
        model = request.read().decode().split('"model":"')[1].split('"')[0]
        seen.append(model)
        if model == "primary":
            return httpx.Response(429, headers={"retry-after": "3600"}, text="daily limit")
        return httpx.Response(200, json={"choices": [{"message": {"content": "hi"}}]})
    real = httpx.AsyncClient
    return lambda **kw: real(transport=httpx.MockTransport(handler), **kw)


class GroqFallbackTest(unittest.TestCase):
    def ask(self, **env):
        seen = []
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": "k", "GROQ_MODEL": "primary", **env}), \
                mock.patch.object(genie.httpx, "AsyncClient", fake_client(seen)):
            try:
                return seen, asyncio.run(genie.groq([], []))
            except RuntimeError as error:
                return seen, str(error)

    def test_falls_back_when_out_of_quota(self):
        seen, answer = self.ask(GROQ_FALLBACK_MODEL="backup")
        self.assertEqual((seen, answer["content"]), (["primary", "backup"], "hi"))

    def test_friendly_error_without_fallback(self):
        seen, answer = self.ask()
        self.assertEqual(seen, ["primary"])
        self.assertIn("try again later", answer)


if __name__ == "__main__":
    unittest.main()
