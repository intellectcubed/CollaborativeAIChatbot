"""Read an admin's command, in any order and any case, without a model call.

Commands look like `<date> <command> <squad> <start> - <end>`, for example `Tonight NoCrew 34 1800 - 2000`,
`11/30 NoCrew 43 1900 - 0600`, `NoCrew 34 tonight`, `NoCrew for 35 on 11-25`, or `get tonight`.

The parser only reads the text. It does not look at the calendar: whether a squad is scheduled, and which
shift a date with no hours means, is decided later (agent/admin_turn.py). Anything it can't read returns None,
and the caller then asks the admin again.

Synonyms (the same command): AddCrew = AddShift; GetShift = Get.
"""

import difflib
import re
from dataclasses import dataclass
from datetime import date, timedelta

ACTIONS = {
    "nocrew": "NoCrew", "no crew": "NoCrew",
    "addcrew": "AddCrew", "add crew": "AddCrew", "addshift": "AddCrew", "add shift": "AddCrew",
    "getshift": "GetShift", "get shift": "GetShift", "get": "GetShift",
}
# Longest first, so "add shift" is matched before "add" alone.
_ACTION_RE = re.compile(r"\b(" + "|".join(sorted(map(re.escape, ACTIONS), key=len, reverse=True)) + r")\b")
_HOURS_RE = re.compile(r"\b(\d{4})\s*(?:-|to)\s*(\d{4})\b")
_SQUAD_RE = re.compile(r"\b(34|35|42|43|54)\b")
_DATE_WORDS = {"today": 0, "tonight": 0, "tomorrow": 1}
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_ISO_RE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_SLASH_RE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b")
_STOPWORDS = {"for", "on", "the", "shift", "squad", "please", "is", "are", "scheduled", "be", "will", "they", "it", "?",
              "from", "at"}
# Spelling close to a command word counts as that word (e.g. "nocew" for NoCrew). Only long words, so "crew" alone does not.
_FUZZY = {"nocrew": "NoCrew", "addcrew": "AddCrew", "addshift": "AddCrew", "getshift": "GetShift"}
_FUZZY_MIN = 0.85
_QUESTION_RE = re.compile(r"^\s*(is|are|will|do|does|can|what|who|when)\b")
_REQUEST_WORDS = re.compile(r"\b(scheduled|schedule|covered|covering|coverage|crew|shift)\b")


@dataclass(frozen=True)
class ParsedCommand:
    action: str  # NoCrew | AddCrew | GetShift
    squad: str | None  # None only for GetShift without a squad
    date: date  # no date given means the current day
    start: str  # "" means no hours were given: the whole shift
    end: str


def parse(text: str, today: date, default_squad: str | None = None) -> ParsedCommand | None:
    """Read a command. `today` is the current day, used for \"today\", \"tonight\" and \"tomorrow\". `default_squad`
    is the squad of the question the admin is answering: used when the command names none."""
    s = " ".join(str(text).lower().replace(",", " ").replace(".", " ").split())
    if not s:
        return None
    if not _ACTION_RE.search(s):
        s = _fuzzy_action_removed(s)

    actions = _ACTION_RE.findall(s)
    if not actions and _QUESTION_RE.match(s):
        # "Is 34 scheduled tomorrow?" is a read: who is on for that squad and date. Nothing is changed.
        action = "GetShift"
    elif len(set(actions)) != 1:
        return None  # no command, or more than one: not something to apply
    else:
        action = ACTIONS[actions[0]]
        s = _ACTION_RE.sub(" ", s, count=1)

    start = end = ""
    hours = _HOURS_RE.search(s)
    if hours:
        start, end = hours.group(1), hours.group(2)
        s = s[:hours.start()] + " " + s[hours.end():]

    squads = _SQUAD_RE.findall(s)
    if len(squads) > 1:
        return None
    squad = squads[0] if squads else None
    s = _SQUAD_RE.sub(" ", s)

    when, s = _read_date(s, today)
    if when is False:
        return None  # a date word was there but could not be read

    leftover = [w for w in s.split() if w not in _STOPWORDS]
    if leftover:
        return None  # something we do not understand: let the admin say it another way

    if action != "GetShift" and squad is None:
        squad = default_squad  # the question's squad, when the admin did not name one
    if action != "GetShift" and squad is None:
        return None  # a change needs a squad
    if bool(start) != bool(end):
        return None
    if start:
        for hhmm in (start, end):
            if int(hhmm[:2]) > 23 or int(hhmm[2:]) > 59:
                return None
    return ParsedCommand(action, squad, when if when is not None else today, start, end)


def _read_date(s: str, today: date):
    """Return (date or None, the text with the date removed). Returns (False, s) when a date is there but unreadable."""
    for word, offset in _DATE_WORDS.items():
        if re.search(rf"\b{word}\b", s):
            return today + timedelta(days=offset), re.sub(rf"\b{word}\b", " ", s, count=1)
    for index, name in enumerate(_WEEKDAYS):
        if re.search(rf"\b{name}\b", s):
            ahead = (index - today.weekday()) % 7  # the next such day, counting today
            return today + timedelta(days=ahead), re.sub(rf"\b{name}\b", " ", s, count=1)
    m = _ISO_RE.search(s)
    if m:
        try:
            when = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return False, s
        return when, s[:m.start()] + " " + s[m.end():]
    m = _SLASH_RE.search(s)
    if m:
        year = m.group(3)
        year = (2000 + int(year) if len(year) == 2 else int(year)) if year else today.year
        try:
            when = date(year, int(m.group(1)), int(m.group(2)))
        except ValueError:
            return False, s
        return when, s[:m.start()] + " " + s[m.end():]
    return None, s


_REF_PREFIX = re.compile(r"^\s*([A-Za-z0-9]{4})\s+(.*)$", re.DOTALL)


def split_ref(text: str, open_refs: set[str]) -> tuple[str | None, str]:
    """A leading reference code that is currently open, and the rest of the message. (None, text) otherwise."""
    m = _REF_PREFIX.match(str(text))
    if m and m.group(1).upper() in open_refs:
        return m.group(1).upper(), m.group(2)
    return None, str(text)


SQUADS = ("34", "35", "42", "43", "54")


def from_model(data: dict, today: date, default_squad: str | None = None) -> ParsedCommand | None:
    """Turn the model's JSON answer into a command, under the same rules as the parser. None if it is not usable.
    The model may propose a command, but never a squad, hours or date that the admin did not give."""
    if not isinstance(data, dict) or data.get("understood") is not True:
        return None
    action = data.get("action")
    if action not in ("NoCrew", "AddCrew", "GetShift"):
        return None
    squad = str(data.get("squad") or "").strip() or (default_squad or "")
    if action != "GetShift" and squad not in SQUADS:
        return None
    if squad and squad not in SQUADS:
        return None
    iso = str(data.get("date") or "").strip()
    try:
        when = date.fromisoformat(iso) if iso else today
    except ValueError:
        return None
    start, end = str(data.get("start") or "").strip(), str(data.get("end") or "").strip()
    if bool(start) != bool(end):
        return None
    for hhmm in (start, end):
        if hhmm and not (len(hhmm) == 4 and hhmm.isdigit() and int(hhmm[:2]) <= 23 and int(hhmm[2:]) <= 59):
            return None
    return ParsedCommand(action, squad or None, when, start, end)


def looks_like_request(text: str) -> bool:
    """A message from the admin that may be a question or command the parser cannot read, so the agent should try
    (with the model). Chatter such as "thanks" is not sent on. Used by ingest only to decide what to queue."""
    s = " ".join(str(text).lower().split())
    return bool(_SQUAD_RE.search(s) or _QUESTION_RE.match(s) or _REQUEST_WORDS.search(s) or _ACTION_RE.search(s))


def _fuzzy_action_removed(s: str) -> str:
    """If one word (or two words run together, like "no crew") is close enough to a command word, take it out of the
    text and return the rest, so the command can be read. Otherwise return the text unchanged."""
    tokens = s.split()
    for i in range(len(tokens)):
        for n in (1, 2):
            window = tokens[i:i + n]
            joined = "".join(window)
            if len(window) < n or len(joined) < 5:
                continue
            for key, canon in _FUZZY.items():
                if difflib.SequenceMatcher(None, joined, key).ratio() >= _FUZZY_MIN:
                    return " ".join(tokens[:i] + [canon.lower()] + tokens[i + n:])
    return s
