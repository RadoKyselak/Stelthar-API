"""One sheet with every visual answer Mirador could draw, for approval before any is built.
Real figures throughout (roll calls, BLS series, state rates) from the engine's own fetches."""
import html
import json
import math
import pathlib
import sys

SP = pathlib.Path(__file__).parent
D = json.load(open(SP / "mock_data.json"))
F = json.load(open(SP / "mock_facts.json"))
OUT = pathlib.Path(sys.argv[1])

INK, MUTED, LINE, SUBTLE, MARK = "#0b0b0b", "#6b6b6b", "#e4e4df", "#f6f6f3", "#ffe58a"
YEA, NAY, NOVOTE = "#1f8f5f", "#d64532", "#c9c9c4"
PD, PR, PI = "#0015bc", "#d81e28", "#7a4fbf"       # Democrats, Republicans, independents
ABSTAIN = "#b4b4ae"
TINT = {"Supported": ("#cdeed6", "#15803d"), "Contradicted": ("#fbd3d0", "#b91c1c"),
        "Mostly accurate": ("#fde3a7", "#a16207"), "Official figure": ("#ffe58a", "#3b3b3b"),
        "Official record": ("#ffe58a", "#3b3b3b"), "Accurate when published": ("#cdeed6", "#15803d"),
        "Which one?": ("#ececE7", "#3b3b3b"), "Not checkable": ("#ececE7", "#3b3b3b"),
        "Supported, with a catch": ("#cdeed6", "#15803d")}
e = html.escape
MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def ym(s):
    return f"{MON[int(s[5:7]) - 1]} {s[:4]}"


# ------------------------------------------------------------------ chambers

def layout(total, rows, r0, r1, cx, cy):
    radii = [r0 + (r1 - r0) * i / (rows - 1) for i in range(rows)]
    raw = [total * r / sum(radii) for r in radii]
    counts = [int(x) for x in raw]
    for i in sorted(range(rows), key=lambda i: raw[i] - counts[i], reverse=True)[: total - sum(counts)]:
        counts[i] += 1
    seats = []
    for r, n in zip(radii, counts):
        for k in range(n):
            a = math.pi - math.pi * (k + 0.5) / n
            seats.append((a, r))
    seats.sort(key=lambda s: (-s[0], s[1]))
    return [(cx + r * math.cos(a), cy - r * math.sin(a)) for a, r in seats]


def block(party, yea, nay, other):
    return [(party, "yea")] * yea + [(party, "nay")] * nay + [(party, "none")] * other


def chamber(seats, total=100, w=680, h=320, dot=10.3, rows=5, r0=96, r1=232, pick=None, dim=False, scheme="C",
            extra=""):
    cx, cy = w / 2, h - 22
    pos = layout(total, rows, r0, r1, cx, cy)
    out = [f'<svg viewBox="0 0 {w} {h}" class="viz">']
    for i, (x, y) in enumerate(pos):
        party, vote = seats[i] if i < len(seats) else ("", "vacant")
        pc = {"D": PD, "R": PR, "I": PI}.get(party, INK)
        fill, stroke = {"yea": (pc, pc), "nay": ("#fff", pc), "none": (ABSTAIN, ABSTAIN)}.get(vote, ("#fff", "#dcdcd6"))
        op = 0.22 if dim and i != pick else 1
        rr = dot * (1.9 if i == pick else 1)
        sw = (3 if total <= 100 else 1.5) if w > 300 else 1.1
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{rr:.1f}" fill="{fill}" stroke="{stroke}" '
                   f'stroke-width="{sw}" opacity="{op}"/>')
        if i == pick:
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{rr + 6:.1f}" fill="none" stroke="{INK}" stroke-width="3"/>')
    out.append(extra.format(cx=cx, cy=cy))
    out.append("</svg>")
    return "".join(out), pos


def legend(items):
    return '<div class="legend">' + "".join(
        f'<span><i style="background:{c};border-color:{b}"></i>{e(t)}</span>' for c, b, t in items) + "</div>"


VOTE_LEGEND = legend([(INK, INK, "Filled: voted for"), ("#fff", INK, "Outlined: voted against"),
                      (ABSTAIN, ABSTAIN, "Grey: did not vote"), (PD, PD, "Democrat"), (PR, PR, "Republican"),
                      (PI, PI, "Independent")])


def sides(left, right):
    return f'<div class="sides"><span>{left}</span><span>{right}</span></div>'


# ------------------------------------------------------------------ lines and rulers

def line(series, w=680, h=250, pad=(14, 56, 30, 34), lo=None, hi=None, bold_from=None, shade=None, marks=(),
         stroke=INK, extra_series=(), ylab=lambda v: f"{v:g}"):
    l, r, t, b = pad
    vals = [v for _, v in series] + [v for s, _c in extra_series for _, v in s]
    lo = min(vals) if lo is None else lo
    hi = max(vals) if hi is None else hi
    n = len(series)
    X = lambda i: l + (w - l - r) * i / (n - 1)
    Y = lambda v: t + (h - t - b) * (1 - (v - lo) / (hi - lo))
    out = [f'<svg viewBox="0 0 {w} {h}" class="viz">']
    for v in (lo, hi):
        out.append(f'<line x1="{l}" x2="{w - r}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="{LINE}" stroke-width="1.5"/>'
                   f'<text x="{w - r + 8}" y="{Y(v) + 6:.1f}" class="ax">{e(ylab(v))}</text>')
    if shade:
        a, bb = shade
        out.append(f'<rect x="{X(a):.1f}" y="{t}" width="{X(bb) - X(a):.1f}" height="{h - t - b}" fill="{MARK}" opacity=".55"/>')
    for s, c in extra_series:
        out.append(f'<polyline fill="none" stroke="{c}" stroke-width="3.2" stroke-linejoin="round" points="'
                   + " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, (_, v) in enumerate(s)) + '"/>')
    pts = [f"{X(i):.1f},{Y(v):.1f}" for i, (_, v) in enumerate(series)]
    if bold_from is None:
        out.append(f'<polyline fill="none" stroke="{stroke}" stroke-width="3.2" stroke-linejoin="round" points="{" ".join(pts)}"/>')
    else:
        out.append(f'<polyline fill="none" stroke="#b9b9b4" stroke-width="2.6" stroke-linejoin="round" points="{" ".join(pts[:bold_from + 1])}"/>')
        out.append(f'<polyline fill="none" stroke="{stroke}" stroke-width="5" stroke-linejoin="round" stroke-linecap="round" points="{" ".join(pts[bold_from:])}"/>')
    for i, label, where, kind in marks:
        x, y = X(i), Y(series[i][1])
        fill = MARK if kind == "mark" else stroke
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{9 if kind == "mark" else 6.5}" fill="{fill}" stroke="{INK}" stroke-width="2.6"/>')
        dx, dy, anchor = {"up": (0, -18, "middle"), "down": (0, 30, "middle"), "left": (-14, 7, "end"),
                          "right": (14, 7, "start"), "upleft": (-10, -16, "end"), "upright": (10, -16, "start"),
                          "downright": (12, 30, "start")}[where]
        out.append(f'<text x="{x + dx:.1f}" y="{y + dy:.1f}" text-anchor="{anchor}" class="lab">{e(label)}</text>')
    out.append(f'<text x="{l}" y="{h - 6}" class="ax">{e(ym(series[0][0]))}</text>'
               f'<text x="{w - r}" y="{h - 6}" text-anchor="end" class="ax">{e(ym(series[-1][0]))}</text></svg>')
    return "".join(out)


def ruler(lo, hi, step, fmt, markers, band=None, w=680, h=200, minor=None):
    l, r, y = 40, 40, 118
    X = lambda v: l + (w - l - r) * (v - lo) / (hi - lo)
    out = [f'<svg viewBox="0 0 {w} {h}" class="viz">']
    if band:
        a, b, col = band
        out.append(f'<rect x="{X(a):.1f}" y="{y - 30}" width="{X(b) - X(a):.1f}" height="60" rx="8" fill="{col}"/>')
    out.append(f'<line x1="{l}" x2="{w - r}" y1="{y}" y2="{y}" stroke="{INK}" stroke-width="3"/>')
    v = lo
    while v <= hi + 1e-9:
        out.append(f'<line x1="{X(v):.1f}" x2="{X(v):.1f}" y1="{y - 9}" y2="{y + 9}" stroke="{INK}" stroke-width="2.4"/>'
                   f'<text x="{X(v):.1f}" y="{y + 36}" text-anchor="middle" class="ax">{e(fmt(v))}</text>')
        v += step
    if minor:
        v = lo
        while v <= hi + 1e-9:
            out.append(f'<line x1="{X(v):.1f}" x2="{X(v):.1f}" y1="{y - 5}" y2="{y + 5}" stroke="{INK}" stroke-width="1.2"/>')
            v += minor
    for mk in markers:
        value, label, kind = mk[:3]
        anchor = mk[3] if len(mk) > 3 else "middle"
        x = X(value)
        if kind == "claim":
            out.append(f'<circle cx="{x:.1f}" cy="{y}" r="13" fill="#fff" stroke="{INK}" stroke-width="3.4"/>'
                       f'<text x="{x:.1f}" y="{y - 46}" text-anchor="{anchor}" class="lab">{e(label)}</text>'
                       f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{y - 38}" y2="{y - 15}" stroke="{INK}" stroke-width="2"/>')
        elif kind == "official":
            out.append(f'<circle cx="{x:.1f}" cy="{y}" r="13" fill="{INK}"/>'
                       f'<text x="{x:.1f}" y="{y - 46}" text-anchor="{anchor}" class="lab b">{e(label)}</text>'
                       f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{y - 38}" y2="{y - 15}" stroke="{INK}" stroke-width="2"/>')
        elif kind == "line":
            out.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{y - 44}" y2="{y + 14}" stroke="{INK}" stroke-width="3" stroke-dasharray="7 6"/>'
                       f'<text x="{x:.1f}" y="{y - 54}" text-anchor="middle" class="lab">{e(label)}</text>')
    out.append("</svg>")
    return "".join(out), X, y


def chip(v):
    bg, fg = TINT[v]
    return f'<span class="chip" style="background:{bg};color:{fg}"><i style="background:{fg}"></i>{e(v)}</span>'


def tile(n, tag, ask, body, verdict, answer, more, wide=False):
    return (f'<section class="tile{" wide" if wide else ""}"><div class="tag"><b>{n:02d}</b>{e(tag)}</div>'
            f'<p class="ask">{e(ask)}</p><div class="body">{body}</div>'
            f'<div class="ans">{chip(verdict)}<p>{answer}</p></div><p class="more">{more}</p></section>')


T = []
idx = {k: {m: i for i, (m, _) in enumerate(D[k])} for k in D}

# 1 Senate vote
ira = block("D", 48, 0, 0) + block("I", 2, 0, 0) + block("R", 0, 50, 0)
svg, _ = chamber(ira)
T.append(tile(1, "A Senate vote · all 100 seats", "did every republican vote against the inflation reduction act",
              svg + sides("Democrats 48 · Independents 2", "Republicans 50") + VOTE_LEGEND, "Supported",
              "<b>50 for, 50 against.</b> All 50 Republicans voted against; the Vice President broke the tie. "
              "Senate roll call 325, August 7, 2022.",
              "Tap a seat for the senator's name, party and state. Seats fill in one by one as the roll is read."))

# 2 one member
svg, pos = chamber(ira, pick=47, dim=True)
x, y = pos[47]
T.append(tile(2, "One member's vote", "did manchin vote for the inflation reduction act",
              svg.replace("</svg>", f'<line x1="{x:.0f}" x2="{x:.0f}" y1="34" y2="{y - 28:.0f}" stroke="{INK}" stroke-width="2.4"/>'
                          f'<text x="{x:.0f}" y="24" text-anchor="middle" class="lab b">Sen. Joe Manchin (D-WV) · voted for</text></svg>'),
              "Supported", "<b>He voted for it.</b> His seat is lit; the rest of the chamber stays in view.",
              "Tap another seat to compare, or ask for your own senators next."))

# 3 your state
iija = block("D", 48, 0, 0) + block("I", 2, 0, 0) + block("R", 19, 30, 1)
svg, pos = chamber(iija)
a, b = pos[72], pos[84]
mx = (a[0] + b[0]) / 2 + 40
ring = "".join(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="17" fill="none" stroke="{INK}" stroke-width="3.4"/>'
               f'<line x1="{mx:.0f}" y1="34" x2="{px:.1f}" y2="{py - 18:.1f}" stroke="{INK}" stroke-width="2.4"/>' for px, py in (a, b))
svg = svg.replace("</svg>", ring + f'<text x="{mx:.0f}" y="24" text-anchor="middle" class="lab b">Cornyn and Cruz (R-TX) · both against</text></svg>')
T.append(tile(3, "Your state's senators", "how did texas senators vote on the infrastructure bill",
              svg + sides("Democrats 48 · Independents 2", "Republicans 50") + VOTE_LEGEND, "Official record",
              "<b>Both Texas senators voted against.</b> It passed 69 to 30: 19 Republicans joined every Democrat. "
              "Roll call 314, August 10, 2021.",
              "Your state is remembered on your device, so “my senators” works next time."))

# 4 House
house = block("D", 220, 0, 0) + block("R", 0, 207, 4)
svg, _ = chamber(house, total=435, dot=5.6, rows=11, r0=84, r1=268, h=320)
T.append(tile(4, "A House vote · all 435 seats", "did the house pass the inflation reduction act",
              svg + sides("Democrats 220", "Republicans 211") + VOTE_LEGEND, "Supported",
              "<b>Passed, 220 to 207.</b> Every Democrat for, every voting Republican against. 4 Republicans did not "
              "vote and 4 seats were vacant. House roll call 420, August 12, 2022.",
              "Pinch to zoom; search a name to find a seat."))

# 5 confirmation, cross-party
conf = block("D", 9, 35, 1) + block("I", 1, 1, 0) + block("R", 49, 0, 4)
svg, _ = chamber(conf)
T.append(tile(5, "A confirmation · votes that cross parties", "did the senate confirm the alaska judge today",
              svg + sides("Democrats 45 · Independents 2", "Republicans 53") + VOTE_LEGEND, "Supported",
              "<b>Confirmed, 59 to 36.</b> 9 Democrats and 1 independent voted with 49 Republicans; 5 senators did "
              "not vote. Roll call 280, November 30, 2026.",
              "The crossover seats are what make a vote like this worth a look."))

# 6 which one
rows_ = []
for m in F["menu"][:3]:
    y_, n_ = m["yea"], m["nay"]
    seats_ = [("", "yea")] * y_ + [("", "nay")] * n_ + [("", "none")] * (100 - y_ - n_)
    mini, _ = chamber(seats_, w=130, h=72, dot=2.2, rows=5, r0=20, r1=52)
    what = m["title"].split(":")[0] + ": " + m["title"].split(":")[1].split(" to be ")[0].split(",")[0].strip()
    rows_.append(f'<div class="pick"><div class="mini">{mini}</div><div><b>Vote {m["number"]} · {ym(m["date"][:7])[:3]} {int(m["date"][8:])}</b>'
                 f'<span>{e(what)}</span></div><em>{e(m["result"])} {y_}–{n_}</em></div>')
T.append(tile(6, "Which one? · when the words fit several records", "did senate vote y/n on the bill today",
              "".join(rows_), "Which one?",
              "<b>No bill was named, so here is what the Senate voted on.</b> One recorded vote today; the two before it "
              "were on November 20.", "Each row opens its own chamber. Nobody is asked to type a follow-up."))

# 7 exact number
svg, X, y = ruler(34, 42, 2, lambda v: f"${v:g}T", [(36, "The claim · $36 trillion", "claim"), (40.82, "Treasury · $40.82 trillion", "official")])
svg = svg.replace("</svg>", f'<path d="M{X(36):.0f} {y + 58} V{y + 70} H{X(40.82):.0f} V{y + 58}" fill="none" stroke="{NAY}" stroke-width="3"/>'
                  f'<text x="{(X(36) + X(40.82)) / 2:.0f}" y="{y + 96}" text-anchor="middle" class="lab" fill="{NAY}">$4.82 trillion apart</text></svg>')
T.append(tile(7, "A number against the record", "is the national debt 36 trillion", svg, "Contradicted",
              "<b>No.</b> Treasury's count on November 27, 2026 is $40.82 trillion.",
              "The gap is drawn to scale, so “a bit off” and “way off” look different."))

# 8 threshold
svg, X, y = ruler(30, 42, 2, lambda v: f"${v:g}T", [(35, "“over $35 trillion”", "line"), (40.82, "$40.82 trillion", "official")],
                  band=(35, 42, "#cdeed6"))
T.append(tile(8, "Over / under a line", "wait is the national debt really over $35T??", svg, "Supported",
              "<b>Yes.</b> Everything right of the dashed line makes the claim true, and the official figure sits inside it.",
              "Works the same for “under”, “at least” and “no more than”."))

# 9 close
svg, X, y = ruler(3.6, 4.4, 0.2, lambda v: f"{v:.1f}%", [(4.1, "The claim · 4.1%", "claim", "start"), (4.0, "BLS · 4.0%", "official", "end")],
                  band=(3.95, 4.05, "#fde3a7"), minor=0.1)
T.append(tile(9, "Close, but not exact", "unemployment in TX was 4.1% in 2023", svg, "Mostly accurate",
              "<b>Off by one tenth of a point.</b> Texas averaged 4.0% in 2023. The shaded band is what would count as a match.",
              "Zoomed in on purpose: the whole story is in that one tick."))

# 10 between
svg, X, y = ruler(2.5, 4.5, 0.5, lambda v: f"{v:g}%", [(3.6, "BLS · 3.6%", "official")], band=(3, 4, "#cdeed6"))
svg = svg.replace("</svg>", f'<text x="{X(3.5):.0f}" y="{y + 72}" text-anchor="middle" class="lab">the range the claim gives</text></svg>')
T.append(tile(10, "Between two numbers", "was unemployment between 3 and 4 percent in 2023", svg, "Supported",
              "<b>Yes.</b> The 2023 average, 3.6%, falls inside the range.", "The range is the claim; the dot is the record."))

# 11 a moment in time
s = D["inflation_rate"][-124:]
i22 = next(i for i, (m, _) in enumerate(s) if m == "2022-06")
T.append(tile(11, "A moment in time", "did inflation hit 9.1% in jun 2022 lol",
              line(s, lo=-0.5, hi=9.5, marks=[(i22, "June 2022 · 9.1%", "upleft", "mark"), (len(s) - 1, "3.7%", "up", "dot")],
                   ylab=lambda v: f"{v:g}%"), "Supported",
              "<b>Yes.</b> 9.1% over the 12 months to June 2022, the peak of the last ten years.",
              "Drag along the line to read any month. The claim's month is the yellow dot."))

# 12 direction
s = D["inflation_rate"][-40:]
ya = next(i for i, (m, _) in enumerate(s) if m == "2025-09")
T.append(tile(12, "Which way is it going", "is inflation going down",
              line(s, lo=1.2, hi=5, bold_from=ya, pad=(14, 170, 30, 34),
                   marks=[(ya, "a year earlier · 3.0%", "upleft", "dot"), (len(s) - 1, "now · 3.7%", "right", "mark")],
                   ylab=lambda v: ""),
              "Contradicted", "<b>No, it is going up.</b> 3.7% in September 2026, from 3.0% a year earlier and 3.5% three months earlier.",
              "The last twelve months are drawn heavy; the years before give the context."))

# 13 is that high
s = D["unemployment_rate"][-121:]
ihi = max(range(len(s)), key=lambda i: s[i][1]); ilo = min(range(len(s)), key=lambda i: s[i][1])
svg = line(s, lo=2, hi=15.5, pad=(14, 150, 30, 34), ylab=lambda v: "",
           marks=[(ihi, "high · 14.8% · April 2020", "right", "dot"), (ilo, "low · 3.4% · April 2023", "down", "dot"),
                  (len(s) - 1, "now · 4.1%", "right", "mark")])
T.append(tile(13, "Is that high? · a judgment gets context, not a verdict", "is unemployment high rn", svg, "Official figure",
              "<b>4.1% in October 2026.</b> Near the bottom of its ten-year range (3.4% to 14.8%), and down from 4.4% a year ago.",
              "“High” is your call. The range is what lets you make it."))

# 14 then and now
s = D["egg_price"][-40:]
a_ = next(i for i, (m, _) in enumerate(s) if m == "2025-09")
T.append(tile(14, "Then and now", "are egg prices up 50% since last year",
              line(s, lo=0.5, hi=6.5, pad=(14, 64, 30, 34), marks=[(a_, "Sep 2025 · $3.49", "upright", "dot"), (len(s) - 1, "Oct 2026 · $2.32", "down", "mark")],
                   ylab=lambda v: f"${v:g}") + '<div class="delta"><b>−33.5%</b><span>the claim said +50%</span></div>',
              "Contradicted", "<b>No. They fell by a third.</b> A dozen eggs: $3.49 a year ago, $2.32 now (BLS average price).",
              "Next: “how much are eggs in my city?”"))

# 15 a term
s = D["payrolls"]
a_, b_ = idx["payrolls"]["2021-01"], idx["payrolls"]["2025-01"]
T.append(tile(15, "A president's term", "did biden create 15 million jobs",
              line(s, lo=128000, hi=162000, shade=(a_, b_), marks=[(a_, "Jan 2021 · 142.9M", "downright", "dot"), (b_, "Jan 2025 · 158.3M", "upleft", "dot")],
                   ylab=lambda v: f"{v / 1000:.0f}M") + '<div class="delta"><b>+15.4 million</b><span>jobs on payrolls over the term</span></div>',
              "Supported", "<b>Yes, about 15.4 million.</b> The shaded stretch is the term. This counts the change; it does not say what caused it.",
              "Swipe to compare with the term before."))

# 16 two things
w0, c0 = dict(D["wages"])["2021-01"], dict(D["cpi"])["2021-01"]
ws = [[m, v / w0 * 100] for m, v in D["wages"] if m >= "2021-01"]
cs = [[m, v / c0 * 100] for m, v in D["cpi"] if m >= "2021-01" and m in dict(D["wages"])]
ws = [r for r in ws if r[0] in dict(cs)]
T.append(tile(16, "Two things, side by side", "are wages keeping up with inflation",
              line(ws, lo=98, hi=136, extra_series=[(cs, NAY)], marks=[(len(ws) - 1, f"wages +{ws[-1][1] - 100:.0f}%", "down", "dot")],
                   ylab=lambda v: f"{v:g}") + legend([(INK, INK, "Average hourly earnings"), (NAY, NAY, "Consumer prices")])
              + '<div class="delta"><b>Past 12 months</b><span>wages +3.5% · prices +3.9%</span></div>',
              "Contradicted", f"<b>Not over the past year.</b> Since January 2021 wages are up {ws[-1][1] - 100:.0f}% and prices {cs[-1][1] - 100:.0f}% "
              "(both set to 100 at the start).", "Slide the start date: the answer changes with where you count from."))

# 17 snapshot
def spark(series, n=48, lo=None, hi=None):
    s_ = series[-n:]
    vals = [v for _, v in s_]
    lo_, hi_ = (min(vals) if lo is None else lo), (max(vals) if hi is None else hi)
    pts = " ".join(f"{6 + 188 * i / (len(s_) - 1):.1f},{50 - 44 * (v - lo_) / (hi_ - lo_):.1f}" for i, (_, v) in enumerate(s_))
    return f'<svg viewBox="0 0 200 56" class="spark"><polyline fill="none" stroke="{INK}" stroke-width="3" points="{pts}"/></svg>'
snap = (f'<div class="snap"><div><span>Real GDP growth</span><b>4.3%</b><em>Q3 2026 · annual rate</em></div>'
        f'<div><span>Unemployment</span><b>4.1%</b><em>October 2026</em>{spark(D["unemployment_rate"])}</div>'
        f'<div><span>Inflation</span><b>3.7%</b><em>12 months to Sep 2026</em>{spark(D["inflation_rate"])}</div></div>')
T.append(tile(17, "A snapshot · when no one number is the answer", "is the economy good", snap, "Official figure",
              "<b>Three readings, newest of each.</b> No verdict: “good” is a judgment.", "Tap a reading to open its own chart."))

# 18 bill journey
steps = [("Introduced", "House · 2021", True), ("Passed the Senate", "Aug 10, 2021 · 69–30", True), ("Passed the House", "Nov 5, 2021 · 228–206", True),
         ("Signed", "Nov 15, 2021", True), ("Public Law 117-58", "in force", True)]
st = '<div class="steps">' + "".join(f'<div class="step{" on" if on else ""}"><i></i><b>{e(a)}</b><span>{e(b)}</span></div>' for a, b, on in steps) + "</div>"
T.append(tile(18, "A bill's journey", "did the infrastructure bill become law", st, "Supported",
              "<b>Yes.</b> H.R. 3684, the Infrastructure Investment and Jobs Act, was signed on November 15, 2021.",
              "Each stop opens its vote: the chamber, seat by seat. A bill that stalled shows where it stopped."))

# 19 FDA label
T.append(tile(19, "What a drug is approved for", "is ozempic approved for weight loss",
              '<div class="label"><div class="lh"><b>Ozempic</b><span>FDA approved · December 5, 2017</span></div>'
              '<p class="ok">On the label<span>Blood sugar control in adults with type 2 diabetes, with diet and exercise</span></p>'
              '<p class="no">Not on the label<span>Weight loss</span></p></div>', "Contradicted",
              "<b>No.</b> FDA approved Ozempic, but weight loss is not among the uses on its label.",
              "Next: “is Wegovy approved for weight loss?”"))

# 20 document
T.append(tile(20, "The document itself", "did trump sign an executive order withdrawing from the WHO",
              '<div class="paper"><span>Federal Register · Presidential Documents</span><b>Executive Order 14155</b>'
              '<p><mark>Withdrawing the United States From the World Health Organization</mark></p>'
              '<em>Signed January 20, 2025</em><div class="rule"></div><div class="rule s"></div><div class="rule"></div><div class="rule s2"></div></div>',
              "Supported", "<b>Yes.</b> The order's own title and date, marked on the page.",
              "Opens the page in the Federal Register at the marked line."))

# 21 nutrition
T.append(tile(21, "A nutrition label", "does a big mac have 1000 calories",
              '<div class="nf"><h4>Nutrition Facts</h4><p>1 sandwich (205 g) · USDA FoodData Central</p><div class="bar"></div>'
              '<div class="cal"><span>Calories</span><b>535</b></div><div class="bar thin"></div>'
              '<div class="cmp"><span>USDA</span><i style="width:53.5%"></i><em>535</em></div>'
              '<div class="cmp c"><span>Claim</span><i style="width:100%"></i><em>1,000</em></div></div>',
              "Contradicted", "<b>No, 535.</b> The claim is almost double USDA's figure for one Big Mac.",
              "Tap the label for the rest: protein, fat, sodium."))

# 22 revision
svg, X, y = ruler(340, 460, 20, lambda v: f"{v:g}k", [(372, "First published · 372,000", "claim"), (434, "Since revised · 434,000", "official")])
svg = svg.replace("</svg>", f'<path d="M{X(372) + 16:.0f} {y} H{X(434) - 20:.0f}" stroke="{INK}" stroke-width="3" marker-end="url(#ar)"/>'
                  f'<defs><marker id="ar" markerWidth="10" markerHeight="10" refX="8" refY="5" orient="auto"><path d="M0 0 L10 5 L0 10 z" fill="{INK}"/></marker></defs></svg>')
T.append(tile(22, "A figure the agency revised", "the economy added 372,000 jobs in june 2022", svg, "Accurate when published",
              "<b>Right at the time.</b> BLS first reported 372,000 for June 2022 and later revised it to 434,000.",
              "Shows why an old quote and today's table can both be honest."))

# 23 map
GRID = {"AK": (0, 0), "ME": (0, 11), "WI": (1, 6), "VT": (1, 10), "NH": (1, 11), "WA": (2, 1), "ID": (2, 2), "MT": (2, 3), "ND": (2, 4),
        "MN": (2, 5), "IL": (2, 6), "MI": (2, 7), "NY": (2, 9), "MA": (2, 10), "OR": (3, 1), "NV": (3, 2), "WY": (3, 3), "SD": (3, 4),
        "IA": (3, 5), "IN": (3, 6), "OH": (3, 7), "PA": (3, 8), "NJ": (3, 9), "CT": (3, 10), "RI": (3, 11), "CA": (4, 1), "UT": (4, 2),
        "CO": (4, 3), "NE": (4, 4), "MO": (4, 5), "KY": (4, 6), "WV": (4, 7), "VA": (4, 8), "MD": (4, 9), "DE": (4, 10), "AZ": (5, 2),
        "NM": (5, 3), "KS": (5, 4), "AR": (5, 5), "TN": (5, 6), "NC": (5, 7), "SC": (5, 8), "DC": (5, 9), "OK": (6, 4), "LA": (6, 5),
        "MS": (6, 6), "AL": (6, 7), "GA": (6, 8), "HI": (7, 0), "TX": (7, 4), "FL": (7, 9)}
stv = F["states_2023"]
lo_, hi_ = min(stv.values()), max(stv.values())
cells = []
for ab, (r_, c_) in GRID.items():
    v = stv.get(ab)
    shade_ = 0.08 + 0.82 * ((v - lo_) / (hi_ - lo_)) if v is not None else 0
    x_, y_ = 20 + c_ * 54, 8 + r_ * 38
    on = ab == "OH"
    cells.append(f'<rect x="{x_}" y="{y_}" width="50" height="34" rx="6" fill="rgba(11,11,11,{shade_:.2f})" '
                 f'stroke="{MARK if on else "none"}" stroke-width="{5 if on else 0}"/>'
                 f'<text x="{x_ + 25}" y="{y_ + 23}" text-anchor="middle" class="st" fill="{"#fff" if shade_ > .5 else INK}">{ab}</text>')
T.append(tile(23, "On the map", "unemployment rate in ohio",
              f'<svg viewBox="0 0 680 316" class="viz">{"".join(cells)}</svg>'
              + f'<div class="scale"><span>{lo_:g}%</span><i></i><span>{hi_:g}%</span><em>2023 annual averages, all 50 states and D.C.</em></div>',
              "Official figure", f"<b>Ohio: {stv['OH']:g}% in 2023.</b> The U.S. average was 3.6%. Darker is higher.",
              "Tap any state to switch. Your own state is where it opens."))

# 24 passage
T.append(tile(24, "A whole passage", "(pasted from an article)",
              '<p class="pass"><u class="s">Inflation hit 9.1% in June 2022</u>, the highest in four decades. '
              '<u class="s">Unemployment was 3.6% that month</u>, and <u class="p">the economy added 372,000 jobs</u>.</p>'
              '<div class="tally"><i class="s" style="flex:2"></i><i class="p" style="flex:1"></i></div>'
              '<div class="legend"><span><i style="background:#1f8f5f;border-color:#1f8f5f"></i>2 supported</span>'
              '<span><i style="background:#e0a72a;border-color:#e0a72a"></i>1 accurate when published</span></div>',
              "Supported", "<b>Three claims found, three checked.</b> “That month” was read as June 2022.",
              "Tap an underline to open that claim's own visual."))

# 25 people and history
bar = (f'<svg viewBox="0 0 680 210" class="viz"><rect x="30" y="86" width="340" height="40" rx="8" fill="{PD}"/>'
       f'<rect x="366" y="86" width="284" height="40" rx="8" fill="{PR}"/>'
       f'<text x="200" y="113" text-anchor="middle" class="lab" fill="#fff">Democrat</text>'
       f'<text x="508" y="113" text-anchor="middle" class="lab" fill="#fff">Republican</text>'
       f'<line x1="366" x2="366" y1="60" y2="140" stroke="{INK}" stroke-width="3"/>'
       f'<text x="366" y="48" text-anchor="middle" class="lab b">1962 · switched parties</text>'
       f'<path d="M497 142 V156 H551 V142" fill="none" stroke="{INK}" stroke-width="3"/>'
       f'<text x="524" y="182" text-anchor="middle" class="lab">President 1981–89</text>'
       f'<text x="30" y="156" class="ax">born 1911</text><text x="650" y="156" text-anchor="end" class="ax">died 2004</text></svg>')
T.append(tile(25, "People and history · answered by web search", "was ronald reagan a democrat", bar, "Supported, with a catch",
              "<b>Yes, until 1962.</b> He was a Republican by the time he was governor and president. "
              "Sources: Miller Center (University of Virginia), Britannica.",
              "When the honest answer is “it changed”, a timeline says it better than a word."))

# 26 not checkable
T.append(tile(26, "Not checkable · a dead end becomes a path", "is biden a good president",
              '<div class="paths"><p>That is an opinion, so there is no record to check it against. These can be checked:</p>'
              '<span>Jobs added in his term</span><span>Inflation during his term</span><span>Bills he signed into law</span>'
              '<span>How the Senate voted on his nominees</span></div>', "Not checkable",
              "<b>No verdict.</b> But nobody leaves with nothing.", "Each chip is a real check with its own visual."))

# 27 two points
T.append(tile(27, "From one number to another", "unemployment fell from 8.1% in 2020 to 3.6% in 2023",
              f'<svg viewBox="0 0 680 230" class="viz"><line x1="150" y1="52" x2="530" y2="176" stroke="{INK}" stroke-width="4"/>'
              f'<circle cx="150" cy="52" r="13" fill="{INK}"/><circle cx="530" cy="176" r="13" fill="{INK}"/>'
              f'<text x="150" y="26" text-anchor="middle" class="lab b">8.1%</text><text x="530" y="212" text-anchor="middle" class="lab b">3.6%</text>'
              f'<text x="150" y="92" text-anchor="middle" class="ax">2020 · claim 8.1% ✓</text><text x="530" y="150" text-anchor="middle" class="ax">2023 · claim 3.6% ✓</text></svg>',
              "Supported", "<b>Both ends check out.</b> Each number is tested on its own, then the fall between them.",
              "If one end is wrong, that end turns red and the other stays."))

# 28 how to read a chamber
big, _ = chamber(conf)
T.append(tile(28, "How every chamber is read", "one rule for the Senate and the House",
              f'<div class="opts"><div class="opt">{big}<span>Roll call 280 · confirmed 59 to 36</span></div>'
              '<div class="key"><p><i class="k f"></i><b>Filled</b> voted for</p><p><i class="k o"></i><b>Outlined</b> voted against</p>'
              '<p><i class="k g"></i><b>Grey</b> did not vote</p><p><i class="k d"></i><b>Blue</b> Democrat</p>'
              '<p><i class="k r"></i><b>Red</b> Republican</p><p><i class="k i"></i><b>Purple</b> independent</p></div>'
              '<div class="key txt"><p>Colour says <b>who</b>. Fill says <b>how they voted</b>. So a party-line vote is one solid block '
              'and one hollow block, and every crossover stands out at a glance.</p><p>It also reads without colour: '
              'filled, hollow and grey are different shapes on a black-and-white print.</p></div></div>',
              "Official record", "<b>Your pick, option C, with grey for anyone who did not vote.</b>",
              "Used for every chamber on this sheet.", wide=True))

mini, _ = chamber(ira, w=300, h=150, dot=4.6, rows=5, r0=44, r1=116)
journey = f'''<header><div class="top"><h1>Mirador · visual answers</h1><p>The design sheet for Mirador's visual answers, as approved by the owner. Every number is real, from the same agency data the engine reads.</p></div>
<div class="journey"><h2>A check is a journey, not an answer box</h2><div class="j">
<div><b>1 · You ask</b><p class="typed"><mark>did every republican vote against the inflation reduction act</mark></p></div>
<div><b>2 · How it was read</b><p><span>Who · Senate Republicans</span><span>Did what · voted against</span><span>On what · H.R. 5376</span></p></div>
<div><b>3 · The record is opened</b><p class="rec">Senate roll call 325<br><em>August 7, 2022 · senate.gov</em></p></div>
<div><b>4 · You see it</b>{mini}</div>
<div><b>5 · The answer</b><p class="big">Yes.<em>0 of 50 voted for it.</em></p></div>
<div><b>6 · Keep going</b><p><span class="go">How did my senators vote?</span><span class="go">The House vote</span><span class="go">What happened to the bill?</span></p></div>
</div></div></header>'''

CSS = '''*{box-sizing:border-box}body{margin:0;width:2400px;background:#f6f6f3;color:#0b0b0b;font:500 22px/1.45 -apple-system,"SF Pro Text","Helvetica Neue",Arial,sans-serif;-webkit-font-smoothing:antialiased}
header{background:#0b0b0b;color:#fff;padding:64px 72px 60px}.top{display:flex;justify-content:space-between;align-items:flex-end;gap:60px}
h1{margin:0;font:700 76px/1 -apple-system,"SF Pro Display",sans-serif;letter-spacing:-.035em}.top p{margin:0;max-width:880px;color:#b9b9b4;font-size:24px}
.journey{margin-top:52px}.journey h2{margin:0 0 22px;font:700 34px/1.1 -apple-system,sans-serif;letter-spacing:-.02em;color:#ffe58a}
.j{display:grid;grid-template-columns:1.25fr 1fr .9fr 1fr .85fr 1fr;gap:18px}.j>div{background:#1a1a1a;border-radius:18px;padding:22px;min-height:232px}
.j b{display:block;font-size:19px;color:#b9b9b4;font-weight:600;margin-bottom:14px}.j p{margin:0}.j .typed{font-size:26px;line-height:1.5}.j mark{background:#ffe58a;color:#0b0b0b;padding:2px 6px;border-radius:4px;-webkit-box-decoration-break:clone}
.j span{display:block;margin-bottom:8px;padding:8px 14px;border-radius:999px;background:#2b2b2b;font-size:20px;width:max-content;max-width:100%}.j span.go{background:#fff;color:#0b0b0b;font-weight:600}
.j .rec{font-size:26px;font-weight:700}.j .rec em{font:500 20px/1.4 inherit;color:#b9b9b4;font-style:normal}.j .big{font:700 62px/1 -apple-system,sans-serif;letter-spacing:-.03em;color:#cdeed6}.j .big em{display:block;margin-top:12px;font:500 22px/1.3 -apple-system,sans-serif;color:#fff;font-style:normal;letter-spacing:0}
.j svg{width:100%;height:auto}
main{display:grid;grid-template-columns:repeat(3,1fr);gap:28px;padding:44px 72px 72px}
.tile{background:#fff;border:1.5px solid #e4e4df;border-radius:24px;padding:30px 32px 26px;display:flex;flex-direction:column}
.tag{font-size:18px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;color:#6b6b6b}.tag b{display:inline-block;margin-right:12px;padding:2px 10px;border-radius:8px;background:#0b0b0b;color:#fff;letter-spacing:0}
.ask{margin:14px 0 18px;font-size:26px;line-height:1.35;font-weight:600}.ask::before{content:"“"}.ask::after{content:"”"}
.body{flex:1;display:flex;flex-direction:column;justify-content:center;min-height:300px;position:relative}.viz{width:100%;height:auto;display:block;overflow:visible}
.ax{font:500 17px -apple-system,sans-serif;fill:#6b6b6b}.lab{font:600 19px -apple-system,sans-serif;fill:#0b0b0b}.lab.b{font-weight:700;font-size:20px}.st{font:700 15px -apple-system,sans-serif}
.legend{display:flex;gap:22px;flex-wrap:wrap;margin-top:12px;font-size:18px;color:#3b3b3b}.legend i{display:inline-block;width:16px;height:16px;border-radius:50%;border:2.4px solid;margin-right:8px;vertical-align:-2px}
.sides{display:flex;justify-content:space-between;margin-top:6px;font-size:18px;font-weight:600;color:#3b3b3b}
.ans{margin-top:20px;padding-top:18px;border-top:1.5px solid #e4e4df}.ans p{margin:10px 0 0;font-size:21px;line-height:1.45;color:#2b2b2b}.ans b{color:#0b0b0b}
.chip{display:inline-flex;align-items:center;gap:9px;padding:5px 14px 5px 11px;border-radius:999px;font-size:18px;font-weight:700}.chip i{width:10px;height:10px;border-radius:50%}
.more{margin:12px 0 0;font-size:18px;color:#6b6b6b}.more::before{content:"↳ ";color:#0b0b0b;font-weight:700}
.pick{display:grid;grid-template-columns:130px 1fr auto;gap:16px;align-items:center;padding:14px 16px;border:1.5px solid #e4e4df;border-radius:16px;margin-bottom:12px}.pick b{display:block;font-size:20px}.pick span{font-size:18px;color:#3b3b3b}.pick em{font-style:normal;font-weight:700;font-size:19px;white-space:nowrap}
.delta{display:flex;align-items:baseline;gap:14px;margin-top:10px}.delta b{font:700 38px/1 -apple-system,sans-serif;letter-spacing:-.02em}.delta span{font-size:18px;color:#6b6b6b}
.snap{display:grid;grid-template-columns:repeat(3,1fr);gap:14px}.snap>div{background:#f6f6f3;border-radius:16px;padding:18px}.snap span{font-size:18px;color:#3b3b3b}.snap b{display:block;font:700 50px/1.15 -apple-system,sans-serif;letter-spacing:-.03em}.snap em{font-style:normal;font-size:16px;color:#6b6b6b}.spark{width:100%;height:56px;margin-top:10px;display:block}
.steps{display:grid;grid-template-columns:repeat(5,1fr);position:relative;margin-top:10px}.steps::before{content:"";position:absolute;left:10%;right:10%;top:15px;height:4px;background:#0b0b0b}.step{text-align:center;position:relative;padding:0 6px}.step i{display:block;width:34px;height:34px;margin:0 auto 14px;border-radius:50%;background:#0b0b0b;border:4px solid #fff;box-shadow:0 0 0 3px #0b0b0b}.step:last-child i{background:#ffe58a}.step b{display:block;font-size:19px;line-height:1.25}.step span{font-size:16.5px;color:#6b6b6b}
.label{border:2.5px solid #0b0b0b;border-radius:16px;overflow:hidden}.lh{background:#0b0b0b;color:#fff;padding:16px 20px}.lh b{font-size:28px;display:block}.lh span{font-size:18px;color:#b9b9b4}.label p{margin:0;padding:16px 20px;font-size:18px;font-weight:700;border-top:1.5px solid #e4e4df}.label p span{display:block;font-weight:500;font-size:21px;margin-top:4px}.label .ok::before{content:"✓ ";color:#15803d}.label .no{background:#fdf1f0}.label .no::before{content:"✕ ";color:#b91c1c}
.paper{background:#fff;border:1.5px solid #cfcfc9;box-shadow:0 14px 34px rgba(0,0,0,.10);padding:28px 30px;max-width:560px;margin:0 auto;width:100%}.paper span{font-size:15px;letter-spacing:.06em;text-transform:uppercase;color:#6b6b6b}.paper b{display:block;margin:12px 0 10px;font:700 28px Georgia,serif}.paper p{margin:0 0 12px;font:500 23px/1.4 Georgia,serif}.paper mark{background:#ffe58a;padding:2px 4px}.paper em{font:italic 19px Georgia,serif;color:#3b3b3b}.rule{height:9px;background:#ececE7;margin-top:14px;border-radius:3px}.rule.s{width:82%}.rule.s2{width:58%}
.nf{border:3px solid #0b0b0b;padding:16px 20px;max-width:520px;margin:0 auto;width:100%}.nf h4{margin:0;font:800 40px/1 "Helvetica Neue",Arial,sans-serif;letter-spacing:-.02em}.nf p{margin:6px 0 8px;font-size:17px}.nf .bar{height:12px;background:#0b0b0b}.nf .bar.thin{height:5px;margin-bottom:14px}.cal{display:flex;justify-content:space-between;align-items:baseline;font:800 30px "Helvetica Neue",Arial,sans-serif}.cal b{font-size:60px;line-height:1.1}
.cmp{display:grid;grid-template-columns:70px 1fr 76px;gap:10px;align-items:center;margin-top:8px;font-size:18px;font-weight:700}.cmp i{height:20px;background:#0b0b0b;border-radius:3px}.cmp.c i{background:#fff;box-shadow:inset 0 0 0 3px #d64532}.cmp em{font-style:normal;text-align:right}
.scale{display:flex;align-items:center;gap:12px;margin-top:8px;font-size:17px;color:#3b3b3b}.scale i{width:200px;height:14px;border-radius:7px;background:linear-gradient(90deg,rgba(11,11,11,.08),rgba(11,11,11,.9))}.scale em{font-style:normal;color:#6b6b6b;margin-left:10px}
.pass{font-size:25px;line-height:1.7;margin:0 0 20px}.pass u{text-decoration:none;padding:2px 3px;border-bottom:5px solid;border-radius:3px}.pass .s{background:#e3f5e8;border-color:#1f8f5f}.pass .p{background:#fdf0cf;border-color:#e0a72a}.tally{display:flex;height:16px;gap:4px;border-radius:8px;overflow:hidden}.tally .s{background:#1f8f5f}.tally .p{background:#e0a72a}
.paths p{margin:0 0 16px;font-size:21px;color:#2b2b2b}.paths span{display:inline-block;margin:0 10px 12px 0;padding:11px 18px;border:2px solid #0b0b0b;border-radius:999px;font-size:20px;font-weight:600}
.tile.wide{grid-column:1/-1}.opts{display:grid;grid-template-columns:1.1fr .7fr 1fr;gap:56px;align-items:center}.opt{text-align:center;font-size:21px;font-weight:600;color:#2b2b2b}.opt span{display:block;margin-top:10px}
.key p{margin:0 0 16px;font-size:24px;display:flex;align-items:center;gap:14px}.key b{font-weight:700}.key.txt p{display:block;font-size:23px;line-height:1.5;color:#2b2b2b}
.k{display:inline-block;width:30px;height:30px;border-radius:50%;border:4px solid #0b0b0b;flex:none}.k.f{background:#0b0b0b}.k.o{background:#fff}.k.g{background:#b4b4ae;border-color:#b4b4ae}.k.d{background:#0015bc;border-color:#0015bc}.k.r{background:#d81e28;border-color:#d81e28}.k.i{background:#7a4fbf;border-color:#7a4fbf}
footer{padding:0 72px 64px;font-size:20px;color:#6b6b6b}'''

OUT.write_text(f'<!doctype html><html><head><meta charset="utf-8"><title>Mirador visual answers</title><style>{CSS}</style></head><body>{journey}'
               f'<main>{"".join(T)}</main><footer>Sources: U.S. Senate and House Clerk roll calls, Congress.gov, BLS, Treasury, BEA, USDA FoodData Central, FDA, Federal Register. '
               f'Tile 25 is the web-search answer production gave on November 30, 2026. Interactions in the “↳” lines are proposals. Built so far (backend/services/charts.py, extension/result-view.js): every tile except 23 (map), 24 (passage underlines) and 25 (timeline).</footer></body></html>')
print("tiles", len(T))
