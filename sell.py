#!/usr/bin/env python3
"""Bucket Watch seller: creates and publishes eBay listings in the owner's own account.

Runs in GitHub Actions (.github/workflows/ebay-sell.yml), started from the page's
"Sell on eBay" section. Every run starts with a fresh one-time eBay sign-in code, so no
eBay user token is ever stored.

Actions
  prepare  set up selling policies + ship-from location (once), then create/update an
           unpublished listing ("API draft") for every bucket in LISTINGS
  publish  payload {"sku", "price", "qty", "weight_oz", "dims":[l,w,h], "photos":[repo paths]}
           update that bucket and publish it (or revise it if it's already live)

Env: EBAY_CLIENT_ID, EBAY_CLIENT_SECRET, EBAY_CODE, SHIP_ZIP, RETURNS ("none" | "30"),
     BW_ACTION, BW_PAYLOAD. Writes sell.json (public, no personal data).
"""
import base64, json, os, sys, urllib.error, urllib.parse, urllib.request
from collections import Counter
from datetime import datetime, timezone

API = os.environ.get("EBAY_API_BASE", "https://api.ebay.com")   # override only for local tests
RUNAME = "Jacob_Katz-JacobKat-bucket-crpngn"
REPO_RAW = "https://raw.githubusercontent.com/yaakov-AI-99/bucket-watch/main/"
OUT = "sell.json"
LOCATION_KEY = "bw-ship-from"
POLICY_PREFIX = "Bucket Watch"
DEFAULT_BOX = {"weight_oz": 48, "dims": [14, 12, 12]}   # roughly 3 lb in a 14x12x12 box: weigh yours

DESC = ("<p>Brand new, unused {name}, purchased at {store}. "
        "Never used for food. Popcorn not included.</p>"
        "<p>Ships double-boxed with padding to arrive in perfect condition. Ships within 1 business day.</p>")
BASE_ASPECTS = {"Type": ["Popcorn Bucket"], "Theme": ["Movies"], "Year Manufactured": ["2026"],
                "Material": ["Plastic"], "Original/Licensed Reproduction": ["Original"], "Signed": ["No"]}
DOOM = {"Franchise": ["Marvel"], "Movie": ["Avengers: Doomsday"]}
DUNE = {"Franchise": ["Dune"], "Movie": ["Dune: Part Three"]}

# Every bucket the tracker follows can be listed. Title, description, price, quantity, box and
# photos can all be changed on the page before publishing; these are the starting points.
LISTINGS = [
  {"sku":"bw-doom-statue", "name":"Doctor Doom statue popcorn bucket", "store":"Regal",
   "title":"Avengers Doomsday Doctor Doom Statue Popcorn Bucket 2026 Regal AMC NEW Marvel",
   "price":109.99, "q":"doctor doom statue popcorn bucket", "aspects":{**DOOM, "Character":["Doctor Doom"],"Brand":["Marvel Studios"]}},
  {"sku":"bw-doom-throne", "name":"Doom's Throne popcorn bucket (Regal exclusive)", "store":"Regal",
   "title":"Avengers Doomsday Doom's Throne Popcorn Bucket Regal Exclusive 2026 NEW Marvel",
   "price":94.99, "q":"doom throne popcorn bucket", "aspects":{**DOOM, "Character":["Doctor Doom"],"Brand":["Regal"]}},
  {"sku":"bw-doom-sentinel", "name":"Sentinel Head popcorn bucket (AMC exclusive)", "store":"AMC",
   "title":"Avengers Doomsday Sentinel Head Popcorn Bucket AMC Exclusive 2026 NEW Marvel",
   "price":109.99, "q":"sentinel popcorn bucket doomsday", "aspects":{**DOOM, "Character":["Sentinel"],"Brand":["AMC Theatres"]}},
  {"sku":"bw-dune-sandworm", "name":"Dune: Part Three Double Sandworm popcorn bucket (AMC exclusive)", "store":"AMC",
   "title":"Dune Part Three Double Sandworm Popcorn Bucket AMC Exclusive 2026 NEW Shai-Hulud",
   "price":59.99, "q":"dune sandworm popcorn bucket", "aspects":{**DUNE, "Character":["Shai-Hulud"],"Brand":["AMC Theatres"]}},
  {"sku":"bw-dune-navigator", "name":"Dune: Part Three Navigator popcorn bucket (Regal exclusive)", "store":"Regal",
   "title":"Dune Part Three Spacing Guild Navigator Popcorn Bucket Regal Exclusive 2026 NEW",
   "price":79.99, "q":"dune navigator popcorn bucket", "aspects":{**DUNE, "Character":["Guild Navigator"],"Brand":["Regal"]}},
  {"sku":"bw-dune-imax", "name":"Dune: Part Three IMAX projector popcorn bucket", "store":"the IMAX Fan Shop",
   "title":"Dune Part Three IMAX 70mm Film Projector Popcorn Bucket 2026 NEW IMAX Exclusive",
   "price":139.99, "q":"imax projector popcorn bucket dune", "aspects":{**DUNE, "Brand":["IMAX"]}},
  {"sku":"bw-werwulf-claw", "name":"Werwulf claw popcorn bucket", "store":"Regal",
   "title":"Werwulf Claw Popcorn Bucket 2026 Robert Eggers Werewolf Paw NEW Regal AMC",
   "price":79.99, "q":"werwulf popcorn bucket", "aspects":{"Franchise":["Werwulf"],"Movie":["Werwulf"],"Character":["Werewolf"],"Brand":["Focus Features"]}},
  {"sku":"bw-godzilla", "name":"Godzilla Minus Zero giant figure popcorn bucket", "store":"Regal",
   "title":"Godzilla Minus Zero Giant Figure Popcorn Bucket 19.5 in 2026 NEW Toho",
   "price":339.99, "q":"godzilla minus zero popcorn bucket", "aspects":{"Franchise":["Godzilla"],"Movie":["Godzilla Minus Zero"],"Character":["Godzilla"],"Brand":["Toho"]}},
  {"sku":"bw-hg-tin", "name":"Hunger Games: Sunrise on the Reaping book popcorn tin (Regal exclusive)", "store":"Regal",
   "title":"Hunger Games Sunrise on the Reaping Book Popcorn Tin Regal Exclusive 2026 NEW",
   "price":74.99, "q":"hunger games sunrise reaping popcorn", "aspects":{"Franchise":["The Hunger Games"],"Movie":["The Hunger Games: Sunrise on the Reaping"],"Brand":["Regal"]}},
]
PREPARE = ["bw-doom-statue", "bw-doom-throne", "bw-doom-sentinel"]   # "prepare" makes drafts for these

class EbayError(Exception):
    pass

def _basic():
    cid, sec = os.environ["EBAY_CLIENT_ID"].strip(), os.environ["EBAY_CLIENT_SECRET"].strip()
    return "Basic " + base64.b64encode(f"{cid}:{sec}".encode()).decode()

def _token(form):
    req = urllib.request.Request(API + "/identity/v1/oauth2/token", method="POST",
        data=urllib.parse.urlencode(form).encode(),
        headers={"Authorization": _basic(), "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())["access_token"]
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        try: why = json.loads(body).get("error_description") or json.loads(body).get("error")
        except Exception: why = body[:200]
        raise EbayError(f"eBay sign-in failed (HTTP {e.code}: {why}). Sign in again from the page; "
                        "the sign-in code only works once and expires after 5 minutes.")

def user_token(code):
    return _token({"grant_type": "authorization_code", "code": code, "redirect_uri": RUNAME})

def app_token():
    return _token({"grant_type": "client_credentials", "scope": "https://api.ebay.com/oauth/api_scope"})

class Client:
    def __init__(self, token):
        self.token = token
    def call(self, method, path, body=None, ok=(200, 201, 204)):
        """Returns (status, json or None). Raises EbayError with eBay's message on failure."""
        step = f"{method} {path.split('?')[0]}"
        print("eBay:", step, flush=True)
        req = urllib.request.Request(API + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json",
                     "Accept": "application/json", "Content-Language": "en-US",
                     "X-EBAY-C-MARKETPLACE-ID": "EBAY_US"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read().decode()
                return r.status, (json.loads(raw) if raw.strip() else None)
        except urllib.error.HTTPError as e:
            raw = e.read().decode(errors="replace")
            try: data = json.loads(raw)
            except Exception: data = {"errors": [{"message": raw[:300]}]}
            if e.code in ok:
                return e.code, data
            print("  failed:", json.dumps(data)[:1500], flush=True)
            raise EbayError(errmsg(data, e.code) + f" [step: {step}]", data)

def errmsg(data, code):
    errs = (data or {}).get("errors") or []
    parts = []
    for x in errs[:3]:
        m = x.get("longMessage") or x.get("message") or ""
        if x.get("errorId"): m += f" (error {x['errorId']})"
        parts.append(m)
    return f"HTTP {code}: " + ("; ".join(parts) or "no details")

def err_ids(e):
    data = e.args[1] if len(e.args) > 1 else {}
    return {x.get("errorId") for x in (data or {}).get("errors", [])}

# ---------- one-time setup ----------
POLICY_KINDS = {
  "fulfillment": ("/sell/account/v1/fulfillment_policy", "fulfillmentPolicies", "fulfillmentPolicyId"),
  "payment": ("/sell/account/v1/payment_policy", "paymentPolicies", "paymentPolicyId"),
  "return": ("/sell/account/v1/return_policy", "returnPolicies", "returnPolicyId"),
}

def shipping_services(c):
    """eBay's own list of shipping service codes (Trading API GeteBayDetails). Best match first."""
    import re
    req = urllib.request.Request(API + "/ws/api.dll", method="POST",
        data=b'<?xml version="1.0" encoding="utf-8"?><GeteBayDetailsRequest xmlns="urn:ebay:apis:eBLBaseComponents">'
             b'<DetailName>ShippingServiceDetails</DetailName></GeteBayDetailsRequest>',
        headers={"X-EBAY-API-CALL-NAME": "GeteBayDetails", "X-EBAY-API-SITEID": "0",
                 "X-EBAY-API-COMPATIBILITY-LEVEL": "1349", "X-EBAY-API-IAF-TOKEN": c.token, "Content-Type": "text/xml"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            xml = r.read().decode(errors="replace")
    except Exception as e:
        print("GeteBayDetails failed:", e, flush=True)
        return []
    if "<Ack>Failure</Ack>" in xml:
        print("GeteBayDetails error:", (re.search(r"<LongMessage>(.*?)</LongMessage>", xml) or [None, xml[:300]])[1], flush=True)
    picks = []
    for block in re.findall(r"<ShippingServiceDetails>(.*?)</ShippingServiceDetails>", xml, re.S):
        tag = lambda t: (re.search(rf"<{t}>(.*?)</{t}>", block, re.S) or [None, ""])[1]
        if "<InternationalService>true" in block or "<ValidForSellingFlow>true" not in block: continue
        if tag("ShippingCarrier") != "USPS" or "<ServiceType>Calculated</ServiceType>" not in block: continue
        desc, code = tag("Description").lower(), tag("ShippingService")
        rank = 0 if "ground advantage" in desc else 1 if "priority mail" in desc and "express" not in desc else None
        if rank is not None and code: picks.append((rank, code))
    return [code for _, code in sorted(picks)]

SERVICE_FALLBACKS = ["USPSGroundAdvantage", "USPSFirstClass", "USPSParcel", "USPSPriority"]

def policy_body(kind, returns, service="USPSGroundAdvantage"):
    base = {"marketplaceId": "EBAY_US", "categoryTypes": [{"name": "ALL_EXCLUDING_MOTORS_VEHICLES"}]}
    if kind == "fulfillment":
        return {**base, "name": f"{POLICY_PREFIX} shipping", "globalShipping": False,
                "handlingTime": {"value": 1, "unit": "DAY"},
                "shippingOptions": [{"optionType": "DOMESTIC", "costType": "CALCULATED",
                    "shippingServices": [{"shippingCarrierCode": "USPS", "shippingServiceCode": service,
                                          "sortOrder": 1, "buyerResponsibleForShipping": False}]}]}
    if kind == "payment":
        return {**base, "name": f"{POLICY_PREFIX} payment", "immediatePay": True}
    if returns == "30":
        return {**base, "name": f"{POLICY_PREFIX} returns 30 days", "returnsAccepted": True,
                "returnPeriod": {"value": 30, "unit": "DAY"}, "returnShippingCostPayer": "BUYER",
                "refundMethod": "MONEY_BACK"}
    return {**base, "name": f"{POLICY_PREFIX} no returns", "returnsAccepted": False}

def setup(c, returns, zip_code):
    try:
        c.call("POST", "/sell/account/v1/program/opt_in", {"programType": "SELLING_POLICY_MANAGEMENT"}, ok=(200, 204, 409))
    except EbayError as e:
        if "already" not in str(e).lower(): raise
    ids = {}
    offered = shipping_services(c)
    print("eBay USPS calculated services (best first):", offered or "none found", flush=True)
    services = list(dict.fromkeys(offered + SERVICE_FALLBACKS))
    for kind, (path, key, idkey) in POLICY_KINDS.items():
        _, have = c.call("GET", f"{path}?marketplace_id=EBAY_US")
        tries = services if kind == "fulfillment" else [None]
        for n, service in enumerate(tries):
            body = policy_body(kind, returns, service)
            mine = [p for p in (have or {}).get(key, []) if p.get("name") == body["name"]]
            try:
                if mine:             # already set up: reuse it as is
                    pid = mine[0][idkey]
                    if kind == "fulfillment":
                        opts = mine[0].get("shippingOptions") or [{}]
                        service = ((opts[0].get("shippingServices") or [{}])[0]).get("shippingServiceCode", service)
                else:
                    _, made = c.call("POST", path, body)
                    pid = made[idkey]
                break
            except EbayError as e:   # a shipping code eBay won't take: try the next one
                if kind != "fulfillment" or n == len(tries) - 1 or "validation" not in str(e).lower():
                    raise
        ids[kind] = pid
        if kind == "fulfillment": ids["service"] = service
    loc = {"location": {"address": {"postalCode": zip_code, "country": "US"}},
           "locationTypes": ["WAREHOUSE"], "name": "Bucket Watch ship-from", "merchantLocationStatus": "ENABLED"}
    try:
        c.call("POST", f"/sell/inventory/v1/location/{LOCATION_KEY}", loc)
    except EbayError as e:
        if not ({25803, 25804} & err_ids(e)) and "exist" not in str(e).lower():
            raise
        try:   # already there: keep it current if eBay allows the change
            c.call("POST", f"/sell/inventory/v1/location/{LOCATION_KEY}/update_location_details",
                   {"location": loc["location"], "name": loc["name"]})
        except EbayError:
            pass
    return ids

def best_category(app, q):
    """Most common leaf category among live listings for this bucket."""
    _, d = app.call("GET", "/buy/browse/v1/item_summary/search?" + urllib.parse.urlencode({"q": q, "limit": 50}))
    cats = Counter(cid for it in (d or {}).get("itemSummaries", []) for cid in (it.get("leafCategoryIds") or [])[:1])
    if cats:
        return cats.most_common(1)[0][0]
    _, s = app.call("GET", "/commerce/taxonomy/v1/category_tree/0/get_category_suggestions?" + urllib.parse.urlencode({"q": "popcorn bucket"}))
    sug = (s or {}).get("categorySuggestions") or []
    if not sug:
        raise EbayError("eBay suggested no category for this bucket. Try again in a few minutes.")
    return sug[0]["category"]["categoryId"]

# ---------- listings ----------
def desc_of(L):
    if L.get("description"):   # written on the page: plain text -> simple HTML paragraphs
        import html
        return "".join(f"<p>{html.escape(p.strip())}</p>" for p in L["description"].split("\n") if p.strip())
    return DESC.format(name=L["name"], store=L["store"])

def inventory_item(L, qty, weight_oz, dims, photos):
    item = {"availability": {"shipToLocationAvailability": {"quantity": qty}},
            "condition": "NEW",
            "product": {"title": L["title"][:80], "description": desc_of(L),
                        "aspects": {**BASE_ASPECTS, **L["aspects"]}},
            "packageWeightAndSize": {"weight": {"value": weight_oz, "unit": "OUNCE"},
                                     "dimensions": {"length": dims[0], "width": dims[1], "height": dims[2], "unit": "INCH"}}}
    if photos:
        item["product"]["imageUrls"] = photos
    return item

def offer_body(L, price, qty, category, ids):
    return {"sku": L["sku"], "marketplaceId": "EBAY_US", "format": "FIXED_PRICE",
            "availableQuantity": qty, "categoryId": category,
            "listingDescription": desc_of(L),
            "listingPolicies": {"fulfillmentPolicyId": ids["fulfillment"], "paymentPolicyId": ids["payment"],
                                "returnPolicyId": ids["return"], "bestOfferTerms": {"bestOfferEnabled": True}},
            "pricingSummary": {"price": {"value": f"{price:.2f}", "currency": "USD"}},
            "merchantLocationKey": LOCATION_KEY}

def find_offer(c, sku):
    _, d = c.call("GET", "/sell/inventory/v1/offer?" + urllib.parse.urlencode({"sku": sku, "marketplace_id": "EBAY_US"}), ok=(200, 404))
    offers = (d or {}).get("offers") or []
    return offers[0] if offers else None

def upsert(c, L, st, price, qty, weight_oz, dims, photos):
    c.call("PUT", f"/sell/inventory/v1/inventory_item/{L['sku']}", inventory_item(L, qty, weight_oz, dims, photos))
    body = offer_body(L, price, qty, st["category"][L["sku"]], st["policies"])
    have = find_offer(c, L["sku"])
    if have:
        c.call("PUT", f"/sell/inventory/v1/offer/{have['offerId']}", body)
        return have["offerId"], (have.get("listing") or {}).get("listingId")
    _, made = c.call("POST", "/sell/inventory/v1/offer", body)
    return made["offerId"], None

def load_state():
    try: return json.load(open(OUT))
    except Exception: return {"items": {}}

def save(st, action, ok, message):
    st["updated"] = datetime.now(timezone.utc).isoformat(timespec="minutes")
    st["last"] = {"action": action, "ok": ok, "message": message, "at": st["updated"]}
    json.dump(st, open(OUT, "w"), indent=1)
    print(("" if ok else "::error::") + message, file=sys.stderr if not ok else sys.stdout)

def main():
    action = os.environ.get("BW_ACTION", "")
    payload = json.loads(os.environ.get("BW_PAYLOAD") or "{}")
    st = load_state()
    st.setdefault("items", {})
    try:
        c = Client(user_token(os.environ["EBAY_CODE"].strip()))
        if action == "prepare":
            zip_code = os.environ.get("SHIP_ZIP", "").strip()
            if not zip_code:
                raise EbayError("Add your ship-from ZIP code as the repository secret SHIP_ZIP first.")
            st["policies"] = setup(c, os.environ.get("RETURNS", "none").strip(), zip_code)
            app = Client(app_token())
            st["category"] = {L["sku"]: best_category(app, L["q"]) for L in LISTINGS}
            for L in (x for x in LISTINGS if x["sku"] in PREPARE):
                cur = st["items"].get(L["sku"], {})
                if cur.get("status") == "live":
                    continue     # don't touch a live listing from "prepare"
                have = find_offer(c, L["sku"])
                if have and have.get("status") == "PUBLISHED":
                    # live on eBay even though sell.json missed it (e.g. a run cut off after publishing):
                    # record it, and don't overwrite its photos, price or quantity
                    lid = (have.get("listing") or {}).get("listingId")
                    st["items"][L["sku"]] = {**cur, "sku": L["sku"], "name": L["name"], "title": cur.get("title") or L["title"],
                                             "price": cur.get("price") or L["price"], "qty": cur.get("qty") or 1,
                                             "status": "live", "offerId": have.get("offerId"), "listingId": lid,
                                             **({"url": f"https://www.ebay.com/itm/{lid}"} if lid else {})}
                    continue
                offer_id, _ = upsert(c, L, st, L["price"], 1, DEFAULT_BOX["weight_oz"], DEFAULT_BOX["dims"], None)
                st["items"][L["sku"]] = {"sku": L["sku"], "name": L["name"], "title": L["title"], "price": L["price"],
                                         "qty": 1, "status": "draft", "offerId": offer_id, **DEFAULT_BOX}
            save(st, action, True, "Listings are ready. Add photos and publish each one when you have it.")
        elif action == "publish":
            sku = payload.get("sku")
            L = next((x for x in LISTINGS if x["sku"] == sku), None)
            if not L or not st.get("policies"):
                raise EbayError("Prepare the listings first.")
            cur0 = st["items"].get(sku, {})
            title = (payload.get("title") or cur0.get("title") or L["title"]).strip()
            if len(title) > 80:
                raise EbayError(f"The title is {len(title)} characters; eBay allows 80.")
            L = {**L, "title": title, "description": (payload.get("description") or cur0.get("description") or "").strip()}
            st.setdefault("category", {})
            if sku not in st["category"]:
                st["category"][sku] = best_category(Client(app_token()), L["q"])
            photos = [REPO_RAW + urllib.parse.quote(p) for p in payload.get("photos") or []]
            if not photos and not st["items"].get(sku, {}).get("photos"):  # noqa: keeps earlier photos
                raise EbayError("Add at least one photo before publishing.")
            photos = photos or cur0["photos"]
            cur = st["items"].get(sku, {})   # anything left blank keeps its last value
            price = float(payload.get("price") or cur.get("price") or L["price"])
            qty = int(payload.get("qty") or cur.get("qty") or 1)
            weight = float(payload.get("weight_oz") or cur.get("weight_oz") or DEFAULT_BOX["weight_oz"])
            dims = [float(x) for x in (payload.get("dims") or cur.get("dims") or DEFAULT_BOX["dims"])]
            offer_id, listing_id = upsert(c, L, st, price, qty, weight, dims, photos)
            if not listing_id:
                _, pub = c.call("POST", f"/sell/inventory/v1/offer/{offer_id}/publish")
                listing_id = pub["listingId"]
                msg = f"{L['name']} is live on eBay."
            else:
                msg = f"{L['name']} was updated on eBay."
            st["items"][sku] = {"sku": sku, "name": L["name"], "title": L["title"], "description": L["description"], "price": price, "qty": qty,
                                "status": "live", "offerId": offer_id, "listingId": listing_id,
                                "url": f"https://www.ebay.com/itm/{listing_id}", "photos": photos,
                                "weight_oz": weight, "dims": dims}
            save(st, action, True, msg)
        else:
            raise EbayError(f"Unknown action {action!r}.")
    except EbayError as e:
        save(st, action, False, str(e.args[0]))
        sys.exit(1)
    except Exception as e:   # anything unexpected: still save what was done (policies, listings already made)
        save(st, action, False, f"Something went wrong talking to eBay ({type(e).__name__}). Try again; nothing already listed was lost.")
        raise

if __name__ == "__main__":
    main()
