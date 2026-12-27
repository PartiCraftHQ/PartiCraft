"""Voice dictation through online transcription providers and audio-capable AI models."""

from base64 import b64decode, b64encode
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from particraft_agent.agent import RpcError
from particraft_agent.dictation import Dictation, MODEL_AUDIO_BYTES


class OnlineDictationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.active = None
        self.credentials: dict[str, tuple[str, str]] = {}
        self.service = Dictation(
            self.root,
            lambda provider: self.credentials.get(provider),
            active_model=lambda: self.active,
        )
        self.requests: list[httpx.Request] = []

    def client_for(self, response):
        def reply(request):
            self.requests.append(request)
            return response

        return patch(
            "particraft_agent.dictation.httpx.AsyncClient",
            return_value=httpx.AsyncClient(transport=httpx.MockTransport(reply)),
        )

    async def send(self, provider="model", mime="audio/wav", recording=b"RIFFtestwav"):
        return await self.service.dispatch(
            "dictation/transcribe",
            {"provider": provider, "audio": b64encode(recording).decode("ascii"), "mimeType": mime},
        )

    async def test_local_whisper_and_ffmpeg_are_completely_removed(self):
        self.assertFalse(hasattr(self.service, "ffmpeg"))
        self.assertFalse(hasattr(self.service, "decoder"))
        self.assertFalse(hasattr(self.service, "checkpoint"))

        config = await self.service.dispatch("dictation/config", {})
        self.assertNotIn("local", config["providers"])
        self.assertEqual(set(config["providers"]), {"openai", "groq", "elevenlabs", "model"})
        self.assertEqual(await self.service.dispatch("dictation/models/list", {}), {"models": []})
        self.assertEqual(await self.service.dispatch("dictation/models/download-progress", {}), {"progress": None})
        self.assertEqual(await self.service.dispatch("dictation/models/cancel", {}), {})
        with self.assertRaisesRegex(RpcError, "removed"):
            await self.service.dispatch("dictation/models/download", {"modelId": "base"})
        with self.assertRaisesRegex(RpcError, "unavailable"):
            await self.send(provider="local", mime="audio/wav")

    async def test_openai_groq_and_elevenlabs_online_transcription(self):
        cases = (
            ("openai", "https://api.openai.test/v1", "sk-openai",
             "https://api.openai.test/v1/audio/transcriptions", "Authorization", "Bearer sk-openai", "whisper-1"),
            ("groq", "https://api.groq.test", "gsk-groq",
             "https://api.groq.test/openai/v1/audio/transcriptions", "Authorization", "Bearer gsk-groq", "whisper-large-v3-turbo"),
            ("elevenlabs", "https://api.elevenlabs.test", "xi-key",
             "https://api.elevenlabs.test/v1/speech-to-text", "xi-api-key", "xi-key", "scribe_v1"),
        )
        for provider, base, key, expected_url, auth_header, auth_value, expected_model in cases:
            with self.subTest(provider=provider):
                self.requests.clear()
                self.credentials[provider] = (base, key)
                cfg = (await self.service.dispatch("dictation/config", {}))["providers"][provider]
                self.assertTrue(cfg["configured"])
                self.assertEqual(cfg["defaultModel"], expected_model)

                with self.client_for(httpx.Response(200, json={"text": f" {provider} transcript "})):
                    out = await self.send(provider=provider, mime="audio/wav", recording=b"RIFF-pcm-wav")
                self.assertEqual(out, {"text": f"{provider} transcript"})
                request, = self.requests
                self.assertEqual(str(request.url), expected_url)
                self.assertEqual(request.headers[auth_header], auth_value)
                body_text = request.content.decode("latin1")
                self.assertIn(expected_model, body_text)
                self.assertIn("audio.wav", body_text)

    async def test_gemini_accepts_webm_and_wav_directly(self):
        self.active = ("google", "models/gemini-3-flash-preview", "https://google.test/v1beta/", "synthetic-key")
        config = (await self.service.dispatch("dictation/config", {}))["providers"]["model"]
        self.assertTrue(config["configured"] and config["usesProviderConfig"])
        self.assertEqual(config["selectedModel"], "models/gemini-3-flash-preview")
        self.assertNotIn("synthetic-key", repr(config))

        for mime, expected_mime in (("audio/webm;codecs=opus", "audio/webm"), ("audio/wav", "audio/wav")):
            self.requests.clear()
            with self.client_for(httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [
                {"text": "Hidden thought", "thought": True}, {"text": " first"}, {"text": " second. "},
            ]}}]})):
                self.assertEqual(await self.send("model", mime, b"test recording"), {"text": "first second."})
            request, = self.requests
            self.assertEqual(str(request.url), "https://google.test/v1beta/models/gemini-3-flash-preview:generateContent")
            self.assertEqual(request.headers["x-goog-api-key"], "synthetic-key")
            payload = json.loads(request.content)
            self.assertNotIn("tools", payload)
            inline = payload["contents"][0]["parts"][1]["inline_data"]
            self.assertEqual(inline["mime_type"], expected_mime)
            self.assertEqual(b64decode(inline["data"]), b"test recording")

    async def test_gpt_audio_accepts_native_wav_and_mp3_without_ffmpeg(self):
        self.active = ("openai", "gpt-4o-audio-preview", "https://openai.test/v1", "synthetic-key")
        response = httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": " result "}}]})
        with self.client_for(response):
            self.assertEqual(await self.send("model", "audio/mpeg", b"mp3"), {"text": "result"})
        request, = self.requests
        self.assertEqual(str(request.url), "https://openai.test/v1/chat/completions")
        self.assertEqual(request.headers["Authorization"], "Bearer synthetic-key")
        payload = json.loads(request.content)
        self.assertNotIn("tools", payload)
        self.assertEqual(payload["modalities"], ["text"])
        self.assertEqual(payload["messages"][0]["content"][1]["input_audio"], {"format": "mp3", "data": "bXAz"})

        self.active = ("particraft_compatible", "gpt-audio-mini", "http://127.0.0.1:9000/chat/completions", None)
        self.requests.clear()
        with self.client_for(response):
            self.assertEqual(await self.send("model", "audio/wav", b"RIFFnativeWAV"), {"text": "result"})
        request, = self.requests
        self.assertEqual(str(request.url), "http://127.0.0.1:9000/chat/completions")
        self.assertNotIn("Authorization", request.headers)
        sound = json.loads(request.content)["messages"][0]["content"][1]["input_audio"]
        self.assertEqual(sound["format"], "wav")
        self.assertEqual(b64decode(sound["data"]), b"RIFFnativeWAV")

        # Without ffmpeg, unsupported webm on GPT-Audio returns a clean explicit error.
        with self.assertRaisesRegex(RpcError, "WAV or MP3"):
            await self.send("model", "audio/webm;codecs=opus", b"raw-webm")

    async def test_unsupported_models_oversized_recordings_and_failed_requests_remain_explicit(self):
        models = (
            ("openai", "gpt-5-mini"),
            ("google", "gemini-3.1-flash-live-preview"),
            ("google", "gemini-3.1-flash-image"),
            ("google", "gemini-3.8-flash-tts"),
            ("chatgpt_codex", "gpt-audio"),
            ("anthropic", "claude-sonnet"),
        )
        for provider, model in models:
            with self.subTest(provider=provider, model=model):
                self.active = (provider, model, "https://unused.test/v1", "synthetic-key")
                self.assertFalse(self.service._config()["providers"]["model"]["configured"])
                with self.assertRaisesRegex(RpcError, "does not support dictation"):
                    await self.send()

        self.active = ("openai", "gpt-audio", "https://openai.test/v1", "synthetic-key")
        with self.assertRaisesRegex(RpcError, "empty or too large"):
            await self.send("model", "audio/wav", b"\0" * (MODEL_AUDIO_BYTES + 1))
        with self.client_for(httpx.Response(401, text="synthetic-key should never appear")):
            with self.assertRaisesRegex(RpcError, r"^The dictation model returned HTTP 401\.$"):
                await self.send("model", "audio/wav")
        with self.client_for(httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {
            "content": "unfinished",
        }}]})):
            with self.assertRaisesRegex(RpcError, "did not return a complete transcript"):
                await self.send("model", "audio/wav")
