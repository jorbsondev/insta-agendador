from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo


class InvalidLocalTime(ValueError):
    pass


def utcnow() -> datetime:
    return datetime.now(UTC)


def to_local(value: datetime, tz_name: str) -> datetime:
    if value.tzinfo is None:
        raise ValueError("Data sem fuso horário")
    return value.astimezone(ZoneInfo(tz_name))


def local_to_utc(day: date, clock: time, tz_name: str) -> datetime:
    """Converte data e hora locais para UTC, recusando horários que não existem (início do horário de verão)."""
    naive = datetime.combine(day, clock)
    aware = naive.replace(tzinfo=ZoneInfo(tz_name))
    result = aware.astimezone(UTC)
    if result.astimezone(ZoneInfo(tz_name)).replace(tzinfo=None) != naive:
        raise InvalidLocalTime("Esse horário não existe nesse dia por causa do horário de verão.")
    return result
