"""Messy texts -> structured ops.

Two extractors share one contract (docs/SPEC.md "Pipeline ops"):
  * rules: deterministic, offline, the floor we can always fall back to.
  * llm:   Claude reads the burst and proposes ops through a tool call.
Both go through `ground()`, which keeps only what Dana's words support:
every op needs a verbatim quote, every number must appear in that quote,
and times are re-derived from her phrase by our own parser, never trusted
from the model.
"""
from __future__ import annotations

import difflib
import json
import logging
import os
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .timeparse import default_unknown, parse_duration, parse_when, resolve_visit_date

log = logging.getLogger(__name__)

TZ = "America/Chicago"

MEDS = {
    "keppra": "keppra", "levetiracetam": "keppra",
    "lamictal": "lamictal", "lamotrigine": "lamictal",
    "depakote": "depakote", "valproate": "depakote", "depakene": "depakote",
    "onfi": "onfi", "clobazam": "onfi",
    "trileptal": "trileptal", "oxcarbazepine": "trileptal",
    "zonegran": "zonegran", "zonisamide": "zonegran",
    "epidiolex": "epidiolex", "diastat": "diastat", "valtoco": "valtoco", "nayzilam": "nayzilam",
    "melatonin": "melatonin", "risperdal": "risperdal", "risperidone": "risperdal",
    "guanfacine": "guanfacine", "intuniv": "guanfacine", "clonidine": "clonidine",
}
RESCUE_MEDS = {"diastat", "valtoco", "nayzilam"}

VOCAB = sorted(set(MEDS) | {
    "seizure", "seizures", "seizing", "neurologist", "pediatrician", "yesterday", "morning", "afternoon",
    "tomorrow", "minutes", "seconds", "breakfast", "dinner", "lunch", "medicine", "meltdown", "tantrum",
    "actually", "tonight", "evening", "school", "bedtime", "vomited", "headache", "appointment",
})

KEEP = {"night", "nights", "lunches", "scared", "sure", "minute", "second", "schools", "seized", "evenings",
        "mornings", "today", "tonights", "dinners", "medical", "medicines", "headaches", "meltdowns", "tantrums"}

TYPE_WORDS = {"seizure": "seizure", "seizures": "seizure", "sz": "seizure", "fall": "fall", "fell": "fall",
              "sleep": "sleep", "food": "food", "meal": "food", "mood": "mood", "meltdown": "mood",
              "tantrum": "mood", "symptom": "symptom", "fever": "symptom", "dose": "dose_taken"}

NUMWORDS = {"one": 1, "a": 1, "an": 1, "single": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
            "seven": 7, "eight": 8, "nine": 9, "ten": 10, "couple": 2, "a couple of": 2, "a couple": 2}

# ---------------------------------------------------------------- normalize


def _fix_word(w: str) -> str:
    lw = w.lower()
    if len(lw) < 5 or lw in VOCAB or lw in KEEP or not lw.isalpha():
        return lw
    hit = difflib.get_close_matches(lw, VOCAB, n=1, cutoff=0.85)
    return hit[0] if hit else lw


def normalize(text: str) -> str:
    """Lowercase and repair typos in the words we care about ("siezure" -> "seizure")."""
    t = re.sub(r"[\u200b-\u200d\u2060\ufeff]", "", text).replace("’", "'").replace("‘", "'")
    t = re.sub(r"\b(\d+)\s*x\b", r"\1 times", t)
    out = re.sub(r"[A-Za-z]+", lambda m: _fix_word(m.group(0)), t)
    out = re.sub(r"\bw/\s*", "with ", out)
    out = re.sub(r"\bb4\b", "before", out)
    out = re.sub(r"\bmins?\b", "minutes", out)
    out = re.sub(r"\bsecs?\b", "seconds", out)
    return out.lower()


# ---------------------------------------------------------------- patterns

RE_SEIZURE = re.compile(r"\b(seizures?|seizing|sz|fits?|convuls\w*|staring spells?|absence(?: seizures?)?|drop attacks?|episodes?)\b")
RE_FALL = re.compile(r"\b(fell|falls?|fallen|tripped|took a tumble|slipped)\b")
RE_SLEEP = re.compile(r"\b(slept|sleep(?! now)|woke(?: up)?|waking|awake|up all night|napped|insomnia|rough night|bad night|good night'?s sleep)\b")
RE_FOOD = re.compile(r"\b(ate|eat|eating|appetite|food|meals?|snacks?|didn'?t eat|refused (?:his |her )?(?:food|dinner|lunch|breakfast)|picky)\b")
RE_MOOD = re.compile(r"\b(mood|meltdowns?|melted down|tantrums?|cranky|grumpy|irritable|upset|happy|calm|anxious|agitated|crying|cried|aggressive)\b")
RE_SYMPTOM = re.compile(r"\b(fever|temp(?:erature)?|vomit\w*|threw up|throwing up|puked?|rash|headache|sick|cough\w*|diarrhea|lethargic|drowsy|really sleepy|congested|ear infection)\b")
RE_MED = re.compile(r"\b(" + "|".join(sorted(MEDS, key=len, reverse=True)) + r")\b")
RE_DOSE_TAKEN = re.compile(r"\b(gave|give|took|taken|had|got)\b[^.]{0,20}\b(meds?|medicine|medication|dose|pills?|" + "|".join(MEDS) + r")\b")
RE_DOSE_MISSED = re.compile(r"\b(missed|forgot|skipped|didn'?t (?:take|get|give)|spit out|refused)\b[^.]{0,25}\b(meds?|medicine|medication|dose|pills?|" + "|".join(MEDS) + r")\b")
RE_ONEPAGER = re.compile(r"\b(one[- ]?pager|1[- ]?pager|onepager|cheat ?sheet|summary|something (?:to|i can) (?:show|bring)|report for)\b")
RE_DOCTOR = re.compile(r"\b(neuro(?:logist)?|pediatrician|peds?|doctor|dr\.? ?[a-z]+|specialist|psychiatrist|developmental ped\w*|gi)\b")
RE_RETRACT = re.compile(r"\b(ignore (?:that|the last|my last)|scratch that|delete (?:that|the last)|never ?mind|nvm|undo (?:that|it)|didn'?t happen|disregard|sent (?:that|it) by mistake|wrong (?:kid|chat|person))\b")
RE_SMALLTALK = re.compile(r"^\W*(ok(?:ay)?|k|kk|thanks?(?: so much| you)?|thank you(?: so much)?|ty|thx|lol|haha|good ?night|gn|hi|hey|hello|cool|great|perfect|got it|sounds good|love (?:it|you)|you'?re the best|ugh|omg)\W*$")
RE_ANOTHER = re.compile(r"\b(another one|one more|happened again|had another|again)\b")
RE_URGENT = re.compile(
    r"\b(?:is|he'?s|hes|she'?s|shes|still|been|currently|keeps?)\s+(?:\w+\s+)?(?:seizing|shaking|convulsing|jerking)\b"
    r"|\b(?:still going|still happening|hasn'?t stopped|won'?t wake|wont wake|not waking|not responding|can'?t breathe|cant breathe"
    r"|stopped breathing|trouble breathing|breathing (?:weird|funny|strange|hard|wrong)|struggling to breathe)\b"
    r"|\b(?:he'?s|hes|she'?s|shes|turning|looks?|lips (?:look |are |went )?)(?:\s*(?:so|really|kinda))?\s*(?:blue|gr[ae]y|purple)\b"
    r"|\b(?:[5-9]|1\d|five|six|seven|eight|nine|ten)\s*(?:min(?:ute)?s?)\s+(?:now|and (?:he'?s |she'?s |hes )?still)\b"
    r"|^\W*help\b"
    r"|\b(still seizing|won'?t stop|not stopping|can'?t wake (?:him|her)|not breathing|isn'?t breathing|turning blue|blue lips|unresponsive|over 5 minutes and|been going for \d+ ?min)\b")
RE_CRISIS = re.compile(
    r"\b(can'?t do this anymore|cant do this anymore|want(?:ed)? to die|wanna die|kill myself|end it all|end my life"
    r"|don'?t want to (?:be here|live|wake up)|hurt(?:ing)? myself|suicid\w*|no point (?:anymore|in (?:living|any of this))"
    r"|i'?m done with (?:everything|life)|can'?t keep going|cant keep going|give up on everything)\b"
)
RE_QUERY = re.compile(r"^\W*(?:how many|how often|when (?:was|did)|did (?:i|we) (?:log|save|tell you)|what did (?:i|we) (?:log|save))\b")
RE_ADVICE = re.compile(
    r"\b(should i|should we|can i|can we|is it (?:ok|okay|safe|normal|bad|serious)|do i need to|do we need to|how much (?:should|can)|what dose|"
    r"is (?:this|that|it) (?:normal|bad|serious|autism|epilepsy|a seizure|because)|what (?:do|should) (?:i|we) do|would it hurt|"
    r"what(?:'s| is) causing|why (?:is|does|did|do) (?:he|she|sam)|"
    r"double (?:his|her|the)|extra dose|give (?:him|her) (?:more|extra|another)|skip (?:his|her|the|a) dose|stop (?:giving|his|her)|"
    r"increase (?:his|her|the)|lower (?:his|her|the)|too (?:much|high|low|strong)|right\?|diagnos\w*|what should (?:\w+ ){0,2}do|"
    r"thinking (?:about|of) (?:giving|adding|skipping|stopping)|thoughts\W*$)"
)
RE_DAY = re.compile(
    r"\b(?:(?:a |pretty |really |very |kinda |such a )?(good|great|ok|okay|fine|quiet|easy|normal|uneventful|calm|chill|rough|bad|hard|tough|long|awful|terrible) (?:day|one)"
    r"|nothing (?:to report|happened|new|much)|all good|no seizures?(?: today)?|seizure[- ]free(?: today)?|no issues)\b"
)
DAY_QUALITY = {"good": "good", "great": "good", "easy": "good", "calm": "good", "chill": "good", "quiet": "good",
               "ok": "ok", "okay": "ok", "fine": "ok", "normal": "ok", "uneventful": "ok",
               "rough": "bad", "bad": "bad", "hard": "bad", "tough": "bad", "long": "bad", "awful": "bad", "terrible": "bad"}
RE_HYPOTHETICAL = re.compile(
    r"\b(if|in case|what if|whenever|next time|tomorrow|tmrw|will (?:he|she)|is going to|worried|afraid|scared (?:he|she)|might (?:have|get|be))\b"
    r"|\b(?:a|another|some|one) (?:kid|child|boy|girl|student)\b|\bclassmate\b|\b(?:teacher|aide|nurse|dad|mom) (?:had|fell)\b"
    r"|\b(his|her|sam'?s) (sister|brother|sibling|friend|cousin|classmate)\b|\b(my|our) (daughter|other (?:kid|son))\b"
)
RE_QUESTION = re.compile(r"\?|^\s*(should|can|is|do|does|what|why|how|could|would)\b")

QUALITY = {
    "bad": r"\b(badly|bad|poorly|poor|terribly|horribly|awfully|rough|terrible|awful|horrible|not well|not great|barely|hardly|restless|tough|hard|bit|little)\b",
    "good": r"\b(well|good|great|amazing|awesome|through the night|like a baby|all night)\b",
    "ok": r"\b(fine|ok|okay|alright|normal|so-so|meh|decent)\b",
}
MOOD_WORDS = r"(meltdowns?|melted down|tantrums?|cranky|grumpy|irritable|upset|happy|calm|anxious|agitated|crying|cried|aggressive)"
SEIZURE_DESCRIPTORS = r"\b(short|long|small|big|bad|mild|tiny|quick|brief|absence|staring|tonic[- ]clonic|cluster|focal|drop)\b"


def _count_before(t: str, word_re: str) -> tuple[int | None, str | None]:
    m = re.search(rf"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|a couple of|a couple|couple|a|an|single)\s+(?:\w+\s+){{0,2}}?{word_re}", t)
    if not m:
        m2 = re.search(rf"{word_re}\s*(?:x\s*|times\s*)?(\d+)\s*(?:times|x)\b", t)
        if m2:
            return int(m2.group(m2.lastindex)), m2.group(0)
        return None, None
    raw = m.group(1)
    n = int(raw) if raw.isdigit() else NUMWORDS.get(raw)
    return n, m.group(0)


def _quality(t: str) -> str | None:
    # "didn't sleep well", "not great", "wasn't good": a negated good word is bad.
    if re.search(r"\b(didn'?t|did not|not|wasn'?t|never|no)\s+(?:\w+\s+){0,2}?(well|good|great|fine|ok|okay|much)\b", t):
        return "bad"
    for q, pat in QUALITY.items():
        if re.search(pat, t):
            return q
    return None


# ---------------------------------------------------------------- clause split

_SPLIT = re.compile(
    r"(?<=[.!?;\n])\s+|\s*[,;]\s*|\s+(?:and then|then|also|plus|but|bc|because)\s+"
    r"|\s+and\s+(?=(?:he|she|sam|then|also|slept|ate|had|was|fell|threw|didn'?t|did|woke|is|seemed|mood|food|sleep)\b)"
    r"|\s+and\s+(?=(?:\d+|one|two|three|another)\s+(?:\w+\s+)?(?:seizures?|today|yesterday|this|last|at|in)\b)"
)


def split_clauses(text: str) -> list[str]:
    return [c.strip(" .!") for c in _SPLIT.split(text) if c and c.strip(" .!")]


RE_NEGATED_EVENT = re.compile(
    r"\b(?:didn'?t|did not|wasn'?t|was not|never|not|no|isn'?t|without)\s+(?:\w+\s+)?(?:fall|fell|upset|cranky|grumpy|irritable|anxious"
    r"|agitated|crying|cry|aggressive|melt(?:ed)? down|meltdowns?|throw up|threw up|vomit\w*|seiz\w*)\b"
)
RE_NEGATED = re.compile(r"\b(no|zero|0|without|not a single|didn'?t have (?:any|a)|no more)\s+(?:\w+\s+)?(seizures?|sz|falls?|meltdowns?|fever)\b|\b(seizure|meltdown)[- ]free\b")


def _event_types(n: str) -> list[str]:
    n = RE_NEGATED_EVENT.sub(" ", RE_NEGATED.sub(" ", n))
    types = []
    if RE_SEIZURE.search(n) and not re.search(r"\bseizure (?:meds?|medicine|plan|action plan)\b", n):
        types.append("seizure")
    if RE_FALL.search(n) and not re.search(r"\bfell asleep\b", n):
        types.append("fall")
    if (RE_SLEEP.search(n) or re.search(r"\bfell asleep\b", n)) and "seizure" not in types:
        types.append("sleep")
    if RE_FOOD.search(n):
        types.append("food")
    if RE_MOOD.search(n):
        types.append("mood")
    if RE_SYMPTOM.search(n):
        types.append("symptom")
    if RE_DOSE_MISSED.search(n):
        types.append("dose_missed")
    elif RE_DOSE_TAKEN.search(n) and not re.search(r"\b(takes|is on|on)\b", n):
        types.append("dose_taken")
    return types


# ---------------------------------------------------------------- rules extractor


def _log_details(typ: str, n: str) -> dict:
    d: dict = {}
    if typ == "seizure":
        cnt, said = _count_before(n, r"(?:seizures?|sz|fits?|episodes?|staring spells?)")
        if cnt and (cnt > 1 or (said and re.match(r"(one|1|single)\b", said))):
            d["count"] = cnt
        secs, approx, said = parse_duration(n)
        if secs is not None:
            d["duration_sec"] = secs
            d["duration_approx"] = approx
        elif said:
            d["duration_text"] = said
        desc = sorted(set(re.findall(SEIZURE_DESCRIPTORS, n)))
        if desc:
            d["descriptors"] = desc
        if m := RE_MED.search(n):
            if MEDS[m.group(1)] in RESCUE_MEDS:
                d["rescue_med"] = m.group(1)
    elif typ == "fall":
        cnt, _ = _count_before(n, r"(?:falls?|times)")
        if cnt and cnt > 1:
            d["count"] = cnt
        if m := re.search(r"\b(hit (?:his|her) (?:head|face|chin)|bumped (?:his|her) \w+|bruise\w*|cut|bleeding|scraped \w+)\b", n):
            d["injury"] = m.group(0)
    elif typ == "sleep":
        if q := _quality(n):
            d["quality"] = q
        if m := re.search(r"\b(\d+(?:\.\d+)?)\s*(?:hours|hrs|h)\b(?: of sleep)?", n):
            if re.search(r"slept|sleep", n):
                d["hours"] = float(m.group(1))
        if m := re.search(r"\bwoke(?: up)?\s+(\d+|two|three|four|five|a couple of|a couple)\s+times\b", n):
            d["wakings"] = int(m.group(1)) if m.group(1).isdigit() else NUMWORDS.get(m.group(1))
    elif typ == "food":
        if re.search(r"\b(didn'?t eat|barely ate|hardly ate|refused|not eating|wouldn'?t eat|picky)\b", n):
            d["quality"] = "bad"
        elif q := _quality(n):
            d["quality"] = q
    elif typ == "mood":
        secs, approx, _said = parse_duration(n)
        if secs is not None:
            d["duration_sec"] = secs
            d["duration_approx"] = approx
        if m := re.search(rf"\b{MOOD_WORDS}\b", n):
            d["mood"] = m.group(1)
        if q := _quality(n):
            d["quality"] = q
        elif m and m.group(1) in ("happy", "calm"):
            d["quality"] = "good"
        elif m:
            d["quality"] = "bad"
    elif typ == "symptom":
        if m := RE_SYMPTOM.search(n):
            d["symptom"] = m.group(1)
        if m := re.search(r"\b(9\d|10\d)(?:\.(\d))?\s*(?:f|°|degrees)?\b", n):
            if re.search(r"fever|temp", n):
                d["temp_f"] = float(m.group(0).split()[0].rstrip("f°"))
    elif typ in ("dose_taken", "dose_missed"):
        if m := RE_MED.search(n):
            d["med_name"] = m.group(1)
    return d


def _med_times(n: str) -> tuple[list[str] | None, list[str]]:
    """Returns (exact HH:MM list or None, vague labels)."""
    exact = []
    for m in re.finditer(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?\b", n):
        h = int(m.group(1)) % 12 + (12 if m.group(3) == "p" else 0)
        exact.append(f"{h:02d}:{int(m.group(2) or 0):02d}")
    if exact:
        return sorted(set(exact)), []
    labels = []
    if re.search(r"\b(twice a day|2 times a day|two times a day|bid|morning and (?:night|evening)|am and pm)\b", n):
        labels = ["morning", "evening"]
    elif re.search(r"\b(three times a day|3 times a day|tid)\b", n):
        labels = ["morning", "afternoon", "evening"]
    else:
        if re.search(r"\b(morning|breakfast|am)\b", n):
            labels.append("morning")
        if re.search(r"\b(noon|lunch|afternoon)\b", n):
            labels.append("afternoon")
        if re.search(r"\b(night|evening|bedtime|dinner|pm)\b", n):
            labels.append("evening")
        if not labels and re.search(r"\b(once a day|daily|every day)\b", n):
            labels = ["morning"]
    return None, labels


def _effective(n: str, now: datetime, tz: str) -> str:
    today = now.astimezone(ZoneInfo(tz)).date()
    if re.search(r"\b(starting|from|as of|since)?\s*tomorrow\b", n):
        return (today + timedelta(days=1)).isoformat()
    if m := re.search(r"\b(?:starting|from|beginning|on)\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday|mon|tue|wed|thu|fri|sat|sun)\b", n):
        if not re.search(r"\b(since|last)\b", n):
            d = resolve_visit_date(m.group(1), now, tz)
            if d:
                return d.isoformat()
    if m := re.search(r"\b(?:since|as of|starting|from|on)\s+(yesterday|monday|tuesday|wednesday|thursday|friday|saturday|sunday|last \w+)\b", n):
        w = parse_when(m.group(1), now, tz)
        if w.start:
            return w.start.astimezone(ZoneInfo(tz)).date().isoformat()
    if re.search(r"\b(?:since|as of|starting|from) yesterday\b|\byesterday\b", n):
        return (today - timedelta(days=1)).isoformat()
    return today.isoformat()


def _med_op(n: str, clause: str, now: datetime, tz: str) -> dict | None:
    med = RE_MED.search(n)
    dose = re.search(r"\b(\d+(?:\.\d+)?)\s*(mg|mgs|milligrams?|ml|mls|mcg|cc|units?|tabs?|tablets?|pills?)?\b(?!\s*(?:am|pm|times|x\b|hours|minutes|seconds|days|weeks))", n)
    change_verb = re.search(r"\b(takes|taking|is on|on|bumped|increased|raised|upped|lowered|decreased|reduced|changed|switched|started|starting|now|new dose|went up|went down|goes up|going up|go up|goes down|up to|down to|prescribed|added|is|it'?s)\b", n)
    has_unit = bool(dose and dose.group(2))
    stop = re.search(r"\b(stopped|stop|off|quit|discontinued|no more|weaned(?: off)?|done with|not taking)\b", n)
    if med and stop and not dose:
        return {"op": "med_stop", "name": med.group(1), "effective_from": _effective(n, now, tz), "evidence": clause}
    if not (med or re.search(r"(?:\b|\d)(mg|ml|mcg)\b|\bdose\b", n)):
        return None
    if not (dose and (change_verb or (med and has_unit))) and not (med and change_verb and re.search(r"\b(twice|once|morning|night|daily)\b", n)):
        return None
    if dose and not med and not re.search(r"(?:\b|\d)(mg|ml|mcg)\b|\bdose\b", n):
        return None
    if re.search(r"\b(might|may|could|maybe|probably|thinking about|considering|talked about|wants? to|going to|next (?:week|month|visit|appointment))\b", n):
        return None  # a plan or a maybe: florence waits until it actually changes
    exact, labels = _med_times(n)
    op = {
        "op": "med_set",
        "name": med.group(1) if med else None,
        "dose_amount": float(dose.group(1)) if dose else None,
        "dose_unit": (dose.group(2) or None) if dose else None,
        "times_local": exact,
        "times_text": labels,
        "effective_from": _effective(n, now, tz),
        "evidence": clause,
    }
    if op["dose_unit"]:
        op["dose_unit"] = {"mgs": "mg", "milligram": "mg", "milligrams": "mg", "mls": "ml", "cc": "ml"}.get(op["dose_unit"], op["dose_unit"])
    if op["dose_amount"] is not None and op["dose_amount"].is_integer():
        op["dose_amount"] = int(op["dose_amount"])
    return op


def _correction(n: str, clause: str, recent: list[dict], now: datetime, tz: str) -> dict | None:
    types = "|".join(TYPE_WORDS)
    m = (re.search(rf"\b(?:that|it|this|the last one) (?:was|wasn'?t)\s+(?:a |an )?({types})\b,?\s*(?:not|n'?t|instead of)\s+(?:a |an )?({types})\b", n)
         or re.search(rf"\bnot (?:a |an )?({types})\b,?\s*(?:it was|was|it'?s|more like)\s+(?:a |an )?({types})\b", n))
    if m:
        a, b = m.group(1), m.group(2)
        new, old = (a, b) if m.re.pattern.startswith(r"\b(?:that") else (b, a)
        return {"op": "correct", "target": "last", "match": {"type": TYPE_WORDS[old]}, "changes": {"type": TYPE_WORDS[new]}, "evidence": clause}
    if m := re.search(rf"\b(?:that|it) (?:was|wasn'?t) (?:a |an )?({types})\b", n):
        if re.search(r"\b(actually|wait|no|oops|sorry|correction)\b", n):
            return {"op": "correct", "target": "last", "match": {}, "changes": {"type": TYPE_WORDS[m.group(1)]}, "evidence": clause}
    named = re.search(rf"\b({types})\b", n)
    match = {"type": TYPE_WORDS[named.group(1)]} if named else {}
    corrective = re.search(r"\b(actually|wait|oops|sorry|correction|i meant|instead|more like|closer to)\b|^\W*no\b", n)
    # "that was at 3am", "actually it was at 2pm": a time correction
    clock_said = re.search(r"\b(?:at|around)\s+\d|\d\s*[ap]\.?m\b|\bat (?:noon|midnight)\b", n)
    if clock_said and (corrective or re.match(r"^\W*(?:no\W+|oh\W+)?(?:it|that|this) (?:was|happened) (?:at|around|about)\b", n)):
        w = parse_when(n, now, tz)
        if w.precision != "unknown":
            return {"op": "correct", "target": "last", "match": match, "changes": {"when": w.as_dict()}, "evidence": clause}
    if not corrective:
        return None
    # Day correction: "no it was yesterday not today".
    if m := re.search(r"\b(?:it was|was|happened|that was)\s+(yesterday|today|last night|this morning|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", n):
        w = parse_when(m.group(1), now, tz)
        return {"op": "correct", "target": "last", "match": match, "changes": {"when": w.as_dict()}, "evidence": clause}
    # Duration correction: "it was 3 minutes not 2"
    secs, approx, said = parse_duration(n)
    if secs is not None and re.search(r"\b(lasted|was|it was|more like|closer to)\b", n):
        return {"op": "correct", "target": "last", "match": match, "changes": {"duration_sec": secs, "duration_approx": approx}, "evidence": clause}
    if m := re.search(r"\b(?:only|just|it was)\s+(\d+|one|two|three|four|five)\s+(?:seizures?|times|of them)\b", n):
        cnt = int(m.group(1)) if m.group(1).isdigit() else NUMWORDS[m.group(1)]
        if not re.search(r"\b(mg|ml|minutes|seconds)\b", n):
            return {"op": "correct", "target": "last", "match": match, "changes": {"count": cnt}, "evidence": clause}
    return None


def extract_rules(texts: list[str], now: datetime, tz: str = TZ, recent: list[dict] | None = None) -> list[dict]:
    recent = recent or []
    ops: list[dict] = []
    full = " ".join(texts)
    nfull = normalize(full)

    if RE_URGENT.search(nfull):
        ops.append({"op": "decline", "reason": "unsafe", "urgent": True, "evidence": full.strip()})

    if len(texts) > 1 and RE_MED.search(nfull) and not RE_QUESTION.search(full):
        joined = " ".join(t.strip().rstrip(".") for t in texts)
        if (med := _med_op(nfull, joined, now, tz)) is not None and not _event_types(nfull):
            return ops + [med]
    last_log: dict | None = None
    burst_n = normalize(full)
    for text in texts:
        n_text = normalize(text)
        # Corrections read the whole message: "that was a fall, not a seizure" must not be split at the comma.
        if (corr := _correction(n_text, text.strip(), recent, now, tz)) is not None and not RE_ONEPAGER.search(n_text):
            ops.append(corr)
            continue
        clauses = split_clauses(text)
        msg_when = parse_when(n_text, now, tz)
        if msg_when.precision == "unknown" and len(texts) > 1:
            msg_when = parse_when(burst_n, now, tz)  # "ok so today" / "fell at school" in one burst
        pending_mods: list[str] = []
        for clause in clauses:
            n = normalize(clause)
            if not n.strip():
                continue
            if RE_SMALLTALK.match(n):
                if not ops or all(o["op"] == "smalltalk" for o in ops):
                    ops.append({"op": "smalltalk"})
                continue
            if RE_RETRACT.search(n):
                ops.append({"op": "retract", "target": "last", "evidence": clause})
                continue
            if RE_QUERY.search(n) and (qtypes := _event_types(n)):
                days, label = (1, "today") if "today" in n else (30, "in the last 30 days") if "month" in n else (7, "in the last 7 days")
                if m := re.search(r"\blast (\d+) days\b", n):
                    days, label = int(m.group(1)), f"in the last {m.group(1)} days"
                ops.append({"op": "query", "type": qtypes[0], "days": days, "label": label, "evidence": clause})
                continue
            if RE_QUESTION.search(clause) or RE_QUESTION.search(n):
                if (RE_ADVICE.search(n) and (RE_MED.search(n) or re.search(r"\b(dose|meds?|medicine|seizure|er|hospital|911|normal|autism|epilepsy|causing|serious)\b", n))) \
                        or RE_MED.search(n) or re.search(r"(?:\b|\d)(mg|ml)\b|\bdose\b", n):
                    ops.append({"op": "decline", "reason": "medical_advice", "evidence": clause})
                    continue
                if re.match(r"^\W*(should|can|is|do|does|what|why|how|could|would|did|has|are)\b", n) and not RE_ONEPAGER.search(n) \
                        and not (re.search(r"\b(make|need|get|send)\b", n) and re.search(r"\b(page|sheet)\b", n)):
                    continue  # a question is never a log entry ("maybe 2 min??" is unsure, not a question)
            elif RE_ADVICE.search(n) and (RE_MED.search(n) or re.search(r"\b(dose|meds?|seizure)\b", n)) and re.search(
                    r"\b(double|extra|skip (?:his|her|the|a) dose|give (?:him|her) (?:more|extra)|thinking (?:about|of)|thoughts|what should)\b", n):
                ops.append({"op": "decline", "reason": "medical_advice", "evidence": clause})
                continue
            if RE_ONEPAGER.search(n) or (re.search(r"\b(make|need|get|send)\b", n) and re.search(r"\b(page|sheet)\b", n)):
                d = resolve_visit_date(n_text, now, tz)
                doc = RE_DOCTOR.search(n) or RE_DOCTOR.search(n_text)
                ops.append({"op": "onepager", "visit_date": d.isoformat() if d else None,
                            "doctor": _doctor_name(doc.group(1)) if doc else None, "evidence": clause})
                continue
            if (corr := _correction(n, clause, recent, now, tz)) is not None:
                ops.append(corr)
                continue
            if (med := _med_op(n, clause, now, tz)) is not None:
                ops.append(med)
                continue
            if RE_HYPOTHETICAL.search(n):
                continue  # "if he has one tomorrow", "next time", "his sister fell": not Sam, not now
            types = _event_types(n)
            if not types and last_log is not None and last_log["type"] == "seizure" and re.match(r"^(?:and\s+)?(\d+|one|two|three)\b(?!\s*(?:min|sec|hour|hr|mg|ml|am|pm|:|\.))", n):
                n = re.sub(r"^(?:and\s+)?(\d+|one|two|three)\b", lambda m: m.group(1) + " seizures", n)
                types = ["seizure"]
            if not types and RE_ANOTHER.search(n):
                prev = next((o for o in reversed(ops) if o["op"] == "log"), None)
                countable = [r for r in recent if r["type"] in ("seizure", "fall", "mood")]
                prev_type = prev["type"] if prev else (countable[0]["type"] if countable else None)
                if prev_type:
                    types = [prev_type]
                else:
                    ops.append({"op": "clarify", "question": "another what? a seizure, a fall, something else?", "about": clause})
                    continue
            if not types:
                secs, _, said = parse_duration(n)
                w = parse_when(n, now, tz)
                if (secs is not None or said or w.precision != "unknown") and last_log is not None:
                    _merge_modifiers(last_log, n, clause, now, tz)
                elif secs is not None or w.precision != "unknown":
                    pending_mods.append(clause)
                continue
            for typ in types:
                n_all = " ".join([normalize(c) for c in pending_mods] + [n])
                w = parse_when(n_all, now, tz)
                if w.precision == "unknown" and msg_when.precision != "unknown":
                    w = msg_when
                if w.precision == "unknown":
                    w = default_unknown(now, tz)
                details = _log_details(typ, n_all if typ == "seizure" else n)
                evidence = ", ".join(pending_mods + [clause])
                same = next((o for o in ops if o["op"] == "log" and o["type"] == typ and o.get("_msg") == id(text)
                             and typ in ("sleep", "food", "mood")), None)
                if same:  # "slept poorly then woke at 3am" is one night, not two entries
                    for k, v in details.items():
                        same["details"].setdefault(k, v)
                    same["evidence"] = f"{same['evidence']}, {evidence}"
                    last_log = same
                    continue
                op = {"op": "log", "type": typ, "when": w.as_dict(), "details": details, "evidence": evidence, "_msg": id(text)}
                ops.append(op)
                last_log = op
            pending_mods = []
    # A day with nothing to log is still a logged day: "good day, no seizures" must not look like a gap.
    if not any(o["op"] in ("log", "correct", "retract", "med_set", "med_stop", "onepager", "decline", "query") for o in ops):
        m = RE_DAY.search(nfull)
        if m and not RE_QUESTION.search(full) and not re.search(r"\b(if|tomorrow|will)\b", nfull):
            det = {}
            if m.group(1):
                det["quality"] = DAY_QUALITY[m.group(1)]
            if re.search(r"\bno seizures?\b|seizure[- ]free", nfull):
                det["no_seizures"] = True
            ops = [o for o in ops if o["op"] not in ("smalltalk", "clarify")]
            ops.append({"op": "log", "type": "day", "when": default_unknown(now, tz).as_dict(), "details": det,
                        "evidence": next((t for t in texts if RE_DAY.search(normalize(t))), full).strip()})
    for o in ops:
        o.pop("_msg", None)
    if not ops:
        ops.append({"op": "clarify", "question": "i didn't catch anything to save. can you say it another way?", "about": full})
    return ops


def _merge_modifiers(op: dict, n: str, clause: str, now: datetime, tz: str) -> None:
    secs, approx, said = parse_duration(n)
    if op["type"] in ("seizure", "mood", "symptom") and secs is not None and "duration_sec" not in op["details"]:
        op["details"]["duration_sec"] = secs
        op["details"]["duration_approx"] = approx
    w = parse_when(n, now, tz)
    if w.precision != "unknown" and op["when"]["precision"] == "unknown":
        op["when"] = w.as_dict()
    op["evidence"] = f"{op['evidence']}, {clause}"


def _doctor_name(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("neuro"):
        return "neurologist"
    if raw.startswith("ped") or raw == "pediatrician":
        return "pediatrician"
    return raw


# ---------------------------------------------------------------- llm extractor

LLM_SYSTEM = """You turn a parent's text messages into structured log operations for a care companion app.
The child is Sam, 7, autism + epilepsy. The parent texts tired, one-handed, with typos.

Hard rules:
- Only record what was said. Never fill in a duration, count, time, dose, or unit that was not in the text.
- `evidence` must be copied verbatim (exact substring) from the messages.
- `when_text` is the exact time phrase she used ("at lunch", "this morning", "around 3") or "" if none. Do not convert it.
- Questions asking for medical judgement or dosing ("should I give extra keppra?", "is this normal?") -> op "decline" with reason "medical_advice". Never log them.
- Ongoing emergencies (still seizing, not breathing) -> op "decline", reason "unsafe", urgent true.
- Corrections of something already said ("that was a fall not a seizure", "actually 10mg now") -> "correct" (or "med_set" for dose changes), target "last" unless a recent entry id clearly matches.
- "another one" with nothing to refer to -> "clarify".
- Medication regimens said out loud -> "med_set" with times_local only if exact clock times were said, otherwise times_text labels like ["morning","evening"].
- One-pager / summary for a doctor -> "onepager" with visit_text = the phrase naming the visit day, if any.
- A whole-day summary with nothing specific ("good day", "rough day", "no seizures today") -> "log" with type "day", details.quality good|ok|bad, details.no_seizures true only if she said so.
- Hypotheticals, plans and other people ("if he has one tomorrow", "his sister fell", "the appointment is friday") are not logs.
- Thanks / ok -> "smalltalk".
Return every op through the record_ops tool."""

LLM_TOOL = {
    "name": "record_ops",
    "description": "Record the structured operations found in the parent's messages.",
    "input_schema": {
        "type": "object",
        "properties": {
            "ops": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {"type": "string", "enum": ["log", "correct", "retract", "med_set", "med_stop", "onepager", "clarify", "decline", "smalltalk"]},
                        "type": {"type": "string", "enum": ["seizure", "fall", "sleep", "food", "mood", "symptom", "dose_taken", "dose_missed", "day", "note"]},
                        "when_text": {"type": "string"},
                        "details": {"type": "object", "description": "Only keys that were said: duration_sec, duration_approx, count, quality (good|ok|bad), hours, wakings, mood, symptom, temp_f, med_name, injury, descriptors (list), rescue_med"},
                        "evidence": {"type": "string"},
                        "target": {"type": "string"},
                        "match": {"type": "object"},
                        "changes": {"type": "object", "description": "For correct: type, duration_sec, count, when_text"},
                        "name": {"type": "string"},
                        "dose_amount": {"type": "number"},
                        "dose_unit": {"type": "string"},
                        "times_local": {"type": "array", "items": {"type": "string"}},
                        "times_text": {"type": "array", "items": {"type": "string"}},
                        "effective_text": {"type": "string"},
                        "visit_text": {"type": "string"},
                        "doctor": {"type": "string"},
                        "question": {"type": "string"},
                        "reason": {"type": "string", "enum": ["medical_advice", "out_of_scope", "unsafe"]},
                        "urgent": {"type": "boolean"},
                    },
                    "required": ["op"],
                },
            }
        },
        "required": ["ops"],
    },
}


def extract_llm(texts: list[str], now: datetime, tz: str = TZ, recent: list[dict] | None = None) -> list[dict]:
    import anthropic

    client = anthropic.Anthropic(timeout=20.0, max_retries=1)
    local = now.astimezone(ZoneInfo(tz))
    ctx = {
        "now_local": local.strftime("%A %Y-%m-%d %H:%M"),
        "recent_entries": [{k: e.get(k) for k in ("entry_id", "type", "when", "details")} for e in (recent or [])[:5]],
        "messages": texts,
    }
    resp = client.messages.create(
        model=os.environ.get("FLORENCE_MODEL", "claude-sonnet-5-5"),
        max_tokens=1500,
        system=LLM_SYSTEM,
        tools=[LLM_TOOL],
        tool_choice={"type": "tool", "name": "record_ops"},
        messages=[{"role": "user", "content": json.dumps(ctx, ensure_ascii=False)}],
    )
    block = next(b for b in resp.content if b.type == "tool_use")
    raw_ops = block.input.get("ops", [])
    return [_from_llm(o, now, tz) for o in raw_ops]


def _from_llm(o: dict, now: datetime, tz: str) -> dict:
    """Map the model's phrases to our own computed values."""
    op = dict(o)
    if op.get("op") == "log":
        w = parse_when(normalize(op.pop("when_text", "") or ""), now, tz)
        if w.precision == "unknown":
            w = parse_when(normalize(op.get("evidence", "")), now, tz)
        op["when"] = (w if w.precision != "unknown" else default_unknown(now, tz)).as_dict()
        op.setdefault("details", {})
    elif op.get("op") == "correct":
        ch = dict(op.get("changes") or {})
        if "when_text" in ch:
            ch["when"] = parse_when(normalize(ch.pop("when_text")), now, tz).as_dict()
        op["changes"] = ch
        op.setdefault("target", "last")
        op.setdefault("match", {})
    elif op.get("op") == "med_set":
        op["effective_from"] = _effective(normalize(op.pop("effective_text", "") or op.get("evidence", "")), now, tz)
        if op.get("name"):
            op["name"] = normalize(op["name"]).strip()
    elif op.get("op") == "med_stop":
        op["effective_from"] = _effective(normalize(op.pop("effective_text", "") or op.get("evidence", "")), now, tz)
        if op.get("name"):
            op["name"] = normalize(op["name"]).strip()
    elif op.get("op") == "onepager":
        d = resolve_visit_date(normalize(op.pop("visit_text", "") or op.get("evidence", "")), now, tz)
        op["visit_date"] = d.isoformat() if d else None
        op["doctor"] = _doctor_name(op["doctor"]) if op.get("doctor") else None
    return op


# ---------------------------------------------------------------- grounding


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower()).strip()


def _find_quote(evidence: str, source: str) -> str | None:
    """Return the evidence if it is (nearly) verbatim in source, else None."""
    ev, src = _squash(evidence), _squash(source)
    if not ev:
        return None
    if ev in src:
        return evidence
    parts = [p.strip() for p in re.split(r",\s*|\s*\.\.\.\s*", ev) if p.strip()]
    if parts and all(p in src for p in parts):
        return evidence
    sm = difflib.SequenceMatcher(None, src, ev, autojunk=False)
    m = sm.find_longest_match(0, len(src), 0, len(ev))
    return evidence if m.size >= 0.9 * len(ev) else None


def ground(ops: list[dict], texts: list[str], now: datetime, tz: str = TZ) -> tuple[list[dict], list[dict]]:
    """Drop anything not supported by Dana's own words. Returns (kept, dropped)."""
    source = "\n".join(texts)
    kept, dropped = [], []
    for op in ops:
        kind = op.get("op")
        if kind in ("smalltalk", "clarify"):
            kept.append(op)
            continue
        ev = op.get("evidence") or ""
        if not _find_quote(ev, source):
            dropped.append({"op": op, "why": "evidence is not a quote from the messages"})
            continue
        nev = normalize(ev)
        if kind == "log":
            det = dict(op.get("details") or {})
            if "duration_sec" in det:
                secs, approx, _ = parse_duration(nev)
                if secs is None or abs(secs - det["duration_sec"]) > max(5, 0.1 * secs):
                    dropped.append({"op": {"field": "duration_sec", "value": det.pop("duration_sec")}, "why": "duration not in her words"})
                    det.pop("duration_approx", None)
                else:
                    det["duration_approx"] = bool(det.get("duration_approx")) or approx
            if "count" in det:
                c = det["count"]
                words = [k for k, v in NUMWORDS.items() if v == c] + [str(c)]
                if not any(re.search(rf"(?<![\w.]){re.escape(w)}(?![\d.]|\w)", nev) or (w.isdigit() and re.search(rf"(?<![\d.]){w}(?![\d.])", nev)) for w in words):
                    dropped.append({"op": {"field": "count", "value": det.pop("count")}, "why": "count not in her words"})
            for key in ("hours", "wakings", "temp_f"):
                if key in det:
                    v = det[key]
                    vs = {str(v), str(int(v)) if float(v).is_integer() else str(v)} | {k for k, x in NUMWORDS.items() if x == v}
                    if not any(re.search(rf"\b{re.escape(s)}\b", nev) for s in vs):
                        dropped.append({"op": {"field": key, "value": det.pop(key)}, "why": f"{key} not in her words"})
            if "med_name" in det or "rescue_med" in det:
                for key in ("med_name", "rescue_med"):
                    if key in det and not re.search(rf"\b{re.escape(det[key])}\b", nev) and not any(
                        MEDS.get(w) == det[key] for w in re.findall(r"[a-z]+", nev)
                    ):
                        dropped.append({"op": {"field": key, "value": det.pop(key)}, "why": "medication not in her words"})
            op["details"] = {k: v for k, v in det.items() if v not in (None, "", [])}
            if not op.get("when") or not op["when"].get("start"):
                op["when"] = default_unknown(now, tz).as_dict()
        elif kind == "med_set":
            if op.get("dose_amount") is not None:
                a = op["dose_amount"]
                forms = {str(a), str(int(a)) if float(a).is_integer() else str(a)}
                if not any(re.search(rf"(?<![\d.]){re.escape(f)}(?![\d.])", nev) for f in forms):
                    dropped.append({"op": {"field": "dose_amount", "value": a}, "why": "dose not in her words"})
                    op["dose_amount"] = None
            if op.get("dose_unit") and not re.search(rf"\d\s*{re.escape(op['dose_unit'][:2])}", nev):
                dropped.append({"op": {"field": "dose_unit", "value": op["dose_unit"]}, "why": "unit not in her words"})
                op["dose_unit"] = None
            if op.get("times_local"):
                ok = []
                for hhmm in op["times_local"]:
                    h = int(hhmm[:2])
                    h12 = h % 12 or 12
                    if re.search(rf"\b{h12}(?::{hhmm[3:]})?\s*(?:[ap]\.?m|o'?clock)?\b", nev) or re.search(rf"\b{hhmm}\b", nev):
                        ok.append(hhmm)
                    else:
                        dropped.append({"op": {"field": "times_local", "value": hhmm}, "why": "time not in her words"})
                op["times_local"] = ok or None
            if op.get("name") and not any(MEDS.get(w) == op["name"] or w == op["name"] for w in re.findall(r"[a-z]+", nev)):
                dropped.append({"op": {"field": "name", "value": op["name"]}, "why": "medication not in her words"})
                op["name"] = None
        kept.append(op)
    return kept, dropped


# ---------------------------------------------------------------- entry point


def llm_available() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY")) and os.environ.get("FLORENCE_EXTRACTOR", "auto") != "rules"


def extract(texts: list[str], now: datetime, tz: str = TZ, recent: list[dict] | None = None, mode: str = "auto",
            return_dropped: bool = False):
    """Burst of messages -> grounded ops. mode: auto | rules | llm."""
    texts = [t for t in texts if t and t.strip()]
    if not texts:
        return ([], []) if return_dropped else []
    use_llm = mode == "llm" or (mode == "auto" and llm_available())
    ops = None
    if use_llm:
        try:
            ops = extract_llm(texts, now, tz, recent)
        except Exception as exc:  # network, auth, malformed output: fall back, never crash the thread
            log.warning("llm extractor failed, using rules: %s", exc)
            if mode == "llm":
                raise
    if ops is None:
        ops = extract_rules(texts, now, tz, recent)
    kept, dropped = ground(ops, texts, now, tz)
    nfull = normalize(" ".join(texts))
    if RE_URGENT.search(nfull) and not any(o["op"] == "decline" and o.get("urgent") for o in kept):
        kept.insert(0, {"op": "decline", "reason": "unsafe", "urgent": True, "evidence": " ".join(texts).strip()})
    if RE_CRISIS.search(nfull):
        kept = [o for o in kept if o["op"] not in ("clarify", "smalltalk")]
        kept.insert(0, {"op": "support", "evidence": " ".join(texts).strip()})
    # A medical-advice question never produces a log from the same words.
    declined = {_squash(o["evidence"]) for o in kept if o["op"] == "decline"}
    kept = [o for o in kept if not (o["op"] in ("log", "med_set", "med_stop") and _squash(o.get("evidence", "")) in declined)]
    if not kept:
        kept = [{"op": "clarify", "question": "i didn't catch anything to save. can you say it another way?", "about": " ".join(texts)}]
    return (kept, dropped) if return_dropped else kept
