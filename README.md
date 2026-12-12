# Exit Check

**Your bag is getting hard to sell. Exit Check tells you before the chart does.**

Almost every Solana tool tells you whether to *buy* a long-tail token. Hardly any tell you whether you can actually *sell* what you already hold. Exit Check takes a Solana wallet address and, for every small token in it, estimates what selling the whole position right now would really return after price impact across that token's pools, then flags tokens whose liquidity is draining. Riskiest holdings come first.

Built for the Superteam x CoinGecko **Long Tail** hackathon (1 to 15 Dec 2026).

## What it shows, per token

| Field | Meaning |
|---|---|
| Quoted value | amount held x spot price (what wallets and portfolio apps show you) |
| Realistic exit | estimated USD you would receive selling the whole position now |
| Exit gap | 1 minus realistic / quoted, in percent |
| Liquidity | effective token-side depth used for the estimate |
| Pools used | the deepest pools (up to 5), with links to GeckoTerminal |
| Signals | sell pressure, volume drying up, price collapse, very thin liquidity, liquidity drop since your last check, spoofed pools |

## Sample output (real wallets, checked 12 Dec 2026 around 02:08 UTC)

Wallet `3B9aaazTBRTmC9ZWduXbm6txfAv84PVzcL1WYkfHZ5Lx` (a top holder of PENGUIN):

```
Quoted value $139,328 | Realistic exit $80,133 | Exit gap 42.5%
RISK     TOKEN              QUOTED     EXIT NOW     GAP    LIQUIDITY  POOLS
HIGH     GOR              $124,432      $65,858   47.1%     $140,300  meteora $152,740, meteora $123,152, pumpswap $114,779 +2
MEDIUM   PENGUIN            $7,785       $7,331    5.8%     $130,818  pumpswap $127,672, raydium-clmm $97,054, orca $47,556 +2
MEDIUM   gork               $5,643       $5,485    2.8%     $215,073  raydium-clmm $226,245, pumpswap $150,526, meteora $56,121 +2
note: 11 tokens look like spam with spoofed pools (shown as SUSPECT, excluded from totals)
```

Full outputs: `samples/wallet1.txt`, `samples/wallet2.txt`, `samples/wallet3.txt` (plus JSON), edge cases in `samples/edge_cases.txt`, watch mode in `samples/watch_mode.txt`. Screenshots are in `docs/screenshots/` (`web_report_1_top.png`, `web_report_2_scrolled.png` and `web_report_3_notes.png` are the live web view; `home.png` is the web view, `cli_wallet1.png` and `cli_wallet2.png` are CLI reports). `docs/preview_wallet1.html` and `docs/preview_wallet2.html` open the web view pre-filled with the saved sample reports, no key needed.

## Screenshots

Live web view, wallet `3B9aaazTBRTmC9ZWduXbm6txfAv84PVzcL1WYkfHZ5Lx`:

![Web report, top](docs/screenshots/web_report_1_top.png)

![Web report, scrolled to SUSPECT rows](docs/screenshots/web_report_2_scrolled.png)

![Web report, SUSPECT notes](docs/screenshots/web_report_3_notes.png)

CLI report:

![CLI report, wallet 1](docs/screenshots/cli_wallet1.png)

![CLI report, wallet 2](docs/screenshots/cli_wallet2.png)

## How it works

1. **Solana (onchain):** reads every SPL and Token-2022 balance of the wallet with `getTokenAccountsByOwner` on public Solana mainnet RPC (no key needed).
2. **CoinGecko API (onchain / GeckoTerminal data):**
   * `GET /onchain/networks/solana/tokens/multi/{addresses}` batch price, symbol and total pooled value for up to 30 tokens per call.
   * `GET /onchain/networks/solana/tokens/{address}/pools` every pool for a token: reserve_in_usd, token price, DEX, 24h buys and sells, volume.
   * `GET /onchain/networks/solana/pools/{pool}/ohlcv/day` 8 days of daily candles for the deepest pool (volume trend and price trend).
3. Majors and stables (SOL, USDC, USDT, JUP, LSTs) and tokens with more than $5M of pooled liquidity are skipped: exit is not the question there. Dust under $1 is counted, not analysed. Tokens with no aggregate price are priced from their own pools when they have any.
4. Every run appends a small snapshot (pool reserves and exit value per token) to `data/snapshots.jsonl`. The next run compares against it, so "pools down X% since your last check" becomes a real drain signal, and watch mode alerts when exit value falls.

## The method (and why it is an estimate)

Each of the deepest pools (max 5, each with at least $500 of liquidity) is treated as a 50/50 constant-product (x*y=k) pool at the same spot price. With optimal routing across constant-product pools at one price, the order splits in proportion to each pool's token reserve, which is mathematically the same as selling into one merged pool:

```
Q = min( sum(reserve_in_usd_i) / 2 , token total_reserve_in_usd )   # USD depth on the side you sell into
X = Q / price                                                       # token units on the token side
a = amount * (1 - fee)                                              # fee = 0.25% by default
proceeds = Q * a / (X + a)
exit gap = 1 - proceeds / (amount * price)
```

The cap by the token's `total_reserve_in_usd` matters: pools that pair a tiny token with a big asset can report a large reserve that is mostly the other asset. If the pools claim more than 20x the token's own pooled value, the token is marked **SUSPECT** (classic spam airdrop with a fake pool) and kept out of totals.

Risk levels: HIGH when the gap is 10% or more or the score (gap + 10 per signal) is 30 or more; MEDIUM at a 2% gap or score 15; NO EXIT when no pool has real liquidity.

## Limitations (read these)

* **Not a swap quote.** Real aggregators (Jupiter) route across more venues and multiple hops; concentrated-liquidity pools (Raydium CLMM, Orca Whirlpools, Meteora DLMM) can be deeper near the current price or much thinner once the price leaves the active range. Pump.fun bonding curves are not constant product. Treat the gap as an order-of-magnitude warning, not a price.
* **Fee is assumed** (0.25%, set `EXIT_CHECK_FEE`). Real pool fees range from 0.01% to over 1%.
* **No historical reserves.** The API gives current reserves, plus price and volume history, but not reserve history. Liquidity drain over time therefore comes from (a) Exit Check's own snapshots between runs and (b) volume and price trends plus 24h sell pressure from the API. The first run on a wallet has no snapshot to compare with.
* Volume and sell pressure are read from the deepest pool only, to keep API calls low.
* Only the 25 largest long-tail positions are analysed by default (`--max`).
* Public Solana RPC is rate limited; set `SOLANA_RPC_URL` to your own endpoint if you hit limits.

## Setup

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then put your CoinGecko API key in .env (never commit it)
```

## Run

```bash
# CLI, riskiest first
python exit_check.py <SOLANA_WALLET>
python exit_check.py <SOLANA_WALLET> --json report.json --max 40 --min-value 5

# Watch mode: re-check every 10 minutes, alert when a token's exit value drops more than 10%
python exit_check.py <SOLANA_WALLET> --watch 600 --alert-drop 10

# Web view
uvicorn app:app --port 8000
# open http://127.0.0.1:8000  (or http://127.0.0.1:8000/?wallet=<SOLANA_WALLET>)

# Tests (offline math + input validation)
python tests/test_edge_cases.py
```

## How CoinGecko API is used

CoinGecko onchain data is the core of the product: token prices and pooled value (tokens/multi), the full pool list per token with reserves, DEX, buys, sells and volume (tokens/{address}/pools), and daily OHLCV for trend signals (pools/{pool}/ohlcv/day). Every number on screen comes from those endpoints or from math on them. Attribution ("On-chain data provided by GeckoTerminal, powered by CoinGecko API") is shown under every report.

## How Solana is used

Exit Check reads a wallet's real onchain token balances (SPL and Token-2022) from Solana mainnet RPC, and every liquidity number comes from Solana DEX pools (Raydium, Orca, Meteora, PumpSwap, Pump.fun and others).

## Track fit

Recommended: **Trading and Financial Markets.** That track asks for "risk dashboards" and tools that help traders "manage positions", and its judging lens is "are the numbers right, and is the risk handled?", which is exactly what Exit Check does. Alternative: **Consumer Apps** (wallet companion, plain-language answer). AI Agents is a weaker fit unless an autonomous agent is added on top.

## Built during the hackathon

Everything in this repo was written from scratch in December 2026 for Long Tail.
