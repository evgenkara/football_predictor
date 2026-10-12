"""Fit a research-only v0.9.2 artifact at an explicit historical cutoff."""

from django.core.management.base import BaseCommand, CommandError

from predictions.management.commands.fit_magicscore_v091 import parse_aware_timestamp
from predictions.services.magicscore_v092.ablations import ABLATION_NAMES
from predictions.services.magicscore_v092.ablation_training import fit_ablation_candidates
from predictions.services.magicscore_v092.training import fit_and_save


class Command(BaseCommand):
    help = "Fit immutable research-only Magicscore v0.9.2 artifacts"

    def add_arguments(self, parser):
        parser.add_argument("--cutoff", required=True)
        parser.add_argument("--output-dir")
        parser.add_argument("--output-root")
        parser.add_argument("--candidate", choices=("combined", "all", "recency_aligned", *ABLATION_NAMES),
                            default="combined")
        parser.add_argument("--universe-audit")
        parser.add_argument("--form-half-life", type=float, default=60.0)
        parser.add_argument("--elo-half-life", type=float, default=180.0)
        parser.add_argument("--ad-half-life", type=float, default=180.0)

    def handle(self, *args, **options):
        cutoff = parse_aware_timestamp(options["cutoff"], "--cutoff")
        candidate = options["candidate"]
        if candidate == "recency_aligned":
            if not options["output_dir"] or options["output_root"] or not options["universe_audit"]:
                raise CommandError("recency_aligned requires --output-dir and --universe-audit")
            if (options["form_half_life"], options["elo_half_life"],
                    options["ad_half_life"]) != (60.0, 180.0, 180.0):
                raise CommandError("Aligned A half-lives are frozen at 60/180/180 days")
            from predictions.services.magicscore_v092.recency_aligned_training import fit_recency_aligned
            try:
                manifest = fit_recency_aligned(cutoff, options["universe_audit"],
                                               options["output_dir"], self.stdout.write)
            except (FileExistsError, ValueError) as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write(self.style.SUCCESS(
                f"Created aligned Recency A: {manifest['training_sample_count']:,} targets"))
            return
        if candidate != "combined":
            if not options["output_root"] or options["output_dir"]:
                raise CommandError("Ablations require --output-root and no --output-dir")
            if (options["form_half_life"], options["elo_half_life"],
                    options["ad_half_life"]) != (60.0, 180.0, 180.0):
                raise CommandError("Ablation half-lives are frozen at 60/180/180 days")
            names = ABLATION_NAMES if candidate == "all" else (candidate,)
            def progress(message):
                self.stdout.write(message)
                self.stdout.flush()
            try:
                manifests = fit_ablation_candidates(cutoff, options["output_root"],
                                                    names, progress)
            except (FileExistsError, ValueError) as exc:
                raise CommandError(str(exc)) from exc
            self.stdout.write(self.style.SUCCESS(
                "Created immutable ablations: " + ", ".join(
                    f"{name} ({manifest['training_sample_count']:,})"
                    for name, manifest in manifests.items()
                )
            ))
            return
        if not options["output_dir"] or options["output_root"]:
            raise CommandError("Combined candidate requires --output-dir and no --output-root")
        try:
            manifest = fit_and_save(
                cutoff, options["output_dir"],
                form_half_life=options["form_half_life"],
                elo_half_life=options["elo_half_life"],
                ad_half_life=options["ad_half_life"],
            )
        except (FileExistsError, ValueError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            f"Created {manifest['model_version']} research artifacts: "
            f"{manifest['training_sample_count']} samples, cutoff={manifest['fit_cutoff']}"
        ))
