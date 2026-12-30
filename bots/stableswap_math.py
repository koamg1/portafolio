"""
KoamDepegHunter - Stableswap Math Engine
Mathematical implementation of Curve's Stableswap invariant, Newton-Raphson solvers,
spot price / slippage calculations, and optimal flash loan sizing (dx*).
"""

import math
from typing import List, Tuple, Callable, Optional


class StableswapMath:
    """
    Curve Stableswap Invariant Solver and Optimizer.
    
    Invariant equation for n tokens:
        A * n^n * sum(x_i) + D = A * D * n^n + D^(n+1) / (n^n * prod(x_i))
    """

    MAX_ITERATIONS = 255
    CONVERGENCE_EPSILON = 1e-7

    @staticmethod
    def compute_d(balances: List[float], A: float) -> float:
        """
        Compute invariant D using Newton-Raphson iteration.
        
        Args:
            balances: List of coin balances (normalized to same precision/scale).
            A: Amplification coefficient (A * n^(n-1) or raw A).
            
        Returns:
            The invariant D.
        """
        n = len(balances)
        if n == 0:
            return 0.0
        
        S = sum(balances)
        if S == 0.0:
            return 0.0

        Ann = A * (n ** n)
        D = S

        for _ in range(StableswapMath.MAX_ITERATIONS):
            # Compute D_P = D^(n+1) / (n^n * prod(x_i))
            D_P = D
            for x in balances:
                if x <= 0:
                    raise ValueError(f"Balance must be positive, got {x}")
                D_P = (D_P * D) / (x * n)

            D_prev = D
            # Newton-Raphson formula for D:
            # D_next = ((Ann * S + D_P * n) * D) / ((Ann - 1) * D + (n + 1) * D_P)
            numerator = (Ann * S + D_P * n) * D
            denominator = (Ann - 1.0) * D + (n + 1.0) * D_P
            
            if denominator == 0:
                break
                
            D = numerator / denominator

            if abs(D - D_prev) <= StableswapMath.CONVERGENCE_EPSILON:
                return D

        return D

    @staticmethod
    def get_y(
        j: int,
        balances: List[float],
        D: float,
        A: float
    ) -> float:
        """
        Calculate the required balance of coin j to preserve invariant D,
        given updated balances for all other coins.
        
        Equation solved via Newton-Raphson:
            y^2 + (b - D) * y - c = 0
            where:
            b = sum(x_{k != j}) + D / Ann
            c = D^(n+1) / (n^n * prod(x_{k != j}) * Ann)
        
        Args:
            j: Index of coin to calculate balance for.
            balances: Balances of coins (with index j holding placeholder or old value).
            D: Target invariant D.
            A: Amplification coefficient.
            
        Returns:
            The required balance y for coin j.
        """
        n = len(balances)
        Ann = A * (n ** n)
        
        S_prime = 0.0
        c = D
        
        for i in range(n):
            if i != j:
                x = balances[i]
                if x <= 0:
                    raise ValueError(f"Balance must be positive, got {x}")
                S_prime += x
                c = (c * D) / (x * n)
        
        # c = D^(n+1) / (n^n * prod_{k!=j}(x_k) * Ann)
        c = (c * D) / (Ann * n)
        b = S_prime + (D / Ann)
        
        # Initial guess for y
        y = D
        
        for _ in range(StableswapMath.MAX_ITERATIONS):
            y_prev = y
            # y_next = (y^2 + c) / (2 * y + b - D)
            numerator = y * y + c
            denominator = 2.0 * y + b - D
            
            if denominator <= 0:
                y = y_prev / 2.0
                continue
                
            y = numerator / denominator
            
            if abs(y - y_prev) <= StableswapMath.CONVERGENCE_EPSILON:
                return y
                
        return y

    @staticmethod
    def calculate_swap_out(
        dx: float,
        i: int,
        j: int,
        balances: List[float],
        A: float,
        fee_bps: int = 4
    ) -> Tuple[float, float]:
        """
        Calculate output amount dy received when swapping dx of coin i for coin j,
        along with the effective fee paid.
        
        Args:
            dx: Input amount of coin i.
            i: Index of input coin.
            j: Index of output coin.
            balances: Current pool reserves.
            A: Amplification coefficient.
            fee_bps: Swap fee in basis points (default 4 bps = 0.04%).
            
        Returns:
            Tuple of (dy_net, fee_amount).
        """
        if dx <= 0:
            return 0.0, 0.0
            
        D = StableswapMath.compute_d(balances, A)
        
        # Create updated balance vector with dx added to token i
        updated_balances = list(balances)
        updated_balances[i] += dx
        
        # Solve for new balance of token j
        new_yj = StableswapMath.get_y(j, updated_balances, D, A)
        
        dy_raw = balances[j] - new_yj
        if dy_raw <= 0:
            return 0.0, 0.0
            
        fee_ratio = fee_bps / 10000.0
        fee_amount = dy_raw * fee_ratio
        dy_net = dy_raw - fee_amount
        
        return dy_net, fee_amount

    @staticmethod
    def calculate_swap_in(
        dy: float,
        i: int,
        j: int,
        balances: List[float],
        A: float,
        fee_bps: int = 4
    ) -> Tuple[float, float]:
        """
        Calculate required input dx of coin i to receive dy of coin j.
        
        Args:
            dy: Desired output amount of coin j.
            i: Index of input coin.
            j: Index of output coin.
            balances: Current pool reserves.
            A: Amplification coefficient.
            fee_bps: Swap fee in basis points.
            
        Returns:
            Tuple of (dx_needed, fee_amount).
        """
        if dy <= 0 or dy >= balances[j]:
            raise ValueError("Output dy must be positive and less than current balance")
            
        fee_ratio = fee_bps / 10000.0
        # dy_raw * (1 - fee_ratio) = dy => dy_raw = dy / (1 - fee_ratio)
        dy_raw = dy / (1.0 - fee_ratio)
        fee_amount = dy_raw * fee_ratio
        
        D = StableswapMath.compute_d(balances, A)
        
        updated_balances = list(balances)
        updated_balances[j] -= dy_raw
        if updated_balances[j] <= 0:
            raise ValueError("Requested dy depletes pool liquidity")
            
        new_xi = StableswapMath.get_y(i, updated_balances, D, A)
        dx_needed = new_xi - balances[i]
        
        return max(0.0, dx_needed), fee_amount

    @staticmethod
    def get_spot_price(
        i: int,
        j: int,
        balances: List[float],
        A: float,
        fee_bps: int = 4
    ) -> float:
        """
        Compute marginal spot price of token i in terms of token j (dy/dx as dx -> 0).
        """
        epsilon = 1e-4  # $0.0001 small increment
        dy, _ = StableswapMath.calculate_swap_out(epsilon, i, j, balances, A, fee_bps=0)
        return dy / epsilon if epsilon > 0 else 1.0

    @staticmethod
    def calculate_slippage(
        dx: float,
        dy: float,
        spot_price: float
    ) -> float:
        """
        Calculate execution slippage relative to spot price.
        
        Returns:
            Slippage in basis points (e.g. 10.0 = 0.10%).
        """
        if dx <= 0 or spot_price <= 0:
            return 0.0
        exec_price = dy / dx
        # Slippage is how much worse the execution price is compared to spot
        slippage_fraction = (spot_price - exec_price) / spot_price
        return max(0.0, slippage_fraction * 10000.0)

    @classmethod
    def find_optimal_flash_loan(
        cls,
        curve_balances: List[float],
        A: float,
        token_in_idx: int,
        token_out_idx: int,
        external_price: float,
        curve_fee_bps: int = 4,
        external_fee_bps: int = 5,
        flash_loan_fee_bps: int = 0,
        gas_cost_usd: float = 0.50,
        max_slippage_bps: int = 50,
        max_capital_limit: Optional[float] = None
    ) -> Tuple[float, float, float]:
        """
        Numerically compute the optimal flash loan size (dx*) that maximizes net profit.
        
        Scenario A: Arbitrage by borrowing dx of token_in, swapping on Curve for dy of token_out,
                    and selling dy on external venue (Uniswap V3) at external_price (token_in per token_out).
                    Or vice versa.
        
        Revenue(dx) = dy(dx) * external_price * (1 - external_fee)
        Cost(dx) = dx * (1 + flash_loan_fee)
        Net Profit(dx) = Revenue(dx) - Cost(dx) - gas_cost_usd
        
        Returns:
            Tuple of (dx_star, max_net_profit, slippage_bps).
        """
        spot_price = cls.get_spot_price(token_in_idx, token_out_idx, curve_balances, A, curve_fee_bps)
        
        # Max search bound is bounded by pool balance or capital limit
        upper_bound = curve_balances[token_in_idx] * 0.35  # Do not exceed 35% of pool
        if max_capital_limit and max_capital_limit > 0:
            upper_bound = min(upper_bound, max_capital_limit)

        if upper_bound <= 10.0:
            return 0.0, 0.0, 0.0

        ext_fee_factor = 1.0 - (external_fee_bps / 10000.0)
        flash_fee_factor = 1.0 + (flash_loan_fee_bps / 10000.0)

        def profit_fn(dx: float) -> float:
            if dx <= 0:
                return -gas_cost_usd
            dy, _ = cls.calculate_swap_out(dx, token_in_idx, token_out_idx, curve_balances, A, curve_fee_bps)
            slippage = cls.calculate_slippage(dx, dy, spot_price)
            if slippage > max_slippage_bps:
                # Heavy penalty if slippage constraint is breached
                return -1e9
            revenue = dy * external_price * ext_fee_factor
            cost = dx * flash_fee_factor
            return revenue - cost - gas_cost_usd

        # Quick check if small loan is profitable
        initial_test = 100.0
        if profit_fn(initial_test) <= -gas_cost_usd and profit_fn(500.0) <= -gas_cost_usd:
            # Check marginal profitability
            dy_1, _ = cls.calculate_swap_out(1.0, token_in_idx, token_out_idx, curve_balances, A, curve_fee_bps)
            marginal_rev = dy_1 * external_price * ext_fee_factor
            if marginal_rev <= flash_fee_factor:
                # No positive spread available
                return 0.0, 0.0, 0.0

        # Golden section search for unimodal concave profit function
        phi = (1 + math.sqrt(5)) / 2
        resphi = 2 - phi

        a = 10.0
        b = upper_bound
        tol = 1.0  # $1 precision

        x1 = a + resphi * (b - a)
        x2 = b - resphi * (b - a)
        f1 = profit_fn(x1)
        f2 = profit_fn(x2)

        for _ in range(60):
            if abs(b - a) < tol:
                break
            if f1 < f2:
                a = x1
                x1 = x2
                f1 = f2
                x2 = b - resphi * (b - a)
                f2 = profit_fn(x2)
            else:
                b = x2
                x2 = x1
                f2 = f1
                x1 = a + resphi * (b - a)
                f1 = profit_fn(x1)

        dx_star = (a + b) / 2.0
        max_profit = profit_fn(dx_star)

        if max_profit <= 0:
            return 0.0, 0.0, 0.0

        dy_opt, _ = cls.calculate_swap_out(dx_star, token_in_idx, token_out_idx, curve_balances, A, curve_fee_bps)
        final_slippage = cls.calculate_slippage(dx_star, dy_opt, spot_price)

        return round(dx_star, 4), round(max_profit, 4), round(final_slippage, 2)
