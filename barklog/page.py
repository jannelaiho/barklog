"""The page of `barklog web`: the numbers behind each view, and the HTML that shows them.

Only dates, numbers and the names of sounds from the log go into the page.
"""

from __future__ import annotations

import base64
import hashlib
import html
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from .digest import SMALLEST_GAP, clock, day_bounds, sentence, span
from .events import BARKING, Bout
from .sounds import spoken
from .store import Store

DAYS = 28  # four of each weekday
HOUR = 3600
ENOUGH = HOUR / 2  # of listening, to call an hour of the week quiet
Span = tuple[float, float]


@dataclass
class Row:
    """One hour of the day view. Everything is cut to fit inside it."""

    start: float
    end: float
    until: float  # how much of it has happened
    bouts: list[tuple[Bout, Bout]]  # the part in this hour, and the whole
    gaps: list[tuple[Span, Span]]  # the same for times without listening


@dataclass
class DayTotal:
    day: date
    bouts: int
    barked: float
    listened: float
    missed: float  # not listening, up to now


@dataclass
class HourTotal:
    barked: float = 0.0
    listened: float = 0.0
    missed: float = 0.0

    @property
    def minutes_per_hour(self) -> float:
        """Of barking while listening. Under an hour of listening counts as a whole one, so that
        one bark in two minutes does not look like barking all the time."""
        return self.barked / 60 / max(self.listened / HOUR, 1)


def within(spans: list[Span], since: float, until: float) -> list[Span]:
    return [(max(a, since), min(b, until)) for a, b in spans if b > since and a < until]


def bouts_within(bouts: list[Bout], since: float, until: float) -> list[Bout]:
    """Split the log read for all views into the bouts for one day or hour."""
    return [
        replace(b, start=max(b.start, since), end=min(b.end, until))
        for b in bouts
        if b.end > since and b.start < until
    ]


def seconds(spans: list[Span]) -> float:
    return sum(b - a for a, b in spans)


def gaps(listening: list[Span], since: float, until: float) -> list[Span]:
    """Times without listening. A restart is too short to count, but not the first minute of a day
    in which barklog has not listened yet."""
    if not listening:
        return [(since, until)] if since < until else []
    edges = [since, *(t for part in listening for t in part), until]
    pairs = zip(edges[::2], edges[1::2], strict=True)
    return [(a, b) for a, b in pairs if b - a >= SMALLEST_GAP]


def day_rows(bouts: list[Bout], listening: list[Span], day: date, now: float) -> list[Row]:
    """An hour per row: 23 or 25 of them when the clocks change."""
    since, until = day_bounds(day)
    missing = gaps(listening, since, min(until, now))
    rows, start = [], since
    while start < until:
        end = min(start + HOUR, until)
        rows.append(
            Row(
                start,
                end,
                max(start, min(end, now)),
                [(part, b) for b in bouts for part in bouts_within([b], start, end)],
                [(part, gap) for gap in missing for part in within([gap], start, end)],
            )
        )
        start = end
    return rows


def day_totals(
    bouts: list[Bout], listening: list[Span], last: date, now: float, days: int = DAYS
) -> list[DayTotal]:
    totals = []
    for ago in range(days - 1, -1, -1):
        day = last - timedelta(days=ago)
        since, until = day_bounds(day)
        until = min(until, now)
        inside = bouts_within(bouts, since, until)
        heard = seconds(within(listening, since, until))
        barked = sum(b.duration for b in inside)
        totals.append(DayTotal(day, len(inside), barked, heard, until - since - heard))
    return totals


def hour_totals(
    bouts: list[Bout], listening: list[Span], last: date, now: float, days: int = DAYS
) -> dict[tuple[int, int], HourTotal]:
    """By weekday (Monday is 0) and hour on the clock."""
    totals = {(weekday, hour): HourTotal() for weekday in range(7) for hour in range(24)}
    barking = [(b.start, b.end) for b in bouts]
    for ago in range(days):
        day = last - timedelta(days=ago)
        start, until = day_bounds(day)
        # Only what touches this day, or a month would be searched for every hour.
        barked, heard = within(barking, start, until), within(listening, start, until)
        while start < min(until, now):
            end = min(start + HOUR, until)
            total = totals[day.weekday(), datetime.fromtimestamp(start).hour]
            total.barked += seconds(within(barked, start, end))
            listened = seconds(within(heard, start, end))
            total.listened += listened
            total.missed += min(end, now) - start - listened
            start = end
    return totals


def page(store: Store, day: date, now: datetime, lan: bool) -> str:
    """The whole page for `day`, as seen at `now` (local time)."""
    today, moment = now.date(), now.timestamp()
    since, until = day_bounds(day)
    until = min(until, moment)
    first, _ = day_bounds(today - timedelta(days=DAYS - 1))
    # Read once for all views, so that they agree about a bout that lasts for days.
    barking = store.bouts(min(since, first), moment)
    bouts = bouts_within(barking, since, until)
    others = store.other_sounds(since, until)
    everything = sorted(bouts + others, key=lambda b: b.start)
    listening = store.listening(since, until)

    month = bouts_within(barking, first, moment), store.listening(first, moment)
    totals = day_totals(*month, today, moment)

    heard = seconds(listening)
    text = html.escape(sentence(bouts, others, heard, until - since - heard, day == today))
    text = re.sub(r"(\d) (s|min|h)\b", "\\1&nbsp;\\2", text)  # no line break inside "8 s"
    who = (
        "Anyone on your network who has the link can open this page while "
        "<code>barklog web --lan</code> runs."
        if lan
        else "Only this computer can open this page, while <code>barklog web</code> runs."
    )
    hint = ""
    if store.is_empty():
        hint = "<p>Nothing is logged yet. <code>barklog run</code> starts listening.</p>"
    return document(
        f"""<header>{day_links(day, today)}
<h1>{text}</h1>{hint}</header>
<main>
<section aria-labelledby="day"><h2 id="day">The day, hour by hour</h2>
{day_view(day_rows(everything, listening, day, moment))}
{key(bool(others))}
{day_list(everything, gaps(listening, since, until))}</section>
<section aria-labelledby="days"><h2 id="days">Times it barked each day, last four weeks</h2>
{days_view(totals, day)}</section>
<section aria-labelledby="hours"><h2 id="hours">When it usually barks, last four weeks</h2>
{hours_view(hour_totals(*month, today, moment))}</section>
</main>
<footer><p>{who} It shows when your home may be empty.</p></footer>"""
    )


def message(text: str) -> str:
    return document(f"<main><h1>{text}</h1></main>")


def document(body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>barklog</title><link rel="icon" href="data:,">
<style>{STYLE}</style></head>
<body>{body}
<div id="tip" hidden></div><script>{SCRIPT}</script></body></html>
"""


def long_day(day: date, today: date) -> str:
    year = f" {day.year}" if day.year != today.year else ""
    return f"{day:%A} {day.day} {day:%B}{year}"


def day_links(day: date, today: date) -> str:
    before, after = day - timedelta(days=1), day + timedelta(days=1)
    later = f'<a href="?day={after}">Next day</a>' if day < today else "<span></span>"
    return (
        f'<nav aria-label="Day"><a href="?day={before}">Previous day</a>'
        f"<strong>{long_day(day, today)}</strong>{later}</nav>"
    )


def place(start: float, end: float, row: Row) -> str:
    """Where something is within its hour, as CSS."""
    length = row.end - row.start
    return f"left:{(start - row.start) / length:.3%};width:{(end - start) / length:.3%}"


def between(start: float, end: float) -> str:
    return f"{clock(start)} to {clock(end)}"


def name(bout: Bout) -> str:
    # Escaped, because it comes from a file and a newer barklog may know other sounds.
    return html.escape(spoken(bout.kind).capitalize())


def day_view(rows: list[Row]) -> str:
    lines = []
    for row in rows:
        marks = [f'<i class="heard" style="{place(row.start, row.until, row)}"></i>']
        for (a, b), whole in row.gaps:
            tip = f"Not listening {between(*whole)}"
            marks.append(f'<i class="gap" style="{place(a, b, row)}" data-tip="{tip}"></i>')
        # Barks first, so that no bark covers another sound.
        for part, bout in sorted(row.bouts, key=lambda pair: pair[1].kind != BARKING):
            tip = f"{name(bout)} at {clock(bout.start)} for {span(bout.duration)}"
            mark = "bark" if bout.kind == BARKING else "other"
            style = place(part.start, part.end, row)
            marks.append(f'<i class="{mark}" style="{style}" data-tip="{tip}"></i>')
        lines.append(f"<li><span>{clock(row.start)}</span><div>{''.join(marks)}</div></li>")
    ticks = "".join(f"<span>{m}</span>" for m in ("0 min", "15", "30", "45"))
    # Read aloud, the list below says the same in fewer words.
    return f'<div aria-hidden="true"><ol class="day">{"".join(lines)}</ol>' + (
        f'<div class="ticks">{ticks}</div></div>'
    )


def day_list(bouts: list[Bout], missing: list[Span]) -> str:
    entries = [
        (b.start, b.end, f"{name(b)}, {b.bursts} {'burst' if b.bursts == 1 else 'bursts'}")
        for b in bouts
    ] + [(start, end, "Not listening") for start, end in missing]
    if not entries:
        return ""
    rows = "".join(
        f"<tr><td>{clock(start)}</td><td>{span(end - start)}</td><td>{what}</td></tr>"
        for start, end, what in sorted(entries)
    )
    return (
        "<details><summary>Show as a list</summary><table><thead><tr><th>Start</th>"
        f"<th>Length</th><th>What</th></tr></thead><tbody>{rows}</tbody></table></details>"
    )


def heard_strip(listened: float, missed: float) -> str:
    """The strip under a day: a line, and grey for the share of the day that was not listened to,
    so that a few minutes of listening never pass for a whole day."""
    if listened and missed < SMALLEST_GAP:
        return '<i class="heard"></i>'
    if listened < SMALLEST_GAP:
        return '<i class="gap" style="width:100%"></i>'
    share = missed / (missed + listened)
    return f'<i class="gap" style="width:{share:.1%}"></i><i class="heard"></i>'


def days_view(totals: list[DayTotal], shown: date) -> str:
    top = max(t.bouts for t in totals)
    bars = []
    for i, t in enumerate(totals):
        if t.bouts:
            times = "once" if t.bouts == 1 else f"{t.bouts} times"
            tip = f"Barked {times}, {span(t.barked)} in all"
            mark = f'<i class="bark" style="height:{t.bouts / top:.1%}"></i>'
        else:
            tip, mark = "No barks", ""
        tip += f", listened for {span(t.listened)}"
        if t.missed >= SMALLEST_GAP:
            tip += f", not listening for {span(t.missed)}"
        tip = f"{t.day:%a} {t.day.day} {t.day:%b}: {tip}"
        # Near the right edge a label would stick out, and the page would scroll sideways.
        side = ' class="last"' if i >= len(totals) - 4 else ""
        label = f"<span{side}>{t.day.day} {t.day:%b}</span>" if t.day.weekday() == 0 else ""
        current = ' aria-current="date"' if t.day == shown else ""
        bars.append(
            f'<li><a href="?day={t.day}" aria-label="{tip}" data-tip="{tip}"{current}>'
            f"<span>{mark}</span><span>{heard_strip(t.listened, t.missed)}</span></a>"
            f"{label}</li>"
        )
    scale = f'<div class="top">{top}</div>' if top else ""
    return f'<div class="days">{scale}<ol>{"".join(bars)}</ol></div>' + (
        "<p>Pick a day to see it above. The grey part of the line under a day shows how much of "
        "the day barklog was not listening, not when.</p>"
    )


STEPS = ((1, "under 1 min"), (5, "1 to 5"), (15, "5 to 15"), (61, "15 or more"))


def level(minutes: float) -> int:
    """Which shade, from 1."""
    return next((n for n, (top, _) in enumerate(STEPS, 1) if minutes < top), len(STEPS))


def hours_view(totals: dict[tuple[int, int], HourTotal]) -> str:
    head = "".join(
        f'<th scope="col"><span{"" if hour % 6 else " class=shown"}>{hour:02}</span></th>'
        for hour in range(24)
    )
    rows = []
    for weekday in range(7):
        name = f"{date(2024, 1, 1 + weekday):%a}"  # that January began on a Monday
        cells = []
        for hour in range(24):
            total = totals[weekday, hour]
            if total.barked:
                mark = f'<i class="bark l{level(total.minutes_per_hour)}"></i>'
                tip = f"barked {span(total.barked)} in {span(total.listened)} of listening"
            else:
                # Not grey in part, like a day: over four weeks that would cover the whole table.
                mark = f'<i class="{"heard" if total.listened >= ENOUGH else "gap"}"></i>'
                tip = f"no barks in {span(total.listened)} of listening"
            if total.missed >= SMALLEST_GAP:
                tip += f", not listening for {span(total.missed)}"
            tip = f"{name} {hour:02}:00 to {(hour + 1) % 24:02}:00: {tip}"
            cells.append(f'<td data-tip="{tip}">{mark}<b>{tip}</b></td>')
        rows.append(f'<tr><th scope="row">{name}</th>{"".join(cells)}</tr>')
    shades = "".join(
        f'<li><i class="bark l{n}"></i>{text}</li>' for n, (_, text) in enumerate(STEPS, 1)
    )
    return (
        f'<table class="hours"><thead><tr><td></td>{head}</tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table>"
        f'<ul class="key"><li>Minutes of barking per hour of listening:</li>{shades}</ul>'
    )


def key(others: bool) -> str:
    other = '<li><i class="other"></i>Another sound</li>' if others else ""
    return f"""<ul class="key"><li><i class="bark"></i>Barking</li>{other}
<li><i class="heard"></i>Quiet</li><li><i class="gap"></i>Not listening</li></ul>"""


# Like the paper of a chart recorder: a pen line while it listens, ink where it barks, and no line
# where it was off. These marks mean the same in every view. Other
# sounds are lower and in another colour, so that they show on top of a bark at the same time.
STYLE = """
:root{--paper:#f4f8f4;--grid:#c9dfd2;--text:#1b2b24;--soft:#50645a;--pen:#7d9a8b;--off:#c5cec8;
--b1:#aaa3e6;--b2:#8a80da;--b3:#665ac9;--b4:#4034b5;--other:#c4660a}
@media(prefers-color-scheme:dark){:root{--paper:#12201b;--grid:#264037;--text:#ddebe3;
--soft:#9db3a8;--pen:#5f7f70;--off:#46554d;--b1:#4f479c;--b2:#7268cc;--b3:#9a91ee;--b4:#c9c4ff;--other:#f09a3e}}
*{box-sizing:border-box}
body{margin:0 auto;max-width:46rem;padding:1rem 1rem 3rem;background:var(--paper);
color:var(--text);font:1rem/1.5 "Avenir Next",Avenir,"Segoe UI",Roboto,"Noto Sans",sans-serif}
a{color:var(--b4)}
:focus-visible{outline:2px solid var(--b4);outline-offset:2px}
h1{font-size:1.75rem;line-height:1.25;font-weight:600;margin:1.25rem 0;text-wrap:balance}
h2{font-size:1.1rem;font-weight:600;margin:3rem 0 .75rem}
p,footer,.key,summary{color:var(--soft);font-size:.9rem}
footer{margin-top:3rem}
nav{display:grid;grid-template-columns:1fr auto 1fr;gap:.75rem;align-items:center;
font-size:.9rem}
nav a{padding:.6rem 0;white-space:nowrap}
nav a:last-child{text-align:right}
nav strong{text-align:center;font-weight:600}
ol,ul{list-style:none;margin:0;padding:0}
i{display:block}
.day li{display:grid;grid-template-columns:3rem 1fr;align-items:center;height:1.25rem}
.day li>span,.ticks,.days,.hours th{font-size:.75rem;color:var(--soft);
font-variant-numeric:tabular-nums}
.day div{position:relative;height:100%;border-right:1px solid var(--grid);
background:linear-gradient(90deg,var(--grid) 1px,transparent 1px) 0 0/25% 100%}
.day i{position:absolute}
.day .heard{top:50%;height:1px;background:var(--pen)}
.day .gap{top:3px;bottom:3px;background:var(--off)}
.day .bark{top:2px;bottom:2px;min-width:3px;border-radius:1px;background:var(--b4)}
.day .other{top:55%;bottom:2px;min-width:3px;border-radius:1px;background:var(--other)}
.day .bark::after,.day .other::after{content:"";position:absolute;inset:-2px -8px}
.ticks{display:grid;grid-template-columns:repeat(4,1fr);margin:.25rem 0 0 3rem}
.key{display:flex;flex-wrap:wrap;gap:.25rem 1.25rem;margin:1rem 0}
.key li{display:flex;align-items:center;gap:.4rem}
.key i{width:1.1rem;height:.9rem;border-radius:1px;background:var(--b4)}
.key .other{height:.5rem;background:var(--other)}
.key .heard{height:1px;background:var(--pen)}
.key .gap{background:var(--off)}
summary{cursor:pointer;padding:.5rem 0}
details table{border-collapse:collapse;font-variant-numeric:tabular-nums}
details th,details td{text-align:left;font-weight:400;padding:.2rem 1.5rem .2rem 0}
details th{color:var(--soft);font-size:.9rem}
.days{position:relative;padding-top:1.25rem}
.days ol{display:grid;grid-template-columns:repeat(28,1fr);height:9.5rem}
.days li{position:relative;padding-bottom:1.5rem}
.days a{display:flex;flex-direction:column;height:100%}
.days a span{display:flex;padding:0 1px}
.days a span:first-child{flex:1;align-items:flex-end;min-height:0}
.days a span+span{height:.65rem;padding-top:2px;align-items:center;
border-top:1px solid var(--grid)}
.days a:hover span:first-child,.days a[aria-current] span:first-child{background:var(--grid)}
.days .bark{width:100%;background:var(--b4);border-radius:3px 3px 0 0;min-height:3px}
.days .heard{flex:1;height:1px;background:var(--pen)}
.days .gap{height:100%;min-width:3px;background:var(--off)}
.days li>span{position:absolute;bottom:0;left:0;white-space:nowrap}
.days li>.last{left:auto;right:0}
.top{position:absolute;top:0;left:0;right:0;border-bottom:1px solid var(--grid)}
.hours{width:100%;table-layout:fixed;border-spacing:2px;border-collapse:separate;margin:0 -2px}
.hours td,.hours th{padding:0;font-weight:400;text-align:left}
.hours thead td{width:2.2rem}
.hours thead th{position:relative;height:1.2rem}
.hours thead span{position:absolute;top:0;left:0;opacity:0}
.hours thead .shown{opacity:1}
.hours td{height:1.5rem;position:relative}
.hours td i{position:absolute;inset:0;border-radius:2px}
.hours .heard{inset:calc(50% - 1px) 0 auto;height:1px;background:var(--pen)}
.hours .gap{background:var(--off)}
.hours b{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);
white-space:nowrap}
i.l1{background:var(--b1)}i.l2{background:var(--b2)}i.l3{background:var(--b3)}
i.l4{background:var(--b4)}
#tip{position:fixed;z-index:1;top:0;left:0;max-width:16rem;padding:.35rem .6rem;border-radius:4px;
background:var(--text);color:var(--paper);font-size:.85rem;line-height:1.35;pointer-events:none}
@media(forced-colors:active){i,.days a{forced-color-adjust:none}}
"""

# Shows what is under the pointer or finger, or has the keyboard. The page works without it.
SCRIPT = """
const tip=document.getElementById('tip');
function show(event){
  const mark=event.target.closest('[data-tip]');
  tip.hidden=!mark;
  if(!mark)return;
  tip.textContent=mark.dataset.tip;
  const at=mark.getBoundingClientRect(),own=tip.getBoundingClientRect();
  const x=event.type==='pointerover'?event.clientX:at.left+at.width/2;
  const left=Math.max(8,Math.min(x-own.width/2,document.documentElement.clientWidth-own.width-8));
  const top=at.top-own.height-8;
  tip.style.transform=`translate(${left}px,${top<8?at.bottom+8:top}px)`;
}
document.addEventListener('pointerover',show);
document.addEventListener('focusin',show);
document.addEventListener('scroll',()=>{tip.hidden=true},{passive:true});
document.documentElement.addEventListener('pointerleave',event=>{
  if(event.pointerType==='mouse')tip.hidden=true;
});
"""

_SCRIPT_HASH = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
# The browser itself refuses to load anything else, or to show this inside another page.
CONTENT_POLICY = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    f"script-src 'sha256-{_SCRIPT_HASH}'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'"
)
