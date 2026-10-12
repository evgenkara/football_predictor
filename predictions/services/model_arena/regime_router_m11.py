"""Research-only linear softmax mixture of MARKET, M7R and M10R."""

from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize
from scipy.special import softmax
from sklearn.preprocessing import StandardScaler

from .candidate_scorer_m7 import RICH_FEATURES, rich_vector
from .market_residual_m10 import ODDS_BINS, probability_metrics


EPS = 1e-6
L2_LAMBDA = 1.0
FEATURE_NAMES = (
    "odds", "market_probability", "market_rank", "is_market_favorite",
    "outcome_H", "outcome_D", "outcome_A",
    "m7r_probability", "m10r_probability",
    "m7r_market_gap", "m10r_market_gap", "m10r_m7r_gap",
    "m7r_market_abs_gap", "m10r_market_abs_gap", "m10r_m7r_abs_gap",
    "expert_probability_std", "expert_probability_range",
    "fp3_avg_probability", "rich_avg_probability", "all5_avg_probability",
    "fp3_probability_std", "fp3_probability_range",
    "five_model_probability_std", "five_model_probability_range",
    "m5_m6_abs_gap", "fp3_market_edge", "rich_market_edge",
    "all5_market_edge", "hours_to_kickoff",
)
M7_FEATURE_INDEX = {name: RICH_FEATURES.index(name) for name in RICH_FEATURES}
REFERENCE_FIELDS = (
    "odds", "market_probability", "market_rank", "is_market_favorite",
    "outcome_H", "outcome_D", "outcome_A", "fp3_avg_probability",
    "rich_avg_probability", "all5_avg_probability", "fp3_probability_std",
    "fp3_probability_range", "five_model_probability_std",
    "five_model_probability_range", "m5_m6_abs_gap", "fp3_market_edge",
    "rich_market_edge", "all5_market_edge",
)
EXPERTS = ("MARKET", "M7R", "M10R")
DISAGREEMENT_BINS = (("<0.02", 0.0, 0.02), ("0.02-0.05", 0.02, 0.05),
                     ("0.05-0.10", 0.05, 0.10), (">=0.10", 0.10, np.inf))


def expert_matrix(rows, m7_probabilities, m10_probabilities):
    matrix = np.column_stack((
        [float(row["market_probability"]) for row in rows],
        np.asarray(m7_probabilities, dtype=float), np.asarray(m10_probabilities, dtype=float),
    ))
    if (matrix.shape != (len(rows), 3) or not np.all(np.isfinite(matrix))
            or np.any((matrix < 0) | (matrix > 1))):
        raise ValueError("Invalid M11 expert probabilities")
    return matrix


def feature_vector(row, m7_probability, m10_probability):
    """Exact M7R context builder plus fixed expert disagreement features."""
    base = rich_vector(row)
    context = {name: float(base[M7_FEATURE_INDEX[name]]) for name in REFERENCE_FIELDS}
    market = context["market_probability"]
    m7, m10 = float(m7_probability), float(m10_probability)
    experts = np.asarray((market, m7, m10), dtype=float)
    values = {
        **context,
        "m7r_probability": m7, "m10r_probability": m10,
        "m7r_market_gap": m7 - market, "m10r_market_gap": m10 - market,
        "m10r_m7r_gap": m10 - m7,
        "m7r_market_abs_gap": abs(m7 - market),
        "m10r_market_abs_gap": abs(m10 - market),
        "m10r_m7r_abs_gap": abs(m10 - m7),
        "expert_probability_std": float(np.std(experts)),
        "expert_probability_range": float(np.ptp(experts)),
        "hours_to_kickoff": float(row["hours_to_kickoff"]),
    }
    output = np.asarray([values[name] for name in FEATURE_NAMES], dtype=float)
    if not np.all(np.isfinite(output)):
        raise ValueError("Non-finite M11 router feature")
    return output


def router_matrix(rows, experts):
    x = np.asarray([feature_vector(row, p7, p10)
                    for row, (_, p7, p10) in zip(rows, experts)], dtype=float)
    if x.shape != (len(rows), len(FEATURE_NAMES)) or not np.all(np.isfinite(x)):
        raise ValueError("M11 router matrix shape/finite mismatch")
    return x


def softmax_weights(gate_m7, gate_m10):
    logits = np.column_stack((np.zeros_like(gate_m7, dtype=float), gate_m7, gate_m10))
    weights = softmax(logits, axis=1)
    if (not np.all(np.isfinite(weights)) or np.any(weights < 0)
            or not np.allclose(np.sum(weights, axis=1), 1.0, atol=1e-12)):
        raise ValueError("Invalid M11 mixture weights")
    return weights


def mixture_probability(experts, weights):
    return np.sum(experts * weights, axis=1)


def _loss_and_gate_gradient(y, experts, weights):
    raw = mixture_probability(experts, weights)
    p = np.clip(raw, EPS, 1 - EPS)
    loss = -np.sum(y * np.log(p) + (1 - y) * np.log1p(-p))
    derivative = (p - y) / (p * (1 - p))
    derivative *= (raw > EPS) & (raw < 1 - EPS)
    gate_gradient = derivative[:, None] * weights[:, 1:] * (experts[:, 1:] - raw[:, None])
    return float(loss), gate_gradient


@dataclass
class StaticMixture:
    logits: np.ndarray
    weights: np.ndarray
    optimizer: dict
    l2_lambda: float = L2_LAMBDA
    probability_eps: float = EPS

    def predict(self, experts):
        return mixture_probability(experts, np.broadcast_to(self.weights, experts.shape))


@dataclass
class DynamicRouter:
    scaler: StandardScaler
    feature_names: tuple
    intercept_m7: float
    intercept_m10: float
    beta_m7: np.ndarray
    beta_m10: np.ndarray
    static_logits: np.ndarray
    static_weights: np.ndarray
    optimizer: dict
    l2_lambda: float = L2_LAMBDA
    probability_eps: float = EPS

    def predict(self, rows, experts):
        if tuple(self.feature_names) != FEATURE_NAMES or experts.shape != (len(rows), 3):
            raise ValueError("M11 model schema mismatch")
        x = self.scaler.transform(router_matrix(rows, experts))
        weights = softmax_weights(self.intercept_m7 + x @ self.beta_m7,
                                  self.intercept_m10 + x @ self.beta_m10)
        return mixture_probability(experts, weights), weights


def _optimizer_info(result, penalty):
    return dict(method="L-BFGS-B", success=bool(result.success),
                iterations=int(result.nit), objective=float(result.fun),
                message=str(result.message), maxiter=5000, ftol=1e-12,
                gtol=1e-8, penalty=penalty)


def fit_static(y, experts):
    """Two constant logits, fixed L2=1 on both logits for stability."""
    y = np.asarray(y, dtype=float)

    def objective(alpha):
        weights = softmax_weights(np.full(len(y), alpha[0]), np.full(len(y), alpha[1]))
        loss, gate_gradient = _loss_and_gate_gradient(y, experts, weights)
        return (loss + 0.5 * L2_LAMBDA * alpha @ alpha,
                np.sum(gate_gradient, axis=0) + L2_LAMBDA * alpha)

    result = minimize(objective, np.zeros(2), jac=True, method="L-BFGS-B",
                      options={"maxiter": 5000, "ftol": 1e-12, "gtol": 1e-8})
    if not result.success:
        raise RuntimeError(f"M11 STATIC optimizer failed: {result.message}")
    weights = softmax_weights(np.asarray([result.x[0]]), np.asarray([result.x[1]]))[0]
    return StaticMixture(np.asarray(result.x, dtype=float), weights,
                         _optimizer_info(result, "0.5 * lambda * sum(logits^2)"))


def fit_dynamic(rows, y, experts, static):
    y = np.asarray(y, dtype=float)
    scaler = StandardScaler().fit(router_matrix(rows, experts))
    x = scaler.transform(router_matrix(rows, experts))
    width = x.shape[1]

    def objective(parameters):
        intercepts = parameters[:2]
        beta7 = parameters[2:2 + width]
        beta10 = parameters[2 + width:]
        weights = softmax_weights(intercepts[0] + x @ beta7,
                                  intercepts[1] + x @ beta10)
        loss, gate_gradient = _loss_and_gate_gradient(y, experts, weights)
        penalty = 0.5 * L2_LAMBDA * (beta7 @ beta7 + beta10 @ beta10)
        gradient = np.concatenate((np.sum(gate_gradient, axis=0),
                                   x.T @ gate_gradient[:, 0] + L2_LAMBDA * beta7,
                                   x.T @ gate_gradient[:, 1] + L2_LAMBDA * beta10))
        return loss + penalty, gradient

    initial = np.zeros(2 + 2 * width)
    initial[:2] = static.logits
    result = minimize(objective, initial, jac=True, method="L-BFGS-B",
                      options={"maxiter": 5000, "ftol": 1e-12, "gtol": 1e-8})
    if not result.success:
        raise RuntimeError(f"M11 DYNAMIC optimizer failed: {result.message}")
    return DynamicRouter(scaler, FEATURE_NAMES, float(result.x[0]), float(result.x[1]),
                         np.asarray(result.x[2:2 + width]),
                         np.asarray(result.x[2 + width:]),
                         static.logits.copy(), static.weights.copy(),
                         _optimizer_info(result, "0.5 * lambda * sum(beta_7^2 + beta_10^2); intercepts unpenalized"))


def weight_analysis(rows):
    weights = np.asarray([[r["weight_market"], r["weight_m7r"], r["weight_m10r"]]
                          for r in rows], dtype=float)
    top = np.argmax(weights, axis=1)  # Stable MARKET/M7R/M10R tie order.
    return {name: dict(mean=float(np.mean(weights[:, index])),
                       median=float(np.median(weights[:, index])),
                       p10=float(np.percentile(weights[:, index], 10)),
                       p90=float(np.percentile(weights[:, index], 90)),
                       top_weight_share=float(np.mean(top == index)))
            for index, name in enumerate(EXPERTS)}


def regime_breakdowns(rows):
    def describe(items):
        if not items:
            return dict(n=0, mean_weights=None, m11_logloss=None)
        return dict(n=len(items), mean_weights={
            name: float(np.mean([row[field] for row in items]))
            for name, field in (("MARKET", "weight_market"),
                                ("M7R", "weight_m7r"), ("M10R", "weight_m10r"))},
            m11_logloss=probability_metrics(items, [row["dynamic_probability"] for row in items])["logloss"])
    return dict(
        outcome={key: describe([row for row in rows if row["outcome_key"] == key])
                 for key in ("H", "D", "A")},
        odds={label: describe([row for row in rows if low <= row["odds"] < high])
              for label, low, high in ODDS_BINS},
        expert_disagreement={label: describe([row for row in rows
                                              if low <= row["expert_probability_range"] < high])
                             for label, low, high in DISAGREEMENT_BINS},
    )
