#!/usr/bin/env python3
"""Meaningful post-export checks, only after actually running Lean."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maam import Calculator, Corpus

def require(condition, message="lean smoke check failed"):
    if not condition:
        raise AssertionError(message)


calc = Calculator(Corpus.load(sys.argv[1]))
for name in ("Demo.andRight", "Demo.modusPonens", "Demo.andSwap"):
    require(calc.raw[name]["eligible_for_score"], calc.raw[name])
require(calc.raw["Demo.admittedExample"]["admitted_dependency"], "admittedExample must be tainted")
require(calc.raw["Demo.admittedExample"]["score"] is None, "admittedExample must have score None")
and_right = calc.raw["Demo.andRight"]
require(and_right["wrapped_signature"] == 3, f"wrapped_signature={and_right['wrapped_signature']}")
require(and_right["wrapped_body"] == 4, f"wrapped_body={and_right['wrapped_body']}")
require(and_right["T0"]["value"] == 1, f"T0={and_right['T0']}")
require(and_right["I0"]["value"] == 4/3, f"I0={and_right['I0']}")
require(calc.convergence["l1_residual"] < 1e-12, f"l1_residual={calc.convergence['l1_residual']}")
print("Lean smoke checks passed; normal theorems eligible and sorry excluded.")
