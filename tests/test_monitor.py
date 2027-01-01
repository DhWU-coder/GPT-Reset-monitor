"""固定样本回归测试，不访问 X，不消耗模型额度，也不发送实际通知。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from reset_monitor import intelligence, sources
from reset_monitor.server import application
from reset_monitor.service import Monitor, overview
from reset_monitor.storage import Settings, Store, now

PREVIEW = "2138509638547222619"
TIMING = "2138759663550452084"
DONE = "2138805081932001443"
EXPECTED = 1798765200


def result(ident=TIMING, expected="2026-12-31T17:00:00-08:00"):
    item = {"id": ident, "kind": "scheduled", "expected": expected, "summary": "预计九点", "scope": ""}
    return json.dumps({"items": [item]})


def analyzed(ident, kind, expected=None):
    return {
        **sources.post(ident, "示例", "feed", verified=True),
        "analysis": {"kind": kind, "expected": expected, "summary": "测试"},
    }


class Logic(unittest.TestCase):
    def test_id_and_author(self):
        self.assertEqual(sources.post_id(sources.BASE + DONE + "?s=20"), DONE)
        self.assertEqual(sources.post(DONE, "测试", "feed")["at"], 1798765843)
        for bad in (
            "https://x.com/other/status/" + DONE,
            "https://example.com/thsottiaux/status/" + DONE,
            sources.BASE + "1",
            "file:///tmp/x",
        ):
            with self.assertRaises(ValueError):
                sources.post_id(bad)

    def test_time_and_mismatched_ids(self):
        rows = [sources.post(TIMING, "测试", "feed")]
        self.assertEqual(intelligence.parse(result(), rows)[TIMING]["expected"], EXPECTED)
        self.assertEqual(intelligence.parse(result(expected=None), rows)[TIMING]["kind"], "announced")
        with self.assertRaises(ValueError):
            intelligence.parse(result(DONE), rows)
        with self.assertRaises(ValueError):
            intelligence.parse(result(expected="2027-01-01T01:00:00"), rows)

    def test_sequence(self):
        # 到了预计时间而尚无完成公告时，不虚构已重置。
        posts = [analyzed(PREVIEW, "announced"), analyzed(TIMING, "scheduled", EXPECTED)]
        state = overview([], posts, EXPECTED + 30)
        self.assertEqual(state["upcoming"]["expected"], EXPECTED)
        self.assertIsNone(state["latest"])
        posts.append(analyzed(DONE, "completed"))
        event = {"post_id": DONE, "at": 1798765843, "state": "confirmed", "kind": "completed"}
        state = overview([event], posts, EXPECTED + 700)
        self.assertIsNone(state["upcoming"])
        self.assertEqual(len(state["history"]), 1)
        self.assertEqual(state["latest"]["post_id"], DONE)

    def test_banked_and_cancelled(self):
        state = overview(
            [],
            [
                analyzed(PREVIEW, "scheduled", EXPECTED),
                analyzed(TIMING, "cancelled"),
                analyzed(DONE, "banked"),
            ],
            EXPECTED + 700,
        )
        self.assertIsNone(state["latest"])
        self.assertEqual(state["upcoming"]["kind"], "cancelled")

    def test_long_post(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        start = "这是比较长的开头" * 35
        short = sources.post(DONE, start + "…", "oEmbed", verified=True)
        full = sources.post(DONE, start + "最后才给出重置预告", "feed")
        store.insert(short)
        store.done(DONE, {"kind": "other"})
        store.insert(full)
        store.insert(short)
        self.assertEqual(len(store.posts()), 1)
        self.assertIsNone(store.posts()[0]["analysis"])
        self.assertEqual(store.posts()[0]["text"], full["text"])
        self.assertTrue(store.posts()[0]["verified"])

    def test_config(self):
        with self.assertRaises(ValueError):
            Settings(base_url="http://example.com")
        with self.assertRaises(ValueError):
            Settings(interval=1)
        self.assertNotIn("secret", str(Settings(api_key="secret", x_token="secret").public()))


class Remote(unittest.IsolatedAsyncioTestCase):
    async def test_api_model_discovery(self):
        # 兼容标准列表和简单数组，不转发上游元数据，也不跟随重定向。
        def serve(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.headers["Authorization"], "Bearer demo-key")
            self.assertNotIn("demo-key", str(request.url))
            if request.url.path == "/v1/models":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {"id": "alpha", "owner": "private"},
                            {"id": "alpha"},
                            {},
                            None,
                            {"id": "beta"},
                        ]
                    },
                )
            if request.url.path == "/custom/models":
                return httpx.Response(200, json=["abc", "def"])
            if request.url.path == "/redirect/models":
                return httpx.Response(302, headers={"location": "https://other.example/models"})
            self.fail("不应向其他地址发起请求")

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(serve), follow_redirects=True
        ) as client:
            fetch = intelligence.api_models
            self.assertEqual(
                await fetch(client, "https://example.com/v1", "demo-key"),
                [{"id": "alpha"}, {"id": "beta"}],
            )
            self.assertEqual(
                await fetch(client, "https://example.com/custom", "demo-key"),
                [{"id": "abc"}, {"id": "def"}],
            )
            with self.assertRaises(httpx.HTTPStatusError):
                await fetch(client, "https://example.com/redirect", "demo-key")

    async def test_api_model_credentials(self):
        # 查询不写回试填的配置，地址或路径发生变化必须重新提供密钥。
        with tempfile.TemporaryDirectory() as folder, patch.object(Monitor, "refresh"):
            app = application(Path(folder))
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://127.0.0.1",
                    headers={"X-Reset-Monitor": "1"},
                ) as client,
            ):
                base = "https://example.com/v1"
                config = {"provider": "api", "base_url": base, "api_key": "saved-key"}
                self.assertEqual((await client.post("/api/settings", json=config)).status_code, 200)
                with patch.object(
                    intelligence, "api_models", return_value=[{"id": "alpha"}]
                ) as discover:
                    for address in ("https://other.example/v1", base + "/other"):
                        res = await client.post("/api/models", json={"base_url": address})
                        self.assertEqual(res.status_code, 400)
                    discover.assert_not_awaited()
                    for key in ("", "new-key", ""):
                        res = await client.post(
                            "/api/models", json={"base_url": base + "/", "api_key": key}
                        )
                        self.assertEqual(res.json(), [{"id": "alpha"}])
                        self.assertEqual(discover.await_args.args[1:], (base, key or "saved-key"))
                    discover.side_effect = ValueError("saved-key")
                    res = await client.post("/api/models", json={"base_url": base})
                    self.assertEqual(res.status_code, 502)
                    self.assertNotIn("saved-key", res.text)
                res = await client.post(
                    "/api/settings",
                    json={"provider": "api", "base_url": base, "api_model": "custom/name"},
                )
                self.assertEqual(res.json()["api_model"], "custom/name")
                self.assertNotIn("saved-key", res.text)

    async def test_codex_models(self):
        # 模拟两页结果，确认模型名、默认标记、重复项和隐藏模型的处理。
        send = AsyncMock(
            side_effect=[
                {
                    "data": [
                        {"id": "first", "model": "cli-first", "isDefault": True},
                        {"id": "hidden", "hidden": True},
                    ],
                    "nextCursor": "more",
                },
                {"data": [{"id": "other"}, {"id": "other"}], "nextCursor": None},
            ]
        )
        with patch.object(intelligence, "_codex_rpc") as rpc:
            rpc.return_value.__aenter__.return_value = send
            self.assertEqual(
                await intelligence.codex_models(),
                [
                    {"id": "cli-first", "is_default": True},
                    {"id": "other", "is_default": False},
                ],
            )
        first, second = [call.args[0] for call in send.await_args_list]
        self.assertEqual(first["method"], "model/list")
        self.assertFalse(first["params"]["includeHidden"])
        self.assertNotIn("cursor", first["params"])
        self.assertEqual(second["params"]["cursor"], "more")

    async def test_custom_model_without_cli(self):
        # CLI 不可用仍可保存自定义值，保存空字符串恢复默认。
        with tempfile.TemporaryDirectory() as folder, patch.object(Monitor, "refresh"):
            app = application(Path(folder))
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as client,
            ):
                with patch.object(intelligence, "codex_models", side_effect=FileNotFoundError()):
                    self.assertEqual((await client.get("/api/codex/models")).status_code, 503)
                for name in ("private/example-v2", ""):
                    response = await client.post(
                        "/api/settings", headers={"X-Reset-Monitor": "1"}, json={"codex_model": name}
                    )
                    self.assertEqual(response.status_code, 200)
                    saved = (await client.get("/api/dashboard")).json()["settings"]
                    self.assertEqual(saved["codex_model"], name)

    async def test_sources(self):
        def serve(request):
            if request.url.host == "codex-reset.com":

                def entry(ident):
                    return {"id": ident, "text": "正文", "url": sources.BASE + ident}

                return httpx.Response(
                    200,
                    json={
                        "profile": {"handle": "thsottiaux"},
                        "tweets": [entry(DONE)],
                        "radar_context": [entry(TIMING)],
                        "fetched_at": "2027-01-01T02:00:00Z",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "author_url": "https://x.com/other",
                    "url": sources.BASE + DONE,
                    "html": "<p>不应采信</p>",
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            posts, _, _ = await sources.timeline(client)
            self.assertEqual([p["id"] for p in posts], [DONE, TIMING])
            with self.assertRaises(ValueError):
                await sources.read_post(client, DONE)

    async def test_api(self):
        def serve(request):
            self.assertEqual(request.url.path, "/v1/responses")
            self.assertEqual(request.headers["Authorization"], "Bearer demo")
            data = json.loads(request.content)
            self.assertFalse(data["store"])
            self.assertTrue(data["text"]["format"]["strict"])
            self.assertNotIn("api_key", data["input"])
            return httpx.Response(
                200, json={"output": [{"content": [{"type": "output_text", "text": result()}]}]}
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            parsed = await intelligence.analyze(
                client,
                Settings(provider="api", api_key="demo"),
                [sources.post(TIMING, "时间", "feed")],
                [],
            )
            self.assertEqual(parsed[TIMING]["expected"], EXPECTED)

    async def test_x_pages(self):
        def serve(request):
            self.assertEqual(request.url.params["since_id"], PREVIEW)
            second = request.url.params.get("pagination_token") == "page2"
            post = {
                "id": TIMING if second else DONE,
                "author_id": "42",
                "text": "测试",
                "referenced_posts": [{"type": "replied_to", "id": PREVIEW}],
            }
            return httpx.Response(
                200, json={"data": [post], "meta": {} if second else {"next_token": "page2"}}
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            rows, _, cursor = await sources.official(client, "demo", "42", PREVIEW)
            self.assertEqual(cursor, DONE)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1]["parent"], PREVIEW)

    async def test_retry_and_dedup(self):
        store = Store(":memory:")
        monitor = Monitor(store)
        await monitor.client.aclose()
        self.addCleanup(store.db.close)
        post = sources.post(DONE, "正文", "feed")
        store.insert(post)
        with patch.object(intelligence, "analyze", side_effect=TimeoutError()) as analyze:
            await monitor.classify()
            await monitor.classify()
            self.assertEqual(analyze.await_count, 1)
            self.assertGreater(store.posts()[0]["retry"], now())
        store.done(DONE, {"kind": "completed"})
        store.insert(post)
        self.assertEqual(store.posts()[0]["analysis"]["kind"], "completed")

    async def test_notify_after_verification(self):
        store = Store(":memory:")
        monitor = Monitor(store)
        await monitor.client.aclose()
        self.addCleanup(store.db.close)
        post = sources.post(DONE, "正文", "feed")
        post["at"] = now()
        store.insert(post, notify=True)
        store.done(DONE, {"kind": "announced", "summary": "新公告"})
        with (
            patch("reset_monitor.service.sys.platform", "darwin"),
            patch("reset_monitor.service.notify") as notify,
        ):
            await monitor.send_pending()
            notify.assert_not_awaited()
            store.insert({**post, "verified": True})
            await monitor.send_pending()
            await monitor.send_pending()
            notify.assert_awaited_once()

    async def test_local_api(self):
        # 使用真实 ASGI 路由和临时 SQLite，禁止启动联网任务。
        with tempfile.TemporaryDirectory() as folder, patch.object(Monitor, "refresh"):
            app = application(Path(folder))
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
                ) as client,
            ):
                self.assertEqual((await client.post("/api/refresh")).status_code, 403)
                self.assertEqual(
                    (await client.get("/api/dashboard", headers={"host": "other"})).status_code, 403
                )
                client.headers["X-Reset-Monitor"] = "1"
                config = {"api_key": "test-secret", "provider": "api"}
                response = await client.post("/api/settings", json=config)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("test-secret", response.text)
                response = await client.post(
                    "/api/settings", json={"provider": "api", "base_url": "https://other"}
                )
                self.assertEqual(response.status_code, 400)
                self.assertNotIn("test-secret", (await client.get("/api/dashboard")).text)
                self.assertEqual(
                    (await client.post("/api/posts", json={"url": "file:///tmp/t"})).status_code, 400
                )
