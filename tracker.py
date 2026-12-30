#!/usr/bin/env python3
"""Bucket Watch resale tracker.

Pulls live eBay listings (asks, sold counts, bids) and bucket news headlines, then
estimates resale profit per bucket.

eBay data:
  * EBAY_CLIENT_ID + EBAY_CLIENT_SECRET set: eBay's free official Browse API
    (listing prices plus eBay's estimated quantity sold per listing). No monthly cap.
  * Otherwise: eBay results through SerpApi (1 search per bucket).
News headlines come through SerpApi (1 search, at most every 12 hours); if that fails the run continues.

Buckets phase out on their own: a bucket stops being tracked once it has been on sale
KEEP_DAYS days AND the last SKIP_RUNS runs with real eBay data said it isn't worth flipping
("skip"). A failed or empty search never counts, and a bucket you have listed on eBay
(live or draft in sell.json) is never phased out.

Two ways to reach SerpApi:
  * GitHub Actions / your own computer: set SERPAPI_KEY and it calls serpapi.com directly.
  * Claude cloud session: leave SERPAPI_KEY unset; it uses mcp.serpapi.com, where the
    session's network proxy injects the key.

Usage: python3 tracker.py out.json [--reuse]
"""
import json, os, re, ssl, statistics, sys, time, urllib.request, urllib.parse, urllib.error, math
from datetime import datetime, timezone

MCP = "https://mcp.serpapi.com/mcp"
TAX = 0.08625      # Nassau County sales tax, added to list prices
EBAY_FEE = 0.1325      # eBay final value fee on item + shipping (most categories)
PER_ORDER_FEE = 0.40

# retail = theater list price before tax (price_src says where it comes from); store = closest location to work.
# What you actually paid (paid.json, set from the page) always wins over these.
ITEMS = [
  {"id":"dune-sandworm","name":"Dune: Part Three Double Sandworm","chain":"AMC","store":"AMC Fantasy 5","sale":"2026-12-17","retail":39.95,"price_src":"AMC list price",
   "q":"dune double sandworm popcorn bucket","must":["sandworm"],"also":["double","twin","two headed","two-headed","2 headed"],
   "exclude":["thumper","wrap","copper","cinemark","regal","imax"]},
  {"id":"dune-navigator","name":"Dune: Part Three Navigator","chain":"Regal","store":"Regal Lynbrook","sale":"2026-12-17","retail":42.95,"price_src":"Regal list price",
   "q":"dune navigator popcorn bucket","must":["navigator"]},
  {"id":"doom-throne","name":"Doomsday: Doom's Throne","chain":"Regal","store":"Regal Lynbrook","sale":"2026-12-17","retail":82.95,"price_src":"Regal list price",
   "q":"doom throne popcorn bucket","must":["throne","doom"],"exclude":["totem","cinemark","skeletor","masters","disney","disneyland","doomstadt","case"]},
  {"id":"doom-sentinel","name":"Doomsday: Sentinel Head","chain":"AMC","store":"AMC Fantasy 5","sale":"2026-12-17","retail":64.99,"price_src":"AMC list price",
   "q":"sentinel popcorn bucket doomsday","must":["sentinel"],"exclude":["cup","drink","vessel"]},
  {"id":"doom-statue","name":"Doomsday: Doctor Doom statue","chain":"All chains","store":"Regal Lynbrook","sale":"2026-12-17","retail":87.95,"price_src":"Regal list price",
   "q":"doctor doom statue popcorn bucket","must":["doom"],"also":["statue","bust"],"exclude":["throne","sentinel","chest","icon","funko","disney"]},
  {"id":"dune-imax","name":"Dune: Part Three IMAX projector bucket","chain":"IMAX (online)","store":"IMAX Fan Shop online","sale":"2026-12-18","retail":50,"price_src":"IMAX list price",
   "q":"imax projector popcorn bucket dune","must":["imax","dune"],"also":["projector","70mm"]},
  {"id":"werwulf-claw","name":"Werwulf claw bucket","chain":"All chains","store":"AMC Fantasy 5","sale":"2026-12-18","retail":59.99,"price_src":"AMC list price",
   "q":"werwulf popcorn bucket","must":["werwulf"],"also":["claw","paw","bucket","popcorn"]},
  {"id":"godzilla","name":"Godzilla Minus Zero giant figure bucket","chain":"AMC / Regal","store":"Regal Lynbrook","sale":"2026-11-06","retail":98.99,"price_src":"Regal list price",
   "q":"godzilla minus zero popcorn bucket","must":["godzilla"],"also":["giant","3d","19"],"exclude":["ghidorah","tin","minus color","black and white","black & white","b&w","monochrome","zero/c"]},
  {"id":"hg-tin","name":"Hunger Games: book tin","chain":"Regal","store":"Regal Lynbrook","sale":"2026-11-18","retail":22.95,"price_src":"Regal list price",
   "q":"hunger games sunrise reaping popcorn","must":["hunger"],"also":["tin","bucket","book"],
   "exclude":["songbird","songbirds","mockingjay","blanket"]},
]
KEEP_DAYS = 21   # after this many days on sale, a bucket is dropped once it stops being a profitable flip
SKIP_RUNS = 2    # ...and only after this many runs in a row with real eBay data said "skip"
BUY_AT, MAYBE_AT = 30, 15   # profit thresholds for Buy / Maybe (index.html and tools.html use the same)
NO_SHIP_DEFAULT = 12        # shipping estimate when no listing shows one (the pages use the same)
# Matched as whole words, so "led" would not hit "sealed". Bundles and cups would skew the bucket's price.
GLOBAL_EXCLUDE = ["poster","posters","sticker","stickers","pin","pins","keychain","magnet","lot","lots","lot of","full set","set of",
    "print","prints","shirt","card","cards","replacement lid","lid only","3d print","stl","decal","photo",
    "cup","cups","tumbler","tumblers","combo","bundle","bundles","& cup","with cup","topper"]
DISCOVER_Q = "popcorn bucket 2026"

searches_used = 0

def _ctx():
    ca = "/root/.ccr/ca-bundle.crt"
    return ssl.create_default_context(cafile=ca) if os.path.exists(ca) else ssl.create_default_context()
CTX = _ctx()

KEY = os.environ.get("SERPAPI_KEY", "").strip()
EBAY_ID = os.environ.get("EBAY_CLIENT_ID", "").strip()
EBAY_SECRET = os.environ.get("EBAY_CLIENT_SECRET", "").strip()
USE_EBAY_API = bool(EBAY_ID and EBAY_SECRET)
EBAY_API = "https://api.ebay.com"
ebay_calls = 0
_ebay_token = None

def ebay_token():
    global _ebay_token
    if _ebay_token: return _ebay_token
    import base64
    basic = base64.b64encode(f"{EBAY_ID}:{EBAY_SECRET}".encode()).decode()
    body = urllib.parse.urlencode({"grant_type":"client_credentials","scope":"https://api.ebay.com/oauth/api_scope"}).encode()
    req = urllib.request.Request(EBAY_API+"/identity/v1/oauth2/token", data=body, method="POST",
        headers={"Authorization":"Basic "+basic, "Content-Type":"application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30, context=CTX) as r:
            _ebay_token = json.loads(r.read().decode())["access_token"]
    except urllib.error.HTTPError as e:
        try: why = json.loads(e.read().decode()).get("error_description", "")
        except Exception: why = ""
        raise QuotaError(f"eBay rejected the app keys (HTTP {e.code}{': '+why if why else ''}). {ebay_key_hint()}")
    return _ebay_token

def ebay_key_hint():
    """Explain a rejected keyset without printing any part of the keys themselves."""
    i, s = EBAY_ID, EBAY_SECRET
    if "-SBX-" in i or s.startswith("SBX-"):
        return "These are Sandbox keys. Use the Production keyset (App ID has -PRD- in it, Cert ID starts with PRD-)."
    if i.startswith("PRD-") and "-PRD-" in s:
        return "The two keys look swapped: EBAY_CLIENT_ID should be the App ID (has -PRD- in the middle), EBAY_CLIENT_SECRET the Cert ID (starts with PRD-)."
    if "-PRD-" not in i:
        return "EBAY_CLIENT_ID doesn't look like a Production App ID (it should contain -PRD-). Make sure you copied the App ID, not the Dev ID."
    if not s.startswith("PRD-"):
        return "EBAY_CLIENT_SECRET doesn't look like a Production Cert ID (it should start with PRD-). Make sure you copied the Cert ID, not the Dev ID."
    return "The keys are the right shape, so the Production keyset may not be switched on yet: finish the Marketplace Account Deletion step (choose the exemption) on developer.ebay.com, then try again."

# Buyer location for shipping costs: without it eBay leaves calculated shipping out of search results.
SHIP_ZIP = os.environ.get("SHIP_ZIP", "").strip() or "11557"

def ebay_get(path, params=None):
    global ebay_calls
    url = EBAY_API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"Authorization":"Bearer "+ebay_token(),
        "X-EBAY-C-MARKETPLACE-ID":"EBAY_US", "Accept":"application/json",
        "X-EBAY-C-ENDUSERCTX":"contextualLocation=" + urllib.parse.quote(f"country=US,zip={SHIP_ZIP}")})
    ebay_calls += 1
    with urllib.request.urlopen(req, timeout=30, context=CTX) as r:
        return json.loads(r.read().decode())

def ebay_search(q, keep=lambda title: True, enrich=50):
    """Search eBay, then look up sold counts for the matching listings. Returns SerpApi-shaped results."""
    d = ebay_get("/buy/browse/v1/item_summary/search", {"q":q, "limit":"200"})
    rows = []
    for it in d.get("itemSummaries", []):
        title = it.get("title") or ""
        if not keep(title): continue
        price = (it.get("price") or it.get("currentBidPrice") or {}).get("value")
        ship = ((it.get("shippingOptions") or [{}])[0].get("shippingCost") or {}).get("value")
        opts = it.get("buyingOptions") or []
        rows.append({"title":title, "price":{"extracted":float(price)} if price else {},
            "shipping":{"extracted":float(ship)} if ship else {}, "bids":it.get("bidCount") or 0,
            "buying_format":"auction" if "AUCTION" in opts else "buy_it_now",
            "link":(it.get("itemWebUrl") or "").split("?")[0], "_id":it.get("itemId"),
            "thumbnail":(it.get("image") or {}).get("imageUrl") or ((it.get("thumbnailImages") or [{}])[0]).get("imageUrl"),
            "extracted_quantity_sold":0, "extracted_watchers":0})
    for r in rows[:enrich]:   # sold counts live on the item detail
        try:
            det = ebay_get("/buy/browse/v1/item/" + urllib.parse.quote(r["_id"], safe=""))
            r["extracted_quantity_sold"] = sum((a.get("estimatedSoldQuantity") or 0) for a in det.get("estimatedAvailabilities") or [])
        except Exception as e:
            print("  item detail failed:", e, file=sys.stderr)
    return {"search_metadata":{"status":"Success"}, "organic_results":rows}

class QuotaError(RuntimeError):
    pass

def _get(url, timeout=60):
    with urllib.request.urlopen(url, timeout=timeout, context=CTX) as r:
        return json.loads(r.read().decode())

def _check(d):
    err = d.get("error") or ""
    if err:
        if any(w in err.lower() for w in ("run out of searches", "searches per month", "plan", "limit", "invalid api key")):
            raise QuotaError(err)
        raise RuntimeError(err)
    return d

def direct_search(params, timeout=120):
    """Costs exactly one SerpApi search. Waiting for slow eBay results uses the free search archive, not new searches."""
    global searches_used
    q = urllib.parse.urlencode({k: v for k, v in params.items() if k != "async"} | {"api_key": KEY, "async": "true"})
    try:
        d = _check(_get("https://serpapi.com/search.json?" + q))
    except urllib.error.HTTPError as e:
        try: body = json.loads(e.read().decode())
        except Exception: body = {"error": f"HTTP {e.code}"}
        _check(body); raise
    searches_used += 1
    sid = d.get("search_metadata", {}).get("id")
    status = d.get("search_metadata", {}).get("status")
    t0 = time.time()
    while status not in ("Success", "Error") and time.time() - t0 < 300:
        time.sleep(5)
        d = _get(f"https://serpapi.com/searches/{sid}.json?" + urllib.parse.urlencode({"api_key": KEY}))
        status = d.get("search_metadata", {}).get("status")
    if status != "Success":
        raise RuntimeError(f"search {status or 'timed out'}")
    return d

def mcp_search(params, timeout=60):
    if KEY:
        return direct_search(params)
    body = json.dumps({"jsonrpc":"2.0","id":1,"method":"tools/call",
        "params":{"name":"search","arguments":{"params":params,"mode":"complete"}}}).encode()
    req = urllib.request.Request(MCP, data=body, method="POST",
        headers={"Content-Type":"application/json","Accept":"application/json, text/event-stream"})
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
        raw = r.read().decode()
    if raw.startswith("event:") or "\ndata:" in raw:  # SSE framing
        raw = [l[5:].strip() for l in raw.splitlines() if l.startswith("data:")][-1]
    d = json.loads(raw)
    res = d.get("result", {})
    txt = res.get("content", [{}])[0].get("text", "")
    if res.get("isError"):
        raise RuntimeError(txt[:300])
    return json.loads(txt) if txt.strip().startswith("{") else {}

def fetch_slow(params, label):
    """eBay searches exceed the 30s relay timeout, so submit async, wait, then read the cached result."""
    global searches_used
    if KEY:
        try:
            return direct_search(params)
        except QuotaError:
            raise
        except Exception as e:
            print(f"  {label}: failed ({e})", file=sys.stderr)
            return None
    for attempt in range(10):
        try:
            out = mcp_search(params)
            if out.get("search_metadata", {}).get("status") == "Success":
                return out
        except Exception as e:
            print(f"  {label}: waiting ({type(e).__name__})", file=sys.stderr)
        time.sleep(30)
    print(f"  {label}: gave up", file=sys.stderr)
    return None

def submit_async(params):
    global searches_used
    if KEY:  # direct mode submits and counts inside direct_search
        return
    try:
        mcp_search(dict(params, **{"async":"true"}), timeout=30)
        searches_used += 1
    except Exception as e:
        print("  async submit failed:", e, file=sys.stderr)

def price_of(x):
    p = x.get("price") or {}
    if "extracted" in p: return p["extracted"]
    if "from" in p: return p["from"].get("extracted")
    return None

_WRE = {}
def has(t, w):
    """Whole-word (or whole-phrase) match, so 'led' doesn't match 'sealed' and 'tin' doesn't match 'printing'."""
    r = _WRE.get(w)
    if r is None:
        r = _WRE[w] = re.compile(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])")
    return bool(r.search(t))

def relevant(item, title):
    t = title.lower()
    if any(has(t, w) for w in GLOBAL_EXCLUDE + item.get("exclude", [])): return False
    if not any(has(t, w) for w in ("popcorn", "bucket", "buckets", "tin")): return False
    if not all(has(t, w) for w in item["must"]): return False
    if item.get("also") and not any(has(t, w) for w in item["also"]): return False
    return True

def analyze(item, data):
    rows = []
    for x in (data or {}).get("organic_results", []):
        title = x.get("title") or ""
        p = price_of(x)
        if not p or not relevant(item, title): continue
        sh = x.get("shipping")
        ship = (sh.get("extracted") if isinstance(sh, dict) else 0) or 0
        rows.append({"title":title[:110],"price":round(p,2),"ship":round(ship,2),
            "sold":x.get("extracted_quantity_sold") or 0,"watchers":x.get("extracted_watchers") or 0,
            "bids":x.get("bids") or 0,"format":x.get("buying_format") or "","link":x.get("link"),
            "img":x.get("thumbnail")})
    # drop obvious outliers (bundles / joke prices)
    if len(rows) >= 5:
        med = statistics.median(r["price"] for r in rows)
        rows = [r for r in rows if med/3 <= r["price"] <= med*3]
    asks = sorted(r["price"] for r in rows)
    units = sum(r["sold"] for r in rows)
    watchers = sum(r["watchers"] for r in rows)
    bids = sum(r["bids"] if isinstance(r["bids"], int) else 0 for r in rows)
    sold_avg = round(sum(r["price"]*r["sold"] for r in rows)/units, 2) if units else None
    med_ask = round(statistics.median(asks), 2) if asks else None
    med_ship = statistics.median([r["ship"] for r in rows]) if rows else NO_SHIP_DEFAULT
    # what you can realistically get: proven sold price if enough sales, else a discount off asking
    if units >= 3:
        est, basis, conf = sold_avg, f"{units} sold at an average of ${sold_avg:.0f}", "high" if units >= 10 else "medium"
    elif med_ask:
        est, basis, conf = round(med_ask*0.8, 2), f"80% of median ask (${med_ask:.0f}), few confirmed sales", "low"
    else:
        est, basis, conf = None, "no listings yet", "none"
    paid = PAID.get(item["id"])
    mp = MOVIE_PRICES.get(item["id"]) or {}
    base, src = (float(mp["price"]), mp.get("src", "store price")) if mp.get("price") else (item["retail"], item.get("price_src", "estimate"))
    cost = round(float(paid), 2) if paid else round(base*(1+TAX), 2)
    cost_src = "what you paid" if paid else f"{src} + tax"
    profit = round(est - EBAY_FEE*(est+med_ship) - PER_ORDER_FEE - cost, 2) if est else None
    gap = round((med_ask - sold_avg)/sold_avg*100) if (med_ask and sold_avg) else None
    demand = math.log1p(units + watchers/5 + bids/2)
    weight = {"high":1.0,"medium":0.8,"low":0.5,"none":0}[conf]
    score = round((profit or 0) * weight * (0.5 + demand), 1)
    verdict = ("nodata" if est is None else
               "buy" if profit >= BUY_AT and conf != "low" else
               "maybe" if profit >= MAYBE_AT else "skip")
    top = sorted(rows, key=lambda r:(r["sold"], r["watchers"]), reverse=True)[:5]
    # photo of the bucket: from the best-selling matching listing that has one
    pic = next((r for r in sorted(rows, key=lambda r:(r["sold"], r["watchers"]), reverse=True) if r.get("img")), None)
    image = {"src":pic["img"].replace("s-l225.", "s-l500.").replace("s-l140.", "s-l500."), "link":pic["link"], "title":pic["title"]} if pic else None
    return {**{k:item[k] for k in ("id","name","chain","store","sale","retail")}, "price_src":item.get("price_src"),
        "listings":len(rows),"low_ask":asks[0] if asks else None,"high_ask":asks[-1] if asks else None,
        "median_ask":med_ask,"units_sold":units,"sold_avg":sold_avg,"watchers":watchers,"bids":bids,
        "ask_vs_sold_pct":gap,"est_sell":est,"basis":basis,"confidence":conf,"profit":profit,
        "score":score,"verdict":verdict,"top":top,"image":image,
        "cost":cost,"cost_src":cost_src,"ship_est":round(med_ship,2),
        "market":[{k:r.get(k) for k in ("title","price","ship","sold","bids","format","link","img")}
                  for r in sorted(rows, key=lambda r:r["price"]+r["ship"])[:40]],
        "ebay":"https://www.ebay.com/sch/i.html?_nkw="+urllib.parse.quote_plus(item["q"])+"&LH_Sold=1&LH_Complete=1"}

NEWS_Q = "popcorn bucket"

def news(prev):
    """Latest popcorn bucket headlines (Google News through SerpApi, 1 search). Keeps the last list if it fails."""
    global searches_used
    if not KEY and USE_EBAY_API:
        return prev
    try:
        d = mcp_search({"engine": "google_news", "q": NEWS_Q, "gl": "us", "hl": "en"})
        if not KEY: searches_used += 1
    except Exception as e:   # nice to have, never worth failing the run
        print("  news skipped:", e, file=sys.stderr); return prev
    flat = []
    for r in d.get("news_results", []):
        flat.extend(r.get("stories") or [r])
    out, seen = [], set()
    for r in flat:
        t, link = (r.get("title") or "").strip(), r.get("link") or ""
        if not t or not link.startswith("https://") or "bucket" not in t.lower() or t.lower() in seen:
            continue
        seen.add(t.lower())
        out.append({"title": t[:160], "link": link, "source": ((r.get("source") or {}).get("name") or "")[:60],
                    "date": (r.get("date") or "")[:40], "img": r.get("thumbnail") if str(r.get("thumbnail", "")).startswith("https://") else None})
        if len(out) >= 12:
            break
    return out or prev

def discover(data):
    rows = []
    for x in (data or {}).get("organic_results", []):
        t = (x.get("title") or "")
        p = price_of(x)
        if not p or any(has(t.lower(), w) for w in GLOBAL_EXCLUDE) or "popcorn" not in t.lower(): continue
        rows.append({"title":t[:110],"price":p,"sold":x.get("extracted_quantity_sold") or 0,
                     "watchers":x.get("extracted_watchers") or 0,"link":x.get("link")})
    rows.sort(key=lambda r:(r["sold"]*3 + r["watchers"]), reverse=True)
    return [r for r in rows if r["sold"] or r["watchers"]][:10]

def listed_ids(out_path):
    """Buckets you have a live or draft eBay listing for (sell.json): never phase these out."""
    try: sell = json.load(open(os.path.join(os.path.dirname(os.path.abspath(out_path)), "sell.json")))
    except Exception: return set()
    return {v.get("sku", k)[3:] for k, v in (sell.get("items") or {}).items()
            if v.get("status") in ("live", "draft") and str(v.get("sku", k)).startswith("bw-")}

def skip_streak(item):
    """How many runs in a row with real eBay data said skip (older data.json files have no counter)."""
    if item.get("verdict") != "skip" or item.get("confidence") == "none": return 0
    return item.get("skip_runs", 0)

def active_items(out_path):
    """Drop buckets on sale KEEP_DAYS+ days that the last SKIP_RUNS real checks said aren't worth flipping."""
    try: prev_data = json.load(open(out_path))
    except Exception: prev_data = {}
    prev = {i["id"]: i for i in prev_data.get("items", [])}
    listed = listed_ids(out_path)
    already = {r["id"]: r for r in prev_data.get("retired", []) if r["id"] not in listed}
    today = datetime.now(timezone.utc).date()
    keep, retired = [], []
    for it in ITEMS:
        age = (today - datetime.fromisoformat(it["sale"]).date()).days
        last = prev.get(it["id"], {})
        if it["id"] in already:          # once phased out, it stays out (unless you list it on eBay)
            retired.append(already[it["id"]])
        elif age > KEEP_DAYS and it["id"] not in listed and skip_streak(last) >= SKIP_RUNS:
            retired.append({"id":it["id"], "name":it["name"],
                "reason":f"on sale {age} days and last check put profit at ${last.get('profit') or 0:.0f}"})
        else:
            keep.append(it)
    return keep, retired

PAID = {}
MOVIE_PRICES = {}
def load_paid(out_path):
    global PAID, MOVIE_PRICES
    try: MOVIE_PRICES = json.load(open(os.path.join(os.path.dirname(os.path.abspath(out_path)), "movies.json"))).get("prices", {})
    except Exception: MOVIE_PRICES = {}
    try: PAID = {k: v for k, v in json.load(open(os.path.join(os.path.dirname(os.path.abspath(out_path)), "paid.json"))).items() if v}
    except Exception: PAID = {}

def main(out_path):
    import urllib.parse  # noqa
    global ITEMS
    raw_path = os.path.join(os.path.dirname(os.path.abspath(out_path)), "raw_results.json")
    load_paid(out_path)
    ITEMS, retired = active_items(out_path)
    if "--reuse" in sys.argv and os.path.exists(raw_path):
        results = json.load(open(raw_path))
        return finish(out_path, results, retired)
    if not USE_EBAY_API and os.environ.get("BW_SCHEDULED") == "1" and datetime.now(timezone.utc).weekday() not in (0, 3):
        print("No eBay API keys yet, so scheduled runs only search through SerpApi on Mondays and Thursdays. Skipping today.", file=sys.stderr)
        sys.exit(0)
    results = {}
    if USE_EBAY_API:
        print(f"Searching eBay's API for {len(ITEMS)} buckets", file=sys.stderr)
        try:
            for it in ITEMS:
                try: results[it["id"]] = ebay_search(it["q"], keep=lambda t, it=it: relevant(it, t))
                except QuotaError: raise
                except Exception as e: print(f"  {it['id']}: failed ({e})", file=sys.stderr); results[it["id"]] = None
            try: results["discover"] = ebay_search(DISCOVER_Q, keep=lambda t: "popcorn" in t.lower() and not any(w in t.lower() for w in GLOBAL_EXCLUDE), enrich=80)
            except Exception as e: print("  discover failed:", e, file=sys.stderr)
        except QuotaError as e:
            print(f"::error::{e} Keeping the last good data.", file=sys.stderr); sys.exit(2)
    else:
        jobs = [(it["id"], {"engine":"ebay","_nkw":it["q"],"_ipg":"120"}) for it in ITEMS]
        jobs.append(("discover", {"engine":"ebay","_nkw":DISCOVER_Q,"_ipg":"120"}))
        print("Submitting", len(jobs), "eBay searches through SerpApi", file=sys.stderr)
        for _, p in jobs: submit_async(p)
        if not KEY: time.sleep(90)
        try:
            for jid, p in jobs:
                results[jid] = fetch_slow(p, jid)
        except QuotaError as e:
            print(f"::error::SerpApi refused the search: {e}. Keeping the last good data. "
                  "This usually means the plan is out of searches for the month.", file=sys.stderr)
            sys.exit(2)
        for jid, p in jobs:  # second pass (relay mode only): these finished server-side, so the re-read is a free cached result
            if results[jid] is None and not KEY:
                results[jid] = fetch_slow(p, jid)
    json.dump(results, open(raw_path, "w"))
    finish(out_path, results, retired)

def finish(out_path, results, retired=()):
    got = sum(1 for it in ITEMS if results.get(it["id"]))
    if ITEMS and got < max(1, len(ITEMS)//2):
        print(f"::error::Only {got} of {len(ITEMS)} eBay searches came back. Keeping the last good data.", file=sys.stderr)
        sys.exit(3)
    try: prev = json.load(open(out_path))
    except Exception: prev = {}
    prev_items = {i["id"]: i for i in prev.get("items", [])}
    items = []
    for it in ITEMS:
        old = prev_items.get(it["id"])
        if results.get(it["id"]) is None and old:
            # this bucket's search failed: keep last run's numbers rather than calling it a skip
            items.append({**old, "stale": True})
            continue
        row = analyze(it, results.get(it["id"]))
        row["skip_runs"] = skip_streak(old or {}) + 1 if row["verdict"] == "skip" and row["confidence"] != "none" else 0
        items.append(row)
    items.sort(key=lambda r: r["score"], reverse=True)
    prev_news, news_at = prev.get("news", []), prev.get("news_at")
    fresh = news_at and (datetime.now(timezone.utc) - datetime.fromisoformat(news_at)).total_seconds() < 12*3600
    if fresh and prev_news:
        nw = prev_news           # headlines at most every 12 hours: saves SerpApi searches when the page refreshes often
    else:
        nw = news(prev_news)
        if nw is not prev_news: news_at = datetime.now(timezone.utc).isoformat(timespec="minutes")
    data = {"updated":datetime.now(timezone.utc).isoformat(timespec="minutes"),
            "source":"eBay API" if USE_EBAY_API else "SerpApi",
            "searches_used":searches_used,"ebay_calls":ebay_calls,"fee_pct":EBAY_FEE,
            "items":items,"retired":list(retired),"hot":discover(results.get("discover")),"news":nw,"news_at":news_at}
    tmp = out_path + ".tmp"
    with open(tmp, "w") as f: json.dump(data, f, indent=1)
    os.replace(tmp, out_path)   # never leave a half-written data.json
    print("Wrote", out_path, "| SerpApi searches:", searches_used, "| eBay API calls:", ebay_calls, file=sys.stderr)

if __name__ == "__main__":
    import urllib.parse
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    main(args[0] if args else "data.json")
