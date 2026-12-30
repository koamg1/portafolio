"""Pruebas de la fórmula de paridad y de los frenos de seguridad."""
import math, os, sys, time
import pytest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from stableswap_math import StableswapMath
from anti_death_spiral import AntiDeathSpiralShield, ValidationResult


# ============================================================================
# 1. STABLESWAP MATH TESTS
# ============================================================================

def test_compute_d_equal_balances():
    """
    When coin balances are identical, D must equal the sum of balances:
    D = sum(x_i) = n * x
    """
    balances = [1_000_000.0, 1_000_000.0]
    A = 2000.0
    D = StableswapMath.compute_d(balances, A)
    assert math.isclose(D, 2_000_000.0, rel_tol=1e-5), f"Expected D=2000000, got {D}"


def test_compute_d_three_coins():
    """
    Test 3-coin pool (e.g. 3pool style) invariant calculation.
    """
    balances = [500_000.0, 500_000.0, 500_000.0]
    A = 1000.0
    D = StableswapMath.compute_d(balances, A)
    assert math.isclose(D, 1_500_000.0, rel_tol=1e-5)


def test_get_y_preserves_invariant():
    """
    Swapping or perturbing balance x_0 and computing y_1 must preserve invariant D.
    """
    balances = [1_000_000.0, 1_000_000.0]
    A = 1500.0
    D = StableswapMath.compute_d(balances, A)

    # Simulate deposit of 100,000 into token 0
    new_balances = [1_100_000.0, balances[1]]
    y = StableswapMath.get_y(j=1, balances=new_balances, D=D, A=A)

    # Recalculate D with the solved y
    resolved_balances = [1_100_000.0, y]
    D_new = StableswapMath.compute_d(resolved_balances, A)
    assert math.isclose(D, D_new, rel_tol=1e-5)


def test_calculate_swap_out_and_fee():
    """
    Test swap output computation: dy must be positive, less than input due to fee and slippage.
    """
    balances = [2_000_000.0, 2_000_000.0]
    A = 2000.0
    dx = 50_000.0
    fee_bps = 4  # 0.04%

    dy, fee = StableswapMath.calculate_swap_out(dx, 0, 1, balances, A, fee_bps)

    assert dy > 0
    assert fee > 0
    # dy + fee should be slightly less than dx due to curvature/price impact
    assert dy + fee <= dx
    # Effective fee should match 4 bps on raw output
    raw_dy = dy + fee
    assert math.isclose(fee, raw_dy * 0.0004, rel_tol=1e-4)


def test_calculate_swap_in_reversibility():
    """
    calculate_swap_in should compute dx needed for dy, approximately matching calculate_swap_out.
    """
    balances = [1_000_000.0, 1_000_000.0]
    A = 1000.0
    target_dy = 10_000.0
    fee_bps = 4

    dx_needed, fee = StableswapMath.calculate_swap_in(target_dy, 0, 1, balances, A, fee_bps)
    assert dx_needed > target_dy

    # Feed dx_needed back into calculate_swap_out
    actual_dy, _ = StableswapMath.calculate_swap_out(dx_needed, 0, 1, balances, A, fee_bps)
    assert math.isclose(actual_dy, target_dy, rel_tol=1e-3)


def test_spot_price_and_slippage():
    """
    Check that spot price is 1.0 for balanced pool, and slippage increases with trade size.
    """
    balances = [1_000_000.0, 1_000_000.0]
    A = 2000.0
    spot = StableswapMath.get_spot_price(0, 1, balances, A, fee_bps=0)
    assert math.isclose(spot, 1.0, rel_tol=1e-3)

    small_dx = 1_000.0
    dy_small, _ = StableswapMath.calculate_swap_out(small_dx, 0, 1, balances, A, fee_bps=0)
    slip_small = StableswapMath.calculate_slippage(small_dx, dy_small, spot)

    large_dx = 300_000.0
    dy_large, _ = StableswapMath.calculate_swap_out(large_dx, 0, 1, balances, A, fee_bps=0)
    slip_large = StableswapMath.calculate_slippage(large_dx, dy_large, spot)

    assert slip_large > slip_small
    assert slip_small < 5.0  # Under 5 bps for small swap in deep pool


def test_optimal_flash_loan_sizing():
    """
    Ensure the optimizer identifies an optimal loan amount dx* when spread is available,
    and returns 0 when trading is unprofitable.
    """
    balances = [5_000_000.0, 5_000_000.0]
    A = 2000.0

    # Case 1: Profitable spread (external price 1.015 = 1.5% premium)
    dx_star, profit, slip = StableswapMath.find_optimal_flash_loan(
        curve_balances=balances,
        A=A,
        token_in_idx=0,
        token_out_idx=1,
        external_price=1.015,
        curve_fee_bps=4,
        external_fee_bps=5,
        flash_loan_fee_bps=0,
        gas_cost_usd=0.50,
        max_slippage_bps=50,
    )
    assert dx_star > 1000.0
    assert profit > 10.0  # Substantial profit
    assert slip <= 50.0   # Bounded by 50 bps max slippage

    # Case 2: Unprofitable market (external price 0.999 = no arb after fees)
    dx_unprof, profit_unprof, _ = StableswapMath.find_optimal_flash_loan(
        curve_balances=balances,
        A=A,
        token_in_idx=0,
        token_out_idx=1,
        external_price=0.999,
        curve_fee_bps=4,
        external_fee_bps=5,
        flash_loan_fee_bps=0,
        gas_cost_usd=0.50,
    )
    assert dx_unprof == 0.0
    assert profit_unprof == 0.0


# ============================================================================
# 2. ANTI-DEATH-SPIRAL SECURITY SHIELD TESTS
# ============================================================================

def test_crash_velocity_normal_fluctuations():
    """
    Normal market volatility (< 8% in 5 min) should not trigger crash velocity.
    """
    shield = AntiDeathSpiralShield()
    token = "USDC"
    t0 = 1000.0

    # Price moves from 1.000 to 0.985 (1.5% drop) in 2 minutes
    shield.record_price(token, 1.000, timestamp=t0)
    triggered, drop, _ = shield.check_crash_velocity(token, 0.985, current_time=t0 + 120)

    assert not triggered
    assert math.isclose(drop, 0.015, rel_tol=1e-3)
    is_bl, _ = shield.is_blacklisted(token, current_time=t0 + 120)
    assert not is_bl


def test_crash_velocity_triggers_blacklist_on_8_percent_drop():
    """
    A drop > 8% within 5 min (e.g. 1.00 to 0.91 = 9% drop) must trigger blacklist.
    """
    shield = AntiDeathSpiralShield(blacklist_duration_sec=43200)
    token = "USDe"
    t0 = 1000.0

    shield.record_price(token, 1.000, timestamp=t0)
    # 3 minutes later, price crashes to 0.910 (9% drop)
    triggered, drop, reason = shield.check_crash_velocity(token, 0.910, current_time=t0 + 180)

    assert triggered
    assert drop >= 0.08
    assert "CRITICAL: Crash velocity triggered" in reason

    # Must now be on blacklist for 12 hours (43200s)
    is_bl, remaining = shield.is_blacklisted(token, current_time=t0 + 181)
    assert is_bl
    assert math.isclose(remaining, 43200 - 1, abs_tol=2)


def test_blacklist_expiration_after_12_hours():
    """
    Blacklist status must clear after 12 hours have elapsed.
    """
    shield = AntiDeathSpiralShield()
    token = "crvUSD"
    t0 = 2000.0

    # Manually blacklist
    shield.blacklist_token(token, current_time=t0, duration_sec=43200)

    # 11 hours later: still blacklisted
    is_bl_11h, rem = shield.is_blacklisted(token, current_time=t0 + 39600)
    assert is_bl_11h
    assert rem > 0

    # 12 hours and 1 second later: blacklist expired
    is_bl_12h, rem2 = shield.is_blacklisted(token, current_time=t0 + 43201)
    assert not is_bl_12h
    assert rem2 == 0.0


def test_reserve_asymmetry_filter():
    """
    Filter 2: Abort if depegged token represents > 80% of pool reserves.
    """
    shield = AntiDeathSpiralShield()

    # Case A: Balanced pool (50% / 50%) -> Pass
    reserves_balanced = [5_000_000.0, 5_000_000.0]
    aborted_bal, share_bal, _ = shield.check_reserve_asymmetry(reserves_balanced, token_index=0)
    assert not aborted_bal
    assert math.isclose(share_bal, 0.50, rel_tol=1e-3)

    # Case B: Imbalanced below threshold (75% / 25%) -> Pass
    reserves_75 = [7_500_000.0, 2_500_000.0]
    aborted_75, share_75, _ = shield.check_reserve_asymmetry(reserves_75, token_index=0)
    assert not aborted_75
    assert math.isclose(share_75, 0.75, rel_tol=1e-3)

    # Case C: Toxic drain above 80% (85% / 15%) -> ABORT
    reserves_toxic = [8_500_000.0, 1_500_000.0]
    aborted_toxic, share_toxic, reason = shield.check_reserve_asymmetry(reserves_toxic, token_index=0)
    assert aborted_toxic
    assert share_toxic > 0.80
    assert "ABORT: Toxic reserve asymmetry detected" in reason


def test_oracle_divergence_filter():
    """
    Filter 3: Abort if spot price diverges > 3.5% from Chainlink oracle price.
    """
    shield = AntiDeathSpiralShield()
    oracle_price = 1.000

    # Case A: 2.0% divergence (spot 0.980 vs oracle 1.000) -> Pass
    aborted_2pct, div_2pct, _ = shield.check_oracle_divergence(0.980, oracle_price)
    assert not aborted_2pct
    assert math.isclose(div_2pct, 0.020, rel_tol=1e-3)

    # Case B: Exactly 3.5% boundary -> Pass
    aborted_35pct, div_35pct, _ = shield.check_oracle_divergence(0.965, oracle_price)
    assert not aborted_35pct

    # Case C: 4.5% divergence (spot 0.955 vs oracle 1.000) -> ABORT
    aborted_45pct, div_45pct, reason = shield.check_oracle_divergence(0.955, oracle_price)
    assert aborted_45pct
    assert div_45pct > 0.035
    assert "ABORT: Oracle divergence threshold breached" in reason


def test_validate_opportunity_full_shield():
    """
    Sequential execution of all 3 filters.
    """
    shield = AntiDeathSpiralShield()
    token = "GHO"
    t0 = 5000.0

    # Record initial price
    shield.record_price(token, 1.00, timestamp=t0)

    # Scenario 1: Clean conditions -> Passed
    result_clean = shield.validate_opportunity(
        token=token,
        spot_price=0.995,
        oracle_price=1.000,
        pool_balances=[5_000_000.0, 5_000_000.0],
        token_index=0,
        current_time=t0 + 60,
    )
    assert result_clean.passed
    assert result_clean.rejection_reason is None

    # Scenario 2: Reserve asymmetry triggered -> Failed
    result_asym = shield.validate_opportunity(
        token=token,
        spot_price=0.995,
        oracle_price=1.000,
        pool_balances=[9_000_000.0, 1_000_000.0],
        token_index=0,
        current_time=t0 + 120,
    )
    assert not result_asym.passed
    assert result_asym.filter_triggered == "RESERVE_ASYMMETRY"
