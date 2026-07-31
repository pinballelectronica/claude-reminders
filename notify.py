#!/usr/bin/env python3
"""
Schedule notifier — checks upcoming events and conflicts, sends ntfy alerts.
Run hourly. Sends alerts for events within the next 24 hours and flags conflicts.
"""
import json
import os
import re
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

load_dotenv()

NTFY_URL = "https://ntfy.sh/claude-reminders060426"
TZ = ZoneInfo("America/New_York")
SEEN_FILE = Path(__file__).parent / ".notify_seen.json"

# How far ahead to alert (in hours)
LOOKAHEAD_HOURS = 24
# Don't re-alert within this many hours of a previous alert for the same event
RESEND_HOURS = 20


def now() -> datetime:
    return datetime.now(tz=TZ)


def load_seen() -> dict:
    if SEEN_FILE.exists():
        return json.loads(SEEN_FILE.read_text())
    return {}


def save_seen(seen: dict):
    SEEN_FILE.write_text(json.dumps(seen, indent=2, default=str))


def already_sent(seen: dict, event_id: str) -> bool:
    if event_id not in seen:
        return False
    last = datetime.fromisoformat(seen[event_id])
    return (now() - last).total_seconds() < RESEND_HOURS * 3600


def mark_sent(seen: dict, event_id: str):
    seen[event_id] = now().isoformat()


def ntfy(title: str, body: str, priority: str = "default", tags: str = "calendar"):
    try:
        requests.post(
            NTFY_URL,
            data=body.encode(),
            headers={
                "Title": title,
                "Priority": priority,
                "Tags": tags,
            },
            timeout=10,
        )
    except Exception as e:
        print(f"ntfy error: {e}", file=sys.stderr)


def dt(d: date, t: time) -> datetime:
    return datetime.combine(d, t, tzinfo=TZ)


# ---------------------------------------------------------------------------
# Event definitions — update when memory changes
# ---------------------------------------------------------------------------

def build_events() -> list[dict]:
    today = now().date()
    events = []

    def add(event_id, label, start: datetime, end: datetime = None, category="event"):
        events.append({
            "id": event_id,
            "label": label,
            "start": start,
            "end": end or start,
            "category": category,
        })

    # JEA Camp sessions (9am–6pm)
    jea_sessions = [
        ("jea-going-global", "JEA Camp: Going Global", date(2026, 6, 1), date(2026, 6, 5)),
        ("jea-mythical-mayhem", "JEA Camp: Mythical Mayhem", date(2026, 6, 8), date(2026, 6, 12)),
        ("jea-adventure-awaits", "JEA Camp: Adventure Awaits", date(2026, 6, 29), date(2026, 7, 3)),
        ("jea-h2-woah", "JEA Camp: H2 Woah!", date(2026, 7, 13), date(2026, 7, 17)),
    ]
    for sid, slabel, start_d, end_d in jea_sessions:
        d = start_d
        while d <= end_d:
            if d.weekday() < 5:  # Mon–Fri
                add(f"{sid}-{d}", f"{slabel} (pickup by 6pm)", dt(d, time(9, 0)), dt(d, time(18, 0)), "camp")
            d += timedelta(days=1)

    # Oatlands Science Magic camp (8:30am–3:30pm)
    oatlands_start = date(2026, 6, 22)
    oatlands_end = date(2026, 6, 26)
    d = oatlands_start
    while d <= oatlands_end:
        if d.weekday() < 5:
            add(f"oatlands-{d}", "Oatlands Science Magic Camp (pickup 3:30pm)", dt(d, time(8, 30)), dt(d, time(15, 30)), "camp")
        d += timedelta(days=1)

    # Swim lessons — Tue & Thu, June 9 – July 2
    swim_start = date(2026, 6, 9)
    swim_end = date(2026, 7, 2)
    d = swim_start
    while d <= swim_end:
        if d.weekday() in (1, 3):  # Tue=1, Thu=3
            add(f"swim-{d}", "Jesse Swim Lesson 6:15–6:45pm", dt(d, time(18, 15)), dt(d, time(18, 45)), "swim")
        d += timedelta(days=1)

    # Play therapy — Wednesdays
    for pt_date in [date(2026, 6, 17), date(2026, 7, 8), date(2026, 7, 22)]:
        add(f"playtherapy-{pt_date}", "Jesse Play Therapy w/ Suzanna 12–12:30pm", dt(pt_date, time(12, 0)), dt(pt_date, time(12, 30)), "therapy")

    # Alex's meetings
    add("meeting-jake-jun9", "Meeting with Jake 10–11am", dt(date(2026, 6, 9), time(10, 0)), dt(date(2026, 6, 9), time(11, 0)), "meeting")
    add("dentist-jun24", "Dentist – Morrison Dental Islands 9:30am", dt(date(2026, 6, 24), time(9, 30)), dt(date(2026, 6, 24), time(10, 30)), "meeting")

    # Custody handoffs
    add("custody-jessica-pickup", "Jessica picks up Jesse at 6:15pm", dt(date(2026, 6, 6), time(18, 15)), dt(date(2026, 6, 6), time(18, 15)), "custody")
    add("custody-jesse-return", "Jesse back from Jessica by 7:30am", dt(date(2026, 6, 9), time(7, 30)), dt(date(2026, 6, 9), time(7, 30)), "custody")

    # Birthdays (alert 1 day before)
    for year in [2026]:
        add(f"bday-jesse-{year}", "Jesse's Birthday tomorrow! (July 20)", dt(date(year, 7, 19), time(8, 0)), category="birthday")
        add(f"bday-jessica-{year}", "Jessica's Birthday tomorrow! (June 9)", dt(date(year, 6, 8), time(8, 0)), category="birthday")
        add(f"bday-alex-{year}", "Alex's Birthday tomorrow! (Aug 25)", dt(date(year, 8, 24), time(8, 0)), category="birthday")

    return events


# ---------------------------------------------------------------------------
# Conflict detection
# ---------------------------------------------------------------------------

def find_conflicts(events: list[dict]) -> list[tuple]:
    """Return pairs of overlapping events that require the same person at the same time.

    Real conflicts:
    - Alex has two things at once (meeting + dentist, etc.)
    - Jesse has two things at once (camp + swim, camp + therapy)
    - A Jesse pickup/dropoff overlaps with an Alex commitment

    NOT a conflict: Jesse is at camp while Alex has a meeting.
    """
    ALEX_CATEGORIES = {"meeting"}
    JESSE_CATEGORIES = {"camp", "swim", "therapy"}
    HANDOFF_CATEGORIES = {"custody"}

    conflicts = []
    for i, a in enumerate(events):
        for b in events[i + 1:]:
            if a["start"].date() != b["start"].date():
                continue
            if not (a["start"] < b["end"] and b["start"] < a["end"]):
                continue

            a_cat, b_cat = a["category"], b["category"]

            # Both require Alex's presence
            if a_cat in ALEX_CATEGORIES and b_cat in ALEX_CATEGORIES:
                conflicts.append((a, b))

            # Both require Jesse to be somewhere
            elif a_cat in JESSE_CATEGORIES and b_cat in JESSE_CATEGORIES:
                conflicts.append((a, b))

            # Custody handoff overlaps with Alex commitment
            elif a_cat in HANDOFF_CATEGORIES and b_cat in ALEX_CATEGORIES:
                conflicts.append((a, b))
            elif b_cat in HANDOFF_CATEGORIES and a_cat in ALEX_CATEGORIES:
                conflicts.append((a, b))

            # Custody handoff overlaps with Jesse's scheduled activity
            elif a_cat in HANDOFF_CATEGORIES and b_cat in JESSE_CATEGORIES:
                conflicts.append((a, b))
            elif b_cat in HANDOFF_CATEGORIES and a_cat in JESSE_CATEGORIES:
                conflicts.append((a, b))

    return conflicts


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    n = now()
    lookahead = n + timedelta(hours=LOOKAHEAD_HOURS)
    seen = load_seen()
    events = build_events()

    # --- Upcoming alerts ---
    upcoming = [e for e in events if n <= e["start"] <= lookahead]
    for e in upcoming:
        if not already_sent(seen, e["id"]):
            delta = e["start"] - n
            hours = int(delta.total_seconds() // 3600)
            mins = int((delta.total_seconds() % 3600) // 60)
            time_str = f"in {hours}h {mins}m" if hours else f"in {mins}m"
            ntfy(
                title=f"Upcoming: {e['label']}",
                body=f"{e['start'].strftime('%a %b %-d %-I:%M%p')} ({time_str})",
                priority="high" if hours < 2 else "default",
                tags="calendar,bell",
            )
            mark_sent(seen, e["id"])
            print(f"Alerted: {e['id']}")

    # --- Conflict check (run daily, alert once per conflict pair) ---
    conflicts = find_conflicts(events)
    for a, b in conflicts:
        conflict_id = f"conflict-{a['id']}-{b['id']}"
        if not already_sent(seen, conflict_id):
            day_str = a["start"].strftime("%a %b %-d")
            suggestion = suggest_fix(a, b)
            ntfy(
                title=f"Schedule conflict on {day_str}",
                body=f"⚠ {a['label']} overlaps with {b['label']}\n{suggestion}",
                priority="high",
                tags="warning,calendar",
            )
            mark_sent(seen, conflict_id)
            print(f"Conflict alerted: {conflict_id}")

    save_seen(seen)


def suggest_fix(a: dict, b: dict) -> str:
    suggestions = {
        frozenset(["camp", "therapy"]): "Consider rescheduling play therapy — camp pickup may conflict.",
        frozenset(["camp", "swim"]): "Camp ends at 6pm; swim is at 6:15pm — tight but possible if pickup is prompt.",
        frozenset(["camp", "meeting"]): "You have a meeting during camp hours. Ensure Jesse has a pickup arranged.",
        frozenset(["swim", "meeting"]): "Meeting overlaps with swim lesson. Consider rescheduling one.",
        frozenset(["custody", "camp"]): "Custody handoff overlaps with camp — coordinate with Jessica.",
        frozenset(["custody", "swim"]): "Custody handoff overlaps with swim lesson — coordinate with Jessica.",
    }
    key = frozenset([a["category"], b["category"]])
    return suggestions.get(key, "Review both events and reschedule if needed.")


if __name__ == "__main__":
    main()
