#!/usr/bin/env python3
"""
Daily reminder script — no Claude, no API, no network.
Reads hard-coded schedule data and fires notify-send + logs to remind.log.
Run via crontab at 7am and 5pm.
"""
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

LOG = Path(__file__).parent / "remind.log"
TODAY = date.today()
TOMORROW = TODAY + timedelta(days=1)


def log(msg: str):
    from datetime import datetime
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M')}] {msg}"
    with open(LOG, "a") as f:
        f.write(line + "\n")
    print(line)


def notify(title: str, body: str):
    log(f"ALERT: {title} — {body}")
    try:
        subprocess.run(
            ["notify-send", "-u", "critical", "-t", "0", title, body],
            check=False, timeout=5,
            env={**__import__("os").environ, "DISPLAY": ":0",
                 "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus"},
        )
    except Exception as e:
        log(f"notify-send failed: {e}")


def d(month: int, day: int, year: int = 2026) -> date:
    return date(year, month, day)


def check(event_date: date, title: str, detail: str = ""):
    if event_date == TODAY:
        notify(f"TODAY: {title}", detail or title)
    elif event_date == TOMORROW:
        notify(f"TOMORROW: {title}", detail or title)


def run():
    log(f"--- remind.py running, today={TODAY} ---")

    # ------------------------------------------------------------------ Alex
    check(d(6, 9),  "Deep clean maid service",   "8:30 AM")
    check(d(6, 9),  "Meeting with Jake",          "10:00–11:00 AM")
    check(d(6, 24), "Dentist — Morrison Dental",  "9:30 AM")

    # ---------------------------------------------------------------- Jesse camp
    # JEA sessions — remind day before each session starts
    jea_sessions = [
        (d(6, 1),  "JEA Camp: Going Global starts",    "Mon–Fri 9am–6pm"),
        (d(6, 8),  "JEA Camp: Mythical Mayhem starts",  "Mon–Fri 9am–6pm"),
        (d(6, 29), "JEA Camp: Adventure Awaits starts", "Mon–Fri 9am–6pm"),
        (d(7, 13), "JEA Camp: H2 Woah! starts",         "Mon–Fri 9am–6pm"),
    ]
    for start, title, detail in jea_sessions:
        check(start, title, detail)

    # Science Magic at Oatlands
    check(d(6, 22), "Science Magic Camp (Oatlands) starts", "8:30 AM–3:30 PM, Jesse")

    # ---------------------------------------------------------------- Swim lessons
    # Tue/Thu June 9 – July 2
    swim_days = []
    for offset in range((d(7, 2) - d(6, 9)).days + 1):
        day = d(6, 9) + timedelta(days=offset)
        if day.weekday() in (1, 3):  # Tuesday=1, Thursday=3
            swim_days.append(day)
    for day in swim_days:
        check(day, "Swim lessons — Jesse", "6:15–6:45 PM, Aquatic Center")

    # ---------------------------------------------------------------- Play therapy
    therapy_sessions = [d(6, 17), d(7, 8), d(7, 22)]
    for day in therapy_sessions:
        check(day, "Play therapy — Jesse & Suzanna", "12:00–12:30 PM, Wilmington Office")

    # ---------------------------------------------------------------- Custody
    check(d(6, 6), "Jessica picks up Jesse", "6:15 PM — Jesse with Jessica until Mon 7:30am")
    check(d(6, 9), "Jesse returns home",     "Jessica drops off by 7:30 AM")

    # ---------------------------------------------------------------- Birthdays
    birthdays = [
        (6, 9,  "Jessica's birthday"),
        (7, 20, "Jesse's birthday"),
        (8, 25, "Alex's birthday"),
    ]
    for month, day, name in birthdays:
        bday = date(TODAY.year, month, day)
        # also fire 3 days out for birthdays
        if bday == TODAY:
            notify(f"TODAY: {name}!", f"Happy birthday!")
        elif bday == TOMORROW:
            notify(f"TOMORROW: {name}", "Birthday tomorrow!")
        elif bday == TODAY + timedelta(days=3):
            notify(f"In 3 days: {name}", f"{bday.strftime('%B %d')}")

    # ---------------------------------------------------------------- Events
    check(d(7, 4), "Tour de France starts!", "Stage 1 — watch this morning")

    log("--- done ---")


if __name__ == "__main__":
    run()
