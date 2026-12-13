#!/usr/bin/env python3
"""Daily markets news dashboard.

Pulls RSS from WSJ / NYT / Bloomberg plus Google News topic searches, sorts
headlines into sections (public markets, private markets, alternatives, PE,
private credit, real estate) and firm commentary (BofA, MS, GS, JPM,
Blackstone, BlackRock), and writes a self-contained index.html.

Stdlib only. Run:  python3 build.py
"""
import concurrent.futures as cf
import email.utils
import html
import json
import random
import time
import urllib.error
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "index.html"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) NewsDashboard/1.0"
MAX_AGE_HOURS = 48
ARCHIVE_DAYS = 7
ARCHIVE = HERE / "archive.json"

# ---------------------------------------------------------------- sources
DIRECT_FEEDS = {
    "WSJ": [
        "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain",
        "https://feeds.content.dowjones.io/public/rss/WSJcomUSBusiness",
        "https://feeds.content.dowjones.io/public/rss/RSSWorldNews",
    ],
    "NYT": [
        "https://rss.nytimes.com/services/xml/rss/nyt/Business.xml",
        "https://rss.nytimes.com/services/xml/rss/nyt/DealBook.xml",
        "https://rss.nytimes.com/services/xml/rss/nyt/Economy.xml",
    ],
    "Bloomberg": [
        "https://feeds.bloomberg.com/markets/news.rss",
        "https://feeds.bloomberg.com/business/news.rss",
        "https://feeds.bloomberg.com/economics/news.rss",
    ],
}

def intitle(terms, size=4):
    """Google News queries with any of `terms` in the headline.

    Google silently ignores `when:` on long queries, so terms are chunked and
    outlet quality is enforced afterwards by TRUSTED instead of site: filters.
    """
    return ["(" + " OR ".join(f'intitle:"{t}"' for t in terms[i:i + size]) + ")"
            for i in range(0, len(terms), size)]


SECTIONS = [
    {
        "id": "public", "name": "Public Markets",
        "blurb": "Equities, rates, Fed, FX, commodities",
        "queries": intitle(["stocks", "S&P 500", "Treasury", "Treasuries", "Fed", "bond yields", "Nasdaq", "Wall Street", "IPO", "Markets Wrap"]),
        "keywords": r"\b(stocks?|s&p|nasdaq|dow jones|the dow|treasur(y|ies)|bond (market|yields?)|yields?|fed\b|federal reserve|powell|warsh|"
                    r"rate (cut|hike|increase|decision)|earnings|ipos?\b|equit(y|ies)|wall street|oil prices?|gold|dollar|yen|"
                    r"inflation|cpi\b|jobs report|payrolls|sell-?off|rally|selloff)",
    },
    {
        "id": "private", "name": "Private Markets",
        "blurb": "Fundraising, LPs, secondaries, evergreen funds",
        "queries": intitle(["private markets", "private assets", "secondaries", "secondary market", "limited partners", "LPs", "evergreen fund", "continuation fund", "fundraising", "dry powder", "endowment"]),
        "keywords": r"\b(private markets?|private assets?|secondar(y|ies) (market|fund|deal)|limited partners?|\blps?\b|fundrais|"
                    r"evergreen|continuation (fund|vehicle)|general partners?|dry powder|endowments?|pension funds?|sovereign wealth|"
                    r"private (wealth|investors?) (fund|vehicle)|semi-?liquid)",
    },
    {
        "id": "alts", "name": "Alternatives",
        "blurb": "Hedge funds, infrastructure, alt managers",
        "queries": intitle(["hedge fund", "hedge funds", "alternative asset", "alternative investments", "infrastructure fund", "Apollo", "KKR", "Carlyle", "Ares", "Brookfield", "Blue Owl", "Citadel", "Millennium Management", "Bridgewater"]),
        "keywords": r"\b(hedge funds?|alternative (asset|invest)|alts\b|infrastructure (fund|invest)|apollo|kkr|carlyle|ares\b|"
                    r"brookfield|tpg\b|blue owl|citadel|millennium|bridgewater|elliott|multistrateg|activist investor|"
                    r"pimco|bain capital|warburg|thoma bravo|vista equity|general atlantic|hps|golub|sixth street)",
    },
    {
        "id": "pe", "name": "Private Equity",
        "blurb": "Buyouts, take-privates, exits, sponsors",
        "queries": intitle(["private equity", "buyout firm", "billion buyout", "leveraged buyout", "take-private", "take private", "LBO", "PE firm", "PE-backed"]),
        "keywords": r"\b(private[- ]equity|buyouts?|take[- ]private|lbo\b|leveraged buyout|portfolio compan|"
                    r"(pe|private equity)[- ]backed|sponsor[- ]backed|carve-?out)",
    },
    {
        "id": "credit", "name": "Private Credit",
        "blurb": "Direct lending, BDCs, asset-based finance",
        "queries": intitle(["private credit", "direct lending", "direct lender", "private debt", "BDC", "asset-based finance", "leveraged loan", "CLO market", "CLOs"]),
        "keywords": r"\b(private credit|direct lend|private debt|bdcs?\b|business development compan|"
                    r"asset[- ]based (financ|lend)|leveraged loans?|junk bonds?|high[- ]yield bonds?|credit funds?|clos?\b|"
                    r"payment[- ]in[- ]kind|pik\b|distressed debt|refinanc)",
    },
    {
        "id": "re", "name": "Real Estate",
        "blurb": "CRE, REITs, housing, mortgages",
        "queries": intitle(["real estate", "REIT", "commercial property", "office market", "office tower", "mortgage", "housing", "home sales", "multifamily", "CMBS", "landlord"]),
        "keywords": r"\b(real estate|reits?\b|commercial property|office (building|tower|market|space|landlord)|landlords?|"
                    r"mortgages?|housing|home (sales|prices|builders?)|homebuilders?|apartments?|multifamily|cmbs|warehouses?|"
                    r"data cent(er|re)s?|property (fund|market|deal))",
    },
]

FIRMS = [
    {"id": "bofa", "domain": "newsroom.bankofamerica.com", "name": "Bank of America", "short": "BofA",
     "q": '("Bank of America" OR "BofA" OR "Brian Moynihan")', "titles": ["Bank of America", "BofA", "Moynihan"], "re": r"bank of america|bofa|moynihan"},
    {"id": "ms", "domain": "morganstanley.com", "name": "Morgan Stanley", "short": "MS",
     "q": '("Morgan Stanley" OR "Ted Pick")', "titles": ["Morgan Stanley", "Ted Pick"], "re": r"morgan stanley|ted pick"},
    {"id": "gs", "domain": "goldmansachs.com", "name": "Goldman Sachs", "short": "GS",
     "q": '("Goldman Sachs" OR "David Solomon")', "titles": ["Goldman", "Solomon"], "re": r"goldman|david solomon"},
    {"id": "jpm", "domain": "jpmorganchase.com", "name": "JPMorgan Chase", "short": "JPM",
     "q": '("JPMorgan" OR "JP Morgan" OR "Jamie Dimon")', "titles": ["JPMorgan", "JPMorganChase", "Dimon"], "re": r"jp ?morgan|j\.p\. morgan|dimon"},
    {"id": "bx", "domain": "blackstone.com", "name": "Blackstone", "short": "BX",
     "q": '("Blackstone" OR "Steve Schwarzman" OR "Jon Gray") -BlackRock', "titles": ["Blackstone", "Schwarzman"], "re": r"blackstone|schwarzman|jon gray"},
    {"id": "blk", "domain": "blackrock.com", "name": "BlackRock", "short": "BLK",
     "q": '("BlackRock" OR "Larry Fink") -Neurotech', "titles": ["BlackRock", "Fink"], "re": r"blackrock(?! neurotech)|larry fink|\bfink\b"},
]

# Sources we label prominently; everything else shows its own name.
BIG3 = {"WSJ", "NYT", "Bloomberg"}
SOURCE_ALIASES = {
    "the wall street journal": "WSJ", "wall street journal": "WSJ", "wsj": "WSJ",
    "the new york times": "NYT", "new york times": "NYT", "nytimes.com": "NYT",
    "bloomberg": "Bloomberg", "bloomberg.com": "Bloomberg", "bloomberg law": "Bloomberg", "bloomberg lei": "Bloomberg",
    "financial times": "FT", "reuters": "Reuters", "cnbc": "CNBC",
}

SKIP_TITLE = re.compile(r"\(podcast\)|^bloomberg (surveillance|talks|daybreak|tech)|crossword|wordle|"
                        r"^opinion\b|^what to watch|^photos?:|market talk|roundup|savings accounts|cd rates|"
                        r"shareholder alert|deadline alert|class action|investors? (who|with) losses|net asset value|stock price and data|(outperforms|underperforms) (the )?(market|competitors)|price and holdings|\bstock (rises|falls|drops|gains) (monday|tuesday|wednesday|thursday|friday)|"
                        r"^watch .*\b(clo|cfo|ceo)\b on", re.I)

# Outlets allowed into sections and firm feeds (lowercase, after alias mapping).
TRUSTED = {s.lower() for s in (
    "WSJ", "NYT", "Bloomberg", "FT", "Reuters", "CNBC", "Barron's", "MarketWatch", "Axios", "Fortune",
    "Business Insider", "The Information", "Semafor", "The Economist", "Financial News", "Dow Jones Newswires",
    "PitchBook", "PE Hub", "Private Equity International", "Private Debt Investor", "Infrastructure Investor",
    "PERE", "Buyouts", "Institutional Investor", "Pensions & Investments", "With Intelligence", "9fin",
    "Bisnow", "Commercial Observer", "The Real Deal", "GlobeSt", "Connect CRE", "Alternatives Watch",
    "Private Equity Wire", "Hedgeweek", "AlphaWeek", "Creditflux", "Debtwire", "LCD", "Fox Business",
    "The Washington Post", "Private Equity News", "Associated Press", "AP News",
)}
OWN_SITE_JUNK = re.compile(r"careers|\bclass [a-z0-9]+\b|\bfund\s*$|\bfund \||\bETF\s*$|"
                           r"(group|team|office) at |^associate|^vice president|^analyst|investor action|law (firm|pllc)", re.I)
# Your subscriptions. Paywalled outlets not listed here are dropped entirely;
# free outlets in TRUSTED are always kept. Add a name here when you subscribe.
SUBSCRIBED = {"WSJ", "Bloomberg", "NYT"}
PAYWALLED = {s.lower() for s in (
    "WSJ", "Bloomberg", "NYT", "FT", "Reuters", "Barron's", "MarketWatch", "Business Insider", "The Information",
    "The Economist", "Financial News", "Private Equity News", "Dow Jones Newswires", "Fortune", "The Washington Post",
    "PitchBook", "PE Hub", "Private Equity International", "Private Debt Investor", "Infrastructure Investor", "PERE",
    "Buyouts", "Institutional Investor", "Pensions & Investments", "With Intelligence", "9fin", "Creditflux",
    "Debtwire", "LCD", "The Real Deal", "Commercial Observer",
)} - {s.lower() for s in SUBSCRIBED}


def readable(source):
    """True if the outlet is free or one you subscribe to."""
    return source.lower() not in PAYWALLED


WIRES = {"business wire", "pr newswire", "globenewswire", "businesswire", "prnewswire"}


# ---------------------------------------------------------------- fetching
def gnews_url(q, days=1):
    q = f"{q} when:{days}d"
    return "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": q, "hl": "en-US", "gl": "US", "ceid": "US:en"})


def fetch(url, tries=4):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    for n in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code != 429 or n == tries - 1:
                raise
            time.sleep(2 * (n + 1) + random.random())


def parse_date(s):
    if not s:
        return None
    try:
        d = email.utils.parsedate_to_datetime(s.strip())
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def clean(s):
    s = html.unescape(s or "")
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", s).strip()


def norm_source(name):
    n = (name or "").strip()
    return SOURCE_ALIASES.get(n.lower(), n)


MEDIA_NS = "{http://search.yahoo.com/mrss/}"


def find_image(it):
    """Largest image from media:content / media:thumbnail / enclosure, sized for cards."""
    best, best_w = None, -1
    for el in list(it.iter(MEDIA_NS + "content")) + list(it.iter(MEDIA_NS + "thumbnail")) + it.findall("enclosure"):
        url = el.get("url")
        kind = (el.get("medium") or el.get("type") or "image")
        if not url or "image" not in kind and el.tag.endswith("content") and el.get("medium"):
            continue
        w = int(el.get("width") or 0)
        if w > best_w:
            best, best_w = url, w
    if best and "images.wsj.net" in best and "?" not in best:
        best += "?width=800&height=533"
    return best


def parse_feed(raw, default_source=None):
    items = []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return items
    for it in root.iter("item"):
        title = clean(it.findtext("title"))
        link = (it.findtext("link") or "").strip()
        src_el = it.find("source")
        source = default_source or (src_el.text if src_el is not None else "")
        # Google News titles end with " - Source"
        if src_el is not None and src_el.text and title.endswith(" - " + src_el.text.strip()):
            title = title[: -len(src_el.text.strip()) - 3].strip()
        desc = clean(it.findtext("description"))
        if default_source is None:  # Google News descriptions are just title+source html
            desc = ""
        if not title or not link or len(title) < 25 or SKIP_TITLE.search(title):
            continue
        items.append({
            "title": title,
            "link": link,
            "source": norm_source(source),
            "summary": desc[:260],
            "image": find_image(it),
            "date": parse_date(it.findtext("pubDate")),
        })
    return items


def title_key(t):
    t = re.sub(r"[^a-z0-9 ]", "", t.lower())
    return " ".join(t.split()[:9])


def dedupe(items):
    seen, out = set(), []
    # Prefer big-3 direct links when duplicates exist
    for it in sorted(items, key=lambda x: (x["source"] not in BIG3, -(x["date"] or EPOCH).timestamp())):
        k = title_key(it["title"])
        if k in seen:
            continue
        seen.add(k)
        out.append(it)
    return sorted(out, key=lambda x: x["date"] or EPOCH, reverse=True)


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def recent(items, hours=MAX_AGE_HOURS):
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    return [i for i in items if i["date"] and i["date"] >= cutoff]


def main():
    jobs = {}  # key -> (url, default_source)
    days = 2 if ARCHIVE.exists() else ARCHIVE_DAYS  # first run backfills a full week
    for src, urls in DIRECT_FEEDS.items():
        for i, u in enumerate(urls):
            jobs[f"direct:{src}:{i}"] = (u, src)
    for s in SECTIONS:
        for i, q in enumerate(s["queries"]):
            jobs[f"sec:{s['id']}:{i}"] = (gnews_url(q, days), None)
    for f in FIRMS:
        jobs[f"firm:{f['id']}:news"] = (gnews_url(intitle(f["titles"])[0], max(days, 3)), None)
        jobs[f"firm:{f['id']}:pr"] = (gnews_url(f"{f['q']} (site:businesswire.com OR site:prnewswire.com OR "
                                                f"site:globenewswire.com OR site:{f['domain']})", 7), None)

    results, errors = {}, []
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(fetch, u): (k, src) for k, (u, src) in jobs.items()}
        for fut in cf.as_completed(futs):
            k, src = futs[fut]
            try:
                results[k] = parse_feed(fut.result(), src)
            except Exception as e:  # keep going if one feed fails
                errors.append(f"{k}: {e}")
                results[k] = []

    direct = [i for k, v in results.items() if k.startswith("direct:") for i in v]
    direct = recent(direct)

    # Top stories: newest from each of the big three, interleaved
    top = []
    by_src = {s: dedupe([i for i in direct if i["source"] == s])[:8] for s in DIRECT_FEEDS}
    for row in zip(*by_src.values()):
        top.extend(row)
    top = top[:18]

    def trusted(i):
        return i["source"].lower() in TRUSTED and readable(i["source"])

    # theme id -> articles found this run (anything up to ARCHIVE_DAYS old)
    found = {}
    for s in SECTIONS:
        kw = re.compile(s["keywords"], re.I)
        gn = [i for k, v in results.items() if k.startswith(f"sec:{s['id']}:") for i in v]
        found[s["id"]] = [i for i in gn if trusted(i)] + [i for i in direct if kw.search(i["title"])]

    for f in FIRMS:
        name_re = re.compile(f["re"], re.I)
        own = f["name"].lower().split()[0]
        news = [i for i in results.get(f"firm:{f['id']}:news", []) + direct
                if trusted(i) and name_re.search(i["title"])]
        for i in results.get(f"firm:{f['id']}:pr", []):
            src = i["source"].lower()
            if OWN_SITE_JUNK.search(i["title"] + " | " + i["source"]):
                continue
            if (src in WIRES or own in src) and name_re.search(i["title"]):
                news.append({**i, "press": True})
            elif trusted(i) and name_re.search(i["title"]):
                news.append(i)
        found[f["id"]] = news

    images = {title_key(i["title"]): i["image"] for i in direct if i.get("image")}
    archive = update_archive(found, images)

    def ser(i):
        return {"t": i["title"], "u": i["link"], "s": i["source"], "d": i["summary"], "im": i.get("image"),
                "ts": i["date"].isoformat() if i["date"] else None, "pr": bool(i.get("press"))}

    themes = ([{"id": s["id"], "name": s["name"], "blurb": s["blurb"], "kind": "section"} for s in SECTIONS] +
              [{"id": f["id"], "name": f["name"], "short": f["short"], "kind": "firm"} for f in FIRMS])
    data = {
        "generated": datetime.now(timezone.utc).isoformat(),
        "top": [ser(i) for i in top],
        "themes": themes,
        "articles": archive,
        "archiveDays": ARCHIVE_DAYS,
        "errors": errors,
    }
    template = (HERE / "template.html").read_text()
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    OUT.write_text(template.replace("/*__DATA__*/null", payload))
    print(f"wrote {OUT} — {len(top)} top stories, {len(archive)} archived articles, {len(errors)} feed errors")
    for e in errors:
        print("  !", e)


def update_archive(found, images):
    """Merge this run's articles into archive.json, keeping ARCHIVE_DAYS of history.

    One record per story (keyed by normalised headline); a story picked up by
    several sections or firms carries all of those themes.
    """
    try:
        store = json.loads(ARCHIVE.read_text())
    except (FileNotFoundError, ValueError):
        store = {}
    now = datetime.now(timezone.utc)
    for theme, items in found.items():
        for i in items:
            if not i["date"]:
                continue
            k = title_key(i["title"])
            rec = store.get(k)
            if rec is None:
                rec = store[k] = {"t": i["title"], "u": i["link"], "s": i["source"], "d": i["summary"],
                                  "ts": i["date"].isoformat(), "pr": False, "th": [], "first": now.isoformat()}
            elif rec["s"] not in BIG3 and i["source"] in BIG3:  # prefer the WSJ/NYT/Bloomberg link
                rec.update(u=i["link"], s=i["source"], d=i["summary"] or rec["d"])
            rec["im"] = rec.get("im") or i.get("image") or images.get(k)
            if not rec["d"] and i["summary"]:
                rec["d"] = i["summary"]
            rec["pr"] = rec["pr"] or bool(i.get("press"))
            if theme not in rec["th"]:
                rec["th"].append(theme)
    cutoff = now - timedelta(days=ARCHIVE_DAYS)
    store = {k: v for k, v in store.items()
             if datetime.fromisoformat(v["ts"]) >= cutoff and not SKIP_TITLE.search(v["t"]) and readable(v["s"])}
    tmp = ARCHIVE.with_suffix(".tmp")
    tmp.write_text(json.dumps(store))
    tmp.replace(ARCHIVE)
    return sorted(store.values(), key=lambda v: v["ts"], reverse=True)


if __name__ == "__main__":
    main()
