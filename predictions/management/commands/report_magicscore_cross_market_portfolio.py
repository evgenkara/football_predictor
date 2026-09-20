"""Prospective-only quality and daily availability of finalized cross-market policies."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
from statistics import mean, median

import numpy as np
from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.cross_market_portfolio import (
    CANDIDATES, DAYS, LIVE, POLICIES, ROOT, SELECTIONS, M10_ROOT, M13_ROOT,
    CANDIDATE_ROOT, check_observed, checkpoint, decisions, by_day,
    load_freeze, local_date, policy_picks, read_jsonl,
)
from predictions.services.model_arena.market_residual_m10 import probability_metrics


OUTCOME_NUMBER={"H":0,"D":1,"A":2}
WEEKDAYS=("Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday")


def fmt(value,n=3):
    return "n/a" if value is None else f"{value:.{n}f}"


def quantiles(values):
    return {f"p{p}":float(np.percentile(values,p)) if values else None for p in (10,25,50,75,90)}


def load_settlements(candidate_root=CANDIDATE_ROOT,m13_root=M13_ROOT,source_freezes=None):
    m10,m10_hash,m12,m12_hash,m13,m13_hash=source_freezes
    result={}
    for row in read_jsonl(Path(candidate_root)/"settlements.jsonl"):
        if row.get("freeze_sha256")!=m10["candidate_outcome_v2"]["freeze_sha256"]:
            raise CommandError("1X2 settlement source freeze mismatch")
        identity=("1X2",int(row["match_id"]),next((k for k,v in OUTCOME_NUMBER.items() if v==int(row["outcome"])),None))
        if identity in result:
            raise CommandError("Duplicate 1X2 settlement")
        result[identity]=dict(hit=int(row["hit"]),profit_units=float(row["profit_units"]))
    for row in read_jsonl(Path(m13_root)/"prospective_settlements.jsonl"):
        if row.get("m13_freeze_sha256")!=m13_hash:
            raise CommandError("BTTS settlement source freeze mismatch")
        identity=("BTTS",int(row["match_id"]),row["outcome"])
        if identity in result:
            raise CommandError("Duplicate BTTS settlement")
        result[identity]=dict(hit=int(row["hit"]),profit_units=float(row["profit_units"]))
    return result


def summary(rows,dates,settlements,k=None):
    confirmed=[(r,settlements[(r["market"],r["match_id"],r["outcome"])]) for r in rows
               if (r["market"],r["match_id"],r["outcome"]) in settlements]
    n=len(confirmed)
    metrics=probability_metrics([{**r,"hit":s["hit"]} for r,s in confirmed],
                                [r["probability"] for r,s in confirmed]) if n else None
    counts=[sum(r["local_date"]==day for r in rows) for day in dates]
    accuracies=[mean(s["hit"] for r,s in confirmed if r["local_date"]==day) for day in dates
                if any(r["local_date"]==day for r,s in confirmed)]
    weak=[min(r["probability"] for r in rows if r["local_date"]==day) for day in dates
          if any(r["local_date"]==day for r in rows)]
    comp=Counter(r["market"] for r in rows)
    profit=sum(s["profit_units"] for _,s in confirmed)
    return dict(picks=len(rows),settled=n,pending=len(rows)-n,accuracy=metrics["actual_hit_rate"] if metrics else None,
                mean_probability=metrics["mean_predicted_probability"] if metrics else None,
                calibration_gap=metrics["calibration_gap"] if metrics else None,
                logloss=metrics["logloss"] if metrics else None,brier=metrics["brier"] if metrics else None,
                average_odds=mean(r["frozen_odds"] for r,s in confirmed) if n else None,
                profit_units=profit,roi=profit/n if n else None,
                one_x_two=comp["1X2"],btts=comp["BTTS"],
                pct_1x2=comp["1X2"]/len(rows) if rows else None,pct_btts=comp["BTTS"]/len(rows) if rows else None,
                unique_matches=len({r["match_id"] for r in rows}),
                finalized_days=len(dates),days_ge1=sum(v>=1 for v in counts),days_ge3=sum(v>=3 for v in counts),
                days_ge5=sum(v>=5 for v in counts),days_ge10=sum(v>=10 for v in counts),days_ge20=sum(v>=20 for v in counts),
                median_per_day=median(counts) if counts else None,**quantiles(counts),
                min_per_day=min(counts) if counts else None,max_per_day=max(counts) if counts else None,
                days_full_k=sum(v>=k for v in counts) if k else None,
                mean_daily_accuracy=mean(accuracies) if accuracies else None,
                median_daily_accuracy=median(accuracies) if accuracies else None,
                min_daily_accuracy=min(accuracies) if accuracies else None,
                max_daily_accuracy=max(accuracies) if accuracies else None,
                accuracy_days={str(int(t*100)):sum(a>=t for a in accuracies) for t in (.6,.7,.8,.9,1)},
                weakest_mean=mean(weak) if weak else None,weakest_median=median(weak) if weak else None,
                weakest_p10=float(np.percentile(weak,10)) if weak else None,
                weakest_p25=float(np.percentile(weak,25)) if weak else None,
                weakest_min=min(weak) if weak else None,weakest_max=max(weak) if weak else None,
                checkpoint=checkpoint(n))


class Command(BaseCommand):
    help="Report finalized prospective cross-market selection quality and availability."

    def add_arguments(self,parser):
        parser.add_argument("--root",default=str(ROOT))

    def handle(self,*args,**options):
        root=Path(options["root"]).expanduser().resolve()
        freeze,digest,sources=load_freeze(root)
        observed=read_jsonl(root/CANDIDATES); check_observed(observed,freeze,digest)
        days=read_jsonl(root/DAYS); selections=read_jsonl(root/SELECTIONS)
        today=local_date(datetime.now(timezone.utc))
        if len({d["local_date"] for d in days})!=len(days) or any(d["local_date"]>=today or d.get("portfolio_freeze_sha256")!=digest for d in days):
            raise CommandError("Invalid finalized portfolio day ledger")
        keys=[(r["policy"],r["local_date"],r["match_id"]) for r in selections]
        if (len(set(keys))!=len(keys) or any(r["local_date"]>=today or r.get("portfolio_freeze_sha256")!=digest
                                     or r["policy"] not in POLICIES for r in selections)):
            raise CommandError("Invalid finalized portfolio selection ledger")
        settled=load_settlements(source_freezes=sources)
        live=json.loads((root/LIVE).read_text()) if (root/LIVE).exists() else None
        if live and (live.get("portfolio_freeze_sha256")!=digest or live.get("status")!="LIVE_NOT_FINALIZED"):
            raise CommandError("Portfolio live status mismatch")
        dates=sorted(d["local_date"] for d in days)
        out=self.stdout.write
        out("MAGICSCORE CROSS-MARKET DAILY PORTFOLIO v1")
        out(f"FREEZE {freeze['created_at']} ({digest}) — prospective shadow only")
        out("LIVE STATUS — NOT FINALIZED")
        if live:
            out(f"date={live['local_date']} 1X2={live['eligible_1x2_matches']} BTTS={live['eligible_btts_matches']} overlap={live['overlap_matches']} union={live['union_matches']} decisions={live['one_pick_decisions']}")
            out("POLICY          N 1X2 BTTS WEAKEST_P")
            for p in POLICIES:
                item=live["policies"][p]
                out(f"{p:<14} {item['n']:3} {item['one_x_two']:3} {item['btts']:4} {fmt(item['weakest_probability']):>9}")
        else:
            out("No current live snapshot")
        out(f"PROSPECTIVE FINALIZED days={len(days)} selection rows={len(selections)}")
        out("POLICY PICKS SETTLED PENDING ACC MEAN_P CAL LL BRIER ODDS PROFIT ROI 1X2 BTTS")
        summaries={}
        for p in POLICIES:
            rows=[r for r in selections if r["policy"]==p]
            k=int(p.removeprefix("XM_TOP")) if p.startswith("XM_TOP") else None
            s=summary(rows,dates,settled,k); summaries[p]=s
            out(f"{p:<12} {s['picks']:4} {s['settled']:7} {s['pending']:7} {fmt(s['accuracy'])} {fmt(s['mean_probability'])} {fmt(s['calibration_gap'])} {fmt(s['logloss'],4)} {fmt(s['brier'],4)} {fmt(s['average_odds'])} {s['profit_units']:+.2f} {fmt(s['roi'])} {s['one_x_two']} {s['btts']}")
        out("DAILY AVAILABILITY — Europe/Kyiv; descriptive only")
        out("POLICY DAYS >=1 >=3 >=5 >=10 >=20 MED P10 P25 P50 P75 P90 MIN MAX FULL_K")
        for p,s in summaries.items():
            out(f"{p:<12} {s['finalized_days']:3} {s['days_ge1']:3} {s['days_ge3']:3} {s['days_ge5']:3} {s['days_ge10']:4} {s['days_ge20']:4} "
                +" ".join(fmt(s[key],1) for key in ("median_per_day","p10","p25","p50","p75","p90","min_per_day","max_per_day","days_full_k")))
        out("DAILY RELIABILITY — settled picks only")
        out("POLICY MEAN MED MIN MAX >=60 >=70 >=80 >=90 ==100")
        for p,s in summaries.items():
            out(f"{p:<12} "+" ".join(fmt(s[key]) for key in ("mean_daily_accuracy","median_daily_accuracy","min_daily_accuracy","max_daily_accuracy"))
                +" "+" ".join(str(s["accuracy_days"][str(t)]) for t in (60,70,80,90,100)))
        out("MARKET-SPECIFIC RELIABILITY — same finalized selections")
        out("POLICY MARKET N ACC MEAN_P CAL LL BRIER")
        for p in POLICIES:
            for market in ("1X2","BTTS"):
                rows=[r for r in selections if r["policy"]==p and r["market"]==market]
                s=summary(rows,dates,settled)
                out(f"{p:<12} {market:<4} {s['settled']:3} {fmt(s['accuracy'])} {fmt(s['mean_probability'])} {fmt(s['calibration_gap'])} {fmt(s['logloss'],4)} {fmt(s['brier'],4)}")
        out("MARKET COMPOSITION — finalized selections")
        for p,s in summaries.items():
            out(f"{p}: 1X2={s['one_x_two']} ({fmt(s['pct_1x2'])}) BTTS={s['btts']} ({fmt(s['pct_btts'])}) unique_matches={s['unique_matches']}")
        out("WORST PICK QUALITY — TOP-K mean median p10 p25 min max")
        for p in POLICIES[:5]:
            s=summaries[p]
            out(f"{p:<12} "+" ".join(fmt(s[key]) for key in ("weakest_mean","weakest_median","weakest_p10","weakest_p25","weakest_min","weakest_max")))
        out("WEEKDAY SUMMARY — finalized days only; composition of TOP5")
        out("DAY DAYS AVG_ELIG TOP3 TOP5 TOP10 P60 P65 PCT_1X2 PCT_BTTS")
        for weekday in WEEKDAYS:
            subset=[d for d in days if d["local_weekday"]==weekday]
            def avg(field):
                return mean(d["one_pick_decisions"] if field=="eligible" else d["policy_counts"][field] for d in subset) if subset else None
            top5=[r for r in selections if r["policy"]=="XM_TOP5" and r["local_date"] in {d["local_date"] for d in subset}]
            comp=Counter(r["market"] for r in top5)
            out(f"{weekday:<10} {len(subset):3} "+" ".join(fmt(avg(p),1) for p in ("eligible","XM_TOP3","XM_TOP5","XM_TOP10","XM_P60","XM_P65"))
                +f" {fmt(comp['1X2']/len(top5) if top5 else None)} {fmt(comp['BTTS']/len(top5) if top5 else None)}")
        out("INCREMENTAL VALUE — same portfolio-observed matches/dates; no historical samples")
        out("POLICY SCOPE N FULL_DAYS ACC MEAN_P WEAKEST_MEAN 1X2 BTTS")
        for p in POLICIES:
            k=int(p.removeprefix("XM_TOP")) if p.startswith("XM_TOP") else None
            variants=[("XM",summaries[p])]
            for market in ("1X2","BTTS"):
                baseline=[]
                for day,ranked in by_day(decisions(observed,market)).items():
                    if day in dates:
                        picks,_=policy_picks(ranked,p)
                        baseline.extend({**r,"local_date":day} for r in picks)
                variants.append((market,summary(baseline,dates,settled,k)))
            for scope,s in variants:
                full=str(s["days_full_k"]) if s["days_full_k"] is not None else "n/a"
                out(f"{p:<12} {scope:<4} {s['picks']:4} {full} {fmt(s['accuracy'])} {fmt(s['mean_probability'])} {fmt(s['weakest_mean'])} {s['one_x_two']} {s['btts']}")
        out("CHECKPOINTS — no winner/loser before 50 settled selections per policy")
        for p,s in summaries.items():
            out(f"{p:<12} {s['checkpoint']['progress']} {s['checkpoint']['status']}")
        out("Proper scoring applies only to portfolio-selected settled rows; never compare it to full scorer universes.")
