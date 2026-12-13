# Bucket Watch

Tracks collectible movie-theater popcorn buckets: which ones are worth flipping on eBay, when they go on sale, and the closest theater to work (Hewlett, NY) for opening night.

- `index.html` – the page (served by GitHub Pages, embedded in Google Sites)
- `data.json` – live resale data the page reads (eBay asks vs. confirmed "X sold", watchers, Google Trends)
- `tracker.py` – pulls listings and sales from eBay's free official API (plus Google Trends through SerpApi) and estimates profit per bucket after eBay fees
- `.github/workflows/update-data.yml` – runs the tracker every morning and commits `data.json`

## One-time setup

1. **Add your keys** – repo **Settings → Secrets and variables → Actions → New repository secret**:
   - `EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET` – the Production App ID and Cert ID from https://developer.ebay.com/my/keys (free, 5,000 calls a day).
   - `SERPAPI_KEY` – optional, only for the Google Trends charts (1 search a run). From https://serpapi.com/manage-api-key.
2. **Turn on GitHub Pages** – **Settings → Pages → Build and deployment → Source: Deploy from a branch**, branch `main`, folder `/ (root)`, Save. After a minute the page is live at `https://<your-username>.github.io/<repo-name>/`.
3. **Test the daily update** – **Actions → Update resale data → Run workflow**. It takes about 2 minutes and commits a fresh `data.json`.

## Put it on your Google Site

1. Open your site in Google Sites and go to the page you want.
2. On the right, under **Insert**, click **Embed** → **By URL**.
3. Paste `https://<your-username>.github.io/<repo-name>/` and choose **Whole page**. Click **Insert**.
4. Drag the embed's corner to make it full width and tall (about 2000 px). Click **Publish**.

The embed updates on its own every day because it shows the live GitHub Pages page.

## Run it yourself

```bash
EBAY_CLIENT_ID=... EBAY_CLIENT_SECRET=... SERPAPI_KEY=... python3 tracker.py data.json
```

With the eBay keys, each run uses at most a few hundred eBay API calls (the free limit is 5,000 a day) and 1 SerpApi search for Trends, so it runs every day at 11:47 UTC (6:47 AM New York time in winter) and Refresh can be tapped freely. Without eBay keys it falls back to SerpApi for everything (about 8 searches a run) and only runs on Mondays and Thursdays. If a service runs out of searches, the run stops and the page keeps the last good data.

**Phase-out:** a bucket stops being tracked once it has been on sale more than 21 days and its last check said Skip. The page also hides a movie once it has been out 3+ weeks and none of its buckets is Buy or Maybe.

## How profit is estimated

- If a bucket has 3 or more confirmed sales on eBay ("X sold" on listings), the sell price is the sales-weighted average of those.
- Otherwise it is 80% of the median asking price, marked **low confidence**.
- Profit = sell price − eBay's 13.25% fee (on price + shipping) − $0.40 order fee − theater price. Buyer pays shipping.
- Theater prices for buckets that haven't been announced are estimates in `ITEMS` at the top of `tracker.py`.
