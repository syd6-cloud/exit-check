"""Offline math tests plus live edge-case checks.  Run:  python -m pytest -q tests  (or python tests/test_edge_cases.py)"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import exitcheck_core as c


def test_cp_math_half_pool():
    # selling as many tokens as the pool holds returns about half the quoted value
    r = c.constant_product_exit(1000, 1.0, [2000], fee=0.0)
    assert abs(r["exit_usd"] - 500) < 1e-6 and abs(r["exit_gap_pct"] - 50) < 1e-6


def test_cp_tiny_position_only_fee():
    r = c.constant_product_exit(1, 1.0, [10_000_000], fee=0.0025)
    assert 0.24 < r["exit_gap_pct"] < 0.26


def test_cp_cap_applies():
    deep = c.constant_product_exit(1000, 1.0, [100_000], fee=0.0)
    capped = c.constant_product_exit(1000, 1.0, [100_000], fee=0.0, depth_cap_usd=5_000)
    assert capped["exit_usd"] < deep["exit_usd"]


def test_no_liquidity():
    r = c.constant_product_exit(1000, 1.0, [], fee=0.0)
    assert r["exit_usd"] == 0 and r["exit_gap_pct"] == 100


def test_bad_address():
    try:
        c.check_wallet("not-a-wallet")
    except c.ApiError as e:
        assert "Solana wallet" in str(e)
    else:
        raise AssertionError("expected ApiError")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
