#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
UNIT TESTS — Q* Analytical Solver
=================================
Verifica la corrección matemática y estabilidad numérica del solver de flash loans.
"""

import sys
import os
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from q_star_solver import (
    fit_hyperbolic_params,
    evaluate_swap_out,
    solve_q_star_linear_sell,
    solve_q_star_2leg,
    solve_from_ticks
)


class TestQStarSolver(unittest.TestCase):
    def test_hyperbolic_fitting_exact(self):
        # Generar puntos sintéticos con alpha=1.0, beta=0.0001
        q1 = 1000.0
        out1 = q1 / (1.0 + 0.0001 * q1)
        q2 = 5000.0
        out2 = q2 / (1.0 + 0.0001 * q2)

        alpha, beta = fit_hyperbolic_params(q1, out1, q2, out2)
        self.assertAlmostEqual(alpha, 1.0, places=5)
        self.assertAlmostEqual(beta, 0.0001, places=7)

    def test_solve_q_star_positive_arb(self):
        # alpha=1.0, beta=0.00005, precio de venta = 1.008 (80 bps spread)
        alpha = 1.0
        beta = 0.00005
        p_sell = 1.008

        q_star = solve_q_star_linear_sell(alpha, beta, p_sell=p_sell, flash_fee_rate=0.0)
        self.assertGreater(q_star, 0.0)

        # Verificar que el beneficio en Q* es positivo y mayor que en Q* / 2 o 2 * Q*
        def profit(q):
            out = evaluate_swap_out(q, alpha, beta)
            return (out * p_sell) - q

        prof_opt = profit(q_star)
        self.assertGreater(prof_opt, 0.0)
        self.assertGreater(prof_opt, profit(q_star * 0.5))
        self.assertGreater(prof_opt, profit(q_star * 1.5))

    def test_solve_q_star_negative_spread(self):
        # Si el precio de venta es menor que la compra, Q* debe ser 0
        q_star = solve_q_star_linear_sell(1.0, 0.0001, p_sell=0.995, flash_fee_rate=0.0)
        self.assertEqual(q_star, 0.0)

    def test_solve_from_ticks_unprofitable(self):
        # Ticks iguales (0 spread)
        res = solve_from_ticks(
            sqrt_px_buy=2**96,
            sqrt_px_sell=2**96,
            liq_buy=1000000,
            liq_sell=1000000
        )
        self.assertFalse(res["profitable"])
        self.assertEqual(res["q_star"], 0.0)


if __name__ == "__main__":
    unittest.main()
