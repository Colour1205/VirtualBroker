"""Judging a result: slice statistics, train-vs-validation verdicts and parameter sensitivity."""
from __future__ import annotations

from statistics import mean, median
from typing import Callable

from backend.app.backtesting.optimizer import SearchSpace

MIN_VALIDATION_TRADES = 3
HOLD_UP_RATIO = 0.5
NEIGHBOUR_KEEP = 0.7  # a neighbour "keeps" the edge when it scores at least this share of the best
STABLE_SHARE = 0.7


def return_histogram(returns: list[float], bins: int = 10) -> dict:
    """``bins`` equal-width bins over min..max: {"edges": [bins+1], "counts": [bins]}."""
    if not returns:
        return {"edges": [], "counts": []}
    low, high = min(returns), max(returns)
    width = (high - low) / bins
    counts = [0] * bins
    for value in returns:
        counts[min(bins - 1, int((value - low) / width)) if width else 0] += 1
    return {"edges": [low + width * i for i in range(bins)] + [high], "counts": counts}


def summarise_slices(metrics: list[dict]) -> dict:
    if not metrics:
        raise ValueError("There are no results to summarise")
    returns = [m["total_return"] for m in metrics]
    count = len(metrics)
    return {"slices": count,
            "profitable_pct": 100 * sum(r > 0 for r in returns) / count,
            "median_return": median(returns), "mean_return": mean(returns),
            "worst_return": min(returns), "best_return": max(returns),
            "worst_drawdown": min(m["max_drawdown"] for m in metrics),
            "median_drawdown": median(m["max_drawdown"] for m in metrics),
            "median_sharpe": median(m["sharpe"] for m in metrics),
            "beats_buy_hold_pct": 100 * sum(m["total_return"] > m["buy_hold_return"] for m in metrics) / count,
            "median_trades": median(m["trades"] for m in metrics)}


def degradation(train_score: float, validation_score: float) -> float | None:
    """Share of the training score lost on validation (0.3 = 30% worse); None if training had no edge."""
    return 1 - validation_score / train_score if train_score > 0 else None


def judge(train: dict, validation: dict, train_score: float, validation_score: float) -> dict:
    """``train``/``validation`` are backtest metrics. Returns {"verdict", "degradation", "reasons"}."""
    loss = degradation(train_score, validation_score)
    val_return, val_trades = validation["total_return"], validation["trades"]
    reasons = [f"It returned {train['total_return']:.1%} on the training period and "
               f"{val_return:.1%} on the period it had never seen."]
    if (validation_score >= HOLD_UP_RATIO * train_score and val_return > 0
            and val_trades >= MIN_VALIDATION_TRADES):
        verdict = "holds_up"
        reasons.append("The unseen period was profitable and kept at least half of the training score.")
    elif train["total_return"] > 0 and val_return < 0:
        verdict = "overfit"
        reasons.append("It made money on training but lost money on validation, which suggests the "
                       "settings were fitted to noise in the training period.")
    elif val_trades < MIN_VALIDATION_TRADES:
        verdict = "inconclusive"
        reasons.append(f"It made only {val_trades} trade{'s' if val_trades != 1 else ''} on the unseen "
                       f"period, too few to judge. Try a longer period.")
    else:
        verdict = "possibly_overfit"
        if val_return <= 0:
            reasons.append("It did not make money on the unseen period.")
        else:
            reasons.append("It stayed profitable on the unseen period but fell well short of the training score.")
    if loss is not None and verdict != "inconclusive":
        reasons.append(f"The score fell by {loss:.0%} from training to validation." if loss > 0
                       else "The score did not fall on validation.")
    return {"verdict": verdict, "degradation": loss, "reasons": reasons}


def sensitivity(best_params: dict, best_score: float, space: SearchSpace,
                score_params: Callable[[dict], float]) -> dict:
    """Re-score the best parameters' neighbours (each optimised param one step up and down)."""
    found = []
    for key, direction, params in space.neighbours(best_params):
        found.append({"param": key, "direction": direction, "value": params[key],
                      "params": params, "score": score_params(params)})
    if not found:
        return {"best_score": best_score, "neighbours": [], "stability": None,
                "label": "nothing to test: no parameter was optimised"}
    if best_score <= 0:
        stability = 0.0
    else:
        stability = sum(n["score"] >= NEIGHBOUR_KEEP * best_score for n in found) / len(found)
    label = "stable plateau" if stability >= STABLE_SHARE else "sensitive: a small change breaks it"
    return {"best_score": best_score, "neighbours": found, "stability": stability, "label": label}
