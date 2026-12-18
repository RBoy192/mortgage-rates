"""Deploy step: write today's rates into the rate-type pages, lender pages and main page (for search engines).

The pages fill their rate tables with JavaScript from rates.json. Search engines that don't run JavaScript, link
previews and AI search tools would otherwise see "Loading rates…" and empty tables. This writes the same numbers
into the HTML when the site is built, and puts the best rate in each page's title and description. The page's
JavaScript still runs as before and replaces what is written here with the full version (logos, 7-day arrows).

Usage: python prerender.py site
"""
import html, json, math, re, sys
from datetime import datetime, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    TORONTO = ZoneInfo("America/Toronto")
except Exception:  # no time zone data: show UTC
    TORONTO = timezone.utc

MORTGAGE_TERMS = ["3-year fixed", "5-year variable", "5-year fixed"]
GIC_TERMS = [f"{y}-year GIC" for y in range(1, 6)]
SAVINGS, SAVINGS_PROMO = "Savings", "Savings promo"
esc = lambda s: html.escape(str(s), quote=True)


def is_deposit(p):
    return bool(re.search(r"\bGIC\b|^Savings", p))


def pct(x):
    """Same as site.js: three decimals only when the third one isn't zero."""
    return (f"{x:.3f}" if math.floor(x * 1000 + 0.5) % 10 else f"{x:.2f}") + "%"


def ordinal(n):
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def cap(s):
    return s[:1].upper() + s[1:]


def group_lenders(data):
    by = {}
    for r in data.get("rates", []):
        if not isinstance(r.get("rate"), (int, float)):
            continue
        by.setdefault(r["institution"], {"name": r["institution"], "cells": {}})["cells"][r["product"]] = r
    return list(by.values())


def ranked(lenders, p):
    """Lenders that list rate p, best first (lowest for mortgages, highest for GICs and savings). Ties share a rank."""
    hi = -1 if is_deposit(p) else 1
    rows = sorted(({"l": l, "c": l["cells"][p]} for l in lenders if p in l["cells"]),
                  key=lambda r: (hi * r["c"]["rate"], r["l"]["name"]))
    for i, r in enumerate(rows):
        r["rank"] = rows[i - 1]["rank"] if i and abs(r["c"]["rate"] - rows[i - 1]["c"]["rate"]) < 0.0005 else i + 1
    return rows


def lender_slugs(site):
    """LENDER_SLUGS from site.js, so links match the page names the JavaScript uses."""
    m = re.search(r"const LENDER_SLUGS = (\{.*?\});", (site / "site.js").read_text(), re.S)
    return json.loads(m.group(1)) if m else {}


def lender_page(name, slugs):
    return (slugs.get(name) or re.sub(r"[^a-z0-9]+", "-", name.lower())) + "-mortgage-rates.html"


def term_page(p):
    if p == SAVINGS:
        return "high-interest-savings-rates.html"
    return p.lower().replace(" ", "-") + "-rates.html" if is_deposit(p) else p.replace(" ", "-") + "-mortgage-rates.html"


def updated_text(iso):
    t = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(TORONTO)
    hour = t.hour % 12 or 12
    return f"Last updated {t:%b} {t.day}, {t.year}, {hour}:{t:%M} {'a.m.' if t.hour < 12 else 'p.m.'} Toronto time"


def day_text(iso):
    t = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(TORONTO)
    return f"{t:%b} {t.day}, {t.year}"


def fill(s, pattern, new, count=1):
    """Replace one element found by pattern (a regex); leave the page as it is when the element isn't there."""
    return re.sub(pattern, lambda m: new, s, count=count, flags=re.S)


def set_meta(s, title_extra=None, lead=None):
    """Add today's figure to the title and put a sentence before the page's description (and its share previews)."""
    if title_extra:
        s = re.sub(r"<title>(.*?)( \| [^<]*)?</title>", lambda m: f"<title>{m.group(1)}{title_extra}{m.group(2) or ''}</title>", s, count=1, flags=re.S)
    if lead:
        m = re.search(r'<meta name="description" content="([^"]*)"', s)
        if m:
            old = m.group(1)
            new = esc(lead) + " " + old
            s = s.replace(f'content="{old}"', f'content="{new}"')  # description, og:description, twitter:description
    return s


def updated_block(s, when):
    return fill(s, r'<div class="m" id="updated">Loading rates…</div>', f'<div class="m" id="updated">{esc(updated_text(when))}</div>')


def drop_demo_text(s):
    # The sample-numbers banner is hidden, but its words are still in the page for search engines to read.
    return re.sub(r'(<div class="banner" id="demo" hidden>)[^<]*(</div>)', r"\1\2", s)


def render_term(s, p, lenders, slugs, when):
    rows = ranked(lenders, p)
    if not rows:
        return s
    dep, name = is_deposit(p), ("savings account" if p == SAVINGS else p)
    best = rows[0]["c"]["rate"]
    tops = ", ".join(r["l"]["name"] for r in rows if r["rank"] == 1)
    last = rows[-1]
    cards = (f'<div class="k"><em>{"Highest" if dep else "Lowest"} {esc(name)} rate today</em><b>{pct(best)}</b>{esc(tops)}</div>'
             f'<div class="k"><em>{"Lowest" if dep else "Highest"}</em><b>{pct(last["c"]["rate"])}</b>{esc(last["l"]["name"])}</div>'
             f'<div class="k"><em>Lenders compared</em><b>{len(rows)}</b>Updated twice a day</div>')
    trs = []
    for r in rows:
        gap = best - r["c"]["rate"] if dep else r["c"]["rate"] - best
        top = r["rank"] == 1
        trs.append(f'<tr{" class=\"top\"" if top else ""}><td class="rk">{r["rank"]}</td>'
                   f'<td class="ln"><a href="{lender_page(r["l"]["name"], slugs)}">{esc(r["l"]["name"])}</a>'
                   + (f'<span class="pn">{esc(r["c"]["note"])}</span>' if dep and r["c"].get("note") else "") + "</td>"
                   f'<td class="rate{" low" if top else ""}{" st" if r["c"].get("stale") else ""}"><b>{pct(r["c"]["rate"])}</b></td>'
                   f'<td class="gap">{("<span class=\"lowtag\">" + ("Highest" if dep else "Lowest") + "</span>") if gap < 0.0005 else ("−" if dep else "+") + f"{gap:.2f}"}</td></tr>')
    s = fill(s, r'<div class="c" id="best"></div>', f'<div class="c" id="best">{cards}</div>')
    s = fill(s, r'<tbody id="rows"></tbody>', f'<tbody id="rows">{"".join(trs)}</tbody>')
    if any(r["c"].get("stale") for r in rows):
        s = s.replace('<p class="f sw" id="stalenote" hidden>', '<p class="f sw" id="stalenote">', 1)
    word = "Highest" if dep else "Lowest"
    s = set_meta(s, f" ({'up to' if dep else 'from'} {pct(best)})",
                 f"{word} {name} rate on {day_text(when)}: {pct(best)} at {tops}, of {len(rows)} lenders.")
    return updated_block(s, when)


def standing(rows, me, p_word, suffix):
    """Where a lender's rate ranks, worded as the page's JavaScript words it."""
    tied = sum(1 for r in rows if r["rank"] == me["rank"]) > 1
    if me["rank"] == 1:
        return f"Tied for {p_word} of {len(rows)} lenders" if tied else f"{cap(p_word)} of {len(rows)} lenders"
    return f"{'Tied ' if tied else ''}{ordinal(me['rank'])} {p_word} of {len(rows)}{suffix}"


def render_lender(s, name, lenders, slugs, when):
    l = next((x for x in lenders if x["name"] == name), None)
    if not l:
        return s
    cards, said = [], []
    for p in MORTGAGE_TERMS:
        c = l["cells"].get(p)
        if not c:
            cards.append(f'<div class="k"><em>{esc(cap(p))}</em><b class="none">—</b><span class="s">{esc(name)} doesn\'t list this rate.</span></div>')
            continue
        rows = ranked(lenders, p)
        me = next(r for r in rows if r["l"] is l)
        best = rows[0]
        st = standing(rows, me, "lowest", " lenders")
        if me["rank"] != 1:
            st += f'. Lowest: {pct(best["c"]["rate"])} at <a href="{lender_page(best["l"]["name"], slugs)}">{esc(best["l"]["name"])}</a>'
        cards.append(f'<div class="k{" lowk" if me["rank"] == 1 else ""}{" st" if c.get("stale") else ""}"><em><a href="{term_page(p)}">{esc(cap(p))}</a></em><b>{pct(c["rate"])}</b>'
                     f'<span class="s">{st}</span>' + (f'<span class="s">{esc(c["note"])}</span>' if c.get("note") else "")
                     + ('<span class="s sw">Couldn\'t be refreshed in the latest update</span>' if c.get("stale") else "") + "</div>")
        said.append(f"{p} {pct(c['rate'])}")
    s = fill(s, r'<div class="c" id="cards"></div>', f'<div class="c" id="cards">{"".join(cards)}</div>')

    items = [(p, p) for p in GIC_TERMS] + [("1-year redeemable GIC", "1-year redeemable GIC"), ("Savings account (regular rate)", SAVINGS)]
    items = [(label, p) for label, p in items if p in l["cells"]]
    if items and '<div class="c c5" id="dcards"></div>' in s:
        dcards = []
        for label, p in items:
            c, rows = l["cells"][p], ranked(lenders, p)
            me = next(r for r in rows if r["l"] is l)
            best = rows[0]
            st = standing(rows, me, "highest", "")
            if me["rank"] != 1:
                st += f'. Highest: {pct(best["c"]["rate"])} at <a href="{lender_page(best["l"]["name"], slugs)}">{esc(best["l"]["name"])}</a>'
            head = f'<a href="{term_page(p)}">{esc(label if p == SAVINGS else cap(label))}</a>' if "redeemable" not in p else esc(cap(label))
            dcards.append(f'<div class="k{" lowk" if me["rank"] == 1 else ""}{" st" if c.get("stale") else ""}"><em>{head}</em><b>{pct(c["rate"])}</b>'
                          f'<span class="s">{st}</span>' + (f'<span class="s">{esc(c["note"])}</span>' if c.get("note") else "")
                          + ('<span class="s sw">Couldn\'t be refreshed in the latest update</span>' if c.get("stale") else "") + "</div>")
        s = fill(s, r'<div class="c c5" id="dcards"></div>', f'<div class="c c5" id="dcards">{"".join(dcards)}</div>')
        s = s.replace('<section id="depsec" hidden>', '<section id="depsec">', 1)
        promo = l["cells"].get(SAVINGS_PROMO)
        if promo and not promo.get("stale"):
            s = fill(s, r'<p class="f" id="dpromo" hidden></p>',
                     f'<p class="f" id="dpromo"><b>Promotional savings offer:</b> {pct(promo["rate"])}'
                     + (f' ({esc(promo["note"])})' if promo.get("note") else "") + ". When it ends, the regular rate applies.</p>")
        for label, p in items:
            if p in ("1-year GIC", "5-year GIC", SAVINGS):
                said.append(f"{'savings' if p == SAVINGS else p} {pct(l['cells'][p]['rate'])}")
    if said:
        s = set_meta(s, None, f"{name} on {day_text(when)}: {', '.join(said)}.")
    return updated_block(s, when)


def render_home(s, lenders, when):
    lows = []
    for p in MORTGAGE_TERMS:
        rows = ranked(lenders, p)
        if rows:
            lows.append((p, rows[0]["c"]["rate"]))
            s = re.sub(rf'(<a href="[^"]*" data-p="{re.escape(p)}"><span class="bt">[^<]*<small>)(</small>)',
                       lambda m, r=rows[0]["c"]["rate"]: f"{m.group(1)}Lowest today: {pct(r)}{m.group(2)}", s, count=1)
    if lows:
        s = set_meta(s, None, f"Lowest rates on {day_text(when)}: " + ", ".join(f"{p} {pct(r)}" for p, r in lows) + ".")
    return updated_block(s, when)


def prerender(site):
    site = Path(site)
    data = json.loads((site / "rates.json").read_text())
    when = data.get("updated_at")
    if data.get("demo") or not when:
        return 0
    lenders, slugs, n = group_lenders(data), lender_slugs(site), 0
    for page in sorted(site.glob("*.html")):
        s = page.read_text()
        m = re.search(r'<body[^>]*\bdata-(term|lender)="([^"]+)"', s)
        if m:
            new = (render_term if m.group(1) == "term" else render_lender)(s, html.unescape(m.group(2)), lenders, slugs, when)
        elif page.name == "index.html":
            new = render_home(s, lenders, when)
        else:
            continue
        new = drop_demo_text(new)
        if new != s:
            page.write_text(new)
            n += 1
    return n


if __name__ == "__main__":
    try:
        print(f"prerender: wrote today's rates into {prerender(sys.argv[1] if len(sys.argv) > 1 else 'site')} pages")
    except Exception as e:  # never stop the deploy: the pages still work with JavaScript alone
        sys.exit(f"prerender: pages left as built ({e})")
