"""M0: hierarchical competition 1X2 prior baseline."""

from collections import Counter, defaultdict

from predictions.services.model_arena.metrics import (
    validate_probability_vector,
)


MODEL_KEY = "m0_league_prior"
MODEL_NAME = "M0 League Prior"

# Competition probability is shrunk toward the global 1X2 prior
# as if the global prior contributed this many matches.
SHRINKAGE_MATCHES = 100.0


class LeaguePriorModel:
    def __init__(
        self,
        *,
        global_counts,
        tournament_counts,
        shrinkage_matches=SHRINKAGE_MATCHES,
    ):
        self.global_counts = Counter(
            {
                int(key): int(value)
                for key, value in global_counts.items()
            }
        )
        self.tournament_counts = {
            int(tournament_id): Counter(
                {
                    int(key): int(value)
                    for key, value in counts.items()
                }
            )
            for tournament_id, counts
            in tournament_counts.items()
        }
        self.shrinkage_matches = float(
            shrinkage_matches
        )

        self.global_probabilities = (
            self._probabilities_from_counts(
                self.global_counts
            )
        )

    @staticmethod
    def _probabilities_from_counts(counts):
        total = sum(
            counts.get(outcome, 0)
            for outcome in (0, 1, 2)
        )

        if total <= 0:
            raise ValueError(
                "LeaguePriorModel requires "
                "at least one training target"
            )

        probabilities = tuple(
            counts.get(outcome, 0) / total
            for outcome in (0, 1, 2)
        )

        return validate_probability_vector(
            probabilities
        )

    @classmethod
    def fit(cls, targets):
        global_counts = Counter()
        tournament_counts = defaultdict(Counter)

        target_count = 0

        for target in targets:
            outcome = int(target.outcome)

            global_counts[outcome] += 1
            tournament_counts[
                target.tournament_id
            ][outcome] += 1

            target_count += 1

        if target_count == 0:
            raise ValueError(
                "No training targets for M0"
            )

        return cls(
            global_counts=global_counts,
            tournament_counts=tournament_counts,
        )

    def predict(self, target):
        counts = self.tournament_counts.get(
            target.tournament_id
        )

        if not counts:
            return self.global_probabilities

        tournament_total = sum(
            counts.get(outcome, 0)
            for outcome in (0, 1, 2)
        )

        alpha = self.shrinkage_matches

        probabilities = tuple(
            (
                counts.get(outcome, 0)
                + alpha
                * self.global_probabilities[outcome]
            )
            / (
                tournament_total
                + alpha
            )
            for outcome in (0, 1, 2)
        )

        return validate_probability_vector(
            probabilities
        )

    def to_dict(self):
        return {
            "model_key": MODEL_KEY,
            "model_name": MODEL_NAME,
            "shrinkage_matches": (
                self.shrinkage_matches
            ),
            "global_counts": {
                str(outcome): (
                    self.global_counts.get(
                        outcome,
                        0,
                    )
                )
                for outcome in (0, 1, 2)
            },
            "global_probabilities": list(
                self.global_probabilities
            ),
            "tournament_counts": {
                str(tournament_id): {
                    str(outcome): (
                        counts.get(
                            outcome,
                            0,
                        )
                    )
                    for outcome in (0, 1, 2)
                }
                for tournament_id, counts
                in self.tournament_counts.items()
            },
        }

    @classmethod
    def from_dict(cls, payload):
        if payload.get("model_key") != MODEL_KEY:
            raise ValueError(
                "Unexpected M0 artifact model key"
            )

        return cls(
            global_counts=payload[
                "global_counts"
            ],
            tournament_counts=payload[
                "tournament_counts"
            ],
            shrinkage_matches=payload[
                "shrinkage_matches"
            ],
        )
