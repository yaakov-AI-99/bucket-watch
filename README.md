# Bucket Watch

Live page: https://yaakov-ai-99.github.io/bucket-watch/

- `index.html` – the main page: what to do now, buckets in theaters (price with tax, online stock, eBay sale price, profit), what's coming up, past resale results and tips.
- `tools.html` – Selling tools: profit per bucket with "I paid" editing, bucket news, Sell on eBay, and every live eBay listing.
- `movies.json` – the facts: movies, buckets, store prices, online stock, store links, watch list. A scheduled Claude check updates it 3 times a day (5:23 AM, 1:23 PM, 7:23 PM New York time).
- `tracker.py` – eBay prices (free eBay API) and bucket news headlines (1 SerpApi search); writes `data.json`. Runs when you tap Refresh, and by itself when you open the page and prices are over 4 hours old (at most once every 3 hours per browser, so a failing search can't use up the eBay quota; headlines at most every 12 hours).
- `paid.json` – what you actually paid per bucket (set on the Selling tools page).

## One-time setup

1. **Add your keys** – repo **Settings → Secrets and variables → Actions → New repository secret**:
   - `EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET` – the Production App ID and Cert ID from https://developer.ebay.com/my/keys (free, 5,000 calls a day).
   - `SERPAPI_KEY` – optional, only for the bucket news headlines (1 search a run). From https://serpapi.com/manage-api-key.
2. **Turn on GitHub Pages** – **Settings → Pages → Build and deployment → Source: Deploy from a branch**, branch `main`, folder `/ (root)`, Save. After a minute the page is live at `https://<your-username>.github.io/<repo-name>/`.
3. **Test an update** – **Actions → Update resale data → Run workflow**. It takes about 2 minutes and commits a fresh `data.json`.

## Put it on your Google Site

1. Open your site in Google Sites and go to the page you want.
2. On the right, under **Insert**, click **Embed** → **By URL**.
3. Paste `https://<your-username>.github.io/<repo-name>/` and choose **Whole page**. Click **Insert**.
4. Drag the embed's corner to make it full width and tall (about 2000 px). Click **Publish**.

The button always opens the live GitHub Pages page, so it shows the latest saved prices.

## Run it yourself

```bash
EBAY_CLIENT_ID=... EBAY_CLIENT_SECRET=... SERPAPI_KEY=... python3 tracker.py data.json
```

Searches run **only when you tap Refresh** on the page (or **Run workflow** in the Actions tab). There is no automatic schedule. With the eBay keys, each run uses at most a few hundred eBay API calls (the free limit is 5,000 a day) and 1 SerpApi search for the bucket news headlines. Without eBay keys it uses SerpApi for everything, about 8 searches a run. If a service runs out of searches, the run stops and the page keeps the last good data.

**Phase-out:** a bucket stops being tracked once it has been on sale more than 21 days and its last 2 checks with real eBay data said Skip. A failed or empty search never counts (the last good numbers are kept), and a bucket you have live or as a draft on eBay is never phased out. The page also hides a movie once it has been out 3+ weeks and none of its buckets is Buy or Maybe (in stock at a good profit, or worth reselling on eBay).

## How profit is estimated

- If a bucket has 3 or more confirmed sales on eBay ("X sold" on listings), the sell price is the sales-weighted average of those.
- Otherwise it is 80% of the median asking price, marked **low confidence**.
- Profit = sell price − eBay's 13.25% fee (on price + shipping) − $0.40 order fee − theater price. Buyer pays shipping (eBay searches use the `SHIP_ZIP` secret, or Hewlett's ZIP, so calculated shipping shows up; $12 is assumed when no listing shows any).
- **Buy** = $30+ profit (not on low confidence), **Maybe** = $15+, otherwise **Skip**. Both pages and the tracker use the same thresholds.
- Listings are matched as whole words, and cups, bundles, combos and tumblers are left out so they don't skew a bucket's price.
- Theater prices for buckets that haven't been announced are estimates in `ITEMS` at the top of `tracker.py`.

## Sell on eBay

The page's **Sell on eBay** section creates listings in your own eBay account through eBay's Sell APIs (`sell.py`, run by `.github/workflows/ebay-sell.yml`).

- Each action starts with an eBay sign-in. eBay returns a one-time code (works once, expires in 5 minutes) that the workflow uses right away. No eBay user token is ever stored.
- **Prepare** sets up the selling policies (USPS Ground Advantage calculated shipping, 1-day handling, immediate payment, returns per the `RETURNS` variable) and your ship-from location, then creates an unpublished listing for each bucket in `LISTINGS`.
- **Publish** uploads your photos into `photos/` (resized and stripped of location data in the browser), then publishes the listing, or updates it if it's already live.
- Needs: repository secret `SHIP_ZIP` (ship-from ZIP, kept private), optional repository variable `RETURNS` (`none` or `30`, default `none`), and the GitHub key's **Contents: Read and write** permission for photo uploads.
- Any tracked bucket can be listed. The page pre-fills the title (80-character limit) and description, suggests a price from the market data (just under the average real sale, or 5% under the typical ask), and shows your profit as you type.
- `sell.json` holds listing status (no personal data).

## Real cost and profit

Profit is the expected sale price minus eBay's fee (13.25% of item + shipping, plus $0.40), minus your cost. Your cost is what you paid (set it on the page with "I paid a different price"; it's saved to `paid.json` and the tracker uses it too), or otherwise the theater's list price plus 8.625% Nassau sales tax.

On the main page, buy advice ("What to do now" and each bucket's row) always uses what buying one *now* costs: the store price plus tax, plus about $10 shipping from an online-only store. What you already paid is used for your own eBay listings.

## eBay market

The bottom of the page lists every matching eBay listing from the last price search for each bucket (price, shipping, units sold, auction or Buy It Now), with a summary table across all buckets. eBay's API doesn't give prices of finished one-off sales, so each bucket also links to eBay's sold listings.
