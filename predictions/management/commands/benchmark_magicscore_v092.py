"""Evaluate a frozen v0.9.2 candidate against paired v0.9.1 snapshots."""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.management.commands.fit_magicscore_v091 import parse_aware_timestamp
from predictions.services.magicscore_v092.ablation_benchmark import run_ablation_benchmark
from predictions.services.magicscore_v092.benchmark import run_benchmark


class Command(BaseCommand):
    help = "Run a chronological, paired research benchmark (no training or production writes)"

    def add_arguments(self, parser):
        parser.add_argument("--artifact-dir")
        parser.add_argument("--ablation-study", action="store_true")
        parser.add_argument("--output-root")
        parser.add_argument("--combined-dir")
        parser.add_argument("--evaluation-end")
        parser.add_argument("--baseline-dir", required=True)
        parser.add_argument("--development-end", required=True)
        parser.add_argument("--output-json", required=True)
        parser.add_argument("--form-half-life", type=float, default=60.0)
        parser.add_argument("--elo-half-life", type=float, default=180.0)
        parser.add_argument("--ad-half-life", type=float, default=180.0)

    def handle(self, *args, **options):
        boundary = parse_aware_timestamp(options["development_end"], "--development-end")
        text_path = Path(options["output_json"]).with_suffix(".txt")
        if text_path.exists():
            raise CommandError(f"Refusing to overwrite benchmark: {text_path}")
        def progress(message):
            self.stdout.write(message)
            self.stdout.flush()
        if options["ablation_study"]:
            if not all((options["output_root"], options["combined_dir"], options["evaluation_end"])):
                raise CommandError("Ablation study requires --output-root, --combined-dir, and --evaluation-end")
            if options["artifact_dir"]:
                raise CommandError("Ablation study uses --output-root, not --artifact-dir")
            evaluation_end = parse_aware_timestamp(options["evaluation_end"], "--evaluation-end")
            try:
                report = run_ablation_benchmark(
                    options["output_root"], options["combined_dir"], options["baseline_dir"],
                    boundary, evaluation_end, options["output_json"], progress)
            except (FileExistsError, ValueError) as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write(self.style.SUCCESS(
                f"Wrote ablation report; development logloss selection="
                f"{report['development_logloss_selection']}"
            ))
            return
        if not options["artifact_dir"]:
            raise CommandError("Single-candidate benchmark requires --artifact-dir")
        try:
            report = run_benchmark(options["artifact_dir"], options["baseline_dir"],
                                   boundary, options["output_json"], progress,
                                   form_half_life=options["form_half_life"],
                                   elo_half_life=options["elo_half_life"],
                                   ad_half_life=options["ad_half_life"])
        except (FileExistsError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        lines = [f"Magicscore v0.9.2 research benchmark: {report['candidate_id']} {report['verdict']}",
                 f"fit_cutoff={report['fit_cutoff']}",
                 f"development_end={report['development_end']}",
                 f"available={report['snapshots_available']} omitted={report['omitted']}",
                 f"late_out_of_order_team_rows_skipped={report['late_out_of_order_team_rows_skipped']}",
                 f"holdout_gain_outside_tiny_confidence_bands={report['holdout_gain_outside_tiny_confidence_bands']}"]
        for period in ("development", "holdout"):
            for model in ("v091", "v092"):
                metrics = report[period][model]
                lines.append(f"{period} {model}: N={metrics['n']} accuracy={metrics.get('accuracy')} "
                             f"logloss={metrics.get('multiclass_logloss')} "
                             f"brier={metrics.get('multiclass_brier')} "
                             f"draw_auc={metrics.get('draw_auc')} "
                             f"draw_ap={metrics.get('draw_average_precision')} "
                             f"actual_draw_rate={metrics.get('actual_draw_rate')} "
                             f"predicted_draw_count={metrics.get('predicted_draw_count')} "
                             f"p_draw_actual_draw={metrics.get('p_draw_actual_draw')} "
                             f"p_draw_actual_non_draw={metrics.get('p_draw_actual_non_draw')}")
                lines.append(f"  H/A: {metrics.get('ha')}")
                for section in ("confidence_bands", "recency_broad", "recency_bands", "raw_coverage_bands"):
                    lines.append(f"  {section}:")
                    for label, group in metrics.get(section, {}).items():
                        lines.append(f"    {label}: N={group['n']} accuracy={group.get('accuracy')} "
                                     f"mean_confidence={group.get('mean_confidence')} "
                                     f"gap={group.get('calibration_gap')} "
                                     f"draw_rate={group.get('actual_draw_rate')}")
        text_path.write_text("\n".join(lines) + "\n")
        self.stdout.write(self.style.SUCCESS(f"Wrote {options['output_json']} and {text_path}"))
