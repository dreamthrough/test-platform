"""Lightweight 5-field standard Cron parser with timezone support (no external scheduler dep)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _parse_field(expr: str, minimum: int, maximum: int, *, alias_seven_to_zero: bool = False) -> set[int]:
    values: set[int] = set()
    for part in expr.split(","):
        part = part.strip()
        if not part:
            raise ValueError("Cron 表达式包含空段")
        step = 1
        if "/" in part:
            base, step_str = part.split("/", 1)
            if not step_str.isdigit() or int(step_str) <= 0:
                raise ValueError(f"无效的 Cron 步长：{part}")
            step = int(step_str)
        else:
            base = part
        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            a, b = base.split("-", 1)
            if not (a.isdigit() and b.isdigit()):
                raise ValueError(f"无效的 Cron 范围：{part}")
            start, end = int(a), int(b)
        else:
            if not base.isdigit():
                raise ValueError(f"无效的 Cron 数值：{part}")
            start = end = int(base)
        if alias_seven_to_zero:
            if start == 7:
                start = 0
            if end == 7 and start <= 6:
                values.add(0)
                end = 6
        if start < minimum or end > maximum or start > end:
            raise ValueError(f"Cron 字段超出范围 ({minimum}-{maximum})：{part}")
        for value in range(start, end + 1, step):
            values.add(0 if alias_seven_to_zero and value == 7 else value)
    if not values:
        raise ValueError("Cron 字段无有效取值")
    return values


def parse_cron(expr: str) -> tuple[set[int], set[int], set[int], set[int], set[int]]:
    parts = expr.strip().split()
    if len(parts) != 5:
        raise ValueError("Cron 表达式必须为 5 段格式：分 时 日 月 周（例如 0 9 * * 1-5）")
    minutes = _parse_field(parts[0], 0, 59)
    hours = _parse_field(parts[1], 0, 23)
    days = _parse_field(parts[2], 1, 31)
    months = _parse_field(parts[3], 1, 12)
    # Standard cron: 0=Sunday, 1=Monday .. 6=Saturday, 7=Sunday
    weekdays = _parse_field(parts[4], 0, 7, alias_seven_to_zero=True)
    return minutes, hours, days, months, weekdays


def validate_timezone(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name.strip() or "Asia/Shanghai")
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"不支持的时区：{tz_name}") from error


def _cron_weekday(dt: datetime) -> int:
    # Python weekday(): Mon=0..Sun=6 -> Cron weekday: Sun=0, Mon=1..Sat=6
    return (dt.weekday() + 1) % 7


def cron_matches(expr: str, dt_utc: datetime, tz_name: str = "Asia/Shanghai") -> bool:
    minutes, hours, days, months, weekdays = parse_cron(expr)
    local = dt_utc.astimezone(validate_timezone(tz_name))
    return (
        local.minute in minutes
        and local.hour in hours
        and local.day in days
        and local.month in months
        and _cron_weekday(local) in weekdays
    )


def cron_slot_key(plan_id: str, dt_utc: datetime, tz_name: str = "Asia/Shanghai") -> str:
    local = dt_utc.astimezone(validate_timezone(tz_name))
    return f"cron:{plan_id}:{local.strftime('%Y-%m-%dT%H:%M')}"


def next_fire_time(expr: str, tz_name: str = "Asia/Shanghai", *, after: datetime | None = None) -> str | None:
    minutes, hours, days, months, weekdays = parse_cron(expr)
    tz = validate_timezone(tz_name)
    base = (after or datetime.now(timezone.utc)).astimezone(tz).replace(second=0, microsecond=0) + timedelta(minutes=1)
    cursor = base
    # Search up to 366 days ahead efficiently by skipping non-matching months/days/hours.
    limit = base + timedelta(days=366)
    while cursor < limit:
        if cursor.month not in months:
            next_month = cursor.month + 1
            next_year = cursor.year + (1 if next_month > 12 else 0)
            cursor = cursor.replace(year=next_year, month=1 if next_month > 12 else next_month, day=1, hour=0, minute=0)
            continue
        if cursor.day not in days or _cron_weekday(cursor) not in weekdays:
            cursor = (cursor + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if cursor.hour not in hours:
            cursor = (cursor + timedelta(hours=1)).replace(minute=0)
            continue
        if cursor.minute not in minutes:
            cursor = cursor + timedelta(minutes=1)
            continue
        return cursor.astimezone(timezone.utc).isoformat(timespec="seconds")
    return None
