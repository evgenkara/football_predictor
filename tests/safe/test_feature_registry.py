"""ML-003A: SimpleTestCase forbids DB queries; synthetic CSV headers only."""
import csv
import io
import json
from dataclasses import FrozenInstanceError
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from football.services.point_in_time import FEATURE_COLUMNS
from predictions.services.global_dataset import COLUMNS, METADATA_COLUMNS, TARGET_COLUMNS
from predictions.services.feature_registry import (
    COLUMN_REGISTRY, FEATURE_PROFILES, describe_profile, get_feature_profile,
    get_metadata_columns, get_target_columns, validate_csv_header,
    validate_dataset_schema, validate_feature_columns,
)


class FeatureRegistryTests(SimpleTestCase):
    def test_registry_covers_actual_exporter_schema_and_roles(self):
        self.assertEqual(tuple(COLUMN_REGISTRY), COLUMNS)
        self.assertEqual(len(COLUMN_REGISTRY), 565)
        for role, expected in (("metadata", METADATA_COLUMNS), ("feature", FEATURE_COLUMNS),
                               ("target", TARGET_COLUMNS)):
            self.assertEqual(tuple(s.name for s in COLUMN_REGISTRY.values() if s.role == role), expected)
        self.assertEqual(get_metadata_columns(), METADATA_COLUMNS)
        self.assertEqual(get_target_columns(), TARGET_COLUMNS)
        self.assertTrue(set(METADATA_COLUMNS).isdisjoint(FEATURE_COLUMNS))
        self.assertTrue(set(TARGET_COLUMNS).isdisjoint(FEATURE_COLUMNS))
        for spec in COLUMN_REGISTRY.values():
            self.assertIn(spec.source, ("canonical_match", "rolling_results",
                                       "rolling_api_football_statistics", "elo", "derived"))
            self.assertIn(spec.optionality, ("always", "nullable_without_history",
                                            "nullable_without_observations"))

    def test_profiles_layers_counts_order_and_immutability(self):
        for name, count, layers in (
            ("core_v1", 130, {"core"}),
            ("core_stats_v1", 514, {"core", "statistics"}),
            ("core_stats_xg_v1", 538, {"core", "statistics", "xg"}),
            ("full_research_v1", 538, {"core", "statistics", "xg"}),
        ):
            with self.subTest(profile=name):
                columns = get_feature_profile(name)
                self.assertIsInstance(columns, tuple)
                self.assertEqual(columns, get_feature_profile(name))
                self.assertEqual(len(columns), count)
                self.assertEqual(len(set(columns)), count)
                self.assertEqual({COLUMN_REGISTRY[n].layer for n in columns}, layers)
                self.assertEqual(columns, tuple(n for n in FEATURE_COLUMNS if n in columns))
                self.assertTrue(set(columns).isdisjoint((*METADATA_COLUMNS, *TARGET_COLUMNS)))
        self.assertEqual(get_feature_profile(), get_feature_profile("core_v1"))
        self.assertLess(set(get_feature_profile("core_v1")), set(get_feature_profile("core_stats_v1")))
        self.assertLess(set(get_feature_profile("core_stats_v1")), set(get_feature_profile("core_stats_xg_v1")))
        with self.assertRaises(TypeError):
            FEATURE_PROFILES["core_v1"] = ()
        with self.assertRaises(TypeError):
            COLUMN_REGISTRY["match_id"] = None
        with self.assertRaises(FrozenInstanceError):
            COLUMN_REGISTRY["match_id"].role = "feature"

    def test_core_windows_and_enrichment_coverage(self):
        core = get_feature_profile()
        for side in ("home", "away"):
            for scope in ("overall", "venue"):
                for window in (5, 10, 20):
                    prefix = f"{side}_{scope}_last_{window}_"
                    for metric in ("matches", "points_per_match", "win_rate", "draw_rate", "loss_rate",
                                   "goals_for_avg", "goals_against_avg", "goal_difference_avg",
                                   "clean_sheet_rate", "failed_to_score_rate"):
                        self.assertIn(prefix + metric, core)
        for name in ("core_stats_v1", "core_stats_xg_v1"):
            columns = get_feature_profile(name)
            for column in columns:
                spec = COLUMN_REGISTRY[column]
                if spec.group in ("statistics", "xg"):
                    count = column.removesuffix("_avg") + "_count"
                    self.assertIn(count, columns)
                    self.assertEqual(COLUMN_REGISTRY[count].layer, spec.layer)
                    self.assertEqual(COLUMN_REGISTRY[count].group, "coverage")
        self.assertFalse(any(COLUMN_REGISTRY[n].source == "rolling_api_football_statistics" for n in core))

    def test_leakage_guards_all_targets_metadata_duplicates_unknown(self):
        for name in TARGET_COLUMNS:
            with self.assertRaisesMessage(ValueError, "target leakage"):
                validate_feature_columns((*get_feature_profile(), name))
        for name in METADATA_COLUMNS:
            with self.assertRaisesMessage(ValueError, "metadata in features"):
                validate_feature_columns((name,))
        with self.assertRaisesMessage(ValueError, "duplicate features"):
            validate_feature_columns((FEATURE_COLUMNS[0], FEATURE_COLUMNS[0]))
        with self.assertRaisesMessage(ValueError, "unknown features"):
            validate_feature_columns(("unregistered",))
        with patch.dict("predictions.services.feature_registry.__dict__",
                        FEATURE_PROFILES={"bad": (*get_feature_profile(), TARGET_COLUMNS[0])}):
            with self.assertRaisesMessage(ValueError, "target leakage"):
                validate_dataset_schema(COLUMNS, "bad")

    def test_schema_validation_failures(self):
        cases = (
            ((*COLUMNS, COLUMNS[0]), "duplicate columns"),
            ((*COLUMNS, "unknown"), "unknown columns"),
            (COLUMNS[1:], "missing required metadata"),
            (COLUMNS[:-1], "missing targets"),
            (tuple(n for n in COLUMNS if n != get_feature_profile()[0]), "missing selected profile features"),
        )
        for columns, message in cases:
            with self.subTest(message=message), self.assertRaisesMessage(ValueError, message):
                validate_dataset_schema(columns)
        for function in (get_feature_profile, describe_profile):
            with self.assertRaisesMessage(ValueError, "Unknown feature profile"):
                function("unknown")

    def test_strict_and_subset_headers(self):
        subset = (*METADATA_COLUMNS, *get_feature_profile(), *TARGET_COLUMNS)
        self.assertTrue(validate_dataset_schema(subset)["valid"])
        self.assertTrue(validate_dataset_schema(COLUMNS, strict=True)["valid"])
        self.assertTrue(validate_dataset_schema(reversed(COLUMNS))["valid"])
        for header in (subset, tuple(reversed(COLUMNS))):
            with self.assertRaisesMessage(ValueError, "strict schema mismatch"):
                validate_dataset_schema(header, strict=True)
        with self.assertRaisesMessage(ValueError, "missing selected profile features"):
            validate_dataset_schema(subset, "core_stats_v1")

    def test_csv_header_only_and_command_json(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "dataset.csv"
            with path.open("w", encoding="utf-8-sig", newline="") as stream:
                csv.writer(stream).writerow(COLUMNS)
                stream.write('"malformed data row deliberately not parsed')
            self.assertTrue(validate_csv_header(path, strict=True)["valid"])
            output = io.StringIO()
            call_command("inspect_feature_profile", "core_v1", "--csv-header", str(path),
                         "--strict", "--json", stdout=output)
            report = json.loads(output.getvalue())
            self.assertEqual(report["feature_count"], 130)
            self.assertEqual(sum(report["groups"].values()), 130)
            self.assertEqual(report["statistics_features"], 0)
            self.assertEqual(report["xg_features"], 0)
            self.assertEqual(report["targets_included"], 0)
            self.assertTrue(report["schema_validation"]["strict"])
            self.assertEqual(report["features"], list(get_feature_profile()))
            path.write_text("unknown\n", encoding="utf-8")
            with self.assertRaises(CommandError):
                call_command("inspect_feature_profile", "--csv-header", str(path), stdout=io.StringIO())
            path.write_text("", encoding="utf-8")
            with self.assertRaisesMessage(ValueError, "missing required metadata"):
                validate_csv_header(path)

    def test_command_text_and_errors(self):
        output = io.StringIO()
        call_command("inspect_feature_profile", "core_stats_xg_v1", stdout=output)
        for text in ("MAGICSCORE FEATURE PROFILE", "Feature count: 538", "Groups:",
                     "Statistics features: 384", "xG features: 24", "Targets included: 0"):
            self.assertIn(text, output.getvalue())
        for args in (("unknown",), ("--strict",), ("--csv-header", "/nonexistent/ml003a.csv")):
            with self.assertRaises(CommandError):
                call_command("inspect_feature_profile", *args, stdout=io.StringIO())
