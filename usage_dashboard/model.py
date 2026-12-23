"""Shared snapshot types for the three usage providers."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    if "." in text:
        head, tail = text.split(".", 1)
        frac, sep, rest = "", "", ""
        for index, char in enumerate(tail):
            if char.isdigit():
                frac += char
            else:
                sep = char
                rest = tail[index + 1 :]
                break
        else:
            sep, rest = "", ""
        text = f"{head}.{frac[:6]}{sep}{rest}" if frac else f"{head}{sep}{rest}"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def isoformat(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    return moment.astimezone(timezone.utc).isoformat()


def seconds_until(moment: datetime | None, now: datetime | None = None) -> int | None:
    if moment is None:
        return None
    current = now or utcnow()
    return int((moment - current).total_seconds())


def format_duration(seconds: int | None) -> str | None:
    if seconds is None:
        return None
    remaining = max(0, int(seconds))
    minutes, _secs = divmod(remaining, 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    if days:
        return f"{days}d {hours}h" if hours else f"{days}d"
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    if minutes:
        return f"{minutes}m"
    return f"{remaining}s"


def format_percent(value: float | None) -> str:
    if value is None:
        return "—"
    if abs(value - round(value)) < 0.05:
        return f"{round(value)}%"
    return f"{value:.1f}%"


def fraction_to_percent(value: object) -> float | None:
    """Antigravity reports remaining as a 0–1 fraction. Values above 1 are already percents."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number < 0:
        return None
    if number <= 1:
        return number * 100
    return number


@dataclass
class Window:
    label: str
    remaining_percent: float | None
    used_percent: float | None = None
    resets_at: str | None = None
    reset_in_seconds: int | None = None
    detail: str | None = None

    @classmethod
    def build(
        cls,
        label: str,
        *,
        remaining_percent: float | None = None,
        used_percent: float | None = None,
        resets_at: datetime | str | None = None,
        reset_in_seconds: int | None = None,
        detail: str | None = None,
        now: datetime | None = None,
    ) -> Window:
        if isinstance(resets_at, datetime):
            moment = resets_at
            reset_iso = isoformat(moment)
        else:
            moment = parse_time(resets_at)
            reset_iso = isoformat(moment) if moment else (resets_at if resets_at else None)
        if reset_in_seconds is None:
            reset_in_seconds = seconds_until(moment, now)
        if remaining_percent is None and used_percent is not None:
            remaining_percent = max(0.0, 100.0 - used_percent)
        if used_percent is None and remaining_percent is not None:
            used_percent = max(0.0, 100.0 - remaining_percent)
        return cls(
            label=label,
            remaining_percent=remaining_percent,
            used_percent=used_percent,
            resets_at=reset_iso,
            reset_in_seconds=reset_in_seconds,
            detail=detail,
        )


@dataclass
class ProviderStatus:
    id: str
    name: str
    ok: bool
    account: str | None = None
    plan: str | None = None
    source: str | None = None
    windows: list[Window] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Snapshot:
    fetched_at: str
    providers: list[ProviderStatus]

    def to_dict(self) -> dict:
        return {
            "fetched_at": self.fetched_at,
            "providers": [provider.to_dict() for provider in self.providers],
        }
