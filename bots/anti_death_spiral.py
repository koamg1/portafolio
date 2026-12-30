"""
KoamDepegHunter - Anti-Death-Spiral Security Shield
Defensive security layer preventing capital allocation during terminal stablecoin collapses
(e.g., UST/LUNA death spiral, catastrophic bank run, or extreme toxic-flow drains).
"""

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from config import (
    MAX_DROP_VELOCITY_5MIN,
    VELOCITY_WINDOW_SECONDS,
    BLACKLIST_DURATION_SECONDS,
    MAX_RESERVE_ASYMMETRY_RATIO,
    MAX_ORACLE_DIVERGENCE,
)


@dataclass
class PricePoint:
    timestamp: float
    price: float


@dataclass
class ValidationResult:
    passed: bool
    rejection_reason: Optional[str] = None
    filter_triggered: Optional[str] = None
    metrics: Dict[str, float] = field(default_factory=dict)


class AntiDeathSpiralShield:
    """
    Three-Tier Defense Shield against terminal depeg events:
    
    1. Crash Velocity Filter:
       If dP/dt > 8% drop within 5 minutes, immediately place token on 12h blacklist.
       
    2. Reserve Asymmetry Filter:
       If depegged token represents > 80% of pool total reserves, abort transaction.
       
    3. Chainlink Oracle Divergence Filter:
       If spot price diverges > 3.5% from Chainlink reference price, abort transaction.
    """

    def __init__(
        self,
        velocity_drop_threshold: float = MAX_DROP_VELOCITY_5MIN,
        velocity_window_sec: int = VELOCITY_WINDOW_SECONDS,
        blacklist_duration_sec: int = BLACKLIST_DURATION_SECONDS,
        max_asymmetry_ratio: float = MAX_RESERVE_ASYMMETRY_RATIO,
        max_oracle_divergence: float = MAX_ORACLE_DIVERGENCE,
    ):
        self.velocity_drop_threshold = velocity_drop_threshold
        self.velocity_window_sec = velocity_window_sec
        self.blacklist_duration_sec = blacklist_duration_sec
        self.max_asymmetry_ratio = max_asymmetry_ratio
        self.max_oracle_divergence = max_oracle_divergence

        # Token price history: token_symbol -> deque[PricePoint]
        self._price_history: Dict[str, deque] = {}
        # Blacklist registry: token_symbol -> blacklist_expiry_timestamp
        self._blacklist: Dict[str, float] = {}

    def record_price(self, token: str, price: float, timestamp: Optional[float] = None) -> None:
        """
        Record a new price point for a token and prune points older than 1 hour.
        """
        now = timestamp if timestamp is not None else time.time()
        token = token.upper()

        if token not in self._price_history:
            self._price_history[token] = deque()

        history = self._price_history[token]
        history.append(PricePoint(timestamp=now, price=price))

        # Prune points older than 1 hour (3600s) to keep memory bounded
        cutoff = now - 3600
        while history and history[0].timestamp < cutoff:
            history.popleft()

    def is_blacklisted(self, token: str, current_time: Optional[float] = None) -> Tuple[bool, float]:
        """
        Check if token is currently blacklisted.
        
        Returns:
            Tuple of (is_blacklisted, remaining_seconds).
        """
        now = current_time if current_time is not None else time.time()
        token = token.upper()

        expiry = self._blacklist.get(token)
        if expiry is None:
            return False, 0.0

        if now < expiry:
            return True, round(expiry - now, 2)

        # Blacklist expired, clean up
        del self._blacklist[token]
        return False, 0.0

    def blacklist_token(self, token: str, current_time: Optional[float] = None, duration_sec: Optional[int] = None) -> float:
        """
        Manually or programmatically blacklist a token.
        
        Returns:
            Expiry timestamp.
        """
        now = current_time if current_time is not None else time.time()
        duration = duration_sec if duration_sec is not None else self.blacklist_duration_sec
        token = token.upper()
        expiry = now + duration
        self._blacklist[token] = expiry
        return expiry

    def check_crash_velocity(
        self,
        token: str,
        current_price: float,
        current_time: Optional[float] = None
    ) -> Tuple[bool, float, Optional[str]]:
        """
        Filter 1: Crash Velocity Filter.
        Inspects price history in the last 5 minutes (300s). If price dropped > 8%
        from any high in that window, blacklist token for 12 hours.
        
        Returns:
            Tuple of (triggered, max_drop_ratio, reason_msg).
        """
        now = current_time if current_time is not None else time.time()
        token = token.upper()

        # Check existing blacklist first
        is_bl, remaining = self.is_blacklisted(token, now)
        if is_bl:
            return True, 0.0, f"Token {token} is currently on 12h BLACKLIST ({remaining:.1f}s remaining)"

        history = self._price_history.get(token, deque())
        if not history:
            # First price point, record and pass
            self.record_price(token, current_price, now)
            return False, 0.0, None

        window_start = now - self.velocity_window_sec
        relevant_points = [p for p in history if p.timestamp >= window_start]

        max_drop = 0.0
        peak_price = current_price

        for p in relevant_points:
            if p.price > peak_price:
                peak_price = p.price
            if p.price > 0:
                drop = (p.price - current_price) / p.price
                if drop > max_drop:
                    max_drop = drop

        # Record this latest price point
        self.record_price(token, current_price, now)

        if round(max_drop, 6) > round(self.velocity_drop_threshold, 6):
            expiry = self.blacklist_token(token, now)
            hours = self.blacklist_duration_sec / 3600
            msg = (
                f"CRITICAL: Crash velocity triggered on {token}! "
                f"Drop of {max_drop * 100:.2f}% in < {self.velocity_window_sec // 60} min "
                f"(Threshold: {self.velocity_drop_threshold * 100:.1f}%). "
                f"Token blacklisted for {hours:.0f} hours until epoch {expiry:.0f}."
            )
            return True, max_drop, msg

        return False, max_drop, None

    def check_reserve_asymmetry(
        self,
        pool_balances: List[float],
        token_index: int
    ) -> Tuple[bool, float, Optional[str]]:
        """
        Filter 2: Reserve Asymmetry Filter.
        If the depegged/selling token represents > 80% of total pool reserves,
        abort to avoid absorbing toxic inventory in a one-way liquidity run.
        
        Returns:
            Tuple of (aborted, token_share, reason_msg).
        """
        if pool_balances is None:
            return False, 0.5, None

        total_reserves = sum(pool_balances)
        if total_reserves <= 0:
            return True, 1.0, "ABORT: Total pool reserves are zero or negative"

        if token_index < 0 or token_index >= len(pool_balances):
            return True, 1.0, f"ABORT: Invalid token index {token_index} for pool"

        token_reserve = pool_balances[token_index]
        token_share = token_reserve / total_reserves

        if round(token_share, 6) > round(self.max_asymmetry_ratio, 6):
            msg = (
                f"ABORT: Toxic reserve asymmetry detected! "
                f"Token at index {token_index} accounts for {token_share * 100:.2f}% of pool reserves "
                f"(Max allowed: {self.max_asymmetry_ratio * 100:.1f}%). Pool is heavily imbalanced."
            )
            return True, token_share, msg

        return False, token_share, None

    def check_oracle_divergence(
        self,
        spot_price: float,
        oracle_price: Optional[float]
    ) -> Tuple[bool, float, Optional[str]]:
        """
        Filter 3: Chainlink Oracle Divergence Limit.
        If spot DEX price deviates by > 3.5% from Chainlink reference price,
        abort to prevent trading during flash loan oracle attacks or unpegged runs.

        If oracle_price is None or <= 0 (e.g. token has no native Chainlink feed on L2),
        Filter 3 is safely bypassed (returning False, 0.0, None), delegating defense
        to Filter 1 (Crash Velocity 8% / 5min) and Filter 2 (Reserve Asymmetry 80%).
        
        Returns:
            Tuple of (aborted, divergence_ratio, reason_msg).
        """
        if oracle_price is None or oracle_price <= 0:
            # Bypass seguro: Al no haber oráculo de referencia externo disponible,
            # no se aplica penalización estática contra $1.0000 para no bloquear
            # depegs legítimos superiores a 3.5%. La protección recae en Filtros 1 y 2.
            return False, 0.0, None

        divergence = abs(spot_price - oracle_price) / oracle_price

        if round(divergence, 6) > round(self.max_oracle_divergence, 6):
            msg = (
                f"ABORT: Oracle divergence threshold breached! "
                f"Spot price ({spot_price:.4f}) diverges {divergence * 100:.2f}% from Chainlink ({oracle_price:.4f}) "
                f"(Max allowed: {self.max_oracle_divergence * 100:.1f}%)."
            )
            return True, divergence, msg

        return False, divergence, None

    def validate_opportunity(
        self,
        token: str,
        spot_price: float,
        oracle_price: Optional[float] = None,
        pool_balances: List[float] = None,
        token_index: int = 0,
        current_time: Optional[float] = None
    ) -> ValidationResult:
        """
        Execute all 3 defense layers sequentially.
        If ANY filter fails, execution is halted immediately.
        """
        now = current_time if current_time is not None else time.time()

        # 1. Crash Velocity Filter
        velocity_triggered, drop_ratio, v_msg = self.check_crash_velocity(token, spot_price, now)
        if velocity_triggered:
            return ValidationResult(
                passed=False,
                rejection_reason=v_msg,
                filter_triggered="CRASH_VELOCITY",
                metrics={"drop_ratio": drop_ratio, "spot_price": spot_price},
            )

        # 2. Reserve Asymmetry Filter
        asymmetry_aborted, token_share, a_msg = self.check_reserve_asymmetry(pool_balances, token_index)
        if asymmetry_aborted:
            return ValidationResult(
                passed=False,
                rejection_reason=a_msg,
                filter_triggered="RESERVE_ASYMMETRY",
                metrics={"token_share": token_share, "pool_balances": pool_balances},
            )

        # 3. Chainlink Oracle Divergence Filter
        divergence_aborted, divergence_ratio, d_msg = self.check_oracle_divergence(spot_price, oracle_price)
        if divergence_aborted:
            return ValidationResult(
                passed=False,
                rejection_reason=d_msg,
                filter_triggered="ORACLE_DIVERGENCE",
                metrics={"divergence_ratio": divergence_ratio, "spot": spot_price, "oracle": oracle_price},
            )

        # All filters passed
        return ValidationResult(
            passed=True,
            rejection_reason=None,
            filter_triggered=None,
            metrics={
                "drop_ratio": drop_ratio,
                "token_share": token_share,
                "divergence_ratio": divergence_ratio,
            },
        )
