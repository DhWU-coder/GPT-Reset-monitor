"""各来源独立的检查周期和限流截止时间，均使用 Unix 时间，重启后仍然有效。"""

from email.utils import parsedate_to_datetime

import httpx

from .storage import Settings


def intervals(settings: Settings) -> dict[str, int]:
    # 付费 X 和免费源共享时间线周期，错误和退避状态分别记录。
    periods = {"feed": settings.feed_interval, "history": settings.history_interval}
    if settings.quota:
        periods["quota"] = settings.quota_interval
    if settings.x_enabled:
        periods["x"] = settings.feed_interval
    return periods


def next_check(state: dict, interval: int) -> float:
    # 缓存从上次真正发出请求时开始计算，读取快照不延长有效期。
    started = state.get("requested_at", state.get("at"))
    normal = started + interval if started is not None else 0
    return max(normal, state.get("retry_at", 0))


def retry_after(exc: Exception, clock: int) -> int:
    """解析 Retry-After 支持的相对秒数或 HTTP 日期。"""
    if not isinstance(exc, httpx.HTTPStatusError):
        return 0
    value = exc.response.headers.get("Retry-After", "").strip()
    if not value:
        return 0
    if value.isascii() and value.isdigit():
        # 避免异常大的响应头产生不可表示的调度时间。
        return clock + int(value) if len(value) <= 10 else 0
    try:
        return max(0, int(parsedate_to_datetime(value).timestamp()))
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


def backoff(state: dict, interval: int, exc: Exception, clock: int) -> dict:
    # 首次失败等待两个周期，此后翻倍，最长六小时；更长的服务端要求优先。
    failures = state.get("failures", 0) + 1
    delay = min(interval * (2 ** min(failures, 10)), 6 * 3600)
    return {
        "failures": failures,
        "retry_at": max(clock + delay, retry_after(exc, clock), state.get("retry_at", 0)),
    }
