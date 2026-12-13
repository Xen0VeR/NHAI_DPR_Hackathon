"""Calibration (build spec section 10.1).

One temperature per question type, fitted on labelled data by minimising the
negative log likelihood. The work is done on the log of the model probabilities:
divide by the temperature and normalise again.
"""
from __future__ import annotations

import math
import random
from typing import Sequence

import numpy as np
from scipy.optimize import minimize_scalar

EPS = 1e-9


def apply_temperature(probs: dict[str, float], temperature: float) -> dict[str, float]:
    """Rescale a probability vector with a temperature. T = 1 returns it unchanged."""
    if not probs:
        return {}
    if temperature is None or abs(temperature - 1.0) < 1e-12:
        return dict(probs)
    keys = list(probs)
    logp = np.log(np.clip(np.array([probs[k] for k in keys], dtype=float), EPS, 1.0)) / float(temperature)
    logp -= logp.max()
    p = np.exp(logp)
    p /= p.sum()
    return {k: float(v) for k, v in zip(keys, p)}


def nll(items: Sequence[tuple[dict[str, float], str]], temperature: float) -> float:
    """Mean negative log likelihood of the true labels. items: (probs, true label)."""
    total = 0.0
    for probs, label in items:
        p = apply_temperature(probs, temperature).get(label, 0.0)
        total -= math.log(max(p, EPS))
    return total / max(len(items), 1)


def fit_temperature(items: Sequence[tuple[dict[str, float], str]]) -> float:
    """Temperature that minimises the negative log likelihood. 1.0 when there is no data."""
    if not items:
        return 1.0
    res = minimize_scalar(lambda t: nll(items, t), bounds=(0.05, 20.0), method="bounded")
    return float(res.x) if res.success else 1.0


def accuracy(items: Sequence[tuple[dict[str, float], str]]) -> float:
    if not items:
        return float("nan")
    hits = sum(1 for probs, label in items if probs and max(probs, key=probs.get) == label)
    return hits / len(items)


def ece(items: Sequence[tuple[dict[str, float], str]], temperature: float = 1.0, bins: int = 10) -> float:
    """Expected calibration error with equal width bins on the top probability."""
    if not items:
        return float("nan")
    conf, hit = [], []
    for probs, label in items:
        p = apply_temperature(probs, temperature)
        top = max(p, key=p.get)
        conf.append(p[top])
        hit.append(1.0 if top == label else 0.0)
    conf_a, hit_a = np.array(conf), np.array(hit)
    edges = np.linspace(0.0, 1.0, bins + 1)
    total = 0.0
    for i in range(bins):
        lo, hi = edges[i], edges[i + 1]
        mask = (conf_a > lo) & (conf_a <= hi) if i > 0 else (conf_a >= lo) & (conf_a <= hi)
        if mask.any():
            total += mask.mean() * abs(hit_a[mask].mean() - conf_a[mask].mean())
    return float(total)


def split_halves(items: list, seed: int) -> tuple[list, list]:
    """Split the labels in two halves with a fixed seed."""
    idx = list(range(len(items)))
    random.Random(seed).shuffle(idx)
    half = len(idx) // 2
    return [items[i] for i in idx[:half]], [items[i] for i in idx[half:]]


def calibration_report(items: list[tuple[dict[str, float], str]], seed: int) -> dict:
    """Fit on the first half, report accuracy and ECE on the second half, before and after."""
    fit_half, test_half = split_halves(items, seed)
    t = fit_temperature(fit_half)
    return {
        "n": len(items), "n_fit": len(fit_half), "n_test": len(test_half),
        "temperature": round(t, 4),
        "accuracy": accuracy(test_half),
        "ece_before": ece(test_half, 1.0),
        "ece_after": ece(test_half, t),
        "nll_before": nll(test_half, 1.0) if test_half else float("nan"),
        "nll_after": nll(test_half, t) if test_half else float("nan"),
    }
