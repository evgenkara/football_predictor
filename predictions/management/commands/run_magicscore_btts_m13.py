"""Retrospective M13U/M13R BTTS fixed market-offset experiment only."""

from collections import Counter, defaultdict
from datetime import datetime
import gzip
import hashlib
import json
from pathlib import Path

import joblib
import numpy as np
from django.core.management.base import BaseCommand, CommandError
from django.db.models import F
from django.utils import timezone

from football.models import Match
from predictions.models import ApiFootballOddsSnapshot
from predictions.services.model_arena.btts_m13 import (
    CUTOFF, DAILY_FLOORS, EV_THRESHOLDS, FLOORS, K_VALUES, ODDS_BINS,
    R_FEATURES, U_FEATURES, btts_poisson, btts_result, correction_stats,
    daily_stats, fit_offset, in_universe, local_day, paired_market,
    read_inventory, replay_feature_rows, selection_stats, time_split,
    top_k_by_day, top_one, verify_model_hash, write_gzip_jsonl,
)
from predictions.services.model_arena.candidate_outcomes_v2 import load_freeze
from predictions.services.model_arena.market_residual_m10 import probability_metrics
from predictions.services.model_arena.models.poisson_context import predict_lambdas
from predictions.services.model_arena.models.poisson_rich_stats import predict_lambdas as predict_m6_lambdas
from predictions.services.model_arena.models.rich_stats_context import RichStatsFeatureState, load_complete_fp4a_stats
from predictions.services.model_arena.post_holdout import build_post_holdout_targets
from predictions.services.model_arena.prospective_v2 import sha256


DEFAULT_SOURCE = Path("artifacts/model_arena/market_universe_audit_v1/normalized_market_inventory.jsonl.gz")
DEFAULT_OUTPUT = Path("artifacts/model_arena/btts_m13_v1")
M12_SOURCE = Path("artifacts/model_arena/candidate_outcome_v2_backtest/candidate_outcome_v2_backtest.jsonl.gz")


def metric_table(rows, fields):
    return {name: probability_metrics(rows, [row[key] for row in rows]) for name, key in fields.items()}


def metric_delta(a, b):
    return {key: a[key]-b[key] for key in ("logloss", "brier", "roc_auc")}


def summary_lines(title, table):
    lines = [title, "MODEL          N    HIT  MEAN_P     CAL      LL   BRIER     AUC"]
    for name, item in table.items():
        auc = f"{item['roc_auc']:.4f}" if item["roc_auc"] is not None else "n/a"
        lines.append(f"{name:<12} {item['n']:4} {item['actual_hit_rate']:6.4f} "
                     f"{item['mean_predicted_probability']:7.4f} {item['calibration_gap']:+7.4f} "
                     f"{item['logloss']:7.4f} {item['brier']:7.4f} {auc:>7}")
    return lines


def fixed_policies(rows, probability_key, dates):
    ev_top = top_one(rows, probability_key)
    reliability_top = top_one(rows, probability_key, reliability=True)
    ev = {f"{t:.2f}": selection_stats([row for row in ev_top if row[probability_key]*row["median_odds"]-1 >= t], probability_key)
          for t in EV_THRESHOLDS}
    floors = {f"{p:.2f}": selection_stats([row for row in reliability_top if row[probability_key] >= p], probability_key)
              for p in FLOORS}
    daily_floor = {f"{p:.2f}": daily_stats([row for row in reliability_top if row[probability_key] >= p], dates)
                   for p in DAILY_FLOORS}
    top_k = {}
    for k in K_VALUES:
        picks, weakest = top_k_by_day(reliability_top, probability_key, k)
        top_k[str(k)] = dict(**selection_stats(picks, probability_key),
                             daily=daily_stats(picks, dates, k), mean_weakest_probability=weakest)
    return dict(ev=ev, floors=floors, daily_floor=daily_floor, top_k=top_k)


def m12_inventory(path):
    if not path.is_file():
        raise CommandError("M12 retrospective source missing")
    by_day = defaultdict(set)
    cutoff = datetime.fromisoformat(CUTOFF)
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if (row.get("mode") == "CLOSE" and row.get("rich_available") is True
                    and 1.4 <= float(row["odds"]) < 2.5
                    and datetime.fromisoformat(row["kickoff"]) >= cutoff):
                by_day[local_day(row["kickoff"])].add(int(row["match_id"]))
    return by_day


def report_text(report):
    lines = ["MAGICSCORE M13 BTTS ARENA v1", "RETROSPECTIVE DEVELOPMENT / NOT FRESH VALIDATION",
             "SOURCE", f"Inventory: {report['source']['path']} ({report['source']['sha256']})",
             f"Kickoff range: {report['source']['earliest_kickoff']} .. {report['source']['latest_kickoff']}",
             f"BTTS complete matches: {report['source']['complete_two_way_matches']}; PRIMARY candidate rows: {report['source']['primary_candidate_rows']}",
             "TRAIN / VALIDATION", f"U: {report['counts']['u_train']} / {report['counts']['u_validation']} rows; "
             f"R: {report['counts']['r_train']} / {report['counts']['r_validation']} rows",
             f"Matches U: {report['counts']['u_train_matches']} / {report['counts']['u_validation_matches']}; "
             f"R: {report['counts']['r_train_matches']} / {report['counts']['r_validation_matches']}",
             "OPTIMIZER", f"M13U: {report['optimizer']['u']}", f"M13R: {report['optimizer']['r']}"]
    lines += summary_lines("UNIVERSAL PROBABILITY QUALITY", report["quality"]["universal"])
    lines += summary_lines("RICH PROBABILITY QUALITY", report["quality"]["rich"])
    lines += ["DELTA (negative LogLoss/Brier is improvement)"]
    for key, values in report["delta"].items():
        lines.append(f"{key}: LL {values['logloss']:+.5f} Brier {values['brier']:+.5f} AUC {values['roc_auc']:+.5f}")
    lines += ["YES/NO CALIBRATION — exact validation rows"]
    for scope, outcomes in report["outcome_calibration"].items():
        lines.append(scope)
        for outcome, table in outcomes.items():
            lines += summary_lines(outcome, table)
    lines += ["ODDS BREAKDOWN — descriptive only"]
    for scope, bins in report["odds_breakdown"].items():
        lines.append(scope)
        for label, item in bins.items():
            lines.append(f"{label}: N={item['n']} hit={item['hit_rate']} market_LL={item['market_logloss']} M13_LL={item['m13_logloss']}")
    lines += ["EV SELECTION — median odds; ROI descriptive only"]
    for name, policies in report["policies"].items():
        lines.append(name)
        for threshold, item in policies["ev"].items():
            lines.append(f"EV>={threshold} N={item['n']} ACC={item['hit_rate']} ODDS={item['average_odds']} "
                         f"P={item['mean_probability']} EV={item['mean_predicted_ev']} PROFIT={item['profit_units']:.2f} ROI={item['roi']}")
    lines += ["PROBABILITY FLOORS — reliability top-one per match"]
    for name in ("M13U", "M13R"):
        lines.append(name)
        for floor, item in report["policies"][name]["floors"].items():
            lines.append(f"P>={floor} N={item['n']} ACC={item['hit_rate']} MEAN_P={item['mean_probability']} "
                         f"CAL={item['calibration_gap']} ODDS={item['average_odds']}")
    lines += ["DAILY AVAILABILITY — Europe/Kyiv, descriptive only"]
    for name in ("M13U", "M13R"):
        lines.append(name)
        for floor, item in report["policies"][name]["daily_floor"].items():
            lines.append(f"P>={floor}: {item}")
        for k, item in report["policies"][name]["top_k"].items():
            lines.append(f"TOP{k}: N={item['n']} ACC={item['hit_rate']} weakest_mean={item['mean_weakest_probability']} {item['daily']}")
    lines += ["INCREMENTAL VALUE VS 1X2 — inventory only; no combined strategy"]
    for day, item in report["incremental_daily_vs_1x2"].items():
        lines.append(f"{day}: {item}")
    lines += ["PRIMARY vs SHADOW — fixed Top-K, descriptive only"]
    for name, values in report["primary_vs_shadow"].items():
        lines.append(name)
        for k, item in values.items():
            lines.append(f"TOP{k}: {item}")
    lines += ["CORRECTION DISTRIBUTION"]
    for name, item in report["correction"].items():
        lines.append(f"{name}: {item}")
    lines += ["TOP STANDARDIZED RESIDUAL COEFFICIENTS"]
    for name, items in report["coefficients"].items():
        lines.append(f"{name}: " + ", ".join(f"{key}={value:+.4f}" for key, value in items))
    lines += ["DATA QUALITY", json.dumps(report["data_quality"], sort_keys=True),
              "PRIMARY decision: proper scoring first; no winner by ROI; no prospective freeze or collector."]
    return "\n".join(lines)+"\n"


class Command(BaseCommand):
    help = "Run isolated retrospective BTTS M13U/M13R fixed-offset research."

    def add_arguments(self, parser):
        parser.add_argument("--source", default=str(DEFAULT_SOURCE))
        parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT))
        parser.add_argument("--candidate-root", default="artifacts/model_arena/candidate_outcome_v2")

    def handle(self, *args, **options):
        source = Path(options["source"]).expanduser().resolve()
        audit_manifest_path = source.parent / "manifest.json"
        inventory, audit_manifest = read_inventory(source, audit_manifest_path)
        paired, market_quality = paired_market(inventory)
        candidate_root = Path(options["candidate_root"]).expanduser().resolve()
        freeze, freeze_hash = load_freeze(candidate_root)
        m2info, m6info = freeze["models"]["M2b"], freeze["models"]["M6"]
        for info in (m2info, m6info):
            verify_model_hash(info)
        m2, m6 = joblib.load(m2info["path"]), joblib.load(m6info["path"])
        # The audit inventory derives from these T24 snapshot FK match IDs.
        ids = set(paired)
        snapshots = {row["match_id"]: row for row in ApiFootballOddsSnapshot.objects.filter(
            snapshot_label="T24",
            match_id__in=ids, available=True, captured_at__lt=F("kickoff"),
            source_updated_at__lt=F("kickoff")).values(
                "match_id", "kickoff", "captured_at", "source_updated_at")}
        matches = {row["id"]: row for row in Match.objects.filter(id__in=ids, status="finished",
            home_score__isnull=False, away_score__isnull=False).values(
                "id", "start_timestamp", "home_score", "away_score")}
        source_quality = Counter()
        eligible = {}
        for match_id, pair in paired.items():
            snapshot, match = snapshots.get(match_id), matches.get(match_id)
            if snapshot is None:
                source_quality["missing_valid_source_snapshot"] += 1
            elif match is None:
                source_quality["missing_final_score"] += 1
            elif (snapshot["kickoff"].isoformat() != pair["YES"]["kickoff"]
                  or match["start_timestamp"] != snapshot["kickoff"]):
                source_quality["kickoff_mapping_mismatch"] += 1
            else:
                eligible[match_id] = pair
        selected_ids = {match_id for match_id, pair in eligible.items() if any(
            in_universe(pair[outcome]["median_odds"], "SHADOW") for outcome in ("YES", "NO"))}
        now = timezone.now()
        targets = build_post_holdout_targets(now)
        stats_by_match = load_complete_fp4a_stats(end=now)
        replay = replay_feature_rows(targets, selected_ids, RichStatsFeatureState(stats_by_match))
        missing_replay = selected_ids - set(replay)
        source_quality["missing_replay_features"] = len(missing_replay)
        match_ids = sorted(selected_ids & set(replay))
        if not match_ids:
            raise CommandError("No BTTS matches with leakage-safe replay features")
        fp3_x = np.asarray([replay[mid][1] for mid in match_ids], dtype=float)
        lh2, la2 = predict_lambdas(m2, fp3_x)
        rich_ids = [mid for mid in match_ids if replay[mid][2] is not None]
        rich_x = np.asarray([replay[mid][2] for mid in rich_ids], dtype=float)
        lh6, la6 = predict_m6_lambdas(m6, rich_x) if len(rich_ids) else ([], [])
        rich_lambda = {mid: (float(lh6[i]), float(la6[i])) for i, mid in enumerate(rich_ids)}
        replay_rows, candidates = [], []
        for index, mid in enumerate(match_ids):
            target = replay[mid][0]
            p2yes = float(btts_poisson(lh2[index], la2[index]))
            m6lh, m6la = rich_lambda.get(mid, (None, None))
            p6yes = float(btts_poisson(m6lh, m6la)) if m6lh is not None else None
            replay_rows.append(dict(match_id=mid, kickoff=target.kickoff.isoformat(),
                                    m2b_lambda_home=float(lh2[index]), m2b_lambda_away=float(la2[index]),
                                    m2b_btts_yes=p2yes, m6_available=m6lh is not None,
                                    m6_lambda_home=m6lh, m6_lambda_away=m6la, m6_btts_yes=p6yes))
            actual = btts_result(target.home_score, target.away_score)
            pair = eligible[mid]
            for outcome in ("YES", "NO"):
                source_row = pair[outcome]
                if not in_universe(source_row["median_odds"], "SHADOW"):
                    continue
                is_yes = outcome == "YES"
                p2 = p2yes if is_yes else 1-p2yes
                p6 = (p6yes if is_yes else 1-p6yes) if p6yes is not None else None
                candidates.append(dict(match_id=mid, kickoff=target.kickoff.isoformat(),
                    local_date=local_day(target.kickoff.isoformat()), outcome=outcome, hit=int(actual==outcome),
                    median_odds=float(source_row["median_odds"]), best_odds=float(source_row["best_odds"]),
                    bookmaker_count=int(source_row["bookmaker_count"]),
                    market_probability=pair["p_yes"] if is_yes else pair["p_no"],
                    m2b_lambda_home=float(lh2[index]), m2b_lambda_away=float(la2[index]),
                    m2b_btts_probability=p2, m6_available=p6 is not None,
                    m6_lambda_home=m6lh, m6_lambda_away=m6la, m6_btts_probability=p6,
                    poisson_avg_probability=(p2+p6)/2 if p6 is not None else None))
        candidates.sort(key=lambda row: (row["kickoff"], row["match_id"], 0 if row["outcome"] == "YES" else 1))
        primary = [row for row in candidates if in_universe(row["median_odds"], "PRIMARY")]
        shadow = candidates
        cutoff = datetime.fromisoformat(CUTOFF)
        u_train, u_valid = time_split(primary)
        r_train = [row for row in u_train if row["m6_available"]]
        r_valid = [row for row in u_valid if row["m6_available"]]
        if not all((u_train, u_valid, r_train, r_valid)):
            raise CommandError("M13 train/validation split empty")
        u_model, r_model = fit_offset(u_train), fit_offset(r_train, rich=True)
        u_valid_ids = {id(row) for row in u_valid}
        # Score every eligible validation row including 2.50–3.00 for descriptive coverage.
        shadow_valid = [row for row in shadow if datetime.fromisoformat(row["kickoff"]) >= cutoff]
        u_predictions = u_model.predict_proba(shadow_valid)
        rich_shadow = [row for row in shadow_valid if row["m6_available"]]
        r_predictions = r_model.predict_proba(rich_shadow)
        for row, p in zip(shadow_valid, u_predictions):
            row["m13u_probability"] = float(p)
            row["m13u_ev"] = float(p*row["median_odds"]-1)
        for row, p in zip(rich_shadow, r_predictions):
            row["m13r_probability"] = float(p)
            row["m13r_ev"] = float(p*row["median_odds"]-1)
        for row in shadow_valid:
            if not row["m6_available"]:
                row.update(m13r_probability=None, m13r_ev=None)
        u_quality = metric_table(u_valid, {"MARKET":"market_probability", "M2B_BTTS":"m2b_btts_probability", "M13U":"m13u_probability"})
        r_quality = metric_table(r_valid, {"MARKET":"market_probability", "M2B_BTTS":"m2b_btts_probability",
            "M6_BTTS":"m6_btts_probability", "POISSON_AVG":"poisson_avg_probability",
            "M13U":"m13u_probability", "M13R":"m13r_probability"})
        outcome_calibration = {}
        for scope, rows, fields in (("UNIVERSAL",u_valid,{"MARKET":"market_probability", "M2B_BTTS":"m2b_btts_probability", "M13U":"m13u_probability"}),
                                     ("RICH",r_valid,{"MARKET":"market_probability", "M2B_BTTS":"m2b_btts_probability", "M6_BTTS":"m6_btts_probability", "POISSON_AVG":"poisson_avg_probability", "M13U":"m13u_probability", "M13R":"m13r_probability"})):
            outcome_calibration[scope] = {outcome: metric_table([row for row in rows if row["outcome"]==outcome], fields)
                                          for outcome in ("YES","NO")}
        dates = sorted({row["local_date"] for row in u_valid})
        policies = {"MARKET":fixed_policies(u_valid,"market_probability",dates),
                    "M13U":fixed_policies(u_valid,"m13u_probability",dates),
                    "M13R":fixed_policies(r_valid,"m13r_probability",dates)}
        m12 = m12_inventory(M12_SOURCE)
        u_matches = defaultdict(set); r_matches = defaultdict(set)
        for row in u_valid: u_matches[row["local_date"]].add(row["match_id"])
        for row in r_valid: r_matches[row["local_date"]].add(row["match_id"])
        u_high = top_one(u_valid,"m13u_probability",reliability=True)
        r_high = top_one(r_valid,"m13r_probability",reliability=True)
        incremental = {}
        for day in sorted(set(dates)|set(m12)):
            baseline, u_set, r_set = m12[day], u_matches[day], r_matches[day]
            incremental[day] = dict(m12_primary_rich_matches=len(baseline), btts_universal_matches=len(u_set),
                btts_rich_matches=len(r_set), universal_not_in_m12=len(u_set-baseline),
                rich_not_in_m12=len(r_set-baseline),
                u_p65_not_in_m12=sum(row["local_date"]==day and row["m13u_probability"]>=.65 and row["match_id"] not in baseline for row in u_high),
                r_p65_not_in_m12=sum(row["local_date"]==day and row["m13r_probability"]>=.65 and row["match_id"] not in baseline for row in r_high))
        primary_vs_shadow = {}
        for name, key, base_rows in (("M13U","m13u_probability",u_valid),("M13R","m13r_probability",r_valid)):
            shadow_rows = [row for row in shadow_valid if name=="M13U" or row["m6_available"]]
            base_top = top_one(base_rows,key,reliability=True)
            shadow_top = top_one(shadow_rows,key,reliability=True)
            primary_vs_shadow[name] = {}
            for k in (3,5,10):
                bp, bw = top_k_by_day(base_top,key,k)
                sp, sw = top_k_by_day(shadow_top,key,k)
                bs, ss = selection_stats(bp,key), selection_stats(sp,key)
                bd, sd = daily_stats(bp,dates,k), daily_stats(sp,dates,k)
                primary_vs_shadow[name][str(k)] = dict(delta_n=ss["n"]-bs["n"],
                    delta_days_full_k=sd["days_full_k"]-bd["days_full_k"],
                    delta_accuracy=ss["hit_rate"]-bs["hit_rate"] if ss["n"] and bs["n"] else None,
                    delta_weakest_probability=sw-bw if sw is not None and bw is not None else None)
        odds_breakdown = {}
        for scope, rows, key in (("PRIMARY_U",u_valid,"m13u_probability"),
                                 ("PRIMARY_R",r_valid,"m13r_probability"),
                                 ("SHADOW_250_300",[row for row in shadow_valid if row["median_odds"]>=2.5],"m13u_probability")):
            odds_breakdown[scope] = {}
            for label, low, high in ODDS_BINS:
                group = [row for row in rows if low<=row["median_odds"]<high]
                odds_breakdown[scope][label] = dict(n=len(group), hit_rate=float(np.mean([row["hit"] for row in group])) if group else None,
                    market_logloss=probability_metrics(group,[row["market_probability"] for row in group])["logloss"] if group else None,
                    m13_logloss=probability_metrics(group,[row[key] for row in group])["logloss"] if group else None)
        def top_coeff(model):
            return [(name,float(value)) for name,value in sorted(zip(model.feature_names,model.coefficients),
                                                                  key=lambda item:(-abs(item[1]),item[0]))[:10]]
        report = dict(experiment="btts_m13_v1", warning="RETROSPECTIVE DEVELOPMENT / NOT FRESH VALIDATION",
            source=dict(path=str(source), sha256=sha256(source), earliest_kickoff=min(row["kickoff"] for row in inventory),
                        latest_kickoff=max(row["kickoff"] for row in inventory),
                        complete_two_way_matches=market_quality["complete_two_way_matches"],
                        primary_candidate_rows=len(primary)),
            counts=dict(u_train=len(u_train),u_validation=len(u_valid),r_train=len(r_train),r_validation=len(r_valid),
                u_train_matches=len({r["match_id"] for r in u_train}),u_validation_matches=len({r["match_id"] for r in u_valid}),
                r_train_matches=len({r["match_id"] for r in r_train}),r_validation_matches=len({r["match_id"] for r in r_valid})),
            optimizer=dict(u=u_model.optimizer,r=r_model.optimizer),
            quality=dict(universal=u_quality,rich=r_quality),
            delta={"M13U_vs_MARKET":metric_delta(u_quality["M13U"],u_quality["MARKET"]),
                   "M13R_vs_MARKET":metric_delta(r_quality["M13R"],r_quality["MARKET"]),
                   "M13R_vs_M13U":metric_delta(r_quality["M13R"],r_quality["M13U"])},
            outcome_calibration=outcome_calibration, odds_breakdown=odds_breakdown,
            policies=policies, incremental_daily_vs_1x2=incremental, primary_vs_shadow=primary_vs_shadow,
            correction=dict(M13U=correction_stats(u_model,u_valid),M13R=correction_stats(r_model,r_valid)),
            coefficients=dict(M13U=top_coeff(u_model),M13R=top_coeff(r_model)),
            data_quality=dict(market=market_quality,source=dict(source_quality),
                              complete_with_final_score=len(eligible), replay_matches=len(match_ids),
                              primary_matches=len({r["match_id"] for r in primary}),
                              shadow_matches=len({r["match_id"] for r in shadow})))
        output = Path(options["output_dir"]).expanduser().resolve()
        output.mkdir(parents=True,exist_ok=True)
        joblib.dump(u_model,output/"m13u_model.joblib")
        joblib.dump(r_model,output/"m13r_model.joblib")
        write_gzip_jsonl(output/"m13_replay_features.jsonl.gz",replay_rows)
        write_gzip_jsonl(output/"m13_validation_predictions.jsonl.gz",u_valid)
        (output/"m13_time_validation.json").write_text(json.dumps(report,indent=2,sort_keys=True)+"\n")
        text=report_text(report)
        (output/"m13_time_validation.txt").write_text(text)
        manifest=dict(experiment="btts_m13_v1", market="BTTS", source_inventory_path=str(source),
            source_inventory_sha256=sha256(source), source_audit_manifest_sha256=sha256(audit_manifest_path),
            historical_date_range=[report["source"]["earliest_kickoff"],report["source"]["latest_kickoff"]],
            m2b_artifact=m2info, m6_artifact=m6info, candidate_freeze_sha256=freeze_hash,
            feature_names_u=list(U_FEATURES),feature_names_r=list(R_FEATURES),cutoff=CUTOFF,
            train_validation_n=report["counts"],market_representative_price="median bookmaker odds",
            market_probability="two-way normalized no-vig",market_logit_coefficient=1.0,l2_lambda=1.0,
            random_split=False,hyperparameter_search=False,threshold_search=False,uses_market_data=True,
            warning=report["warning"],snapshot_mapping_quality=dict(source_quality),
            m12_inventory_source_sha256=sha256(M12_SOURCE),
            artifacts_sha256={name:sha256(output/name) for name in (
                "m13u_model.joblib","m13r_model.joblib","m13_replay_features.jsonl.gz",
                "m13_validation_predictions.jsonl.gz","m13_time_validation.json","m13_time_validation.txt")})
        (output/"manifest.json").write_text(json.dumps(manifest,indent=2,sort_keys=True)+"\n")
        self.stdout.write(text)
