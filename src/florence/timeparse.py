"""Turn the way a parent says time ("this morning", "around 3", "last night")
into a UTC range plus how precise it really was. Never invents precision."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .clock import iso

# Part-of-day windows, local time. (start, end) in hours; end may pass midnight.
PARTS: dict[str, tuple[float, float]] = {
    "early morning": (4, 7),
    "before school": (6, 8.5),
    "breakfast": (6.5, 9),
    "morning": (5, 12),
    "lunchtime": (11, 13.5),
    "lunch": (11, 13.5),
    "midday": (11, 14),
    "noon": (11.5, 12.5),
    "afternoon": (12, 17),
    "recess": (9.5, 13.5),
    "at school": (8, 15),
    "after midnight": (24, 30),
    "after school": (15, 18),
    "nap": (12, 16),
    "dinner": (17, 19.5),
    "supper": (17, 19.5),
    "evening": (17, 21),
    "bathtime": (18, 20.5),
    "bath": (18, 20.5),
    "bedtime": (19, 21.5),
    "middle of the night": (24, 29),
    "overnight": (21, 30),
    "tonight": (17, 24),
    "night": (18, 30),
}

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
WEEKDAY_ABBR = {"mon": 0, "tue": 1, "tues": 1, "wed": 2, "thu": 3, "thur": 3, "thurs": 3, "fri": 4, "sat": 5, "sun": 6}
_DAY_NAMES = "|".join(WEEKDAYS + list(WEEKDAY_ABBR))


@dataclass
class When:
    text: str
    start: datetime | None
    end: datetime | None
    precision: str  # exact | approx | part_of_day | day | unknown

    def as_dict(self) -> dict:
        return {"text": self.text, "start": iso(self.start), "end": iso(self.end), "precision": self.precision}


_PART_RE = "|".join(re.escape(p) for p in sorted(PARTS, key=len, reverse=True))
_APPROX_RE = r"(?:around|about|abt|like|maybe|roughly|approx(?:imately)?|~)"


def local_dt(d: date, hours: float, tz: ZoneInfo) -> datetime:
    """Local wall time -> aware datetime. Handles hours >= 24 and DST gaps (moves forward)."""
    extra_days, h = divmod(hours, 24)
    hh = int(h)
    mm = int(round((h - hh) * 60))
    if mm == 60:
        hh, mm = hh + 1, 0
    naive = datetime.combine(d + timedelta(days=int(extra_days)), time(hh, mm))
    aware = naive.replace(tzinfo=tz, fold=0)
    return aware.astimezone(ZoneInfo("UTC")).astimezone(tz)


def _resolve_day(t: str, now_local: datetime) -> tuple[date | None, str | None]:
    today = now_local.date()
    if m := re.search(r"\b(yesterday|yday|yest)\b", t):
        return today - timedelta(days=1), m.group(0)
    if m := re.search(r"\b(today|tdy)\b", t):
        return today, m.group(0)
    if m := re.search(r"\b(\d+|two|three|a couple(?: of)?) days ago\b", t):
        n = {"two": 2, "three": 3, "a couple": 2, "a couple of": 2}.get(m.group(1)) or int(m.group(1))
        return today - timedelta(days=n), m.group(0)
    if m := re.search(rf"\b(?:on |last |this past )?({_DAY_NAMES})\b", t):
        word = m.group(1)
        wd = WEEKDAYS.index(word) if word in WEEKDAYS else WEEKDAY_ABBR[word]
        return today - timedelta(days=(today.weekday() - wd) % 7), m.group(0)
    return None, None


def parse_when(text: str, now: datetime, tz: str = "America/Chicago") -> When:
    """Find the time reference in `text`, relative to `now` (aware). Past-facing."""
    zone = ZoneInfo(tz)
    now_local = now.astimezone(zone)
    t = text.lower()
    day, day_text = _resolve_day(t, now_local)

    if m := re.search(r"\b(just now|just happened|just had|right now|a (?:few|couple) (?:min(?:ute)?s?) ago)\b", t):
        return When("just now", now - timedelta(minutes=15), now, "approx")
    if m := re.search(r"\b(\d+|five|ten|fifteen|twenty|thirty)\s*(min(?:ute)?s?|hours?|hrs?)\s+ago\b", t):
        n = int(m.group(1)) if m.group(1).isdigit() else {"five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30}[m.group(1)]
        at = now - (timedelta(hours=n) if m.group(2).startswith("h") else timedelta(minutes=n))
        return When(m.group(0), at - timedelta(minutes=5), min(now, at + timedelta(minutes=5)), "approx")
    if m := re.search(r"\b(?:an|1|one) (?:hour|hr) ago\b", t):
        return When(m.group(0), now - timedelta(minutes=90), now - timedelta(minutes=30), "approx")
    if m := re.search(r"\blast night\b", t):
        base = now_local.date() - timedelta(days=1)
        if now_local.hour < 6:  # texting at 2am about "last night" = earlier tonight
            base = now_local.date() - timedelta(days=1)
        return When(m.group(0), local_dt(base, 18, zone), min(local_dt(base, 30, zone), now), "part_of_day")

    # Clock times need a marker so "2 seizures" is never read as 2 o'clock.
    clock = re.search(
        rf"(?:\b(?P<approx>{_APPROX_RE})\s+|\bat\s+)(?P<h>\d{{1,2}})(?![\d.])(?::(?P<m>\d{{2}}))?\s*(?P<ampm>[ap]\.?m\.?)?(?P<ish>\s*-?ish)?(?![\d.])(?!\s*(?:min|sec|mg|ml|hour|hr|time|x\b|seizure|day|week))"
        rf"|\b(?P<h2>\d{{1,2}})(?::(?P<m2>\d{{2}}))?\s*(?P<ampm2>[ap]\.?m\.?)(?P<ish2>\s*-?ish)?"
        rf"|\b(?P<h3>\d{{1,2}}):(?P<m3>\d{{2}})\b",
        t,
    )
    if clock:
        h = int(clock.group("h") or clock.group("h2") or clock.group("h3"))
        mnt = int(clock.group("m") or clock.group("m2") or clock.group("m3") or 0)
        ampm = (clock.group("ampm") or clock.group("ampm2") or "").replace(".", "")
        approx = bool(clock.group("approx") or clock.group("ish") or clock.group("ish2"))
        if h <= 23 and mnt < 60:
            if ampm == "pm" and h < 12:
                h += 12
            elif ampm == "am" and h == 12:
                h = 0
            hours = [h] if (ampm or h > 12 or h == 0) else [h, (h + 12) % 24]
            if not ampm and h <= 12:
                approx = True  # am/pm was guessed
            d0 = day or now_local.date()
            options = []
            for hh in hours:
                for back in ((0,) if day else (0, 1)):
                    dt = local_dt(d0 - timedelta(days=back), hh + mnt / 60, zone)
                    if day or dt <= now:
                        options.append(dt)
            if options:
                best = max(options)
                said = clock.group(0).strip()
                if day_text and day_text not in said:
                    said = f"{day_text} {said}"
                pad = timedelta(minutes=30 if approx else 0)
                return When(said, best - pad, best + pad, "approx" if approx else "exact")

    if m := re.search(rf"\b({_PART_RE})\b", t):
        part = m.group(1)
        if part == "night" and not re.search(r"\b(at night|in the night|during the night)\b", t):
            part = None
        if part == "lunch" and re.search(r"\b(ate|eat|had|for|packed|skipped|refused)\s+(his |her |a |some )?lunch\b", t):
            part = None  # food, not time
        if part:
            lo, hi = PARTS[part]
            d = day or now_local.date()
            start = local_dt(d, lo, zone)
            if day is None and start > now:
                d -= timedelta(days=1)
                start = local_dt(d, lo, zone)
            end = local_dt(d, hi, zone)
            if day is None:
                end = min(end, now)
            prefix = re.search(rf"\b(?:(?:this|at|before|after|during|in the|around|yesterday|last|{_DAY_NAMES})\s+)+{re.escape(part)}\b", t)
            said = prefix.group(0) if prefix else part
            if day_text and day_text not in said:
                said = f"{day_text} {said}"
            return When(said, start, max(end, start), "part_of_day")

    if day is not None:
        return When(day_text or "", local_dt(day, 0, zone), local_dt(day, 24, zone), "day")
    return When("", None, None, "unknown")


def default_unknown(now: datetime, tz: str = "America/Chicago") -> When:
    """No time said: the day she reported it, marked unknown so nothing pretends to be precise."""
    zone = ZoneInfo(tz)
    d = now.astimezone(zone).date()
    return When("", local_dt(d, 0, zone), now, "unknown")


def resolve_visit_date(text: str, now: datetime, tz: str = "America/Chicago") -> date | None:
    """Future-facing date for appointments: 'friday' means the coming friday."""
    t = text.lower()
    today = now.astimezone(ZoneInfo(tz)).date()
    if re.search(r"\b(tomorrow|tmrw|tmr|tmrow)\b", t):
        return today + timedelta(days=1)
    if re.search(r"\btoday\b", t):
        return today
    if m := re.search(rf"\b({_DAY_NAMES})\b", t):
        word = m.group(1)
        wd = WEEKDAYS.index(word) if word in WEEKDAYS else WEEKDAY_ABBR[word]
        if re.search(rf"\blast {word}\b", t):
            return today - timedelta(days=(today.weekday() - wd) % 7 or 7)
        delta = (wd - today.weekday()) % 7 or 7
        if re.search(r"\bnext week\b", t) and delta < 7:
            delta += 7
        return today + timedelta(days=delta)
    if m := re.search(r"\b(\d{1,2})/(\d{1,2})\b", t):
        mo, dd = int(m.group(1)), int(m.group(2))
        try:
            d = date(today.year, mo, dd)
        except ValueError:
            return None
        return d if d >= today else d.replace(year=today.year + 1)
    return None


_WORDNUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "ten": 10,
            "fifteen": 15, "twenty": 20, "thirty": 30, "forty five": 45, "a couple of": 2, "a couple": 2,
            "couple": 2, "half a": 0.5}
_NUM = r"(\d+(?:\.\d+)?|a couple of|a couple|couple|forty five|fifteen|twenty|thirty|half a|one|two|three|four|five|six|ten|an|a)"


def parse_duration(text: str) -> tuple[int | None, bool, str | None]:
    """'about 2 minutes' -> (120, True, 'about 2 minutes'); 'a few minutes' -> (None, True, 'a few minutes')."""
    t = text.lower()
    if m := re.search(rf"(?:\b(?P<ap>{_APPROX_RE})\s+)?\b(?P<n>a|an|one|\d+)\s+(?P<u>min(?:ute)?s?|hours?|hrs?)\s+and a half\b", t):
        base = 1 if m.group("n") in ("a", "an", "one") else int(m.group("n"))
        return int((base + 0.5) * (3600 if m.group("u").startswith("h") else 60)), bool(m.group("ap")), m.group(0).strip()
    if m := re.search(rf"(?:\b{_APPROX_RE}\s+)?(?:\ba\s+)?\b(few|several)\s+(sec(?:ond)?s?|min(?:ute)?s?)\b", t):
        return None, True, m.group(0).strip()
    m = re.search(
        rf"(?:\b(?P<approx>{_APPROX_RE}|almost|nearly|over|under|less than|more than|at least)\s+)?\b{_NUM}"
        rf"(?:\s*(?:-|to)\s*(?P<hi>\d+(?:\.\d+)?))?\s*(?P<unit>seconds?|secs?|minutes?|mins?|hours?|hrs?|s\b|m\b)(?![a-z])(?P<ish>\s*-?ish)?(?!\s*ago\b)",
        t,
    )
    if not m:
        return None, False, None
    raw = m.group(2)
    val = _WORDNUM.get(raw)
    if val is None:
        try:
            val = float(raw)
        except ValueError:
            return None, False, None
    unit = m.group("unit")
    if m.group("hi"):  # "2-3 min": the low end she said, marked approximate; never a midpoint she didn't say
        return int(round(val * (1 if unit.startswith("s") else 3600 if unit.startswith("h") else 60))), True, m.group(0).strip()
    if raw in ("a", "an") and unit.startswith("s"):  # "for a sec" means brief, not 1 second
        return None, True, m.group(0).strip()
    if unit == "m" and re.search(r"\d\s*m\b\s*(g|l)", t):
        return None, False, None
    mult = 1 if unit.startswith("s") else 3600 if unit.startswith("h") else 60
    approx = bool(m.group("approx") or m.group("ish") or m.group("hi") or raw in ("a couple", "a couple of", "couple"))
    if m.group("hi"):
        val = (val + float(m.group("hi"))) / 2
    return int(round(val * mult)), approx, m.group(0).strip()
