"""定时采集、模型任务和面板数据。各来源独立失败，保留上次成功的快照。"""

import asyncio
import logging
import math
import sqlite3
import sys
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from . import intelligence, polling, sources
from .storage import POST_LIMIT, Store, now

LOG = logging.getLogger(__name__)
BEIJING = ZoneInfo("Asia/Shanghai")
LABELS = {
    "hint": "重置暗示",
    "announced": "重置预告",
    "scheduled": "时间已定",
    "completed": "重置公告",
    "banked": "重置卡",
    "cancelled": "延期或取消",
}


def describe(exc):
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "请求超时"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.RequestError):
        return "网络连接失败"
    if isinstance(exc, FileNotFoundError):
        return "找不到本机命令"
    if isinstance(exc, RuntimeError):
        return str(exc)[:80]
    return "数据格式异常"


async def notify(title, message):
    # 始终按参数传入文本，避免帖子内容成为脚本的一部分。
    script = "on run argv\n display notification (item 2 of argv) with title (item 1 of argv)\nend run"
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/osascript", "-e", script, title, message, stderr=asyncio.subprocess.DEVNULL
    )
    if await proc.wait():
        raise RuntimeError("通知失败")


def overview(events, posts, clock, archived=()):
    """只统计确认记录。预告倒计时结束时等待新证据，不自动晋级。"""
    history = [row for row in events if row["state"] == "confirmed" and row["at"]]
    seen = {row["post_id"] for row in history if row["post_id"]}
    latest = max((row["at"] for row in history if row["kind"] == "completed"), default=0)

    def distinct(ident, kind, at):
        # 历史源后续补录时，同一原帖或半小时内的同类记录以历史源为准。
        return ident not in seen and not any(
            event["kind"] == kind and abs(event["at"] - at) < 1800 for event in history
        )

    for event in archived:
        if distinct(event["post_id"], event["kind"], event["at"]):
            history.append(event)
            seen.add(event["post_id"])
    signals = []
    for row in events:
        if row["state"] == "announced" and row["kind"] == "completed" and row["published"]:
            signals.append(
                {
                    "at": row["published"],
                    "expected": row["expected"],
                    "id": row["post_id"],
                    "kind": "scheduled" if row["expected"] else "announced",
                    "summary": row["window"] or "已发布预告，等待具体时间",
                    "verified": False,
                }
            )
    for row in posts:
        ai = row["analysis"]
        if not ai or ai["kind"] == "other":
            continue
        if ai["kind"] in ("completed", "banked"):
            # 已收录的历史以核对后的事件为准，防止重复算入同一轮的多条回复。
            if row["verified"] and row["at"] > latest and distinct(row["id"], ai["kind"], row["at"]):
                history.append(
                    {
                        "id": row["id"],
                        "post_id": row["id"],
                        "url": sources.BASE + row["id"],
                        "kind": ai["kind"],
                        "at": row["at"],
                        "inferred": True,
                    }
                )
            continue
        signals.append(dict(**ai, at=row["at"], id=row["id"], verified=bool(row["verified"])))
    history.sort(key=lambda e: e["at"], reverse=True)
    last = next((e for e in history if e["kind"] == "completed"), None)
    cutoff = last["at"] if last else 0
    active = [
        s
        for s in signals
        if s["at"] > cutoff
        and s["id"] not in seen
        and ((s["expected"] or s["at"]) >= clock - (86400 if s["expected"] else 3 * 86400))
    ]
    # 同一帖子有模型解读时优先采用；后续泛泛暗示不覆盖已确定时间。
    active.sort(key=lambda s: (s["at"], s["verified"]), reverse=True)
    upcoming = next((s for s in active if s["kind"] != "hint"), active[0] if active else None)
    return {"history": history, "latest": last, "upcoming": upcoming}


class Monitor:
    def __init__(self, store: Store):
        self.store = store
        self.client = httpx.AsyncClient(headers={"User-Agent": "CodexResetMonitor/0.1"}, timeout=12)
        self.scheduler = AsyncIOScheduler()
        self.workers: dict[str, asyncio.Task] = {}
        self.verification_lock = asyncio.Lock()
        self.closing = False
        self.model_worker = None
        self.health = store.get("health", {})

    def status(self, name, error=None, **details):
        state = self.health.setdefault(name, {})
        state.update(at=now(), error=error, **details)
        if not error:
            state.update(ok=now(), failures=0, retry_at=0)
        else:
            LOG.warning("%s: %s", name, error)
        self.store.put("health", self.health)

    def deadlines(self):
        return {
            name: polling.next_check(self.health.get(name, {}), period)
            for name, period in polling.intervals(self.store.settings).items()
        }

    def schedule(self):
        # 只在最近一个来源到期时唤醒，避免固定轮询造成小数分钟误差。
        if self.closing or not self.scheduler.running:
            return
        pending = [at for name, at in self.deadlines().items() if name not in self.workers]
        if pending:
            self.scheduler.add_job(
                self.tick,
                "date",
                run_date=datetime.fromtimestamp(max(time.time(), min(pending)), UTC),
                replace_existing=True,
                id="poll",
                misfire_grace_time=None,
            )

    async def start(self):
        # 清理协程与采集任务共用事件循环，避免从调度线程访问 SQLite 连接。
        self.scheduler.add_job(
            self.cleanup,
            "cron",
            hour=3,
            minute=0,
            timezone=BEIJING,
            id="cleanup",
            coalesce=True,
            misfire_grace_time=None,
        )
        self.scheduler.start()
        await self.cleanup()
        self.refresh()

    async def cleanup(self):
        try:
            days = self.store.settings.retention_days
            clock = now()
            # 北京时间 03:00 划分清理周期，错过任务时启动补跑，同一周期重启不重复清理。
            slot = datetime.fromtimestamp(clock, BEIJING).replace(hour=3, minute=0, second=0)
            if slot.timestamp() > clock:
                slot -= timedelta(days=1)
            if not days or self.store.get("last_cleanup", 0) >= slot.timestamp():
                return
            cutoff = max(0, clock - days * 86400)
            archive = self.store.get("archived_resets", [])
            if self.store.posts("at < ?", (cutoff,), 1):
                # 只归档已核验的重置事件，不能受面板最近 150 条的限制，也不保留正文和分析详情。
                candidates = self.store.reset_candidates()
                data = overview(self.store.get("events", []), candidates, clock, archive)
                saved = {event["id"] for event in archive}
                archive.extend(
                    e
                    for e in data["history"]
                    if e.get("inferred") and e["at"] < cutoff and e["id"] not in saved
                )
            removed = self.store.prune(clock, cutoff, archive)
            if removed:
                LOG.info("清理了 %d 条过期帖子", removed)
            self.store.reclaim_space(clock)
        except sqlite3.Error:
            LOG.exception("历史帖子清理或空间回收失败")

    def automatic_since(self):
        # 手动导入仍可指定旧帖。自动采集跳过过期内容和已清理的时间段。
        days = self.store.settings.retention_days
        return max(self.store.get("pruned_before", 0), now() - days * 86400 if days else 0)

    async def close(self):
        self.closing = True
        self.scheduler.shutdown(wait=False)
        tasks = list(self.workers.values())
        if self.running(self.model_worker):
            tasks.append(self.model_worker)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.client.aclose()
        self.store.db.close()

    @staticmethod
    def running(task):
        return task is not None and not task.done()

    async def tick(self):
        self.refresh()

    def refresh(self):
        """定时检查、重启、设置变更和手动刷新共用同一套截止时间。"""
        if self.closing:
            return []
        settings = self.store.settings
        started = []
        for name, due in self.deadlines().items():
            if name not in self.workers and due <= time.time():
                self.workers[name] = asyncio.create_task(self.poll(name, settings))
                started.append(name)
        self.schedule()
        if not self.workers:
            self.kick_model()
        return started

    def kick_model(self):
        if (
            not self.closing
            and not self.verification_lock.locked()
            and self.store.settings.provider != "off"
            and not self.running(self.model_worker)
            and self.health.get("model", {}).get("retry_at", 0) <= now()
            and self.store.posts("analysis IS NULL AND retry<=?", (now(),), 1)
        ):
            self.model_worker = asyncio.create_task(self.classify())

    async def poll(self, name, settings):
        # 请求开始前持久化时间。即使中途重启，也不会紧接着重复访问同一来源。
        self.health.setdefault(name, {})["requested_at"] = time.time()
        self.store.put("health", self.health)
        previous = self.store.get("last_sync")
        try:
            try:
                if name == "quota":
                    self.save_quota(await intelligence.quota())
                    self.status(name)
                elif name == "history":
                    events, data_at = await sources.history(self.client)
                    self.store.put("events", events)
                    self.status(name, data_at=data_at)
                elif name == "feed":
                    rows, data_at, stale = await sources.timeline(self.client)
                    self.save_posts(rows, previous)
                    self.status(name, data_at=data_at, stale=stale)
                elif name == "x":
                    rows, uid, cursor = await sources.official(
                        self.client, settings.x_token, self.store.get("uid"), self.store.get("cursor")
                    )
                    self.save_posts(rows, previous)
                    self.store.put("uid", uid)
                    self.store.put("cursor", cursor)
                    self.status(name)
            except (
                httpx.HTTPError,
                OSError,
                ValueError,
                KeyError,
                TypeError,
                AttributeError,
                RuntimeError,
            ) as exc:
                period = polling.intervals(settings)[name]
                self.status(
                    name,
                    describe(exc),
                    **polling.backoff(self.health[name], period, exc, math.ceil(time.time())),
                )
            self.store.put("checked", now())
            if name != "quota":
                # 不同来源可能同时发现同一条帖子，串行筛选尚未核验的 ID。
                async with self.verification_lock:
                    await self.verify_posts(previous)
                    await self.send_pending()
            self.kick_model()
        finally:
            self.workers.pop(name, None)
            self.schedule()

    def save_quota(self, result):
        # 只提示观测到的增加，不能仅凭余额变化认定为额外重置。
        old = self.store.get("quota", {})
        for window in result["windows"]:
            prev = next((w for w in old.get("windows", []) if w["minutes"] == window["minutes"]), None)
            if prev and prev["used"] > window["used"]:
                window["increased"] = now()
            elif prev and prev.get("increased"):
                window["increased"] = prev["increased"]
        self.store.put("quota", result)

    def save_posts(self, rows, previous):
        # 首次只分析最近的 12 条，历史从事件源回填，避免无上限调用。
        since = self.automatic_since()
        selected = sorted((p for p in rows if p["at"] >= since), key=lambda p: p["at"], reverse=True)
        if not previous:
            selected = selected[:12]
        for row in selected:
            if not previous or row["at"] >= self.store.get("first_at", 0):
                self.store.insert(row, bool(previous and row["at"] >= previous - 1800))
        if selected:
            if not previous:
                earliest = min(p["at"] for p in selected)
                self.store.put("first_at", min(self.store.get("first_at", earliest), earliest))
            self.store.put("last_sync", now())

    async def read_post(self, ident):
        """自动核验和手动导入共享已核验原帖及 oEmbed 的退避状态。"""
        cached = self.store.posts("id=? AND verified=1", (ident,), 1)
        if cached:
            return cached[0]
        state = self.health.get("oembed", {})
        if state.get("retry_at", 0) > now():
            raise RuntimeError("X 原帖接口暂缓请求，请稍后再试")
        try:
            result = await sources.read_post(self.client, ident)
            # 手动导入也能在冷却结束后恢复状态；同批其他请求触发的退避不能被覆盖。
            current = self.health.get("oembed", {})
            if current.get("error") and current.get("retry_at", 0) <= now():
                self.status("oembed")
            return result
        except httpx.HTTPError as exc:
            # 单帖被删除、设为私密等情况不影响其他帖子的核验。
            transient = (
                not isinstance(exc, httpx.HTTPStatusError)
                or exc.response.status_code in (408, 429)
                or exc.response.status_code >= 500
            )
            if transient:
                current = self.health.get("oembed", {})
                clock = math.ceil(time.time())
                deadline = polling.retry_after(exc, clock)
                if current.get("retry_at", 0) <= now():
                    self.status("oembed", describe(exc), **polling.backoff(current, 60, exc, clock))
                elif deadline > current["retry_at"]:
                    self.status("oembed", describe(exc), retry_at=deadline)
            raise

    async def verify_posts(self, previous):
        if self.health.get("oembed", {}).get("retry_at", 0) > now():
            return
        # 若时间线出现缺口，补查另一来源中近期的原帖。
        since = self.automatic_since()
        candidates = {
            r["id"]
            for r in self.store.posts("verified=0 AND checked<? AND at>=?", (now() - 1800, since), 12)
        }
        missing = {k: v for k, v in self.store.get("missing_posts", {}).items() if v > now()}
        for event in self.store.get("events", [])[:5]:
            ident = event["post_id"]
            if (
                ident
                and ident not in missing
                and (event["at"] or event["published"] or 0) > now() - 86400
                and sources.post_time(ident) >= since
                and not self.store.posts("id=?", (ident,))
            ):
                candidates.add(ident)
        if candidates:
            sem = asyncio.Semaphore(3)

            async def verify(ident):
                async with sem:
                    try:
                        result = await self.read_post(ident)
                        # 等待网络期间可能已跨过清理时间，落库前再次检查。
                        if result["at"] >= self.automatic_since():
                            self.store.insert(result, bool(previous and result["at"] >= previous - 1800))
                        return True
                    except (httpx.HTTPError, ValueError, KeyError, TypeError, RuntimeError):
                        if self.health.get("oembed", {}).get("retry_at", 0) > now():
                            return False
                        with self.store.db:
                            updated = self.store.db.execute(
                                "UPDATE posts SET checked=? WHERE id=?", (now(), ident)
                            )
                            if not updated.rowcount:
                                missing[ident] = now() + 1800
                        return False

            checks = await asyncio.gather(*(verify(i) for i in candidates))
            self.store.put("missing_posts", missing)
            if self.health.get("oembed", {}).get("retry_at", 0) <= now():
                self.status("oembed", None if all(checks) else f"{checks.count(False)} 条未核验")

    async def classify(self):
        settings = self.store.settings
        targets = self.store.posts("analysis IS NULL AND retry<=?", (now(),), 12)
        if not targets:
            return
        ids = {p["id"] for p in targets}
        newest = max(t["at"] for t in targets)
        context = [
            p
            for p in self.store.posts("at <= ?", (newest,), limit=40)
            if p["id"] not in ids and p["at"] >= min(t["at"] for t in targets) - 3 * 86400
        ]
        # 尽量补全被回复或引用的原帖，包括较早的父帖。
        for p in targets:
            if p["parent"] and p["parent"] not in ids:
                context = self.store.posts("id=?", (p["parent"],)) + context
        context = list({p["id"]: p for p in context}.values())[:14]
        try:
            decisions = await intelligence.analyze(self.client, settings, targets, context)
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            self.store.retry(ids)
            self.status(
                "model", describe(exc), retry_at=polling.retry_after(exc, math.ceil(time.time()))
            )
            return
        self.status("model", provider=settings.provider)
        for target in targets:
            result = decisions[target["id"]]
            # 推理期间帖子可能已经清理或补全，仅为仍存在且正文未变的帖子写回结论。
            latest = self.store.posts("id=?", (target["id"],), 1)
            if latest and latest[0]["text"] == target["text"]:
                self.store.done(target["id"], {**result, "provider": settings.provider})
        await self.send_pending()
        # 手动导入可能与正在进行的推理重叠。
        if self.store.posts("analysis IS NULL AND retry<=?", (now(),), 1):
            asyncio.get_running_loop().call_soon(self.kick_model)

    async def send_pending(self):
        # 处理原帖核验晚于模型完成的情况；订阅通知只针对近期新帖。
        for target in self.store.posts("notify=1 AND verified=1 AND analysis IS NOT NULL"):
            result = target["analysis"]
            with self.store.db:
                claimed = self.store.db.execute(
                    "UPDATE posts SET notify=0 WHERE id=? AND notify=1", (target["id"],)
                )
            if (
                claimed.rowcount
                and result["kind"] in LABELS
                and self.store.settings.notifications
                and sys.platform == "darwin"
                and target["at"] > now() - 6 * 3600
            ):
                try:
                    await notify("Codex · " + LABELS[result["kind"]], result["summary"])
                    self.status("notify")
                except (OSError, RuntimeError):
                    self.status("notify", "系统通知发送失败")

    def snapshot(self):
        rows = self.store.posts()
        # 动态列表只发最近的帖子，日历和统计还需包含更早的重置事件。
        older = self.store.reset_candidates(rows[-1]) if len(rows) == POST_LIMIT else []
        data = overview(
            self.store.get("events", []), rows + older, now(), self.store.get("archived_resets", [])
        )
        health = dict(self.health)
        for name, due in self.deadlines().items():
            health[name] = {**health.get(name, {}), "next_at": due, "busy": name in self.workers}
        return {
            **data,
            "posts": rows,
            "health": health,
            "checked": self.store.get("checked"),
            "quota": self.store.get("quota") if self.store.settings.quota else None,
            "refreshing": bool(self.workers),
            "analyzing": self.running(self.model_worker),
            "settings": self.store.settings.public(),
            "storage": self.store.stats(),
        }
