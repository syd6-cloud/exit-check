"""Exit Check core: wallet holdings from Solana RPC, liquidity from CoinGecko onchain API.

The API key is read from the COINGECKO_API_KEY environment variable (or a .env file).
It is never printed or logged.
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

try:
    from dotenv import load_dotenv

    load_dotenv()  # local .env (gitignored)
except Exception:  # pragma: no cover
    pass

CG_BASE = os.environ.get("COINGECKO_BASE_URL", "https://pro-api.coingecko.com/api/v3")
SOLANA_RPC = os.environ.get("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
NETWORK = "solana"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"

# Assumed swap fee per pool when estimating proceeds. Real fees vary by DEX (0.01% to 1%+).
DEFAULT_FEE = float(os.environ.get("EXIT_CHECK_FEE", "0.0025"))
# Only the deepest N pools are used for the estimate.
MAX_POOLS = 5
# Pools with less than this much liquidity are ignored (often dead or spoofed).
MIN_POOL_RESERVE_USD = 500.0
# A token is "long tail" when its total onchain liquidity is below this.
# Pools reporting more than this multiple of the token's own pooled value are treated as spoofed.
SPOOF_RATIO = 20.0
LONG_TAIL_RESERVE_USD = float(os.environ.get("EXIT_CHECK_LONG_TAIL_USD", "5000000"))

# Majors and stables we skip: they are not long tail and exit is not the question.
MAJORS = {
    "So11111111111111111111111111111111111111112": "wSOL",
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT",
    "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN": "JUP",
    "J1toso1uCk3RLmjorhTtrVwY9HJ7X8V9yYac6Y7kGCPn": "JitoSOL",
    "mSoLzYCxHdYgdzU16g5QSh3i5K3z3KZK7ytfqcJm7So": "mSOL",
    "bSo13r4TkiE4KumL71LsHTPpL2euBYLFx6h9HP3piy1": "bSOL",
    "jupSoLaHXQiZZTSfEWMTRRgpnyFm8f6sZdosWBjx93v": "JupSOL",
    "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo": "PYUSD",
    "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB": "USD1",
}


class ApiError(Exception):
    pass


_session = requests.Session()


def _cg_key() -> str:
    key = os.environ.get("COINGECKO_API_KEY", "").strip()
    if not key:
        raise ApiError("COINGECKO_API_KEY is not set. Copy .env.example to .env and add your key.")
    return key


def cg_get(path: str, params: dict | None = None, retries: int = 3) -> dict:
    """GET a CoinGecko endpoint. Retries on 429/5xx. Never includes the key in errors."""
    url = CG_BASE + path
    last = ""
    for attempt in range(retries):
        try:
            r = _session.get(url, params=params or {}, headers={"x-cg-pro-api-key": _cg_key(), "accept": "application/json"}, timeout=30)
        except requests.RequestException as e:
            last = f"network error: {type(e).__name__}"
            time.sleep(1.5 * (attempt + 1))
            continue
        if r.status_code == 200:
            return r.json()
        if r.status_code == 404:
            return {"data": None, "_status": 404}
        last = f"CoinGecko API HTTP {r.status_code}" + (" (API key missing, invalid or expired)" if r.status_code in (401, 403) else "")
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(2.0 * (attempt + 1))
            continue
        break
    raise ApiError(last)


def rpc(method: str, params: list, retries: int = 4) -> Any:
    last = ""
    for attempt in range(retries):
        try:
            r = _session.post(SOLANA_RPC, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=40)
            if r.status_code == 200:
                j = r.json()
                if "error" in j:
                    last = f"RPC error: {j['error'].get('message')}"
                    if "Invalid param" in last:
                        break
                else:
                    return j["result"]
            else:
                last = f"RPC HTTP {r.status_code}"
        except requests.RequestException as e:
            last = f"RPC network error: {type(e).__name__}"
        time.sleep(2.0 * (attempt + 1))
    raise ApiError(last)


def is_probably_address(s: str) -> bool:
    alphabet = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")
    return 32 <= len(s) <= 44 and all(c in alphabet for c in s)


def get_wallet_tokens(wallet: str) -> dict[str, float]:
    """Return {mint: ui_amount} for all SPL and Token-2022 balances > 0 (onchain, via Solana RPC)."""
    holdings: dict[str, float] = {}
    for program in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        res = rpc("getTokenAccountsByOwner", [wallet, {"programId": program}, {"encoding": "jsonParsed", "commitment": "confirmed"}])
        for acc in res.get("value", []):
            try:
                info = acc["account"]["data"]["parsed"]["info"]
                amt = info["tokenAmount"]
                ui = float(amt.get("uiAmountString") or amt.get("uiAmount") or 0)
            except (KeyError, TypeError, ValueError):
                continue
            if ui > 0:
                holdings[info["mint"]] = holdings.get(info["mint"], 0.0) + ui
    return holdings


def get_token_prices(mints: list[str]) -> dict[str, dict]:
    """Batch token data (price, total reserve, symbol) via /onchain/networks/solana/tokens/multi."""
    out: dict[str, dict] = {}
    for i in range(0, len(mints), 30):
        chunk = mints[i : i + 30]
        j = cg_get(f"/onchain/networks/{NETWORK}/tokens/multi/{','.join(chunk)}")
        for t in j.get("data") or []:
            a = t.get("attributes", {})
            out[a.get("address")] = a
    return out


def get_token_pools(mint: str) -> list[dict]:
    j = cg_get(f"/onchain/networks/{NETWORK}/tokens/{mint}/pools", {"page": 1})
    return j.get("data") or []


def get_pool_ohlcv_daily(pool: str, days: int = 8) -> list[list[float]]:
    j = cg_get(f"/onchain/networks/{NETWORK}/pools/{pool}/ohlcv/day", {"limit": days, "currency": "usd", "include_empty_intervals": "true"})
    d = j.get("data") or {}
    return (d.get("attributes") or {}).get("ohlcv_list") or []


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def usd(x: float) -> str:
    return "${:,.0f}".format(x) if abs(x) >= 100 else "${:,.2f}".format(x)


def constant_product_exit(amount: float, price_usd: float, pools_reserve_usd: list[float], fee: float = DEFAULT_FEE, depth_cap_usd: float | None = None) -> dict:
    """Estimate USD proceeds of selling 'amount' tokens across constant-product pools.

    Each pool is treated as a 50/50 x*y=k pool holding reserve/2 USD of the token and reserve/2 USD of the
    quote asset, all at the same spot price. With optimal routing across CP pools at one price, the order is split
    in proportion to each pool's token reserve, which is the same as selling into one merged pool:

        Q = sum(reserve_i / 2)       (USD on the quote side)
        X = Q / price                (token units on the token side)
        a = amount * (1 - fee)
        proceeds = Q * a / (X + a)

    Exit gap = 1 - proceeds / (amount * price).

    depth_cap_usd: optional cap on Q. We pass the token's total_reserve_in_usd from CoinGecko, which tracks the
    value of the token itself sitting in pools. Pools that pair a small token with a big asset (or concentrated
    pools out of range) can report a large reserve_in_usd that is mostly the other asset; the cap stops those
    from making a thin token look deep.
    """
    quoted = amount * price_usd
    Q = sum(r / 2.0 for r in pools_reserve_usd if r > 0)
    if depth_cap_usd is not None and depth_cap_usd > 0:
        Q = min(Q, depth_cap_usd)
    if quoted <= 0 or Q <= 0 or price_usd <= 0:
        return {"quoted_usd": quoted, "exit_usd": 0.0, "exit_gap_pct": 100.0 if quoted > 0 else 0.0, "price_impact_pct": 100.0 if quoted > 0 else 0.0}
    X = Q / price_usd
    a = amount * (1 - fee)
    proceeds = Q * a / (X + a)
    return {
        "quoted_usd": quoted,
        "exit_usd": proceeds,
        "exit_gap_pct": max(0.0, (1 - proceeds / quoted) * 100),
        "price_impact_pct": a / (X + a) * 100,
    }


@dataclass
class TokenReport:
    mint: str
    symbol: str = "?"
    name: str = ""
    amount: float = 0.0
    price_usd: float = 0.0
    quoted_usd: float = 0.0
    exit_usd: float = 0.0
    exit_gap_pct: float = 0.0
    price_impact_pct: float = 0.0
    total_reserve_usd: float = 0.0
    position_share_of_liquidity_pct: float = 0.0
    effective_depth_usd: float = 0.0
    pools_used: list[dict] = field(default_factory=list)
    signals: list[str] = field(default_factory=list)
    drain: dict = field(default_factory=dict)
    risk_score: float = 0.0
    risk_level: str = "LOW"
    status: str = "ok"  # ok | no_pools | no_price | error
    error: str = ""


def _drain_signals(rep: TokenReport, deepest_pool: dict | None, ohlcv: list[list[float]], snapshot_change: float | None) -> None:
    sig: list[str] = []
    drain: dict = {}
    if deepest_pool is not None:
        a = deepest_pool.get("attributes", {})
        vol = a.get("volume_usd") or {}
        tx = (a.get("transactions") or {}).get("h24") or {}
        buys, sells = _f(tx.get("buys")), _f(tx.get("sells"))
        drain["h24_buys"], drain["h24_sells"] = int(buys), int(sells)
        drain["h24_buyers"], drain["h24_sellers"] = int(_f(tx.get("buyers"))), int(_f(tx.get("sellers")))
        if sells >= 20 and sells > 1.5 * max(buys, 1):
            sig.append(f"Sell pressure: {int(sells)} sells vs {int(buys)} buys in 24h")
        drain["h24_volume_usd"] = _f(vol.get("h24"))
        if ohlcv:
            # rows are newest first: [ts, o, h, l, c, volume]; row 0 is today's partial day
            ohlcv = sorted(ohlcv, key=lambda r: r[0], reverse=True)
            day0 = int(time.time()) // 86400 * 86400
            ohlcv = [r for r in ohlcv if r[0] >= day0 - 8 * 86400]
            closes = [r[4] for r in ohlcv]
            vols = [r[5] for r in ohlcv]
            if ohlcv and ohlcv[0][0] < day0:
                vols = [0.0] + vols  # no candle today means no trades today in this pool
            last_full = vols[1] if len(vols) > 1 else None
            prior = vols[2:]
            if last_full is not None and prior:
                avg_prior = sum(prior) / len(prior)
                drain["volume_last_full_day_usd"] = last_full
                drain["avg_daily_volume_prior_usd"] = avg_prior
                if avg_prior > 0:
                    ratio = last_full / avg_prior
                    drain["volume_vs_prior_avg"] = ratio
                    if ratio < 0.35 and avg_prior > 1000:
                        sig.append(f"Volume drying up: last day {usd(last_full)} vs {usd(avg_prior)}/day before")
            if len(closes) >= 2 and closes[-1] > 0:
                chg = (closes[0] / closes[-1] - 1) * 100
                drain["price_change_window_pct"] = chg
                drain["window_days"] = len(closes) - 1
                if chg <= -50:
                    sig.append(f"Price down {abs(chg):.0f}% over {len(closes) - 1} days")
    if snapshot_change is not None:
        drain["reserve_change_since_last_check_pct"] = snapshot_change
        if snapshot_change <= -15:
            sig.append(f"Liquidity draining: pools {snapshot_change:.0f}% since your last check")
    if rep.total_reserve_usd and rep.total_reserve_usd < 10000:
        sig.append(f"Very thin: only {usd(rep.total_reserve_usd)} total liquidity")
    rep.signals.extend(sig)
    rep.drain = drain


def _score(rep: TokenReport) -> None:
    if rep.status == "no_pools":
        rep.risk_score, rep.risk_level = 100.0, "NO EXIT"
        return
    if rep.status == "suspect":
        rep.risk_score, rep.risk_level = 0.0, "SUSPECT"
        return
    if rep.status != "ok":
        rep.risk_score, rep.risk_level = 0.0, "UNKNOWN"
        return
    score = rep.exit_gap_pct + 10 * len(rep.signals)
    rep.risk_score = round(min(score, 100.0), 1)
    rep.risk_level = "HIGH" if rep.exit_gap_pct >= 10 or score >= 30 else "MEDIUM" if rep.exit_gap_pct >= 2 or score >= 15 else "LOW"


SNAP_FILE = Path(os.environ.get("EXIT_CHECK_SNAPSHOTS", str(Path(__file__).parent / "data" / "snapshots.jsonl")))


def _load_last_snapshot(mint: str, min_age_s: float = 300) -> float | None:
    if not SNAP_FILE.exists():
        return None
    now = time.time()
    best = None
    with SNAP_FILE.open() as fh:
        for line in fh:
            try:
                s = json.loads(line)
            except ValueError:
                continue
            if s.get("mint") == mint and now - s.get("ts", now) >= min_age_s:
                best = s
    return best.get("reserve_usd") if best else None


def _save_snapshots(reports: list[TokenReport]) -> None:
    SNAP_FILE.parent.mkdir(parents=True, exist_ok=True)
    ts = time.time()
    with SNAP_FILE.open("a") as fh:
        for r in reports:
            if r.status == "ok":
                used = sum(p["reserve_usd"] for p in r.pools_used)
                fh.write(json.dumps({"ts": ts, "mint": r.mint, "reserve_usd": used, "exit_usd": r.exit_usd}) + "\n")


def analyze_token(mint: str, amount: float, meta: dict | None) -> TokenReport:
    rep = TokenReport(mint=mint, amount=amount)
    if meta:
        rep.symbol = meta.get("symbol") or "?"
        rep.name = meta.get("name") or ""
        rep.price_usd = _f(meta.get("price_usd"))
        rep.total_reserve_usd = _f(meta.get("total_reserve_in_usd"))
    try:
        pools = get_token_pools(mint)
    except ApiError as e:
        rep.status, rep.error = "error", str(e)
        _score(rep)
        return rep
    usable = []
    for p in pools:
        res = _f(p.get("attributes", {}).get("reserve_in_usd"))
        if res >= MIN_POOL_RESERVE_USD:
            usable.append((res, p))
    usable.sort(key=lambda t: t[0], reverse=True)
    usable = usable[:MAX_POOLS]
    if not usable:
        rep.status = "no_pools"
        rep.quoted_usd = amount * rep.price_usd
        rep.signals.append("No pool with real liquidity found: there may be no way to sell")
        _score(rep)
        return rep
    top_attr = usable[0][1]["attributes"]
    price = _f(top_attr.get("token_price_usd")) or rep.price_usd
    if price <= 0:
        rep.status = "no_price"
        _score(rep)
        return rep
    rep.price_usd = price
    for res, p in usable:
        a = p["attributes"]
        dex = (((p.get("relationships") or {}).get("dex") or {}).get("data") or {}).get("id", "")
        rep.pools_used.append({"address": a.get("address"), "name": a.get("name"), "dex": dex, "reserve_usd": round(res, 2),
                               "url": f"https://www.geckoterminal.com/solana/pools/{a.get('address')}"})
    est = constant_product_exit(amount, price, [p["reserve_usd"] for p in rep.pools_used], depth_cap_usd=rep.total_reserve_usd or None)
    rep.effective_depth_usd = min(sum(p["reserve_usd"] for p in rep.pools_used) / 2, rep.total_reserve_usd or float("inf"))
    rep.quoted_usd, rep.exit_usd = est["quoted_usd"], est["exit_usd"]
    rep.exit_gap_pct, rep.price_impact_pct = est["exit_gap_pct"], est["price_impact_pct"]
    used_res = sum(p["reserve_usd"] for p in rep.pools_used)
    rep.position_share_of_liquidity_pct = (rep.quoted_usd / rep.effective_depth_usd * 100) if rep.effective_depth_usd else 0.0
    if not rep.total_reserve_usd:
        rep.total_reserve_usd = sum(_f(p.get("attributes", {}).get("reserve_in_usd")) for p in pools)
    # Spoof check: pools that claim far more liquidity than the token itself has in pools are a classic
    # spam-airdrop pattern (fake pool with a fake price). Treat those as unsellable and keep them out of totals.
    if rep.total_reserve_usd > 0 and (used_res / 2) / rep.total_reserve_usd > SPOOF_RATIO:
        rep.status = "suspect"
        rep.signals.append(f"Pool data looks spoofed: pools report {usd(used_res)} but only {usd(rep.total_reserve_usd)} of this token is in them. Likely spam; treat as unsellable")
        _score(rep)
        return rep
    ohlcv: list = []
    try:
        ohlcv = get_pool_ohlcv_daily(rep.pools_used[0]["address"])
    except ApiError as e:
        rep.drain["history_error"] = str(e)
    prev = _load_last_snapshot(mint)
    snap_change = ((used_res / prev - 1) * 100) if prev else None
    _drain_signals(rep, usable[0][1], ohlcv, snap_change)
    _score(rep)
    return rep


def check_wallet(wallet: str, max_tokens: int = 25, min_value_usd: float = 1.0, save_snapshot: bool = True, progress=None) -> dict:
    """Full Exit Check for a wallet. Returns a JSON-serialisable dict."""
    if not is_probably_address(wallet):
        raise ApiError("That does not look like a Solana wallet address.")
    started = datetime.now(timezone.utc)
    holdings = get_wallet_tokens(wallet)
    mints = [m for m in holdings if m not in MAJORS]
    skipped_majors = [MAJORS[m] for m in holdings if m in MAJORS]
    meta: dict[str, dict] = {}
    price_error = ""
    try:
        meta = get_token_prices(mints)
    except ApiError as e:
        price_error = str(e)
    valued, unpriced, not_long_tail = [], [], []
    dust = 0
    for m in mints:
        a = meta.get(m)
        if not a or _f(a.get("price_usd")) <= 0:
            unpriced.append(m)
            continue
        val = holdings[m] * _f(a.get("price_usd"))
        if _f(a.get("total_reserve_in_usd")) >= LONG_TAIL_RESERVE_USD:
            not_long_tail.append(a.get("symbol"))
            continue
        if val < min_value_usd:
            dust += 1
            continue
        valued.append((val, m))
    # Tokens with no aggregate price may still trade in a pool: price them from their pools (capped).
    no_market = 0
    prepriced: dict[str, TokenReport] = {}
    for m in unpriced[:40]:
        r = analyze_token(m, holdings[m], meta.get(m))
        if r.status in ("ok", "suspect") and r.total_reserve_usd < LONG_TAIL_RESERVE_USD:
            if r.quoted_usd >= min_value_usd:
                valued.append((r.quoted_usd, m))
                prepriced[m] = r
            else:
                dust += 1
        else:
            no_market += 1
    no_market += max(0, len(unpriced) - 40)
    valued.sort(reverse=True)
    reports: list[TokenReport] = []
    todo = valued[:max_tokens]
    for i, (_, m) in enumerate(todo):
        if progress:
            progress(i + 1, len(todo), (meta.get(m) or {}).get("symbol") or m[:6])
        if m in prepriced:
            reports.append(prepriced[m])
            continue
        try:
            reports.append(analyze_token(m, holdings[m], meta.get(m)))
        except Exception as e:  # never let one token kill the report
            reports.append(TokenReport(mint=m, amount=holdings[m], symbol=(meta.get(m) or {}).get("symbol", "?"), status="error", error=type(e).__name__, risk_level="UNKNOWN"))
    order = {"NO EXIT": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "UNKNOWN": 4, "SUSPECT": 5}
    reports.sort(key=lambda r: (order.get(r.risk_level, 9), -r.risk_score, -r.quoted_usd))
    if save_snapshot:
        try:
            _save_snapshots(reports)
        except OSError:
            pass
    ok = [r for r in reports if r.status == "ok"]
    total_q = sum(r.quoted_usd for r in ok)
    total_e = sum(r.exit_usd for r in ok)
    return {
        "wallet": wallet,
        "checked_at_utc": started.strftime("%Y-%m-%d %H:%M:%S"),
        "token_accounts_with_balance": len(holdings),
        "skipped_majors": skipped_majors,
        "skipped_not_long_tail": not_long_tail,
        "unpriced_tokens": no_market,
        "dust_positions": dust,
        "analysed": len(reports),
        "suspect_spam_tokens": sum(1 for r in reports if r.status == "suspect"),
        "more_not_analysed": max(0, len(valued) - max_tokens),
        "price_error": price_error,
        "totals": {"quoted_usd": total_q, "exit_usd": total_e, "exit_gap_pct": (1 - total_e / total_q) * 100 if total_q else 0.0},
        "assumptions": {"fee": DEFAULT_FEE, "max_pools": MAX_POOLS, "min_pool_reserve_usd": MIN_POOL_RESERVE_USD, "long_tail_reserve_usd": LONG_TAIL_RESERVE_USD},
        "tokens": [asdict(r) for r in reports],
        "attribution": "On-chain data provided by GeckoTerminal, powered by CoinGecko API. Wallet balances from Solana mainnet RPC.",
    }
