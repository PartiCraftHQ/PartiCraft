"""Shared public job date semantics, independent of clients and solver numerics."""
from datetime import datetime, timezone


def timestamp(value):
    if not value:
        return float('-inf')
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.replace(tzinfo=timezone.utc).timestamp() if parsed.tzinfo is None else parsed.timestamp()
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError('日期格式无效，请使用 ISO 8601 日期时间') from exc


def date_interval(since='', until=''):
    lower = timestamp(since)
    upper = timestamp(until) if until else float('inf')
    if lower > upper:
        raise ValueError('开始日期不能晚于结束日期')
    return lower, upper
