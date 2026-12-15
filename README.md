# CartCheck

[![CI](https://github.com/Dhruvdubey17/CartCheck/actions/workflows/ci.yml/badge.svg)](https://github.com/Dhruvdubey17/CartCheck/actions/workflows/ci.yml)

CartCheck reads your grocery receipts and tells you what you'll run out of this week and the cheapest way to buy it at the stores near you.

<!-- Demo GIF: docs/demo.gif goes here. -->

## Install and run

You need [uv](https://docs.astral.sh/uv/). Reading receipts (`add`, and uploads on the web page) also needs macOS, for Apple Vision, and [Ollama](https://ollama.com) running with the `qwen3:4b` model. Everything else runs on any OS.

```
uv python install 3.15
uv sync
ollama pull qwen3:4b
mkdir -p data && cp config.example.toml data/config.toml
```

Edit `data/config.toml`: one `[[people]]` entry per person (name, shop day, subscriptions, what an hour of their time is worth), plus the stores and delivery subscriptions. The example has the branches nearest Northeastern. `data/` is in `.gitignore`, so none of it is ever committed.

```
uv run cartcheck fetch                       # download the public data into data/public.duckdb
uv run cartcheck add alex r1.jpg r2.jpg      # read receipts, print what was read, save the ones that add up
uv run cartcheck needs alex                  # this week's list, with run-out dates and 80% ranges
uv run cartcheck have alex eggs              # "still have some": pushes that item's run-out later
uv run cartcheck plan alex --max-stops 2     # what to buy where, and what one more stop would save
uv run cartcheck backtest                    # rerun the public backtests into results/
uv run cartcheck readme                      # rewrite the results table below from results/
uv run cartcheck serve                       # the web page, for friends on the same Wi-Fi
```

`needs`, `have` and `plan` take `--on YYYY-MM-DD` to ask about another day. `needs` and `plan` wait until a person has enough saved receipts, and say how many more to add. `cartcheck backtest reading` and `cartcheck backtest savings` measure reading and savings on the receipts in `data/`. Exit codes: 0 done, 1 nothing to buy this week, 2 an error, printed as one sentence saying what to do.

Tests: `uv run pytest`. Two opt-in markers check the real thing on a Mac: `uv run pytest -m real_ocr` (Apple Vision on a drawn receipt) and `uv run pytest -m real_model` (the local model through Ollama).

### The web page

`cartcheck serve` answers on this Mac's address, port 8000 by default, one request at a time. Give each `[[people]]` entry a `key` (the config shows how to make one). On start it prints one link per person, `http://<this Mac>:8000/#person=<name>&key=<key>`. Anyone with a link sees that person's list and plan, so send each person only their own. It won't start while a key is missing, weak, the example's, or shared by two people.

The page shows this week's plan, what's running low (with "Still have some"), and receipt uploads. The built page is in `src/cartcheck/static/`, so serving it needs no Node. Its source is in `web/` (React, Vite, TypeScript). To change it, run `cd web && npm ci && npm run build`. `npm test` runs its tests.

## Results

`cartcheck readme` writes this table from the files in `results/`, and `cartcheck backtest` writes those files with the data counts, the commit and the date. The run-out, price and plan rows are backtests on public dunnhumby data. The reading and savings rows come from synthetic receipts.

<!-- results:start -->
| Measure | Result | Simple rule | Count | Data | From |
| --- | --- | --- | --- | --- | --- |
| Run-out date, mean absolute error | 33.5 days | same as the last gap: 45.5 days; the person's average gap: 40.5 days | 24,894 held-out gaps, 2,047 households, 61 items | dunnhumby households (public data) | `results/cycles.json` (39d19dc, 2026-12-13) |
| Run-out 80% range, share that held | 86.8% | should hold 80% | 24,894 held-out gaps, 2,047 households, 61 items | dunnhumby households (public data) | `results/cycles.json` (39d19dc, 2026-12-13) |
| Next regular price, mean absolute percentage error | 10.25% | same as last seen: 12.78% | 60,902 held-out regular prices, 1,818 products, 160 stores, 60 items | dunnhumby households (public data) | `results/prices.json` (39d19dc, 2026-12-13) |
| Price 80% range, share that held | 90.4% | should hold 80% | 60,902 held-out regular prices, 1,818 products, 160 stores, 60 items | dunnhumby households (public data) | `results/prices.json` (39d19dc, 2026-12-13) |
| Plan against the cheapest single store, time counted (negative is cheaper) | mean -1.0%, median +0.0% | the cheapest single store | 125 of 266 households got a plan; 141 stopped on an item with no price | pipeline check on dunnhumby households, not a savings claim | `results/plan.json` (39d19dc, 2026-12-13) |
| Receipts whose total checked out | 49 of 60 receipts (81.7%) | no simple rule | 60 receipt images | synthetic receipts made without knowledge of the parser, not real receipts | `results/reading.json` (e120f3c, 2026-12-12) |
| Lines read right (precision, recall) | 0.957, 0.962 | no simple rule | 776 right of 811 read and 807 printed | synthetic receipts made without knowledge of the parser, not real receipts | `results/reading.json` (e120f3c, 2026-12-12) |
| Saved lines matched to the right staple | 77.0% | no simple rule | 612 saved lines | synthetic receipts made without knowledge of the parser, not real receipts | `results/reading.json` (e120f3c, 2026-12-12) |
| Card-like numbers in saved lines | 0 | no simple rule | 49 saved receipts | synthetic receipts made without knowledge of the parser, not real receipts | `results/reading.json` (e120f3c, 2026-12-12) |
| Savings against the cheapest single store, time counted | mean 0.0% cheaper, median 0.0% cheaper; groceries alone: mean 0.0% cheaper, median 0.0% cheaper | the cheapest single store | 3 of 4 people had 10 receipts that checked out; 13 of 13 baskets got a plan; 28 items no store had a price for left out of 11 baskets | synthetic receipts, not real baskets | `results/savings.json` (39d19dc, 2026-12-13) |
<!-- results:end -->

## How it works

```
receipt image -> read_text (Apple Vision) -> parse_receipt (local model, JSON schema) -> check_total
             -> match_items (catalog, cached by chain and name) -> save (DuckDB)
saved purchases of one person -> cycles (when each staple runs out) -> needs (this week's list)
saved purchases of everyone + BLS average prices -> prices (today's price per store, with a range)
needs + prices + config (stores, subscriptions, time per stop) -> plan (what to buy where)
```

One module per stage, in `src/cartcheck/`. The staples are listed in `catalog.toml`, each with a unit, a shelf life, and the public data's product types that count as it.

Reading (`read.py`, `match.py`). Apple Vision reads the photo. The text is straightened and grouped into the rows printed on the receipt. Code then joins each count or weight row (the "2 @" and "lb @" rows) to the item above it and takes each savings row off the price above it, so the model only has to copy prices. `qwen3:4b` turns the text into JSON that must fit a strict schema: whole cents, no field for card or loyalty numbers. The lines and tax must match the printed total to within rounding, or the receipt isn't saved and `add` prints the lines and the gap. Each new (chain, name) pair is matched to a catalog staple once by the model, whose answer must be a catalog id or `other`, and cached.

Run-out (`cycles.py`). Use is measured in days per pack: the gap between two purchases divided by the packs bought at the first. Days per pack follows a gamma distribution with a shape per item and a rate that has a gamma prior. Both come from everyone's purchases of that item, by method of moments. The update is conjugate, so the next pack's length is a beta prime distribution and its median and 80% range are exact. With few purchases the estimate leans on the population and with many it leans on the person, which is partial pooling. "Still have some" on day t conditions the prediction on the pack lasting past t, so it can only push the date later. An item is on this week's list when its median run-out falls before the shop after next, in enough packs to reach that shop, capped by its shelf life.

Prices (`prices.py`). Each (item, branch) pair has a local level model in log unit price: the level drifts as a random walk and each receipt is a noisy look at it. A one-dimensional Kalman filter in NumPy gives today's estimate and an 80% range that widens with the days since the price was last seen. The drift and noise variances are fit per item by maximum likelihood, pooled across branches, on the public data. Sale prices stay out of the level. An item never seen at a branch falls back, in order, to the same chain's other branches, then the store's price index times the item's average across stores, then the store's index times the BLS U.S. average. Every printed price says which source it came from and how old it is.

Plan (`plan.py`). An integer program in PuLP, solved by CBC. Each needed item is bought once, in person or by delivery, from a store that has a price for it. The cost is the items (with any delivery markup), plus the person's time for each store visited, plus delivery fees, which are waived only when the order clears the subscription's minimum. `--max-stops` caps visits plus deliveries. The plan solves for one stop more than the cap, to say what that stop would save, and compares against the cheapest single store on the same estimates.

## Design decisions

- Run-out: a conjugate gamma model with a beta prime prediction, chosen over a fitted machine learning model because a person with one purchase still gets the population's answer, the 80% range comes out exact in a few lines of SciPy, and every step can be checked by hand.
- Prices: a local level Kalman filter in log price. Receipts see a store's price only now and then, and the filter gives a range that grows with the time since. Working in logs makes a change a percentage, so cheap and expensive items share one model. The last price seen is the simple rule it's measured against in Results.
- Plan: an integer program. Picking the cheapest store for each item can't weigh the time a visit costs or a delivery fee that depends on the order total, because those are yes-or-no choices across the whole order.
- Savings: the plan is compared with the cheapest single store counting the person's time, since that's what the plan minimizes. A plan can spend a little more on groceries to skip a long trip, so the groceries-only figure is shown next to it.
- Reading: a local model behind a strict schema and a total check, so receipt photos stay on the Mac. The model is often wrong, so its output is treated as untrusted: anything off the schema is rejected, card-like numbers are dropped, and a receipt whose lines don't add up isn't saved. It also took unit prices for line totals and skipped savings rows, so that arithmetic happens in code before the model sees the text.
- Storage: DuckDB, one file with no server. The public data loads into the same table shapes as the receipts, so one query serves both. Money is whole cents everywhere.
- Price fallbacks: an item never seen at a branch still gets a price from the most specific source available, and the plan prints which one, so a plan can cover stores nobody has shopped at yet and still show where each number came from.
- Measuring reading: there were no real receipts yet, so the reading numbers come from synthetic receipt images made without knowledge of the parser, with ground truth for every line. A prompt rewording tuned on a few made-up receipts was reverted. When the first run showed the price column read apart from the names, the fix (straightening and row grouping) had its settings chosen before looking at the scores. The second fix, doing the sums in code, was built while looking at some of the synthetic receipts, so the reading numbers aren't fully held out.
- The web page: Python's own `http.server`, served from the Mac on the local Wi-Fi, with a key per person and no accounts or hosting. It added no Python dependency.

## Data sources and credits

- dunnhumby, "The Complete Journey": grocery purchases by one US retailer's loyalty-card households, from the [completejourney](https://github.com/bradleyboehmke/completejourney) R package's data files (CC0). Used for the population priors, the price noise, and the backtests.
- U.S. Bureau of Labor Statistics [average retail prices](https://www.bls.gov/cpi/data.htm), U.S. city average series, through the [public API](https://www.bls.gov/developers/). Used as the last price fallback.
- `cartcheck fetch` downloads both into `data/`. The data files never go in git.
- The page's fonts, [Public Sans](https://github.com/uswds/public-sans) and [Courier Prime](https://github.com/quoteunquoteapps/CourierPrime), are under the SIL Open Font License. Their license files ship next to them in `src/cartcheck/static/`.

## Privacy

- Everything stays on the Mac that runs CartCheck, in `data/`. Nothing leaves it except the public data downloads in `fetch` and the web page's answers to each person's own link.
- From a receipt, CartCheck saves the chain, branch, date and total, and per line the name as printed, quantity, size, price and whether it was on sale. The raw OCR text is never saved. Card digits, auth codes and loyalty numbers have no field in the schema, and any line name with a long run of digits or a masked number is dropped before saving.
- A photo uploaded through the web page is written to a private temporary folder while Vision reads it, then deleted.
- Prices are pooled across everyone's receipts. Purchase histories are not: each person's list and plan come only from their own receipts, and the web page shows them only with that person's key. Whoever runs the server holds everyone's data in `data/` on their Mac.

## Limitations

- Prices come only from receipts and published averages. There's no live store price feed, so a price can be weeks old. The plan always says how old.
- Reading receipts needs a Mac (Apple Vision). Everything else runs anywhere.
- Reading still refuses some receipts (see Results). In the failures looked at, Vision misread a digit in a price or in the total, so the lines didn't add up and nothing wrong was saved. Each receipt is a local model call, which is slow.
- On the synthetic receipts the plan never beat the cheapest single store. The receipts were made with one chain cheapest on nearly everything, and a second stop's time cost more than it saved, so this says nothing yet about real stores.
- Buying is treated as using, so a stock-up stretches the estimate, and an item bought once months ago shows up every week until it's bought again.
- The population prior can outweigh a person's own history: someone who buys an item every week can still be predicted the population's longer gap, so it may not make the list.
- Both 80% ranges held more often than 80% in the backtests (see Results), so they are wider than they claim. On a person's receipts the price ranges are wider still, because the noise is fit on public data that mixes brands and sizes.
- One needed item that no store has a price for stops the whole plan. Some staples can't be priced per catalog unit: chicken thighs and deli turkey have no package size in the public data and no BLS series, bell peppers sell by the each against a price per pound, and ramen sells by the pack. The savings check leaves such items out of both plans instead of stopping.
- The public backtests use one US retailer's loyalty-card households, not Boston students.
- Delivery fees and markups are copied from the providers' pages on a stated date and change without notice. A figure a provider doesn't publish is left at 0 in the example config.
- The web page is plain HTTP. Keys and photos cross the Wi-Fi unencrypted, which may be fine on a home network but not on shared campus Wi-Fi.

## License

MIT. See `LICENSE`.
