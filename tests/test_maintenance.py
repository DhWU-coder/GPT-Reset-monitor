"""用临时目录验证清理边界、历史归档和运行中的日志轮转。"""

import logging
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import httpx

from reset_monitor import cli, intelligence, sources
from reset_monitor.server import application
from reset_monitor.service import BEIJING, Monitor
from reset_monitor.storage import Store

DAY = 86400
CLOCK = int(datetime(2027, 3, 1, 3, tzinfo=BEIJING).timestamp())
CUTOFF = CLOCK - 30 * DAY


def post(ident, at, verified=True):
    return {"id": ident, "at": at, "text": "原文", "source": "feed", "verified": verified}


class Maintenance(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.folder / "monitor.sqlite3")
        self.addCleanup(self.store.db.close)
        self.monitor = Monitor(self.store)
        self.addAsyncCleanup(self.monitor.client.aclose)
        self.clock = self.enterContext(patch("reset_monitor.service.now", return_value=CLOCK))

    async def test_retention_and_history(self):
        # 包括已收录事件、同轮公告、重置卡、未核验帖子和刚好达到保留天数的帖子。
        event = {"post_id": "a", "at": CUTOFF - 5 * DAY, "state": "confirmed", "kind": "completed"}
        self.store.put("events", [event])
        for ident, offset, kind in [
            ("a", -5 * DAY, "completed"),
            ("b", -4 * DAY, "completed"),
            ("c", -4 * DAY + 60, "completed"),
            ("d", -3 * DAY, "banked"),
            ("e", -2 * DAY, "completed"),
            ("f", -1, "other"),
            ("g", 0, "other"),
        ]:
            self.store.insert(post(ident, CUTOFF + offset, verified=ident != "e"))
            self.store.done(ident, {"kind": kind, "summary": "分析详情"})
        before = self.monitor.snapshot()["history"]
        self.assertEqual([e["post_id"] for e in before], ["d", "c", "a"])
        await self.monitor.cleanup()
        self.assertEqual(self.monitor.snapshot()["history"], before)
        self.assertEqual([p["id"] for p in self.store.posts()], ["g"])
        archive = self.store.get("archived_resets")
        self.assertEqual(len(archive), 2)
        self.assertNotIn("原文", str(archive))
        self.assertNotIn("分析详情", str(archive))
        # 相同公告后来被历史源补录，应当只计入一次。
        confirmed = {**event, "post_id": "c", "at": CUTOFF - 4 * DAY}
        self.store.put("events", [confirmed, event])
        self.assertEqual(self.monitor.snapshot()["history"], [before[0], confirmed, event])
        self.store.put("settings", {"retention_days": 0})
        self.monitor.save_posts([post("f", CUTOFF - 1)], previous=CLOCK)
        self.assertEqual(self.store.stats()["post_count"], 1)

    async def test_disabled_then_catchup(self):
        self.store.put("settings", {"retention_days": 0})
        self.monitor.save_posts([post("old", CUTOFF - 1)], previous=None)
        await self.monitor.cleanup()
        self.assertIsNone(self.store.stats()["last_cleanup"])
        self.assertEqual(self.store.stats()["post_count"], 1)
        # 模拟在 02:59 重启，补跑上个周期，03:00 应继续执行当天任务。
        self.clock.return_value = CLOCK - 60
        self.store.put("settings", {"retention_days": 30})
        with patch.object(self.monitor, "refresh"):
            await self.monitor.start()
        try:
            job = self.monitor.scheduler.get_job("cleanup")
            self.assertEqual(job.next_run_time.astimezone(BEIJING).hour, 3)
            self.assertEqual(self.store.stats()["last_cleanup"], CLOCK - 60)
            self.assertEqual(self.store.stats()["post_count"], 1)
            self.clock.return_value = CLOCK
            await job.func()
            self.assertEqual(self.store.stats()["post_count"], 0)
            self.clock.return_value = CLOCK + 1
            await self.monitor.cleanup()
            self.assertEqual(self.store.stats()["last_cleanup"], CLOCK)
        finally:
            await self.monitor.close()

    async def test_rollback_and_retry(self):
        # 模拟归档后的删除失败，不能留下半套结果或错误标记任务完成。
        self.store.insert(post("old", CUTOFF - 1))
        self.store.done("old", {"kind": "completed"})
        self.store.db.execute(
            "CREATE TRIGGER fail BEFORE DELETE ON posts BEGIN SELECT RAISE(ABORT, '模拟删除失败'); END"
        )
        with self.assertLogs("reset_monitor.service", level="ERROR"):
            await self.monitor.cleanup()
        self.assertEqual(self.store.stats()["post_count"], 1)
        self.assertIsNone(self.store.get("archived_resets"))
        self.assertIsNone(self.store.get("last_cleanup"))
        self.store.db.execute("DROP TRIGGER fail")
        await self.monitor.cleanup()
        self.assertEqual(self.store.stats()["post_count"], 0)

    async def test_cleanup_during_analysis(self):
        # 模型返回时旧帖已删，不能写回结果或干扰同批其他帖子。
        self.store.insert(post("old", CUTOFF - 1))
        self.store.insert(post("new", CLOCK))

        async def analyze(*args):
            await self.monitor.cleanup()
            return {key: {"kind": "other"} for key in ("old", "new")}

        with patch.object(intelligence, "analyze", side_effect=analyze):
            await self.monitor.classify()
        self.assertEqual(self.store.posts()[0]["analysis"]["kind"], "other")
        self.assertEqual(self.store.stats()["post_count"], 1)

    async def test_no_automatic_reimport(self):
        # 最近事件引用的是过期原帖，不应再次核验和消耗模型额度。
        ident = "2138805081932001443"
        self.monitor.save_posts([post(ident, sources.post_time(ident))], previous=None)
        self.store.put("events", [{"post_id": ident, "at": CLOCK}])
        with patch.object(self.monitor, "read_post") as read:
            await self.monitor.verify_posts(None)
            read.assert_not_awaited()
        self.assertEqual(self.store.stats()["post_count"], 0)

    async def test_reclaim_and_count(self):
        # 清理范围和存储统计不受面板 150 条上限影响，空闲页较多时回收文件空间。
        with self.store.db:
            self.store.db.executemany(
                "INSERT INTO posts(id,at,text,source) VALUES (?, ?, ?, 'feed')",
                [(str(i), CUTOFF - 1, "文" * 4000) for i in range(160)],
            )
        self.store.insert(post("older", CUTOFF - DAY))
        self.store.done("older", {"kind": "banked"})
        snapshot = self.monitor.snapshot()
        self.assertEqual(len(snapshot["posts"]), 150)
        self.assertEqual([e["id"] for e in snapshot["history"]], ["older"])
        self.store.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        before = self.store.stats()
        self.assertEqual(before["post_count"], 161)
        await self.monitor.cleanup()
        self.assertEqual(self.monitor.snapshot()["history"], snapshot["history"])
        self.assertEqual(self.store.get("last_vacuum"), CLOCK)
        self.assertLess(self.store.stats()["database_bytes"], before["database_bytes"])


class Configuration(unittest.IsolatedAsyncioTestCase):
    async def test_settings(self):
        # 旧页面未传保留天数时不覆盖已保存设置，非法输入不得触发误删。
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
                self.assertEqual(
                    (await client.get("/api/dashboard")).json()["settings"]["retention_days"], 30
                )
                for days in (7, 0):
                    reply = await client.post("/api/settings", json={"retention_days": days})
                    self.assertEqual(reply.json()["retention_days"], days)
                for invalid in (-1, 1.5, False):
                    reply = await client.post("/api/settings", json={"retention_days": invalid})
                    self.assertEqual(reply.status_code, 422)
                reply = await client.post("/api/settings", json={"quota": False})
                self.assertEqual(reply.json()["retention_days"], 0)

    def test_rotation(self):
        # 隔离全局日志配置，使用服务实际的文件处理器跨越多次轮转。
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(logging, "basicConfig") as configure,
            patch.object(logging, "captureWarnings"),
            patch.object(logging.getLogger("reset_monitor"), "setLevel"),
        ):
            folder = Path(directory)
            cli.configure_logging(folder)
            handler = configure.call_args.kwargs["handlers"][0]
            try:
                for i in range(6):
                    record = logging.LogRecord(
                        "轮转测试", logging.WARNING, __file__, 0, "%d %s", (i, "x" * 1_000_000), None
                    )
                    handler.handle(record)
            finally:
                handler.close()
            files = sorted(folder.glob("monitor.log*"))
            self.assertEqual(len(files), 4)
            self.assertEqual([path.read_bytes()[:1] for path in files], [b"5", b"4", b"3", b"2"])
            store = Store(folder / "monitor.sqlite3")
            try:
                self.assertEqual(store.stats()["log_bytes"], sum(path.stat().st_size for path in files))
            finally:
                store.db.close()
