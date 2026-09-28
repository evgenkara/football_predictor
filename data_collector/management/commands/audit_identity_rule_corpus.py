"""Read-only, bounded audit of identity rules against current team data."""

from django.core.management.base import BaseCommand, CommandError

from data_collector.identity.rule_corpus import (
    CorpusLimitExceeded,
    canonical_name_ambiguities,
    evaluate_baseline,
    evaluate_current_corpus,
    evaluate_golden_candidates,
    load_current_identity_corpus,
)


class Command(BaseCommand):
    help = "Audit identity-rule collisions against the bounded current team corpus."

    def add_arguments(self, parser):
        parser.add_argument("--chunk-size", type=int, default=500)
        parser.add_argument("--examples", type=int, default=10)
        parser.add_argument("--max-entities", type=int, default=20_000)

    def handle(self, *args, **options):
        chunk_size = options["chunk_size"]
        example_limit = options["examples"]
        max_entities = options["max_entities"]
        if chunk_size < 1:
            raise CommandError("--chunk-size must be at least 1")
        if example_limit < 0:
            raise CommandError("--examples cannot be negative")
        if max_entities < 1:
            raise CommandError("--max-entities must be at least 1")

        try:
            corpus = load_current_identity_corpus(
                chunk_size=chunk_size,
                max_entities=max_entities,
            )
        except (CorpusLimitExceeded, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        results = evaluate_current_corpus(corpus, example_limit=example_limit)
        candidates = evaluate_golden_candidates(corpus, results)
        baseline = evaluate_baseline(corpus.names, example_limit=example_limit)
        ambiguities = canonical_name_ambiguities(corpus, example_limit=example_limit)

        self.stdout.write("IDENTITY RULE CORPUS SAFETY v1")
        self.stdout.write("")
        self.stdout.write("CORPUS")
        self.stdout.write(f"teams: {corpus.teams}")
        self.stdout.write(f"external identities: {corpus.external_identities}")
        self.stdout.write(f"unique names: {corpus.unique_names}")
        self.stdout.write(f"canonical entities: {corpus.canonical_entities}")
        self.stdout.write("")
        self.stdout.write("BASELINE COLLISIONS")
        self.stdout.write(f"keys: {baseline.collision_keys}")
        self.stdout.write(f"entities: {baseline.colliding_entities}")
        for example in baseline.collision_examples:
            self.stdout.write(
                f"PREEXISTING_CORPUS_COLLISION: key={example['normalized']!r} "
                f"entities={example['canonical_team_ids']} "
                f"observations={example['observations']}"
            )
        self.stdout.write("")
        self.stdout.write("RULE FAMILY SUMMARY")
        self.stdout.write(
            "family | names evaluated | baseline collision keys | "
            "transformed collision keys | NEW collision keys | "
            "NEW colliding entities | semantic conflicts | classification"
        )
        for result in results:
            self.stdout.write(
                f"{result.family} | {result.names_evaluated} | "
                f"{result.baseline_collision_keys} | "
                f"{result.transformed_collision_keys} | "
                f"{result.new_collision_keys} | {result.new_colliding_entities} | "
                f"{result.semantic_conflicts} | {result.classification.value}"
            )

        self.stdout.write("")
        self.stdout.write("COLLISION EXAMPLES")
        printed = False
        for result in results:
            self.stdout.write(
                f"{result.family}: baseline_collision_keys="
                f"{result.baseline_collision_keys} transformed_collision_keys="
                f"{result.transformed_collision_keys} NEW_COLLISION_KEYS="
                f"{result.new_collision_keys} NEW_COLLIDING_ENTITY_PAIRS="
                f"{result.new_colliding_entity_pairs} preexisting_collision_keys="
                f"{result.preexisting_collision_keys} unchanged_collision_keys="
                f"{result.unchanged_collision_keys}"
            )
            for example in result.collision_examples:
                printed = True
                if example["classification"] == "RULE_INDUCED_COLLISION":
                    self.stdout.write("RULE_INDUCED_COLLISION")
                    self.stdout.write(
                        f"entity A: {example['entity_a']} | original name A: "
                        f"{example['original_name_a']!r} | baseline key A: "
                        f"{example['baseline_key_a']!r}"
                    )
                    self.stdout.write(
                        f"entity B: {example['entity_b']} | original name B: "
                        f"{example['original_name_b']!r} | baseline key B: "
                        f"{example['baseline_key_b']!r}"
                    )
                    self.stdout.write(
                        f"transformed key: {example['transformed_key']!r} | "
                        f"rule family: {example['rule_family']}"
                    )
                else:
                    self.stdout.write(
                        "PREEXISTING_CORPUS_COLLISION: "
                        f"baseline_key={example['baseline_key']!r} "
                        f"entities={example['canonical_team_ids']} "
                        f"rule_family={example['rule_family']}"
                    )
        if not printed:
            self.stdout.write("none")

        self.stdout.write("")
        self.stdout.write("CANONICAL NAME AMBIGUITIES")
        if not ambiguities:
            self.stdout.write("none")
        for ambiguity in ambiguities:
            self.stdout.write(
                f"normalized name: {ambiguity['normalized_name']!r} | "
                f"team IDs: {ambiguity['team_ids']} | "
                f"ambiguous: {ambiguity['is_ambiguous']}"
            )
            for team in ambiguity["teams"]:
                self.stdout.write(
                    f"team ID={team['team_id']} | names={team['names']} | "
                    f"short names={team['short_names']} | "
                    f"country_code={team['country_code']} | gender={team['gender']}"
                )

        self.stdout.write("")
        self.stdout.write("ENTITY-SPECIFIC CANDIDATES")
        for row in candidates:
            self.stdout.write(
                f"{row['left']} <-> {row['right']} | {row['family']} | "
                f"left_entities={row['left_entities']} | "
                f"right_entities={row['right_entities']} | "
                f"shared_entities={row['shared_entities']} | "
                f"{row['classification'].value}"
            )

        self.stdout.write("")
        self.stdout.write("SAFETY")
        self.stdout.write("database writes: 0")
        self.stdout.write("external HTTP: 0")
        self.stdout.write("production matcher changes: 0")
