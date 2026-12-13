"""The one-pager: what's been happening, how it lined up with med changes, what to ask.

Rule for every sentence on this page: it is a count or a quote. No trends, no
"better" or "worse", no diagnosis. Days with no log are shown as gaps, never as zero.
"""
from __future__ import annotations

import html
import uuid
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import clock, store
from .db import conn, tx
from .extract import TZ

WINDOW_DAYS = 42
COMPARE_MAX = 14
MIN_COMPARE = 5
MIN_COVERAGE = 0.6


def _ld(iso_utc: str) -> date:
    return datetime.fromisoformat(iso_utc).astimezone(ZoneInfo(TZ)).date()


def _fmt(d: date) -> str:
    return d.strftime("%a %b ") + str(d.day)


def _seizure_n(e: dict) -> int:
    return int(e["details"].get("count") or 1)


def analyze(today: date) -> dict:
    start = today - timedelta(days=WINDOW_DAYS - 1)
    entries = [e for e in store.active_entries() if e["type"] != "question" and e["when"]["start"]]
    in_win = [e for e in entries if start <= _ld(e["when"]["start"]) <= today]
    logged_days = {_ld(e["when"]["start"]) for e in in_win}
    sz_by_day: Counter = Counter()
    for e in in_win:
        if e["type"] == "seizure":
            sz_by_day[_ld(e["when"]["start"])] += _seizure_n(e)

    # Med changes inside the window, compared on equal windows either side.
    changes = []
    hist = store.med_history()
    by_med = defaultdict(list)
    for m in hist:
        by_med[m["med_id"]].append(m)
    for versions in by_med.values():
        versions.sort(key=lambda m: m["version"])
        real = [v for v in versions if v["status"] in ("active", "superseded", "stopped")]
        for prev, cur in zip(real, real[1:]):
            changed_dose = (prev["dose_amount"], prev["dose_unit"]) != (cur["dose_amount"], cur["dose_unit"])
            if not (changed_dose or cur["status"] == "stopped") or cur["effective_from"] == prev["effective_from"] and not changed_dose:
                continue
            c = date.fromisoformat(cur["effective_from"])
            if not (start < c <= today):
                continue
            n = min(COMPARE_MAX, (c - start).days, (today - c).days + 1)
            item = {"date": c, "prev": prev, "cur": cur, "n": n}
            if n >= MIN_COMPARE:
                before = [c - timedelta(days=i) for i in range(1, n + 1)]
                after = [c + timedelta(days=i) for i in range(0, n)]
                item.update(
                    before_sz=sum(sz_by_day[d] for d in before), after_sz=sum(sz_by_day[d] for d in after),
                    before_logged=sum(d in logged_days for d in before), after_logged=sum(d in logged_days for d in after),
                )
            changes.append(item)
    changes.sort(key=lambda x: x["date"])

    weeks = []
    for w in range(WINDOW_DAYS // 7):
        ws = start + timedelta(days=7 * w)
        days = [ws + timedelta(days=i) for i in range(7)]
        weeks.append({"start": ws, "seizures": sum(sz_by_day[d] for d in days), "logged": sum(d in logged_days for d in days)})

    recent_cut = today - timedelta(days=13)
    notable = [e for e in in_win if e["type"] in ("seizure", "fall", "symptom") and _ld(e["when"]["start"]) >= recent_cut]
    said_no_seizures = len({_ld(e["when"]["start"]) for e in in_win if e["type"] == "day" and e["details"].get("no_seizures")})
    long_sz = [e for e in in_win if e["type"] == "seizure" and (e["details"].get("duration_sec") or 0) >= 300]
    sleep = [e for e in in_win if e["type"] == "sleep" and _ld(e["when"]["start"]) >= recent_cut]
    corrected = conn().execute(
        "SELECT COUNT(DISTINCT entry_id) n FROM entries WHERE version > 1 AND status = 'active' "
        "AND change_reason IS NOT NULL AND change_reason != 'undo' AND start_utc >= ?",
        (clock.iso(datetime.combine(start, datetime.min.time(), ZoneInfo(TZ))),)).fetchone()["n"]
    now = clock.now()
    doses = conn().execute(
        "SELECT status, COUNT(*) n FROM dose_slots WHERE local_date >= ? AND scheduled_utc <= ? "
        "AND (reminded_at IS NULL OR reminded_at NOT LIKE 'never:%') GROUP BY status",
        (recent_cut.isoformat(), clock.iso(now))).fetchall()
    dose_counts = {r["status"]: r["n"] for r in doses}
    questions = [e for e in store.active_entries(types=("question",))]
    with_duration = [e for e in in_win if e["type"] == "seizure" and "duration_sec" in e["details"]]
    return {
        "start": start, "today": today, "total_sz": sum(sz_by_day.values()),
        "sz_entries": sum(1 for e in in_win if e["type"] == "seizure"), "with_duration": len(with_duration),
        "logged_days": len(logged_days), "changes": changes, "weeks": weeks, "notable": notable,
        "long_sz": long_sz, "sleep_bad": sum(1 for e in sleep if e["details"].get("quality") == "bad"),
        "sleep_logged": len(sleep), "corrected": corrected, "doses": dose_counts, "questions": questions,
        "meds": store.active_meds(), "falls": sum(1 for e in in_win if e["type"] == "fall"),
        "said_no_seizures": said_no_seizures,
    }


def compare_sentence(ch: dict) -> str:
    from .agent import describe_med

    what = (f"{ch['cur']['name']} stopped" if ch["cur"]["status"] == "stopped"
            else f"{ch['cur']['name']} changed from {describe_med({**ch['prev'], 'times_local': []}).split(' ', 1)[-1]} "
                 f"to {describe_med({**ch['cur'], 'times_local': []}).split(' ', 1)[-1]}")
    head = f"{_fmt(ch['date'])}: {what}."
    if "before_sz" not in ch:
        return f"{head} Too recent to compare ({ch['n']} day{'s' if ch['n'] != 1 else ''} of data since)."
    n = ch["n"]
    s = (f"{head} {ch['after_sz']} seizure{'s' if ch['after_sz'] != 1 else ''} logged in the {n} days after, "
         f"{ch['before_sz']} in the {n} days before.")
    gaps = (n - ch["before_logged"]) + (n - ch["after_logged"])
    if gaps:
        s += f" {gaps} of those {2 * n} days have no log at all, so the real counts may be higher."
    if ch["before_logged"] < MIN_COVERAGE * n or ch["after_logged"] < MIN_COVERAGE * n:
        s += " Not enough logged days to compare the two."
    return s


def suggested_questions(a: dict) -> list[str]:
    qs = [f"“{q['evidence']}” (Dana asked on {_fmt(_ld(q['when']['start']))})" for q in a["questions"][:4]]
    for ch in a["changes"]:
        if "before_sz" in ch:
            qs.append(f"How should we read the seizure counts before and after the {ch['cur']['name']} change on {_fmt(ch['date'])}?")
    if a["long_sz"]:
        e = a["long_sz"][0]
        qs.append(f"A seizure on {_fmt(_ld(e['when']['start']))} lasted 5 minutes or more. Is the rescue plan still right?")
    missed = a["doses"].get("missed", 0)
    if missed:
        qs.append(f"{missed} dose{'s were' if missed > 1 else ' was'} missed in the last 2 weeks. What should we do when a dose is missed?")
    return qs[:6]


def _bars_svg(weeks: list[dict], changes: list[dict], start: date) -> str:
    w, h, pad = 520, 120, 22
    mx = max([wk["seizures"] for wk in weeks] + [1])
    bw = (w - pad) / len(weeks)
    parts = [f'<svg viewBox="0 0 {w} {h + 30}" role="img" aria-label="Seizures logged per week">']
    for i, wk in enumerate(weeks):
        bh = (h - 20) * wk["seizures"] / mx
        x = pad + i * bw + 6
        y = h - bh
        parts.append(f'<rect x="{x:.0f}" y="{y:.0f}" width="{bw - 12:.0f}" height="{bh:.0f}" rx="3" fill="#1c466f"/>')
        parts.append(f'<text x="{x + (bw - 12) / 2:.0f}" y="{y - 4:.0f}" text-anchor="middle" font-size="12" fill="#2d3142">{wk["seizures"]}</text>')
        label = wk["start"].strftime("%b ") + str(wk["start"].day)
        parts.append(f'<text x="{x + (bw - 12) / 2:.0f}" y="{h + 14}" text-anchor="middle" font-size="11" fill="#5f6b7e">{label}</text>')
        if wk["logged"] < 7:
            parts.append(f'<text x="{x + (bw - 12) / 2:.0f}" y="{h + 27}" text-anchor="middle" font-size="10" fill="#5f6b7e">{wk["logged"]}/7 days logged</text>')
    for ch in changes:
        off = (ch["date"] - start).days / 7
        x = pad + off * bw
        parts.append(f'<line x1="{x:.0f}" x2="{x:.0f}" y1="0" y2="{h}" stroke="#6eb9ff" stroke-width="2" stroke-dasharray="4 3"/>')
        parts.append(f'<text x="{x + 3:.0f}" y="10" font-size="10" fill="#1c466f">{html.escape(ch["cur"]["name"])}</text>')
    parts.append("</svg>")
    return "".join(parts)


def render(a: dict, visit: date | None, doctor: str | None) -> str:
    from .agent import describe, describe_med

    e = html.escape
    title = f"Sam's one-pager{' for the ' + e(doctor) if doctor else ''}"
    visit_s = f"Visit: {_fmt(visit)}" if visit else "Visit date not given"
    meds = "".join(f"<li>{e(describe_med(m))} <span class='muted'>(since {e(_fmt(date.fromisoformat(m['effective_from'])))})</span></li>" for m in a["meds"]) or "<li class='muted'>No medications logged.</li>"
    changes = "".join(f"<li>{e(compare_sentence(c))}</li>" for c in a["changes"]) or "<li class='muted'>No medication changes in this window.</li>"
    def _line(n):
        parts = describe(n).split(", ")
        return ", ".join([parts[0]] + parts[2:])  # the date is shown in bold already

    notable = "".join(
        f"<li><b>{e(_fmt(_ld(n['when']['start'])))}</b> {e(_line(n))}"
        f"<div class='quote'>\u201c{e(n['evidence'].split(' | correction:')[0])}\u201d</div></li>"
        for n in sorted(a["notable"], key=lambda n: n["when"]["start"], reverse=True)[:8]
    ) or "<li class='muted'>Nothing logged in the last 2 weeks.</li>"
    qs = "".join(f"<li>{e(q)}</li>" for q in suggested_questions(a)) or "<li class='muted'>No questions saved yet.</li>"
    d = a["doses"]
    dose_line = (f"{d.get('taken', 0)} given, {d.get('missed', 0)} missed, {d.get('pending', 0)} with no answer"
                 if sum(d.values()) else "No dose reminders in the last 2 weeks.")
    sleep_line = (f"{a['sleep_bad']} bad night{'s' if a['sleep_bad'] != 1 else ''} out of {a['sleep_logged']} nights logged"
                  if a["sleep_logged"] else "No sleep logged.")
    gap_days = WINDOW_DAYS - a["logged_days"]
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
:root{{--ink:#2d3142;--yale:#1c466f;--deep:#253c59;--muted:#5f6b7e;--cloud:#f0f4f8;--rule:#e2e6ec;--sky:#6eb9ff;--paper:#fffdf8}}
*{{box-sizing:border-box}}
body{{margin:0;font:16px/1.5 "Inter","Inter Tight",system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--ink);background:#e9edf2}}
.sheet{{max-width:820px;margin:28px auto;background:#fff;border-radius:24px;overflow:hidden;box-shadow:0 20px 50px -24px #2d314259}}
.band{{position:relative;color:#fff;padding:30px 36px 28px;background:linear-gradient(#112e4c,#1c466f);overflow:hidden}}
.band:before{{content:"";position:absolute;inset:0;background-image:linear-gradient(to right,#ffffff0f 1px,transparent 1px),linear-gradient(to bottom,#ffffff0f 1px,transparent 1px);background-size:48px 48px;
 -webkit-mask-image:radial-gradient(65% 75% at 50% 42%,#000 0%,#0000008c 55%,#0000 100%);mask-image:radial-gradient(65% 75% at 50% 42%,#000 0%,#0000008c 55%,#0000 100%)}}
.band>*{{position:relative}}
.eyebrow{{font:500 11.5px/1.3 "IBM Plex Mono",ui-monospace,SFMono-Regular,Menlo,monospace;letter-spacing:.12em;text-transform:uppercase;opacity:.8}}
h1{{font-family:"Spectral","Source Serif 4",Georgia,serif;font-weight:500;letter-spacing:-0.04em;font-size:40px;line-height:1.08;margin:10px 0 0}}
.sub{{margin-top:10px;color:#d6e2ef;font-size:15px}}
main{{padding:8px 36px 32px}}
h2{{font:500 11.5px/1.3 "IBM Plex Mono",ui-monospace,SFMono-Regular,Menlo,monospace;letter-spacing:.12em;text-transform:uppercase;color:var(--muted);
 margin:28px 0 10px;padding-top:14px;border-top:1px solid var(--rule)}}
.muted{{color:var(--muted)}}
.stats{{display:grid;grid-template-columns:repeat(3,1fr);gap:0;margin-top:22px;border-top:1px solid #ffffff2e}}
.stat{{padding:14px 0 0;color:#d6e2ef;font-size:14px}}.stat+.stat{{padding-left:18px;border-left:1px solid #ffffff2e}}
.stat b{{display:block;font-family:"Spectral","Source Serif 4",Georgia,serif;font-weight:500;font-size:34px;letter-spacing:-0.03em;color:#fff;line-height:1.05}}
ul{{margin:0;padding-left:0;list-style:none}}li{{margin:0;padding:9px 0;border-bottom:1px solid var(--rule)}}li:last-child{{border-bottom:0}}
.qs li{{font-weight:500;padding-left:26px;position:relative}}.qs li:before{{content:"?";position:absolute;left:0;top:11px;width:18px;height:18px;border-radius:999px;
 background:var(--cloud);color:var(--yale);font:600 11px/18px "IBM Plex Mono",ui-monospace,monospace;text-align:center}}
.quote{{color:var(--muted);font-family:"Spectral","Source Serif 4",Georgia,serif;font-style:italic;font-size:15.5px;margin-top:2px}}
b{{font-weight:600}}svg{{width:100%;height:auto;margin-top:4px}}
footer{{margin:26px 36px 0;padding:14px 0 28px;border-top:1px solid var(--rule);color:var(--muted);font-size:12.5px}}
.cols{{display:grid;grid-template-columns:1fr 1fr;gap:0 32px}}
@media print{{body{{background:#fff;font-size:12px}}.sheet{{margin:0;box-shadow:none;border-radius:0;max-width:none}}
 .band{{-webkit-print-color-adjust:exact;print-color-adjust:exact;padding:18px 22px}}h1{{font-size:26px}}.stat b{{font-size:22px}}main{{padding:0 22px}}
 h2{{margin-top:10px;padding-top:6px}}li{{padding:3px 0}}footer{{margin:8px 22px 0;font-size:10px}}
 svg{{max-height:125px}}.sd{{display:grid;grid-template-columns:1fr 1fr;column-gap:28px}}
 .band{{padding:14px 22px}}.sub{{margin-top:2px}}.stats{{margin-top:10px}}.quote{{font-size:12px}}.recent{{columns:2;column-gap:28px}}.recent li{{break-inside:avoid}}
 .sheet{{break-inside:auto;zoom:.9}}@page{{size:letter;margin:10mm}}}}
@media (max-width:640px){{.sheet{{margin:0;border-radius:0}}.band,main{{padding-left:20px;padding-right:20px}}footer{{margin:20px}}h1{{font-size:32px}}.cols{{grid-template-columns:1fr}}}}
</style></head><body><div class="sheet">
<header class="band">
<div class="eyebrow">florence · one-pager · {e(visit_s)}</div>
<h1>{title}</h1>
<div class="sub">Sam, age 7 · Covers {e(_fmt(a['start']))} to {e(_fmt(a['today']))} · Made from Dana's texts</div>
<div class="stats">
<div class="stat"><b>{a['total_sz']}</b>seizure{'s' if a['total_sz'] != 1 else ''} logged</div>
<div class="stat"><b>{a['logged_days']}/{WINDOW_DAYS}</b>days with any log</div>
<div class="stat"><b>{a['falls']}</b>fall{'s' if a['falls'] != 1 else ''} logged</div>
</div>
</header><main>
<h2>Questions to ask</h2><ul class="qs">{qs}</ul>
<h2>Medications now</h2><ul>{meds}</ul>
<h2>Medication changes and seizures</h2><ul>{changes}</ul>
<h2>Seizures per week</h2>{_bars_svg(a['weeks'], a['changes'], a['start'])}
<p class="muted">{a['with_duration']} of {a['sz_entries']} seizure entries have a length. {gap_days} days have no log, and they are left blank, not counted as zero.{f" On {a['said_no_seizures']} day{'s' if a['said_no_seizures'] != 1 else ''} Dana said there were no seizures." if a['said_no_seizures'] else ''}</p>
<h2>Last 2 weeks, in Dana's words</h2><ul class="recent">{notable}</ul>
<h2>Sleep and doses, last 2 weeks</h2><ul class="sd"><li>Sleep: {e(sleep_line)}</li><li>Doses: {e(dose_line)}</li></ul>
</main><footer>Every number here is a count of what Dana logged by text. It is not a diagnosis or medical advice.
{f"{a['corrected']} entr{'y was' if a['corrected'] == 1 else 'ies were'} corrected by Dana; this page shows the corrected versions." if a['corrected'] else ''}
Made {e(_fmt(a['today']))}.</footer>
</div></body></html>"""


def build_onepager(visit_date: str | None, doctor: str | None) -> tuple[str, str]:
    today = clock.now().astimezone(ZoneInfo(TZ)).date()
    visit = date.fromisoformat(visit_date) if visit_date else None
    a = analyze(today)
    page = render(a, visit, doctor)
    pid = uuid.uuid4().hex[:12]
    with tx() as c:
        c.execute("INSERT INTO onepagers (id, created_at, visit_date, doctor, html) VALUES (?,?,?,?,?)",
                  (pid, clock.iso(clock.now()), visit_date, doctor, page))
    who = f" for the {doctor}" if doctor else ""
    when = f" ({_fmt(visit).lower()})" if visit else ""
    summary = f"here's sam's one-pager{who}{when}. {a['total_sz']} seizure{'s' if a['total_sz'] != 1 else ''} logged in the last 6 weeks"
    gaps = WINDOW_DAYS - a["logged_days"]
    summary += f", {gaps} day{'s' if gaps != 1 else ''} with no log." if gaps else "."
    if not visit:
        summary += " tell me the visit day if you want it on the page."
    return pid, summary


def get_onepager(pid: str) -> str | None:
    r = conn().execute("SELECT html FROM onepagers WHERE id = ?", (pid,)).fetchone()
    return r["html"] if r else None
