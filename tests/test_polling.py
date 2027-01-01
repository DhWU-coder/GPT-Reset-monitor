"""使用本机临时库、模拟时钟和假响应，验证调度及限流，测试不访问外部服务。"""

import asyncio
import tempfile
import unittest
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

import httpx

from reset_monitor import intelligence, polling, sources
from reset_monitor.service import Monitor
from reset_monitor.storage import Settings, Store, now

START = 1800000000


def limited(value):
    response = httpx.Response(
        429, headers={"Retry-After": value}, request=httpx.Request("GET", sources.FEED)
    )
    return httpx.HTTPStatusError("请求过于频繁", request=response.request, response=response)


class Configuration(unittest.TestCase):
    def test_periods_and_limits(self):
        self.assertEqual(polling.intervals(Settings()), {"feed": 60, "history": 600, "quota": 300})
        for field, minimum in [("feed_interval", 60), ("history_interval", 300), ("quota_interval", 60)]:
            for invalid in (minimum - 1, 3601):
                with self.subTest(field=field, invalid=invalid), self.assertRaises(ValueError):
                    Settings(**{field: invalid})
        self.assertEqual(
            polling.intervals(Settings(feed_interval=90, x_enabled=True, quota=False)),
            {"feed": 90, "history": 600, "x": 90},
        )

    def test_migration(self):
        # 只替换旧版通用默认值，不丢失已有模型配置，不加快付费 X。
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.db"
            for old, paid, expected in [(120, False, 60), (91, False, 91), (120, True, 120)]:
                store = Store(path)
                store.put("settings", {"interval": old, "codex_model": "demo", "x_enabled": paid})
                store.db.close()
                store = Store(path)
                self.assertEqual(store.settings.feed_interval, expected)
                self.assertEqual(store.settings.codex_model, "demo")
                self.assertNotIn("interval", store.get("settings"))
                store.db.close()

    def test_retry_headers(self):
        date = format_datetime(datetime.fromtimestamp(START + 600, UTC), usegmt=True)
        self.assertEqual(polling.retry_after(limited(date), START), START + 600)
        self.assertEqual(polling.retry_after(limited("bad"), START), 0)
        self.assertEqual(polling.backoff({}, 60, limited("10"), START)["retry_at"], START + 120)
        self.assertEqual(
            polling.backoff({"failures": 30}, 600, TimeoutError(), START)["retry_at"], START + 21600
        )
        self.assertEqual(polling.backoff({}, 60, limited("30000"), START)["retry_at"], START + 30000)


class Scheduler(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # 调度器单独测试真实唤醒。其余场景推进墙钟，不等待数分钟。
        self.clock = self.enterContext(patch("time.time", return_value=START))
        self.feed = self.enterContext(patch.object(sources, "timeline", return_value=([], START, False)))
        self.history = self.enterContext(patch.object(sources, "history", return_value=([], START)))
        self.quota = self.enterContext(patch.object(intelligence, "quota", return_value={"windows": []}))
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "test.db"
        self.monitor = Monitor(Store(self.path))

    async def asyncTearDown(self):
        await self.monitor.client.aclose()
        self.monitor.store.db.close()

    async def advance(self, offset):
        self.clock.return_value = START + offset
        started = self.monitor.refresh()
        await asyncio.gather(*self.monitor.workers.values())
        return set(started)

    async def test_intervals_and_cache(self):
        # 禁止前后两次手动刷新、同一批并发刷新或配置保存穿透缓存。
        self.assertEqual(set(self.monitor.refresh()), {"feed", "history", "quota"})
        self.assertEqual(self.monitor.refresh(), [])
        await asyncio.gather(*self.monitor.workers.values())
        self.assertEqual(await self.advance(59), set())
        self.assertEqual(self.monitor.snapshot()["checked"], START)
        self.assertEqual(await self.advance(60), {"feed"})
        self.assertEqual(await self.advance(300), {"feed", "quota"})
        self.assertEqual(await self.advance(600), {"feed", "history", "quota"})
        self.assertEqual(
            [self.feed.await_count, self.history.await_count, self.quota.await_count], [4, 2, 3]
        )
        self.monitor.store.put(
            "settings", {"feed_interval": 90, "history_interval": 300, "quota": False}
        )
        self.assertEqual(await self.advance(660), set())
        self.assertEqual(await self.advance(690), {"feed"})
        self.assertEqual(await self.advance(900), {"feed", "history"})
        self.assertEqual(self.quota.await_count, 3)

    async def test_one_slow_source(self):
        # 等待历史数据时，时间线仍按时更新。
        release = asyncio.Event()

        async def slow_history(_):
            await release.wait()
            return [], START

        self.history.side_effect = slow_history
        self.monitor.refresh()
        await self.monitor.workers["feed"]
        self.clock.return_value = START + 60
        self.assertEqual(self.monitor.refresh(), ["feed"])
        release.set()
        await asyncio.gather(*self.monitor.workers.values())
        self.history.assert_awaited_once()

    async def test_restart_backoff_and_recovery(self):
        self.feed.side_effect = [limited("450"), TimeoutError(), ([], START + 690, False)]
        await self.advance(0)
        self.assertEqual(self.monitor.deadlines()["feed"], START + 450)
        await self.monitor.client.aclose()
        self.monitor.store.db.close()
        self.monitor = Monitor(Store(self.path))
        self.assertEqual(await self.advance(20), set())
        self.assertEqual(await self.advance(300), {"quota"})
        self.assertEqual(await self.advance(450), {"feed"})
        self.assertEqual(self.monitor.deadlines()["feed"], START + 690)
        self.assertEqual(await self.advance(600), {"history", "quota"})
        self.assertEqual(await self.advance(690), {"feed"})
        self.assertEqual(self.monitor.health["feed"]["failures"], 0)
        self.assertEqual(self.monitor.deadlines()["feed"], START + 750)

    async def test_failure_keeps_last_good_data(self):
        self.quota.side_effect = [{"windows": [{"minutes": 300, "used": 31}]}, TimeoutError()]
        await self.advance(0)
        await self.advance(300)
        self.assertEqual(self.monitor.snapshot()["quota"]["windows"][0]["used"], 31)
        self.assertEqual(self.monitor.health["quota"]["ok"], START)
        self.assertEqual(self.monitor.deadlines()["quota"], START + 900)
        self.assertEqual(await self.advance(600), {"feed", "history"})

    async def test_oembed_cache_and_cooldown(self):
        post = sources.post("2138805081932001443", "示例", "oEmbed", verified=True)
        self.monitor.store.insert(post)
        with patch.object(sources, "read_post", side_effect=limited("300")) as read:
            with self.assertRaises(httpx.HTTPStatusError):
                await self.monitor.read_post("different")
            self.assertEqual((await self.monitor.read_post(post["id"]))["text"], "示例")
            with self.assertRaises(RuntimeError):
                await self.monitor.read_post("another")
            read.assert_awaited_once()
            self.clock.return_value = START + 300
            read.side_effect = None
            read.return_value = post
            await self.monitor.read_post("different")
            self.assertEqual(self.monitor.health["oembed"]["failures"], 0)


class Wakeup(unittest.IsolatedAsyncioTestCase):
    async def test_timer(self):
        # 从已缓存状态启动，最近一个来源到期时只唤醒它。
        store = Store(":memory:")
        store.put(
            "health",
            {
                "feed": {"requested_at": datetime.now(UTC).timestamp() - 59.5},
                "quota": {"at": now()},
                "history": {"at": now()},
            },
        )
        monitor = Monitor(store)
        event = asyncio.Event()

        async def tick_feed(_):
            event.set()
            return [], now(), False

        with (
            patch.object(sources, "timeline", side_effect=tick_feed),
            patch.object(sources, "history") as history,
            patch.object(intelligence, "quota") as quota,
        ):
            await monitor.start()
            try:
                await asyncio.wait_for(event.wait(), timeout=3)
                await asyncio.gather(*monitor.workers.values())
                self.assertIsNotNone(monitor.scheduler.get_job("poll"))
                history.assert_not_awaited()
                quota.assert_not_awaited()
            finally:
                await monitor.close()
