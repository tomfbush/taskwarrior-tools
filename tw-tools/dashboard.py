#!/usr/bin/env python3
"""Taskwarrior/Timewarrior dashboard: a city of this week's hours plus a task constellation.

Top half: one district per Timewarrior tag. Building height is hours tracked this
week (half an hour per floor). Overdue Taskwarrior tasks for the matching project
show as red cracks in that district.

Bottom half: every pending task as a star. Bright stars are high priority, dim
stars are blocked by unfinished dependencies, and lines join a task to the tasks
it depends on.

Usage:
  python3 dashboard.py          # live curses view, refreshes every 60s, q to quit
  python3 dashboard.py --text   # print one frame to stdout (no curses)

Optional config: ~/.config/tw-dashboard.json maps Timewarrior tags to Taskwarrior
projects when the names differ, e.g. {"tag-name": "PROJECT-NAME"}. Keep client
names in that file, not in this repo.
"""

import curses
import hashlib
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime, timezone

CONFIG_PATH = os.path.expanduser("~/.config/tw-dashboard.json")
REFRESH_SECONDS = 60
FLOOR_HOURS = 0.5
MIN_DISTRICT_WIDTH = 9

# Curses colour pair ids
C_BUILDING, C_WINDOW, C_CRACK, C_STAR_H, C_STAR, C_STAR_DIM, C_LINE, C_TITLE = range(1, 9)


def tw_export(filter_args):
    cmd = ["task", "rc.verbose=nothing", "rc.confirmation=no", "rc.json.array=on",
           "rc.context=", *filter_args, "export"]
    out = subprocess.run(cmd, capture_output=True, text=True).stdout
    return json.loads(out) if out.strip() else []


def timew_week():
    out = subprocess.run(["timew", "export", ":week"], capture_output=True, text=True).stdout
    return json.loads(out) if out.strip() else []


def parse_utc(s):
    return datetime.strptime(s, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def hours_by_tag(entries, now):
    totals = {}
    for e in entries:
        start = parse_utc(e["start"])
        end = parse_utc(e["end"]) if "end" in e else now
        hours = max((end - start).total_seconds() / 3600, 0)
        for tag in e.get("tags", []) or ["untagged"]:
            totals[tag] = totals.get(tag, 0) + hours
    return totals


def load_mapping():
    try:
        with open(CONFIG_PATH) as f:
            return {k.lower(): v for k, v in json.load(f).items()}
    except (OSError, ValueError):
        return {}


def overdue_by_district(tasks, districts, mapping, now):
    counts = {d: 0 for d in districts}
    lower = {d.lower(): d for d in districts}
    for t in tasks:
        due = t.get("due")
        if not due or parse_utc(due) >= now:
            continue
        project = (t.get("project") or "").split(".")[0].lower()
        for tag_lower, proj in mapping.items():
            if proj.lower() == project and tag_lower in lower:
                counts[lower[tag_lower]] += 1
        if project in lower:
            counts[lower[project]] += 1
    return counts


def draw_city(width, height, totals, overdue):
    """Return list of rows, each a list of (char, colour_id) cells."""
    grid = [[(" ", 0)] * width for _ in range(height)]
    names = sorted(totals)
    if not names:
        return grid
    ground = height - 2
    dw = max([MIN_DISTRICT_WIDTH] + [len(n) + 1 for n in names])
    for i, name in enumerate(names):
        x0 = i * dw + 1
        if x0 + dw > width:
            break
        floors = min(math.ceil(totals[name] / FLOOR_HOURS), ground - 1)
        for y in range(ground - floors, ground):
            for x in range(x0, x0 + dw - 2):
                lit = (x + y) % 3 != 0
                grid[y][x] = ("▪", C_WINDOW) if lit else ("░", C_BUILDING)
        label = name
        for j, ch in enumerate(label):
            if x0 + j < width:
                grid[height - 1][x0 + j] = (ch, C_TITLE)
        for k in range(min(overdue.get(name, 0), 4)):
            y = ground - 1 - k
            if y >= 0:
                grid[y][x0 + (dw - 2) // 2] = ("ϟ", C_CRACK)
    for x in range(width):
        grid[ground][x] = ("▔", C_BUILDING)
    return grid


def star_position(uuid, width, height):
    h = hashlib.sha256(uuid.encode()).digest()
    x = 1 + int.from_bytes(h[0:4], "big") % max(width - 2, 1)
    y = 1 + int.from_bytes(h[4:8], "big") % max(height - 2, 1)
    return x, y


def draw_line(grid, x0, y0, x1, y1):
    dx, dy = abs(x1 - x0), -abs(y1 - y0)
    sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
    err = dx + dy
    x, y = x0, y0
    h, w = len(grid), len(grid[0])
    while True:
        if 0 <= y < h and 0 <= x < w and grid[y][x][0] == " ":
            grid[y][x] = ("╌", C_LINE)
        if x == x1 and y == y1:
            break
        e2 = 2 * err
        if e2 >= dy:
            err += dy
            x += sx
        if e2 <= dx:
            err += dx
            y += sy


def draw_sky(width, height, tasks):
    grid = [[(" ", 0)] * width for _ in range(height)]
    pending = {t["uuid"]: t for t in tasks if t.get("status") == "pending"}
    pos = {u: star_position(u, width, height) for u in pending}
    # Dependency lines first so stars draw on top.
    for uuid, t in pending.items():
        for dep in (t.get("depends") or []):
            if dep in pos:
                (x0, y0), (x1, y1) = pos[uuid], pos[dep]
                draw_line(grid, x0, y0, x1, y1)
    for uuid, t in pending.items():
        x, y = pos[uuid]
        blocked = any(d in pending for d in (t.get("depends") or []))
        pri = t.get("priority")
        if blocked:
            grid[y][x] = ("·", C_STAR_DIM)
        elif pri == "H":
            grid[y][x] = ("*", C_STAR_H)
        elif pri == "M":
            grid[y][x] = ("+", C_STAR)
        else:
            grid[y][x] = ("·", C_STAR)
    return grid


def build_frame(width, height, now):
    city_h = max(height // 2, 6)
    sky_h = height - city_h
    entries = timew_week()
    totals = hours_by_tag(entries, now)
    tasks = tw_export(["status:pending"])
    overdue = overdue_by_district(tasks, list(totals), load_mapping(), now)
    city = draw_city(width, city_h, totals, overdue)
    sky = draw_sky(width, sky_h, tasks)
    header = f" Week {now.astimezone().strftime('%a %d %b %H:%M')} | " + ", ".join(
        f"{n} {totals[n]:.1f}h" for n in sorted(totals)) + " "
    return header, city, sky


def run_text():
    width = int(os.environ.get("COLUMNS", 100))
    height = int(os.environ.get("LINES", 40))
    now = datetime.now(timezone.utc)
    header, city, sky = build_frame(width, height - 1, now)
    print(header)
    for row in city + sky:
        print("".join(ch for ch, _ in row))


def run_curses(stdscr):
    curses.curs_set(0)
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(C_BUILDING, curses.COLOR_BLUE, -1)
    curses.init_pair(C_WINDOW, curses.COLOR_YELLOW, -1)
    curses.init_pair(C_CRACK, curses.COLOR_RED, -1)
    curses.init_pair(C_STAR_H, curses.COLOR_RED, -1)
    curses.init_pair(C_STAR, curses.COLOR_WHITE, -1)
    curses.init_pair(C_STAR_DIM, curses.COLOR_BLACK, -1)
    curses.init_pair(C_LINE, curses.COLOR_CYAN, -1)
    curses.init_pair(C_TITLE, curses.COLOR_GREEN, -1)
    stdscr.timeout(1000)
    last = 0
    header, city, sky = "", [], []
    while True:
        if time.time() - last >= REFRESH_SECONDS or not city:
            h, w = stdscr.getmaxyx()
            now = datetime.now(timezone.utc)
            header, city, sky = build_frame(w, h - 1, now)
            last = time.time()
        stdscr.erase()
        stdscr.addnstr(0, 0, header, stdscr.getmaxyx()[1], curses.color_pair(C_TITLE) | curses.A_BOLD)
        for y, row in enumerate(city + sky, start=1):
            for x, (ch, cid) in enumerate(row):
                if x < stdscr.getmaxyx()[1] - 1 and y < stdscr.getmaxyx()[0]:
                    try:
                        stdscr.addstr(y, x, ch, curses.color_pair(cid) if cid else 0)
                    except curses.error:
                        pass
        stdscr.refresh()
        key = stdscr.getch()
        if key in (ord("q"), ord("Q")):
            return


def main():
    if "--text" in sys.argv:
        run_text()
    else:
        curses.wrapper(run_curses)


if __name__ == "__main__":
    main()
