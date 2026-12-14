# Stock screener

Scans US-listed companies **outside the S&P 500** and keeps only the ones that clear six questions:

| # | Your question | How the bot answers it | Code |
|---|---|---|---|
| 1 | Can you explain how it makes money? | Claude reads the company's business description and either explains who pays the company, for what, and how it earns a profit, or says it can't. "Can't" means the company is dropped. | `narrative.py` |
| 2 | Are revenue and profit growing? | Revenue grew at least 5%/yr over the last 3+ fiscal years, grew in the latest year, and the latest quarter isn't shrinking. Net income is positive, higher than at the start of the window, and grew in the latest year. | `criteria.check_growth` |
| 3 | Does it have a lot of debt? | Net debt / EBITDA is at most 3x (net cash always passes) and interest coverage (EBIT / interest) is at least 4x. | `criteria.check_leverage` |
| 4 | Is the price high vs earnings or peers? | Trailing P/E is positive and at most 25, **and** no higher than the median P/E of its industry peers (needs 5+ peers; falls back to sector). | `criteria.check_valuation` |
| 5 | What would have to go wrong for you to sell? | Two parts: measurable tripwires built from the company's own numbers (e.g. "net debt/EBITDA above 4x, now 1.9x"), plus 3 to 5 business-specific triggers from Claude. A company needs at least two specific triggers to make the list. | `criteria.build_tripwires`, `narrative.py` |
| 6 | Not in the S&P 500 | The S&P 500 list is downloaded first and those tickers are dropped before anything else happens. If the list can't be loaded the run **stops** rather than quietly including them. | `universe.py` |

Cheap checks run first, so statements are only downloaded for companies that already look reasonable, and Claude is only called for companies that pass every number.

## Run it

Needs Python 3.11+.

```bash
cd stock-screener
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...                    # PowerShell: $env:ANTHROPIC_API_KEY="sk-ant-..."

python -m screener --limit 100        # trial run on the first 100 tickers - do this first
python -m screener                    # the whole US market (slow the first time; downloads are cached)
```

Other useful forms:

```bash
python -m screener --tickers ROKU,ETSY,CROX --no-llm     # specific names, numbers only (no API key needed)
python -m screener --config my_thresholds.toml           # your own cut-offs (copy thresholds.example.toml)
python -m screener --sp500-file sp500.csv                # if the S&P 500 download is blocked on your network
python -m screener --refresh                             # ignore cached downloads
```

## What you get (in `./out`)

- `report.html` - the readable version: a funnel (how many companies survived each question), then one card per company that answers all six questions in your order.
- `results.csv` - every company that got far enough to be judged, with its numbers and which checks it failed. Opens in Excel or Google Sheets.
- `shortlist.json` - full detail for the shortlist, if you want to feed it into something else.

## A web page that updates every Thursday (GitHub)

`.github/workflows/weekly-screen.yml` re-runs the screen every Thursday at about 6:17 AM Chicago time on GitHub's servers and publishes the report to a fixed address, so you can just bookmark it. Setup is all in the browser:

1. **Create a repository.** Sign in at github.com (free account), click **New repository**, name it `stock-screener`, choose **Public**, and click Create. (GitHub's free Pages hosting needs a public repository, so anyone with the link can open the page. It asks search engines not to list it.)
2. **Upload the files.** On the new repository page click **uploading an existing file** and drag in everything *inside* the unzipped `stock-screener` folder. Click **Commit changes**.
3. **Add the workflow.** If the `.github` folder didn't come along (it's hidden on a Mac, and the folder drag often skips it), click **Add file > Create new file**, type `.github/workflows/weekly-screen.yml` as the name (typing the slashes creates the folders), paste in the contents of `weekly-screen.yml`, and commit.
4. **Add your API key as a secret.** **Settings > Secrets and variables > Actions > New repository secret.** Name: `ANTHROPIC_API_KEY`. Value: your key. GitHub keeps it hidden; it never appears on the page.
5. **Turn on Pages.** **Settings > Pages > Build and deployment > Source: GitHub Actions.**
6. **Run it once now.** **Actions** tab > **Weekly screen** > **Run workflow**. The first full-market run is slow. When it turns green your page is at `https://YOUR-USERNAME.github.io/stock-screener/`. Bookmark it.

After that it refreshes itself every Thursday morning. The date at the top of the page tells you when it last ran.

If a run fails (Yahoo throttling, a missing secret), the previous week's page stays up and the failure shows in the Actions tab. GitHub pauses scheduled workflows in public repositories after 60 days without activity, so the last step of each run re-enables the schedule to prevent that.

## Tuning

Every cut-off is in `thresholds.example.toml` (copy it, edit, pass with `--config`). If nothing passes, the usual culprits are the 25x P/E ceiling, the "no pricier than the peer median" rule, and the 5% growth floor. Try `max_pe_vs_peer_median = 1.2` first.

## Things to know

- **Not yet run against live data.** The tests (`python -m pytest`) use synthetic companies, a fake data provider and a stub Claude client, and they cover every rule, the S&P exclusion, the report and the command line. The environment I built this in couldn't reach Yahoo, Nasdaq or Wikipedia, so the first real run is the real test. Start with `--limit 100`, and if Yahoo has renamed a field the fix is in the two small parsing functions at the top of `data.py`.
- **Yahoo data is unofficial.** It comes through the `yfinance` library, which can break or be rate-limited. Keep `--workers` modest (default 6). Failed downloads are counted and retried on the next run.
- **Peers are other non-S&P 500 companies** in the same industry among the ones being screened, not the big index members.
- **Banks, insurers and brokers are skipped** by default (`exclude_sectors`) because "debt" and "profit" mean something different for them. REITs and utilities carry a lot of debt by design and will mostly fail question 3.
- **"Total debt" includes lease obligations**, and P/E is trailing and unadjusted for one-offs.
- **Claude sees only Yahoo's short business description and the screener's numbers.** It is told to say "can't explain" instead of guessing, but it can't verify the description. Treat its answers as a first read, not a substitute for the company's 10-K.
- **This is a filter, not advice.** It never places trades and doesn't tell you what to buy.

## Ideas for later

Pull the business description from the 10-K (SEC EDGAR) for a better answer to question 1; write results to a Google Sheet; run it on a weekly schedule and flag companies that newly pass or newly fail.
