"""Protocol-level tests using a local browser callback and synthetic account data."""

import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from particraft_agent._brand import FAVICON_SVG, LOGO_SVG
from particraft_agent.agent import Agent, RpcError
from particraft_agent.desktop import DesktopExtensions
from particraft_agent.codex_subscription import (
    ACCOUNTS,
    DEFAULT_CODEX_MODELS,
    ISSUER,
    PLAN_SCOPE,
    RESOURCE,
    CodexSubscription,
)
from particraft_agent.model import ModelError
from particraft_agent.model_protocol import create_resilient_async_client, resolve_effective_proxy_mounts


# Synthetic key generated for this fixture only. Production verifies vendor JWKS.
MODULUS = base64.b64decode(
    "wOq1HYNiCc2ZEDljeN7Hh3v9f8CYFxZOdca9TyI3g+MjVnHKr5WI9bBWrAKFpTix3eo79KDmLzEjWorW7yPWDUnX"
    "m0TQYuJfn0iCjQf9seWdExDn33tQg0PSDLI/gqinV4O3EzefG50n4BVAuWtzGnxjIgrEZhKoCXh9q1v8I+hYjWTr"
    "Ufp1OElfbnMDbqSuR0LuFc4rmHezR4JTrmNk8u0TvZot53/oXHq8MM7HVMLU28l9E0Dq6XiJmwZ1/rDS7MZFFna"
    "A/BBLwEQwJZip8yfE3R2HyD9pO5ZL4nqbEVt6WMPYTXwWKACi5epwVMdzfz+tI4hAqz+xiYGvx6P82Q=="
)
PRIVATE_EXPONENT = int.from_bytes(base64.b64decode(
    "qoZNNhtOa6/q3qZ7wPnbkW0ONQC+75luHTlhWTO7sr7yG5VWPkKF3/bRhhZsoBEvWCOWf7RCA/EBeSVEu/oHWZOu"
    "G7eGJAJJ1/g2PgeUPs3iPFozPB46mu02HLbq4MnHsdnh2ADQiY4vEyp2HfBWvFC7J/owhLF1C3oQS4pxpCJSPDM"
    "4kYOV5xepknU9lQhTgnPGukWDmUglHv2thCYAeuo8vKuFVblRmeBC4PfUrvcdtvTr4YMAvRNc6t3dWqwgZmVgw6"
    "pc1gD3t32dOH4Q1kjA9abFlhHOYN6/rY/RAld3Fp5OhG+S9cMpZxVEabwKopFc/vruvLL5AulvSStZCQ=="
), "big")
ACCOUNT = "test-account"
CLIENT = "oaiapp_fixture"
MODEL = "fixture-codex"


def encoded(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def identity(nonce, audience=CLIENT, *, sub=ACCOUNT, iss=ISSUER, exp_offset=60, float_claims=False):
    header = encoded(json.dumps({"kid": "fixture", "alg": "RS256"}).encode())
    now = time.time()
    exp_val = (now + exp_offset) if float_claims else int(now + exp_offset)
    claims = {"sub": sub, "iss": iss, "aud": audience, "nonce": nonce, "exp": exp_val}
    if float_claims:
        claims["iat"] = now + 25.25
        claims["nbf"] = now + 20.5
    payload = encoded(json.dumps(claims).encode())
    prefix = f"{header}.{payload}"
    digest = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(prefix.encode()).digest()
    block = b"\x00\x01" + b"\xff" * (len(MODULUS) - len(digest) - 3) + b"\x00" + digest
    signature = pow(int.from_bytes(block, "big"), PRIVATE_EXPONENT, int.from_bytes(MODULUS, "big"))
    return f"{prefix}.{encoded(signature.to_bytes(len(MODULUS), 'big'))}"


def event(kind, **data):
    return "data: " + json.dumps({"type": kind, **data}) + "\n\n"


async def browser_callback(callback_url, **query):
    url = urlsplit(callback_url)
    reader, writer = await asyncio.open_connection(url.hostname, url.port)
    try:
        writer.write(f"GET {url.path}?{urlencode(query)} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
        await writer.drain()
        return await reader.read()
    finally:
        writer.close()
        await writer.wait_closed()


class SubscriptionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        test_dir = TemporaryDirectory()
        self.addCleanup(test_dir.cleanup)
        self.directory = Path(test_dir.name)
        self.requests = []
        self.auth = {}
        self.callbacks = []
        self.inference = []
        self.wrong_audience = False
        self.loop = asyncio.get_running_loop()
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.respond))
        self.addAsyncCleanup(self.client.aclose)
        self.account = CodexSubscription(self.client, self.directory, lambda data, encrypt: data[::-1])

    def account_session(self, **updates):
        session = {"access_token": "initial-access", "refresh_token": "initial-refresh", "scopes": PLAN_SCOPE,
                   "expires_at": time.time() + 300, "client_id": CLIENT, "subject": ACCOUNT, "id_token": "test-id",
                   "models": [{"id": MODEL, "name": "Test Codex"}]}
        self.account._save(session | updates)

    async def test_desktop_account_summaries_omit_credentials_and_url_paths(self):
        desktop = DesktopExtensions(self.client, self.directory, None)
        desktop.registry.codex = self.account
        desktop.registry.write({"format": 1, "providers": {
            "custom": {"base_url": "https://api.example.org/private/v1", "credential": "private-key"},
            "empty": {"base_url": "https://unused.example.org/", "credential": ""},
        }})
        self.assertEqual(await desktop(None, "providers/accounts", {}), {
            "accounts": {"custom": {"apiKeyConfigured": True, "host": "api.example.org"}},
        })
        self.assertEqual(await desktop(None, "providers/subscription-usage", {}), {
            "windows": [], "configured": False, "quotaSource": "none", "unavailableReason": None, "localWindows": [],
        })
        self.assertEqual(self.requests, [])

    async def test_display_labels_do_not_forward_tokens_or_arbitrary_claims(self):
        claims = {"sub": ACCOUNT, "name": "initial-refresh", "email": "initial-access",
                  "https://api.openai.com/auth": {"chatgpt_plan_type": "initial-access"}}
        self.account_session(id_token="a." + encoded(json.dumps(claims).encode()) + ".b")
        summary = self.account.account_details()
        self.assertNotIn("plan", summary)
        self.assertNotIn("initial-", json.dumps(summary))

    async def test_account_labels_and_usage_only_expose_supported_windows(self):
        self.assertEqual(await self.account.usage_windows(), [])
        self.assertEqual(self.requests, [])
        claims = {"sub": ACCOUNT, "email": "test@example.org", "name": "Studio",
                  "https://api.openai.com/auth": {"chatgpt_account_id": "acct42", "chatgpt_plan_type": "pro"}}
        self.account_session(id_token="a." + encoded(json.dumps(claims).encode()) + ".b")
        self.assertEqual(self.account.account_details(), {
            "email": "test@example.org", "name": "Studio", "plan": "ChatGPT Pro",
            "planBadge": "PRO", "planDetected": True,
        })
        week = {"used_percent": 20, "limit_window_seconds": 604800, "reset_at": 1900000000}
        five = {"used_percent": 40, "limit_window_seconds": 18000, "reset_at": 1800000000}
        response = {"primary_window": week, "secondary_window": five}
        def usage(request):
            self.assertEqual(str(request.url), "https://chatgpt.com/backend-api/wham/usage")
            self.assertEqual(request.headers["ChatGPT-Account-Id"], "acct42")
            self.assertEqual(request.headers["Authorization"], "Bearer initial-access")
            return httpx.Response(200, json={"rate_limit": response, "extra": "initial-refresh"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(usage)) as client:
            self.account.client = client
            self.assertEqual(await self.account.usage_windows(), [
                {"seconds": 18000, "usedPercent": 40, "resetAt": 1800000000},
                {"seconds": 604800, "usedPercent": 20, "resetAt": 1900000000},
            ])
            response.pop("secondary_window")
            self.assertEqual(await self.account.usage_windows(), [
                {"seconds": 604800, "usedPercent": 20, "resetAt": 1900000000},
            ])
            response["primary_window"] = {"limit_window_seconds": 3600, "used_percent": 2}
            self.assertEqual(await self.account.usage_windows(), [{"seconds": 18000, "usedPercent": 2}])
            response.clear()
            self.assertEqual(await self.account.usage_windows(), [])

    def respond(self, request):
        self.requests.append((request.method, str(request.url)))
        url = str(request.url)
        if url == f"{ACCOUNTS}/oauth/token":
            params = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
            self.assertEqual(params["client_id"], CLIENT)
            self.assertEqual(params["resource"], RESOURCE)
            if params["grant_type"] == "refresh_token":
                self.assertEqual(params["refresh_token"], "initial-refresh")
                return httpx.Response(200, json={"access_token": "refreshed-access", "expires_in": 3600})
            self.assertEqual(params["grant_type"], "authorization_code")
            self.assertEqual(params["code"], "issued-code")
            self.assertEqual(params["redirect_uri"], self.auth["redirect_uri"])
            self.assertEqual(self.auth["code_challenge"], encoded(hashlib.sha256(params["code_verifier"].encode()).digest()))
            return httpx.Response(200, json={
                "access_token": "authorized-access", "refresh_token": "authorized-refresh",
                "scope": PLAN_SCOPE, "expires_in": 3600,
                "id_token": identity(self.auth["nonce"], "wrong-client" if self.wrong_audience else CLIENT),
            })
        if url == f"{ISSUER}/.well-known/jwks.json":
            return httpx.Response(200, json={"keys": [{"kid": "fixture", "kty": "RSA", "n": encoded(MODULUS), "e": "AQAB"}]})
        if url == f"{RESOURCE}/models":
            self.assertIn(request.headers["Authorization"], {"Bearer authorized-access", "Bearer refreshed-access"})
            return httpx.Response(200, json={"models": [
                {"slug": "hidden-model", "visibility": "hide"},
                {"slug": MODEL, "display_name": "Test Codex", "visibility": "list"},
                {"slug": MODEL, "display_name": "Duplicate", "visibility": "list"},
            ]})
        if url == f"{RESOURCE}/responses":
            self.assertEqual(request.headers["Authorization"], "Bearer initial-access")
            self.inference.append(json.loads(request.content))
            if getattr(self, "reject_cache", False) and "prompt_cache_key" in self.inference[-1]:
                return httpx.Response(400, json={"error": {"message": "Unsupported prompt_cache_key"}})
            return httpx.Response(200, content=self.streams.pop(0))
        if url == f"{ACCOUNTS}/oauth/revoke":
            return httpx.Response(503)
        raise AssertionError("Unexpected request destination")

    def open_browser(self, authorization_url, deny=False):
        parsed = urlsplit(authorization_url)
        self.assertEqual(parsed._replace(query="").geturl(), f"{ACCOUNTS}/authorize")
        self.auth = {key: values[0] for key, values in parse_qs(parsed.query).items()}

        async def return_to_app():
            uri = self.auth["redirect_uri"]
            rejected = await browser_callback(uri, state="wrong", code="invalid", client_id=CLIENT)
            self.assertIn(b"400 Bad Request", rejected)
            fields = {"error": "access_denied"} if deny else {"code": "issued-code", "client_id": CLIENT}
            return await browser_callback(uri, state=self.auth["state"], **fields)

        self.loop.call_soon_threadsafe(lambda: self.callbacks.append(asyncio.create_task(return_to_app())))
        return True

    async def test_authorization_enrolls_host_verifies_identity_and_lists_account_models(self):
        with patch("particraft_agent.codex_subscription.webbrowser.open", self.open_browser):
            models = await self.account.authenticate()
        self.assertIn(b"200 OK", await self.callbacks[0])
        self.assertEqual(models, [{"id": MODEL, "name": "Test Codex"}])
        self.assertEqual(models, self.account.catalog())
        self.assertEqual(self.auth["client_id"], "dynamic_agent_client")
        self.assertEqual(self.auth["agent_name_hint"], "PartiCraft")
        self.assertEqual(self.auth["resource"], RESOURCE)
        self.assertIn(PLAN_SCOPE, self.auth["scope"].split())
        self.assertEqual(self.auth["ext_agent_host_id"], self.account.host_path.read_text("ascii"))
        self.assertNotIn(b"authorized-access", self.account.secret_path.read_bytes())

    async def test_hub023_switch_registers_new_client_and_preserves_active_account_until_verified(self):
        self.account_session()
        desktop = DesktopExtensions(self.client, self.directory, None)
        desktop.registry.codex = self.account
        agent = Agent(None, lambda response: None, extensions=desktop)
        await agent._dispatch("initialize", {"protocolVersion": 1})
        method = "_particraft/providers/config/authenticate"
        provider = {"providerId": "chatgpt_codex"}
        old_model = self.account.model(MODEL)
        old_shared_scope = type(old_model)(self.account, "shared-model", old_model.identity).replay_scope
        old_blob = self.account.secret_path.read_bytes()
        old_host = self.account._host_id()
        new_client = "oaiapp_another_workspace"
        new_catalog = [{"id": name, "name": name} for name in ("alternate-model", "shared-model")]
        token_requests = []

        def open_browser(url, *, deny=False):
            params = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
            self.auth = params
            fields = {
                "state": params["state"],
                "code": "issued-code",
                "client_id": new_client,
            }
            if deny or params["client_id"] != "dynamic_agent_client":
                fields |= {
                    "error": "access_denied",
                    "error_description": "3p_login_workspace_scope_denied alongside issued-code",
                    "request_id": "req_workspace_test",
                }
            uri = params["redirect_uri"]
            self.loop.call_soon_threadsafe(
                lambda: self.callbacks.append(asyncio.create_task(browser_callback(uri, **fields)))
            )
            return True

        async def respond(request):
            if request.url.path == "/api/accounts/oauth/token":
                params = parse_qs(request.content.decode())
                token_requests.append(params["client_id"][0])
                self.assertEqual(params["client_id"], [new_client])
                self.assertEqual(params["redirect_uri"], [self.auth["redirect_uri"]])
                self.assertEqual(self.account.secret_path.read_bytes(), old_blob)
                return httpx.Response(200, json={
                    "access_token": "alternate-access",
                    "refresh_token": "alternate-refresh",
                    "scope": PLAN_SCOPE,
                    "expires_in": 3600,
                    "id_token": identity(self.auth["nonce"], new_client, sub="alternate-subject"),
                })
            if request.url.path == "/v1/models":
                self.assertEqual(request.headers["Authorization"], "Bearer alternate-access")
                self.assertEqual(self.account._load()["subject"], "alternate-subject")
                return httpx.Response(200, json={"data": new_catalog})
            return self.respond(request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            self.account.client = client
            with patch("particraft_agent.codex_subscription.webbrowser.open", open_browser):
                result = await agent._dispatch(method, {**provider, "newAccount": True})
            self.assertTrue(result["status"]["isConfigured"])
            self.assertIn(b"200 OK", await self.callbacks[0])
            self.assertEqual(self.auth["agent_name_hint"], "PartiCraft")
            self.assertNotIn("id_token_hint", self.auth)
            self.assertNotIn("login_hint", self.auth)
            self.assertEqual(self.auth["ext_agent_host_id"], old_host)
            self.assertEqual(self.account.catalog(), new_catalog)
            self.assertEqual(desktop.registry.defaults()["modelId"], "alternate-model")
            self.assertNotEqual(old_shared_scope, self.account.model("shared-model").replay_scope)
            with self.assertRaisesRegex(ModelError, "account changed"):
                await self.account.access_token(old_model.identity)

            new_blob = self.account.secret_path.read_bytes()
            with patch("particraft_agent.codex_subscription.webbrowser.open", lambda url: open_browser(url, deny=True)):
                with self.assertRaises(RpcError) as denied:
                    await agent._dispatch(method, {**provider, "newAccount": True})
            self.assertEqual(denied.exception.data["errorCode"], "3p_login_workspace_scope_denied")
            self.assertEqual(denied.exception.data["requestId"], "req_workspace_test")
            self.assertNotIn("issued-code", str(denied.exception.data))
            callback = await self.callbacks[1]
            self.assertIn(b"req_workspace_test", callback)
            self.assertNotIn(b"issued-code", callback)
            self.assertEqual(self.account.secret_path.read_bytes(), new_blob)
            self.assertEqual(self.account.catalog(), new_catalog)
            self.assertEqual(token_requests, [new_client])

    async def test_hub023_reauthorize_uses_original_registration_and_rejects_other_identity(self):
        self.account_session()
        old_blob = self.account.secret_path.read_bytes()
        issuer_calls = []
        response_subject = ACCOUNT

        def respond(request):
            if request.url.path == "/api/accounts/oauth/token":
                params = parse_qs(request.content.decode())
                issuer_calls.append(params["client_id"])
                return httpx.Response(200, json={
                    "access_token": "authorized-access", "refresh_token": "renewed-refresh",
                    "scope": PLAN_SCOPE, "expires_in": 3600,
                    "id_token": identity(self.auth["nonce"], sub=response_subject),
                })
            return self.respond(request)

        def open_browser(url, client_id=None):
            self.auth = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
            fields = {"state": self.auth["state"], "code": "issued-code"}
            if client_id is not None:
                fields["client_id"] = client_id
            self.loop.call_soon_threadsafe(
                lambda: self.callbacks.append(asyncio.create_task(browser_callback(self.auth["redirect_uri"], **fields)))
            )
            return True

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            self.account.client = client
            with patch("particraft_agent.codex_subscription.webbrowser.open",
                       lambda url: open_browser(url, "oaiapp_wrong_workspace")):
                with self.assertRaisesRegex(ModelError, "different client ID"):
                    await self.account.authenticate(new_account=False)
            self.assertIn(b"400 Bad Request", await self.callbacks[0])
            self.assertEqual(issuer_calls, [])
            self.assertEqual(old_blob, self.account.secret_path.read_bytes())

            response_subject = "another-subject"
            with patch("particraft_agent.codex_subscription.webbrowser.open", open_browser):
                with self.assertRaisesRegex(ModelError, "different sign-in identity"):
                    await self.account.authenticate(new_account=False)
                self.assertEqual(old_blob, self.account.secret_path.read_bytes())
                response_subject = ACCOUNT
                result = await self.account.authenticate(new_account=False)
            self.assertIn(b"400 Bad Request", await self.callbacks[1])
            self.assertIn(b"200 OK", await self.callbacks[2])
            self.assertEqual(issuer_calls, [[CLIENT], [CLIENT]])
            self.assertEqual(self.auth["client_id"], CLIENT)
            self.assertEqual(self.auth["id_token_hint"], "test-id")
            self.assertNotIn("agent_name_hint", self.auth)
            self.assertEqual(self.account._load()["refresh_token"], "renewed-refresh")
            self.assertEqual(result[0]["id"], MODEL)

    async def test_hub023_catalog_refresh_cannot_return_models_from_inactive_registration(self):
        self.account_session()
        refreshing = asyncio.Event()
        switched = asyncio.Event()

        async def old_catalog(token):
            self.assertEqual(token, "initial-access")
            refreshing.set()
            await switched.wait()
            return [{"id": "old-model", "name": "Old model"}]

        current_models = [{"id": "new-model", "name": "New model"}]
        with patch.object(self.account, "_catalog", old_catalog):
            pending = asyncio.create_task(self.account.models())
            try:
                await asyncio.wait_for(refreshing.wait(), 3)
                self.account_session(
                    access_token="another-access",
                    client_id="oaiapp_other",
                    subject="other-account",
                    models=current_models,
                )
            finally:
                switched.set()
            self.assertEqual(await pending, current_models)
        self.assertEqual(self.account.catalog(), current_models)

    async def test_hub023_cancel_waits_for_listener_and_returns_false_after_commit(self):
        self.account_session()
        old_blob = self.account.secret_path.read_bytes()
        desktop = DesktopExtensions(self.client, self.directory, None)
        desktop.registry.codex = self.account
        replies = asyncio.Queue()
        agent = Agent(None, replies.put_nowait, extensions=desktop)
        await agent._dispatch("initialize", {"protocolVersion": 1})
        self.addAsyncCleanup(agent.shutdown)
        method = "_particraft/providers/config/authenticate"
        provider = {"providerId": "chatgpt_codex"}
        browser = asyncio.Queue()
        catalog_started = asyncio.Event()
        release_catalog = asyncio.Event()
        original_catalog = self.account._catalog

        def open_without_callback(url):
            self.loop.call_soon_threadsafe(browser.put_nowait, url)
            return True

        async def slow_catalog(token):
            catalog_started.set()
            await release_catalog.wait()
            return await original_catalog(token)

        def send(request_id, operation, attempt_id):
            agent.receive({
                "jsonrpc": "2.0", "id": request_id, "method": operation,
                "params": {**provider, "attemptId": attempt_id},
            })

        with patch("particraft_agent.codex_subscription.webbrowser.open", open_without_callback):
            send(1, method, "pending")
            request = await asyncio.wait_for(browser.get(), 3)
            params = parse_qs(urlsplit(request).query)
            send(2, method + "/cancel", "unknown")
            self.assertEqual((await asyncio.wait_for(replies.get(), 3))["result"], {"cancelled": False})
            send(3, method + "/cancel", "pending")
            responses = {}
            for _ in range(2):
                reply = await asyncio.wait_for(replies.get(), 3)
                responses[reply["id"]] = reply
            self.assertEqual(responses[3]["result"], {"cancelled": True})
            self.assertEqual(responses[1]["error"]["data"]["reason"], "oauth_cancelled")
            with self.assertRaises(OSError):
                await browser_callback(params["redirect_uri"][0], state=params["state"][0], code="late")
        self.assertEqual(self.account.secret_path.read_bytes(), old_blob)
        self.assertEqual(self.requests, [])

        with patch("particraft_agent.codex_subscription.webbrowser.open", self.open_browser), \
                patch.object(self.account, "_catalog", slow_catalog):
            send(4, method, "committed")
            try:
                await asyncio.wait_for(catalog_started.wait(), 3)
                send(5, method + "/cancel", "committed")
                self.assertEqual((await asyncio.wait_for(replies.get(), 3))["result"], {"cancelled": False})
            finally:
                release_catalog.set()
            self.assertTrue((await asyncio.wait_for(replies.get(), 3))["result"]["status"]["isConfigured"])
            self.assertIn(b"200 OK", await self.callbacks[0])
        send(6, method + "/cancel", "committed")
        self.assertEqual((await asyncio.wait_for(replies.get(), 3))["result"], {"cancelled": False})

    async def test_hub023_legacy_transport_uses_oauth_without_cli_probe_or_launch(self):
        desktop = DesktopExtensions(self.client, self.directory, None)
        desktop.registry.codex = self.account
        registry = desktop.registry
        provider = {"providerId": "chatgpt_codex"}
        fixture = self.directory / "codex.cmd"
        fixture.write_text("exit /b 1", encoding="ascii")
        with patch.dict(os.environ, {
            "PARTICRAFT_CODEX_BIN": str(fixture), "PARTICRAFT_CODEX_TRANSPORT": "cli",
        }), patch("subprocess.Popen", side_effect=AssertionError("CLI process launched")) as spawn, \
                patch("shutil.which", side_effect=AssertionError("CLI executable probed")) as probe, \
                patch("particraft_agent.codex_subscription.webbrowser.open", self.open_browser):
            for legacy_mode in ("auto", "cli"):
                registry.write({"format": 1, "defaults": {}, "providers": {
                    "chatgpt_codex": {"codex_transport": legacy_mode, "codex_bin_path": str(fixture)},
                }})
                entries = (await registry.dispatch("providers/list", {"providerIds": ["chatgpt_codex"]}))["entries"]
                self.assertFalse(entries[0]["configured"])
                fields = (await registry.dispatch("providers/config/read", provider))["fields"]
                self.assertEqual({field["key"]: field["value"] for field in fields}["CODEX_TRANSPORT"], "oauth")
                await registry.dispatch("providers/config/save", {**provider, "fields": [
                    {"key": "CODEX_TRANSPORT", "value": legacy_mode},
                    {"key": "CODEX_BIN_PATH", "value": str(fixture)},
                ]})
                self.assertEqual(registry.read()["providers"]["chatgpt_codex"], {"codex_transport": "oauth"})
            await registry.dispatch("providers/config/authenticate", provider)
            self.assertEqual(await registry.dispatch("providers/readiness/check", provider),
                             {"ready": True, "transport": "oauth"})
            self.assertEqual(registry.model_for().name, MODEL)
            self.assertEqual(await registry.refresh("chatgpt_codex"), registry.codex.catalog())
            await registry.dispatch("providers/config/delete", provider)
            self.assertFalse(registry.configured("chatgpt_codex"))
        self.assertIn(b"200 OK", await self.callbacks[0])
        spawn.assert_not_called()
        probe.assert_not_called()
        self.assertEqual(fixture.read_text(encoding="ascii"), "exit /b 1")

    async def test_denial_and_wrong_audience_never_enroll_account(self):
        with patch("particraft_agent.codex_subscription.webbrowser.open", lambda url: self.open_browser(url, deny=True)):
            with self.assertRaisesRegex(ModelError, "authorization was denied"):
                await self.account.authenticate()
        self.assertIn(b"400 Bad Request", await self.callbacks[0])
        self.assertEqual(self.requests, [])
        self.wrong_audience = True
        with patch("particraft_agent.codex_subscription.webbrowser.open", self.open_browser):
            with self.assertRaisesRegex(ModelError, "invalid sign-in identity"):
                await self.account.authenticate()
        self.assertIn(b"400 Bad Request", await self.callbacks[1])
        self.assertFalse(self.account.configured())
        self.assertNotIn(("GET", f"{RESOURCE}/models"), self.requests)

    async def test_refresh_is_persisted_and_local_logout_survives_remote_revoke_failure(self):
        self.account_session(expires_at=1)
        self.assertEqual((await self.account.models())[0]["id"], MODEL)
        self.assertEqual(self.account._load()["access_token"], "refreshed-access")
        await self.account.logout()
        self.assertIn(("POST", f"{ACCOUNTS}/oauth/revoke"), self.requests)
        self.assertFalse(self.account.configured())

    async def test_cache_key_fallback_does_not_replay_success(self):
        self.account_session()
        self.reject_cache = True
        self.streams = [event("response.completed", response={"output": [
            {"type": "message", "content": [{"type": "output_text", "text": "done"}]}
        ]})] * 2
        model = self.account.model(MODEL)

        async def emit(text):
            pass

        for content in ("one", "two"):
            turn = await model.complete([{"role": "user", "content": content}], [], emit)
            self.assertEqual(turn.content, "done")
            if content == "one":
                self.assertEqual([a["retry_reason"] for a in turn.attempts], [None, "transport_retry"])
        self.assertEqual(["prompt_cache_key" in p for p in self.inference], [True, False, False])

    async def test_stream_replays_completed_function_and_private_reasoning_items(self):
        self.account_session()
        encrypted = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": "encrypted-fixture"}
        function = {"type": "function_call", "namespace": "particraft", "call_id": "call_1",
                    "name": "measure", "arguments": '{"id":1}'}
        self.streams = [
            event("response.output_text.delta", delta="Inspecting.") +
            event("response.completed", response={"status": "completed", "output": [encrypted, function]}),
            event("response.completed", response={"output": [
                {"type": "message", "content": [{"type": "output_text", "text": "Done."}]}
            ]}),
        ]
        model = self.account.model(MODEL)
        messages = [{"role": "system", "content": "Be precise."}, {"role": "user", "content": "Check the plate."}]
        tools = [{"type": "function", "function": {"name": "measure", "description": "Measure part",
                                                  "parameters": {"type": "object"}}}]
        displayed = []

        async def emit(text):
            displayed.append(text)

        turn = await model.complete(messages, tools, emit)
        self.assertEqual(turn.finish_reason, "tool_calls")
        self.assertEqual(turn.replay, [encrypted])
        self.assertEqual(displayed, ["Inspecting."])
        assistant = {"role": "assistant", "content": turn.content, "tool_calls": turn.calls}
        messages += [assistant, {"role": "tool", "tool_call_id": "call_1", "content": '{"width":12}'}]
        second = await model.complete(messages, tools, emit, replay={id(assistant): turn.replay})
        self.assertEqual((second.finish_reason, second.content), ("stop", "Done."))
        self.assertEqual(displayed, ["Inspecting.", "Done."])
        first_payload, continuation = self.inference
        self.assertEqual(first_payload["model"], MODEL)
        self.assertEqual(first_payload["instructions"], "Be precise.")
        self.assertEqual(first_payload["tools"][0]["name"], "particraft")
        self.assertFalse(continuation["store"])
        self.assertTrue(continuation["stream"])
        self.assertIn(encrypted, continuation["input"])
        self.assertIn(function, continuation["input"])
        self.assertIn({"type": "function_call_output", "call_id": "call_1", "output": '{"width":12}'},
                      continuation["input"])

    async def test_unfinished_stream_and_changed_account_reject_pending_calls(self):
        self.account_session()
        self.streams = [event("response.output_item.added", item={
            "type": "function_call", "call_id": "call_partial", "name": "measure", "arguments": "{}"
        })]
        model = self.account.model(MODEL)

        async def emit(text):
            self.fail(text)

        with self.assertRaisesRegex(ModelError, "without a complete response"):
            await model.complete([{"role": "user", "content": "Check."}], [], emit)
        self.account_session(subject="a-different-account")
        with self.assertRaisesRegex(ModelError, "account changed"):
            await model.complete([{"role": "user", "content": "Check."}], [], emit)
        self.assertEqual(len(self.inference), 1)

    async def test_hub018_centered_industrial_callback_html_official_logo_and_duplicate_head_favicon(self):
        duplicate_replies: list[bytes] = []

        def open_browser_with_probes(authorization_url: str) -> bool:
            parsed = urlsplit(authorization_url)
            self.auth = {key: values[0] for key, values in parse_qs(parsed.query).items()}

            async def drive_callbacks():
                uri = self.auth["redirect_uri"]
                u = urlsplit(uri)

                # 1) Neither favicon requests nor HEAD may consume the callback future.
                for raw_req in (
                    b"HEAD /favicon.ico HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
                    b"GET /favicon.ico HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
                    f"HEAD {u.path}?{urlencode({'state': self.auth['state']})} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode(),
                ):
                    r, w = await asyncio.open_connection(u.hostname, u.port)
                    try:
                        w.write(raw_req)
                        await w.drain()
                        headers, body = (await r.read()).split(b"\r\n\r\n", 1)
                        if b"/favicon.ico" in raw_req:
                            self.assertIn(b"200 OK", headers)
                            self.assertIn(b"Content-Type: image/svg+xml", headers)
                            self.assertIn(f"Content-Length: {len(FAVICON_SVG)}".encode(), headers)
                            self.assertEqual(body, FAVICON_SVG if raw_req.startswith(b"GET") else b"")
                        else:
                            self.assertIn(b"204 No Content", headers)
                            self.assertEqual(body, b"")
                    finally:
                        w.close()
                        await w.wait_closed()

                # 2) Two concurrent callbacks with the SAME valid state (browser prefetch + main navigation)
                first_cb, second_cb = await asyncio.gather(
                    browser_callback(uri, state=self.auth["state"], code="issued-code", client_id=CLIENT),
                    browser_callback(uri, state=self.auth["state"], code="issued-code", client_id=CLIENT),
                )
                duplicate_replies.extend([first_cb, second_cb])
                return first_cb

            self.loop.call_soon_threadsafe(lambda: self.callbacks.append(asyncio.create_task(drive_callbacks())))
            return True

        with patch("particraft_agent.codex_subscription.webbrowser.open", open_browser_with_probes):
            models = await self.account.authenticate()
        await self.callbacks[0]
        self.assertEqual(models, [{"id": MODEL, "name": "Test Codex"}])
        self.assertEqual(len(duplicate_replies), 2)
        for raw_reply in duplicate_replies:
            text = raw_reply.decode("utf-8")
            self.assertIn("HTTP/1.1 200 OK", text)
            self.assertIn("Content-Type: text/html; charset=utf-8", text)
            self.assertIn("min-height: 100vh", text)
            self.assertIn("display: flex", text)
            self.assertIn("align-items: center", text)
            self.assertIn("justify-content: center", text)
            self.assertIn("img-src data:", text)
            self.assertNotIn("data:image/png", text)
            self.assertIn(LOGO_SVG, text)
            self.assertIn("登录已完成", text)
            self.assertIn("Sign-in complete. Return to PartiCraft.", text)

    async def test_hub018_concurrent_relogin_cancels_previous_listener_and_never_deadlocks_lock(self):
        first_opened = asyncio.Event()
        captured_urls: list[str] = []

        def open_first(url: str) -> bool:
            captured_urls.append(url)
            self.loop.call_soon_threadsafe(first_opened.set)
            return True

        with patch("particraft_agent.codex_subscription.webbrowser.open", open_first):
            first_task = asyncio.create_task(self.account.authenticate())
            await asyncio.wait_for(first_opened.wait(), timeout=3.0)

            # While first auth waits on 600s browser callback, self.lock MUST NOT be held:
            self.assertFalse(self.account.lock.locked())
            self.assertFalse(self.account.configured())
            self.assertEqual(self.account.catalog(), [])

        # User clicks Sign-in a second time -> first listener cancelled immediately, second completes!
        with patch("particraft_agent.codex_subscription.webbrowser.open", self.open_browser):
            second_models = await asyncio.wait_for(self.account.authenticate(), timeout=5.0)
        self.assertEqual(second_models, [{"id": MODEL, "name": "Test Codex"}])
        with self.assertRaisesRegex(ModelError, "cancelled"):
            await asyncio.wait_for(first_task, timeout=2.0)

    async def test_hub018_clock_skew_float_claims_omitted_scope_multi_jwk_account_switch_and_corrupted_self_heal(self):
        # 1) Corrupted existing DPAPI file must NOT block configured(), catalog(), or re-login
        self.account.secret_path.parent.mkdir(parents=True, exist_ok=True)
        self.account.secret_path.write_bytes(b"\xff\x00corrupted-dpapi-blob")

        def strict_protect(data: bytes, encrypt: bool) -> bytes:
            if not encrypt and data.startswith(b"\xff\x00"):
                raise RuntimeError("DPAPI CryptUnprotectData failed")
            return data[::-1]

        self.account.protect = strict_protect
        self.assertFalse(self.account.configured())
        self.assertEqual(self.account.catalog(), [])

        new_client = "oaiapp_switched_client"
        new_subject = "switched-account-sub"
        transient_token_failures = {"left": 1}

        def custom_respond(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == f"{ACCOUNTS}/oauth/token":
                if transient_token_failures["left"] > 0:
                    transient_token_failures["left"] -= 1
                    raise httpx.ProxyError("Transient local proxy socket reset")
                params = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
                # RFC 6749 §5.1 omitted scope + float expires_in + clock-skewed (-30.5s) float JWT + trailing slash iss
                return httpx.Response(
                    200,
                    json={
                        "access_token": "switched-access-tok",
                        "refresh_token": "switched-refresh-tok",
                        "expires_in": 3600.75,
                        "id_token": identity(
                            self.auth["nonce"],
                            audience=new_client,
                            sub=new_subject,
                            iss=f"{ISSUER}/",
                            exp_offset=-30.5,
                            float_claims=True,
                        ),
                    },
                )
            if url == f"{ISSUER}/.well-known/jwks.json":
                # Multi-key JWKS including another RSA key with same kid first (key rollover resilience)
                wrong_mod = (b"\x81" + MODULUS[1:-1] + b"\x03")
                return httpx.Response(
                    200,
                    json={
                        "keys": [
                            {"kid": "other", "kty": "RSA", "n": encoded(MODULUS), "e": "AQAB"},
                            {"kid": "fixture", "kty": "RSA", "n": encoded(wrong_mod), "e": "AQAB"},
                            {"kid": "fixture", "kty": "RSA", "n": encoded(MODULUS), "e": "AQAB"},
                        ]
                    },
                )
            if url == f"{RESOURCE}/models":
                # Standard OpenAI {"data": [...]} payload structure
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {"id": "text-embedding-3-large"},
                            {"id": "gpt-5.3-codex", "name": "GPT-5.3 Codex"},
                        ]
                    },
                )
            raise AssertionError(f"Unexpected URL {url}")

        async with httpx.AsyncClient(transport=httpx.MockTransport(custom_respond)) as custom_http:
            self.account.client = custom_http

            def open_switch_browser(url: str) -> bool:
                parsed = urlsplit(url)
                self.auth = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                self.loop.call_soon_threadsafe(
                    lambda: self.callbacks.append(
                        asyncio.create_task(
                            browser_callback(
                                self.auth["redirect_uri"],
                                state=self.auth["state"],
                                code="switch-code",
                                client_id=new_client,
                            )
                        )
                    )
                )
                return True

            # First login heals corrupted DPAPI file
            with patch("particraft_agent.codex_subscription.webbrowser.open", open_switch_browser):
                models_1 = await self.account.authenticate()
            self.assertEqual(models_1, [{"id": "gpt-5.3-codex", "name": "GPT-5.3 Codex"}])
            self.assertEqual(self.account._load()["subject"], new_subject)
            self.assertEqual(self.account._load()["client_id"], new_client)

            # Explicit account switching registers a different client FROM (oaiapp_fixture, test-account) TO (new_client, new_subject)
            self.account_session(client_id=CLIENT, subject=ACCOUNT)
            with patch("particraft_agent.codex_subscription.webbrowser.open", open_switch_browser):
                models_2 = await self.account.authenticate(new_account=True)
            self.assertEqual(models_2, [{"id": "gpt-5.3-codex", "name": "GPT-5.3 Codex"}])
            saved = self.account._load()
            self.assertEqual(saved["client_id"], new_client)
            self.assertEqual(saved["subject"], new_subject)

    async def test_hub018_catalog_failure_still_persists_credentials_and_falls_back_to_default_codex_models(self):
        catalog_attempts = {"count": 0}

        def failing_catalog_respond(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == f"{ACCOUNTS}/oauth/token":
                return httpx.Response(
                    200,
                    json={
                        "access_token": "persisted-despite-503",
                        "refresh_token": "persisted-refresh",
                        "scope": PLAN_SCOPE,
                        "expires_in": 3600,
                        "id_token": identity(self.auth["nonce"], CLIENT),
                    },
                )
            if url == f"{ISSUER}/.well-known/jwks.json":
                return httpx.Response(
                    200,
                    json={"keys": [{"kid": "fixture", "kty": "RSA", "n": encoded(MODULUS), "e": "AQAB"}]},
                )
            if url == f"{RESOURCE}/models":
                catalog_attempts["count"] += 1
                return httpx.Response(503, json={"error": {"message": "Models service temporarily overloaded"}})
            raise AssertionError(f"Unexpected URL {url}")

        async with httpx.AsyncClient(transport=httpx.MockTransport(failing_catalog_respond)) as custom_http:
            self.account.client = custom_http
            with patch("particraft_agent.codex_subscription.webbrowser.open", self.open_browser):
                models = await self.account.authenticate()
            cb_html = (await self.callbacks[0]).decode("utf-8")
            self.assertIn("HTTP/1.1 200 OK", cb_html)
            # Retried GET /v1/models once (2 total attempts), saved credentials anyway, and returned fallback models!
            self.assertEqual(catalog_attempts["count"], 2)
            self.assertTrue(self.account.configured())
            self.assertEqual([m["id"] for m in models], [m["id"] for m in DEFAULT_CODEX_MODELS])
            self.assertEqual(self.account._load()["access_token"], "persisted-despite-503")

    async def test_hub018_error_callback_renders_escaped_diagnostic_stage_and_redacts_all_secrets(self):
        leaked_jwt = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJzZWNyZXQifQ.sig_secret_12345"

        def hostile_error_respond(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url == f"{ACCOUNTS}/oauth/token":
                params = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
                # Hostile upstream echoes raw code, code_verifier, Bearer token, JWT, and XSS tag!
                evil_desc = (
                    f"<script>alert(1)</script> code={params['code']} "
                    f"verifier={params['code_verifier']} Bearer super_secret_bearer_tok {leaked_jwt}"
                )
                return httpx.Response(
                    400,
                    json={"error": "invalid_grant", "error_description": evil_desc},
                )
            raise AssertionError(f"Unexpected URL {url}")

        async with httpx.AsyncClient(transport=httpx.MockTransport(hostile_error_respond)) as custom_http:
            self.account.client = custom_http
            with patch("particraft_agent.codex_subscription.webbrowser.open", self.open_browser):
                with self.assertRaises(ModelError) as err_ctx:
                    await self.account.authenticate()

            err_text = str(err_ctx.exception)
            cb_raw = (await self.callbacks[0]).decode("utf-8")

            self.assertIn("HTTP/1.1 400 Bad Request", cb_raw)
            self.assertIn("Content-Type: text/html; charset=utf-8", cb_raw)
            self.assertIn(LOGO_SVG, cb_raw)
            self.assertIn("登录未完成", cb_raw)
            self.assertIn("Sign-in failed. Return to PartiCraft.", cb_raw)
            self.assertIn("token_exchange", cb_raw)
            self.assertIn("invalid_grant", cb_raw)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", cb_raw)
            self.assertNotIn("<script>alert(1)</script>", cb_raw)

            for forbidden_secret in ("issued-code", "super_secret_bearer_tok", leaked_jwt):
                self.assertNotIn(forbidden_secret, cb_raw)
                self.assertNotIn(forbidden_secret, err_text)

    async def test_hub018_explicit_missing_plan_scope_and_windows_proxy_integration(self):
        # 1) Explicit scope missing chatgpt.tokens.use.direct gives clear bilingual subscription guidance
        def no_plan_scope_respond(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "access_token": "free-tier-tok",
                    "refresh_token": "free-tier-ref",
                    "scope": "openid profile email offline_access",
                    "expires_in": 3600,
                    "id_token": identity(self.auth["nonce"], CLIENT),
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(no_plan_scope_respond)) as custom_http:
            self.account.client = custom_http
            with patch("particraft_agent.codex_subscription.webbrowser.open", self.open_browser):
                with self.assertRaisesRegex(ModelError, "chatgpt\\.tokens\\.use\\.direct"):
                    await self.account.authenticate()
            cb_text = (await self.callbacks[0]).decode("utf-8")
            self.assertIn("chatgpt.tokens.use.direct", cb_text)
            self.assertNotIn("free-tier-tok", cb_text)

        # 2) Proxy integration: NO_PROXY + Registry proxy + missing socksio creates working resilient client
        mounts = resolve_effective_proxy_mounts(
            {"NO_PROXY": "127.0.0.1,localhost,::1", "ALL_PROXY": "socks5://127.0.0.1:7891"},
            registry_proxies={"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"},
            socks_available=False,
        )
        self.assertEqual(mounts["https://"], "http://127.0.0.1:7890")
        self.assertIsNone(mounts["all://127.0.0.1"])
        async with create_resilient_async_client(timeout=5.0, trust_env=True) as resilient_client:
            self.assertTrue(resilient_client._trust_env)
