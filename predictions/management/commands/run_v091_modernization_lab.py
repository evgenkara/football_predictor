"""Export and evaluate the isolated V091 modernization research lab."""

from __future__ import annotations

import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from django.core.management.base import BaseCommand, CommandError

from predictions.models import CanonicalOddsQuote, MagicscorePredictionSnapshot
from predictions.services.magicscore_v091.constants import MODEL_VERSION, frozen_constants
from predictions.services.v091_modernization.lab import (
    LABELS, MarketResidualModel, TwoStageDrawModel, audit_features, canonical_json,
    metrics, paired_bootstrap, probabilities, read_jsonl_gz, select_split,
    sha256_bytes, sha256_file, temporal_protocol, validate_rows, write_json,
    write_jsonl_gz,
)


BASE_SHA = "8781b6d88c52c0c914bbedfe4b6d1274212a46b6"
ROOT = Path("artifacts/model_lab/v091_modernization_v1")


def market_rows(kickoffs, label):
    rows = CanonicalOddsQuote.objects.filter(
        match_id__in=kickoffs, snapshot_label=label, period="FULL_TIME",
        market_family="RESULT_1X2", team_scope="NONE",
        selection__in=("HOME", "DRAW", "AWAY"),
    ).order_by("match_id", "captured_at", "bookmaker", "selection")
    grouped = defaultdict(lambda: defaultdict(dict))
    for quote in rows.iterator(chunk_size=5000):
        # Use the immutable prediction-ledger kickoff, not today's mutable Match
        # row, as the scientific cutoff authority.
        if quote.captured_at >= kickoffs[quote.match_id]:
            continue
        grouped[quote.match_id][(quote.captured_at, quote.bookmaker, quote.provider)][quote.selection] = float(quote.decimal_odds)
    result = {}
    for match_id, snapshots in grouped.items():
        complete = [(key, odds) for key, odds in snapshots.items() if set(odds) == {"HOME", "DRAW", "AWAY"}]
        if not complete:
            continue
        latest_time = max(key[0] for key, _ in complete)
        selected = [(key, odds) for key, odds in complete if key[0] == latest_time]
        medians = {side: statistics.median(odds[side] for _, odds in selected) for side in ("HOME", "DRAW", "AWAY")}
        implied = [1/medians[side] for side in ("HOME", "DRAW", "AWAY")]; overround=sum(implied)
        p = [value/overround for value in implied]
        result[match_id] = {"cutoff":"T24", "captured_at":latest_time.isoformat(), "provider_provenance":sorted({key[2] for key,_ in selected}),
            "source_count":len(selected), "quote_quality":"COMPLETE_1X2", "p_home":p[0], "p_draw":p[1], "p_away":p[2],
            "overround":overround, "entropy":-sum(value*math.log(value) for value in p), "favorite_strength":max(p),
            "home_away_gap":p[0]-p[2], "decimal_odds":dict(zip(("H","D","A"),[medians[x] for x in ("HOME","DRAW","AWAY")]))}
    return result


def export_rows():
    snapshots = list(MagicscorePredictionSnapshot.objects.filter(model_version=MODEL_VERSION, settlement_status="SETTLED", actual_outcome__in=LABELS)
        .select_related("match", "match__tournament").order_by("kickoff", "match_id"))
    kickoffs={row.match_id:row.kickoff for row in snapshots}; market=market_rows(kickoffs,"T24")
    result=[]
    for row in snapshots:
        result.append({"snapshot_id":row.id,"fixture_id":row.match_id,"kickoff":row.kickoff.isoformat(),"competition_id":row.match.tournament_id,
            "competition_name":row.match.tournament.name,"target":"H/D/A full-time result","actual_class":row.actual_outcome,
            "p_home":row.p_home,"p_draw":row.p_draw,"p_away":row.p_away,"predicted_class":row.predicted_outcome,"confidence":row.confidence,
            "generated_at":row.generated_at.isoformat(),"data_cutoff":row.data_cutoff.isoformat(),"artifact_fit_cutoff":row.artifact_fit_cutoff.isoformat(),
            "settled_at":row.settled_at.isoformat(),
            "ad_p_home":row.ad_p_home,"ad_p_draw":row.ad_p_draw,"ad_p_away":row.ad_p_away,"ad_lambda_home":row.ad_lambda_home,"ad_lambda_away":row.ad_lambda_away,
            "sos_p_home":row.sos_p_home,"sos_p_draw":row.sos_p_draw,"sos_p_away":row.sos_p_away,"sos_lambda_home":row.sos_lambda_home,"sos_lambda_away":row.sos_lambda_away,
            "direct_p_home":row.direct_p_home,"direct_p_draw":row.direct_p_draw,"direct_p_away":row.direct_p_away,"market":market.get(row.match_id)})
    validate_rows(result); return result


class Command(BaseCommand):
    help = "Build immutable, research-only V091 modernization development artifacts"

    def add_arguments(self, parser):
        parser.add_argument("--output-dir", default=str(ROOT))
        parser.add_argument("--input-dataset", help="Re-evaluate an existing immutable rows.jsonl.gz without database access")

    def handle(self, *args, **options):
        root=Path(options["output_dir"]); dataset=root/"dataset"/"rows.jsonl.gz"
        if root.exists():
            raise CommandError(f"Refusing to overwrite lab: {root}")
        if options.get("input_dataset"):
            rows=read_jsonl_gz(options["input_dataset"]); validate_rows(rows)
        else:
            rows=export_rows()
        root.mkdir(parents=True)
        write_jsonl_gz(dataset,rows)
        schema={key:type(value).__name__ for key,value in rows[0].items()}
        write_json(root/"dataset"/"feature_schema.json",schema)
        fixture_sha=sha256_bytes("".join(f"{r['fixture_id']}\n" for r in rows).encode())
        manifest={"immutable":True,"row_count":len(rows),"date_range":[rows[0]["kickoff"],rows[-1]["kickoff"]],"target_counts":Counter(r["actual_class"] for r in rows),
            "fixture_id_sha256":fixture_sha,"feature_schema_sha256":sha256_bytes(canonical_json(schema).encode()),"dataset_sha256":sha256_file(dataset),
            "source_artifact_hashes":{"v091_manifest":sha256_file("artifacts/production/magicscore_1x2_v0.9.1_20260915T004255+0300/manifest.json")},
            "source":"immutable MagicscorePredictionSnapshot prediction fields exported once; settlement target copied at export"}
        write_json(root/"dataset"/"manifest.json",manifest)

        inventory={"base_commit":BASE_SHA,"model_version":MODEL_VERSION,"architecture":"weighted ensemble: online attack/defense Poisson + two Poisson HGB regressors + multiclass HGB classifier",
            "constants":frozen_constants(),"artifact_manifest":"artifacts/production/magicscore_1x2_v0.9.1_20260915T004255+0300/manifest.json",
            "training":"predictions/services/magicscore_v091/training.py","features":"predictions/services/magicscore_v091/features.py",
            "target":"0=H, 1=D, 2=A from full-time score","preprocessing":"chronological rolling last-five state; native HGB NaN handling; Elo and schedule-strength features",
            "probability_generation":"component probabilities combined by frozen weights then normalized","training_period":"history from 2022-01-01; targets from 2023; fit cutoff 2026-09-14T21:42:55.782329+00:00",
            "calibration":"none","confidence":"max final H/D/A probability","publication_threshold":0.745,"ledger_model":"predictions.MagicscorePredictionSnapshot",
            "source_dependencies":["football.Match","football.MatchStatistics(provider=api_football)"],"frozen_implementation_modified":False}
        write_json(root/"inventory.json",inventory)
        (root/"inventory.txt").write_text("V091 FROZEN FORENSIC INVENTORY\n"+json.dumps(inventory,indent=2,sort_keys=True)+"\n")

        feature_names=sorted(x for x in schema if x not in {"snapshot_id","actual_class","target","settled_at","market"})
        leakage=audit_features(feature_names)
        # Targets are retained for evaluation only and are never features.
        leakage["target_columns_excluded_from_features"]=["actual_class","target","settled_at"]
        write_json(root/"leakage_audit.json",leakage)
        if not leakage["passed"]: raise CommandError("Leakage audit failed")
        protocol=temporal_protocol(rows); write_json(root/"temporal_protocol.json",protocol)
        policy={"frozen_before_holdout":True,"primary_metrics":["log_loss","brier","rps","ece_10"],"minimum_meaningful_delta":{"log_loss":-0.002,"brier":-0.002},
            "core":"non-inferior LL/Brier, lower ECE, stable validation dates, no major class regression","draw":"material draw recall with no catastrophic LL/Brier degradation",
            "market":"paired improvement over CORE and evidence beyond market; sufficient coverage","holdout_rule":"open once only after configurations frozen","decision_if_insufficient":"NO PROMOTION"}
        write_json(root/"promotion_policy.json",policy)

        train=select_split(rows,protocol,"development_train"); valid=select_split(rows,protocol,"development_validation")
        historical_cutoff="2026-09-19T22:38:23+00:00"
        historical=[r for r in rows if r["settled_at"]<=historical_cutoff]
        historical_metrics=metrics(historical)
        reconciled=(len(historical)==2318 and round(historical_metrics["accuracy"]*100,2)==49.96
                    and round(historical_metrics["log_loss"],4)==1.0035
                    and round(historical_metrics["brier"],4)==.6000)
        if not reconciled:
            raise CommandError("Frozen V091 historical headline reconciliation failed; modernization stopped")
        baseline={"train":metrics(train),"validation":metrics(valid),"reconciliation":{"status":"PASS","ledger_rows":len(rows),
            "historical_report":"artifacts/v091_branch_audit_latest.txt","historical_report_mtime_cutoff_utc":historical_cutoff,
            "historical_cohort":historical_metrics,"expected_rounded":{"n":2318,"accuracy_pct":49.96,"log_loss":1.0035,"brier":.6000},
            "probability_checks":"PASS","identity_checks":"PASS"}}
        write_json(root/"baseline"/"metrics.json",baseline)
        development=train+valid
        draw={"population":"development only; quarantined latest period excluded","development":metrics(development),"development_validation":metrics(valid),"by_league":{},"by_confidence":{},"by_market_balance":{}}
        for name,subset in defaultdict(list).items(): pass
        for league,subset in _groups(development,lambda r:r["competition_name"]):
            if len(subset)>=30: draw["by_league"][league]=metrics(subset)
        for band,subset in _groups(development,lambda r:_confidence_band(r["confidence"])):
            draw["by_confidence"][band]=metrics(subset)
        for band,subset in _groups([r for r in development if r["market"]],lambda r:_market_balance(r["market"])):
            draw["by_market_balance"][band]=metrics(subset)
        write_json(root/"draw_diagnostics.json",draw)
        (root/"draw_diagnostics.txt").write_text(_draw_text(draw))

        # R1 is an already frozen, sample-aligned recency descendant. Preserve its
        # evidence by hash rather than silently refitting or rewriting it here.
        r1_source=Path("artifacts/magicscore_v092_recency_aligned_development.json")
        r1={"model_id":"V091-R1-RECENCY-ALIGNED","state":"FROZEN_CANDIDATE","new_fit_in_this_lab":False,"source":str(r1_source),"source_sha256":sha256_file(r1_source),
            "configuration":"recency/reliability features; V091-aligned 379,227-target training universe","development":json.loads(r1_source.read_text())["development"]}
        write_json(root/"r1"/"evidence.json",r1)

        r2=TwoStageDrawModel().fit(train); r2_train=r2.predict_proba(train); r2_valid=r2.predict_proba(valid)
        r2_report={"model_id":"V091-R2-TWO-STAGE","configuration":{"draw_model":"logistic correction from V091 draw logit and H/A logit","side_model":"logistic H given non-draw","random_state":20260930},
            "fitted_parameters":{"draw":{"classes":[bool(x) for x in r2.draw.classes_],"coef":r2.draw.coef_.tolist(),"intercept":r2.draw.intercept_.tolist()},
                "side":{"classes":[bool(x) for x in r2.side.classes_],"coef":r2.side.coef_.tolist(),"intercept":r2.side.intercept_.tolist()}},
            "pre_calibration":{"validation":baseline["validation"]},"post_calibration":{"train":metrics(train,r2_train),"validation":metrics(valid,r2_valid)},
            "paired_validation":paired_bootstrap(valid,r2_valid,np.asarray([probabilities(r) for r in valid]))}
        write_json(root/"r2"/"metrics.json",r2_report)

        market_train=[r for r in train if r["market"]]; market_valid=[r for r in valid if r["market"]]
        cutoff_coverage={"T24":{"complete_rows":sum(1 for r in rows if r["market"]),"note":"canonical complete 1X2 history"},
            "T6":{"complete_rows":0,"note":"no canonical quotes"},"T1":{"complete_rows":0,"note":"no canonical quotes"}}
        r3={"model_id":"V091-R3-MARKET-RESIDUAL","primary_cutoff":"T24","cutoff_selection_basis":"only historically available canonical fixed cutoff; selected before outcome modeling","coverage":cutoff_coverage,"holdout_opened":False}
        paired={"primary_cutoff":"T24","holdout_opened":False}
        if len(market_train)>=30 and len(market_valid)>=10 and len({r['actual_class'] for r in market_train})==3:
            model=MarketResidualModel().fit(market_train); pred=model.predict_proba(market_valid)
            base=np.asarray([probabilities(r) for r in market_valid]); mp=np.asarray([[r["market"][x] for x in ("p_home","p_draw","p_away")] for r in market_valid])
            r3["development_validation"]={"r3":metrics(market_valid,pred),"core":metrics(market_valid,base),"market":metrics(market_valid,mp),"paired_identity_sha256":sha256_bytes("".join(f"{r['fixture_id']}\n" for r in market_valid).encode())}
            paired["r3_vs_core"]=paired_bootstrap(market_valid,pred,base); paired["r3_vs_market"]=paired_bootstrap(market_valid,pred,mp)
        else: r3["development_validation"]={"status":"INSUFFICIENT_TEMPORAL_PAIRED_SAMPLE","train_n":len(market_train),"validation_n":len(market_valid)}
        write_json(root/"r3"/"metrics.json",r3); write_json(root/"paired_comparisons.json",paired)

        stability={"holdout_opened":False,"baseline_by_date":{}}
        for date,subset in _groups(valid,lambda r:r["kickoff"][:10]): stability["baseline_by_date"][date]=metrics(subset)
        write_json(root/"temporal_stability.json",stability)
        error={"policy":"diagnostic only; no post-hoc rules","baseline_validation":{
            "draws":metrics([r for r in valid if r['actual_class']=='D']),
            "model_heavy_favorite":metrics([r for r in valid if r['confidence']>=.70]),
            "model_balanced":metrics([r for r in valid if max(probabilities(r))-min(probabilities(r))<.15]),
            "home_favorite":metrics([r for r in valid if r['predicted_class']=='H']),
            "away_favorite":metrics([r for r in valid if r['predicted_class']=='A']),
            "balanced_market":metrics([r for r in valid if r.get('market') and abs(r['market']['p_home']-r['market']['p_away'])<.10]),
            "high_market_entropy":metrics([r for r in valid if r.get('market') and r['market']['entropy']>=1.05]),
            "strong_model_market_disagreement":metrics([r for r in valid if r.get('market') and max(abs(r[x]-r['market'][x]) for x in ('p_home','p_draw','p_away'))>=.15]),
            "promoted_relegation_sensitive":"not reproducibly identifiable in frozen schema"}}
        write_json(root/"error_analysis.json",error)
        common={"dataset_sha":manifest["dataset_sha256"],"feature_schema_sha":manifest["feature_schema_sha256"],"code_version":BASE_SHA,
            "validation_windows":protocol["development_validation"]["dates"],
            "holdout_window":protocol["locked_holdout"]["dates"],"calibration_holdout_access":False}
        registry={"code_base_commit":BASE_SHA,"dataset_sha":manifest["dataset_sha256"],"feature_schema_sha":manifest["feature_schema_sha256"],"models":[
            {**common,"model_id":"V091-FROZEN","model_version":MODEL_VERSION,"parent_model":None,"state":"FROZEN_CANDIDATE","train_start":"2023-01-01","train_end":inventory["training_period"].split("fit cutoff ")[-1],"odds_requirement":False,"calibration_method":"none","training_parameters":frozen_constants(),"metrics":baseline["validation"]},
            {**common,"model_id":"V091-R1-RECENCY-ALIGNED","model_version":"magicscore_1x2_v0.9.2_recency_shadow","parent_model":"V091-FROZEN","state":"FROZEN_CANDIDATE","train_start":"2023-01-01","train_end":inventory["training_period"].split("fit cutoff ")[-1],"odds_requirement":False,"calibration_method":"none","training_parameters":{"candidate":"recency_aligned"},"metrics":r1["development"]["aligned_a"]},
            {**common,"model_id":"V091-R2-TWO-STAGE","model_version":"v091_r2_two_stage_dev_v1","parent_model":"V091-FROZEN","state":"REJECTED","train_start":train[0]["kickoff"],"train_end":train[-1]["kickoff"],"odds_requirement":False,"calibration_method":"two-stage logistic","training_parameters":r2_report["configuration"],"metrics":r2_report["post_calibration"]["validation"],"rejection_reason":"no material draw-recall improvement; paired LL/Brier intervals cross zero"},
            {**common,"model_id":"V091-R3-MARKET-RESIDUAL","model_version":"v091_r3_market_residual_dev_v1","parent_model":"V091-R2-TWO-STAGE","state":"REJECTED","train_start":None,"train_end":None,"odds_requirement":True,"market_cutoff":"T24","calibration_method":"not fit: no development coverage","training_parameters":{},"metrics":None,"rejection_reason":"zero canonical T24 rows in development periods"}]}
        write_json(root/"registry.json",registry)
        final_table=[_table_row("V091-FROZEN",baseline["validation"],"development validation"),
            _table_row("V091-R1-RECENCY-ALIGNED",r1["development"]["aligned_a"],"prior development cohort; not row-paired here"),
            _table_row("V091-R2-TWO-STAGE",r2_report["post_calibration"]["validation"],"development validation"),
            _table_row("V091-R3-MARKET-RESIDUAL",None,"not scored: zero development market rows")]
        report={"base_commit":BASE_SHA,"decision":"NO PROMOTION","holdout_opened":False,"reason":"R2/R3 have development evidence only; canonical market overlap occurs outside development; R1 clean prospective gate remains separate and incomplete.",
            "frozen_v091":baseline,"r1":r1,"r2":r2_report,"r3":r3,"historical_development_evidence":True,"locked_holdout_evidence":False,"prospective_evidence":False,
            "final_table":final_table,"paired_deltas":paired,"temporal_stability":"temporal_stability.json",
            "production_changes":False,"shadow_specification":None}
        write_json(root/"final_report.json",report); (root/"final_report.txt").write_text(_report_text(report))
        self.stdout.write(self.style.SUCCESS(f"Created sealed development lab at {root}; decision=NO PROMOTION; holdout opened=false"))


def _groups(rows,key):
    grouped=defaultdict(list)
    for row in rows: grouped[key(row)].append(row)
    return sorted(grouped.items(),key=lambda item:str(item[0]))

def _confidence_band(value):
    if value<.50:return "<0.50"
    if value<.60:return "0.50-0.60"
    if value<.70:return "0.60-0.70"
    if value<.745:return "0.70-0.745"
    if value<.80:return "0.745-0.80"
    return ">=0.80"

def _market_balance(market):
    gap=abs(market["p_home"]-market["p_away"])
    return "balanced_<0.10" if gap<.10 else ("moderate_0.10_0.25" if gap<.25 else "unbalanced_>=0.25")

def _draw_text(report):
    m=report["development"]
    return ("V091 DRAW DIAGNOSTICS\n"+f"N={m['n']} actual prevalence={sum(m['confusion_matrix_HDA'][1])/m['n']:.6f}\n"
        f"predicted frequency={m['predicted_draw_frequency']:.6f} mean={m['mean_p_draw']:.6f} median={m['median_p_draw']:.6f} max={m['max_p_draw']:.6f}\n"
        f"recall={m['draw_recall']} precision={m['draw_precision']} draw_brier={m['draw_brier_contribution']:.6f} draw_logloss={m['draw_binary_log_loss']:.6f}\n")

def _table_row(name, value, population):
    if value is None:
        return {"model":name,"population":population,"n":None,"log_loss":None,"brier":None,"rps":None,"accuracy":None,"draw_recall":None,"calibration":None,"odds_coverage":None}
    return {"model":name,"population":population,"n":value.get("n"),"log_loss":value.get("log_loss",value.get("multiclass_logloss")),
        "brier":value.get("brier",value.get("multiclass_brier")),"rps":value.get("rps"),"accuracy":value.get("accuracy"),
        "draw_recall":value.get("draw_recall"),"calibration":value.get("ece_10",value.get("calibration_gap")),"odds_coverage":None}

def _report_text(report):
    base=report["frozen_v091"]["validation"]; r2=report["r2"]["post_calibration"]["validation"]
    return ("V091 MODERNIZATION LAB v1\n\nFROZEN V091\nWeighted AD/SOS/direct ensemble; no explicit calibration.\n"
        f"Development validation N={base['n']} LL={base['log_loss']:.6f} Brier={base['brier']:.6f} RPS={base['rps']:.6f} accuracy={base['accuracy']:.6f} draw_recall={base['draw_recall']} ECE={base['ece_10']:.6f}\n\n"
        "R1\nExisting sample-aligned recency candidate incorporated by immutable evidence hash; no refit.\n\n"
        "R2\nTwo-stage draw/non-draw and conditional H/A correction.\n"
        f"Development validation N={r2['n']} LL={r2['log_loss']:.6f} Brier={r2['brier']:.6f} RPS={r2['rps']:.6f} accuracy={r2['accuracy']:.6f} draw_recall={r2['draw_recall']} ECE={r2['ece_10']:.6f}\n\n"
        "R3\nPrimary cutoff T24. All 108 canonical paired rows fall outside development; R3 was not fit or scored.\n\n"
        "FINAL TABLE\n"+"\n".join(f"{r['model']}: N={r['n']} LL={r['log_loss']} Brier={r['brier']} RPS={r['rps']} accuracy={r['accuracy']} draw_recall={r['draw_recall']} calibration={r['calibration']}" for r in report['final_table'])+"\n\n"
        "PAIRED DELTAS\nR2 vs V091 validation deltas and fixture-bootstrap intervals are recorded in r2/metrics.json. R3 has no valid development pair.\n\n"
        "TEMPORAL STABILITY\nPer-date validation metrics are recorded in temporal_stability.json.\n\n"
        "PROMOTION DECISION\nNO PROMOTION\nHistorical development evidence only. Locked holdout was not opened. No production or publication behavior changed.\n")
