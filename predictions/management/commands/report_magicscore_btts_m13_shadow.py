"""Descriptive, checkpoint-gated prospective M13U BTTS report."""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
from statistics import mean, median

import numpy as np
from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.btts_m13_shadow import (
    CANDIDATES, DAYS, LIVE, POLICIES, ROOT, SELECTIONS, SETTLEMENTS,
    checked_candidates, checkpoint, incremental_overlap, load_freeze, local_date, read_jsonl,
)
from predictions.services.model_arena.m12_shadow import (
    eligible_shadow_rows, load_freeze as load_m12_freeze,
)
from predictions.services.model_arena.market_residual_m10 import probability_metrics


def fmt(value, n=3):
    return "n/a" if value is None else f"{value:.{n}f}"


def quantiles(values):
    return [float(np.percentile(values,p)) if values else None for p in (10,25,50,75,90)]


def policy_summary(policy, days, selections, settled):
    picks=[r for r in selections if r["policy"]==policy]
    confirmed=[(r,settled[(r["match_id"],r["outcome"])]) for r in picks
               if (r["match_id"],r["outcome"]) in settled]
    counts=[sum(r["local_date"]==d["local_date"] for r in picks) for d in days]
    daily_acc=[mean(result["hit"] for r,result in confirmed if r["local_date"]==d["local_date"])
               for d in days if any(r["local_date"]==d["local_date"] for r,_ in confirmed)]
    weak=[min(r["m13u_probability"] for r in picks if r["local_date"]==d["local_date"])
          for d in days if policy.startswith("M13U_TOP") and any(r["local_date"]==d["local_date"] for r in picks)]
    hit=mean(x[1]["hit"] for x in confirmed) if confirmed else None
    p=mean(x[0]["m13u_probability"] for x in confirmed) if confirmed else None
    profit=sum(x[1]["profit_units"] for x in confirmed)
    k=int(policy.removeprefix("M13U_TOP")) if policy.startswith("M13U_TOP") else None
    return dict(total=len(picks),settled=len(confirmed),pending=len(picks)-len(confirmed),accuracy=hit,
                mean_probability=p,calibration_gap=hit-p if p is not None else None,
                average_odds=mean(x[0]["median_odds"] for x in confirmed) if confirmed else None,
                profit=profit,roi=profit/len(confirmed) if confirmed else None,
                days=len(days),days_ge1=sum(v>=1 for v in counts),days_ge3=sum(v>=3 for v in counts),
                days_ge5=sum(v>=5 for v in counts),days_ge10=sum(v>=10 for v in counts),
                median_per_day=median(counts) if counts else None,quantiles=quantiles(counts),
                min_per_day=min(counts) if counts else None,max_per_day=max(counts) if counts else None,
                days_full_k=sum(v>=k for v in counts) if k else None,
                mean_daily_accuracy=mean(daily_acc) if daily_acc else None,
                median_daily_accuracy=median(daily_acc) if daily_acc else None,
                min_daily_accuracy=min(daily_acc) if daily_acc else None,
                max_daily_accuracy=max(daily_acc) if daily_acc else None,
                accuracy_days={str(int(t*100)):sum(a>=t for a in daily_acc) for t in (.6,.7,.8,.9,1)},
                weakest=(mean(weak),median(weak),min(weak),max(weak)) if weak else (None,)*4,
                checkpoint=checkpoint(len(confirmed),(50,100,250,500,1000)))


def m12_match_ids(by_date, future_by_date, m10_root, m12_root, candidate_root, now):
    freeze,digest=load_m12_freeze(m12_root,m10_root,candidate_root)
    rows=eligible_shadow_rows(read_jsonl(Path(m10_root)/"prospective_shadow.jsonl"),freeze,digest)
    for row in rows:
        day=local_date(row["kickoff"])
        by_date[day].add(int(row["match_id"]))
        if datetime.fromisoformat(row["kickoff"])>now:
            future_by_date[day].add(int(row["match_id"]))


class Command(BaseCommand):
    help = "Report all settled M13U candidate quality and finalized frozen policies."

    def add_arguments(self, parser):
        parser.add_argument("--root",default=str(ROOT))
        parser.add_argument("--m12-root",default="artifacts/model_arena/daily_selector_m12_v1")
        parser.add_argument("--m10-root",default="artifacts/model_arena/market_residual_m10_v1")
        parser.add_argument("--candidate-root",default="artifacts/model_arena/candidate_outcome_v2")

    def handle(self,*args,**options):
        root=Path(options["root"]).expanduser().resolve()
        freeze,digest=load_freeze(root)
        candidates=read_jsonl(root/CANDIDATES); checked_candidates(candidates,digest,freeze["frozen_at"])
        settlements=read_jsonl(root/SETTLEMENTS)
        settled={}
        for row in settlements:
            key=(int(row["match_id"]),row["outcome"])
            if key in settled or row.get("m13_freeze_sha256")!=digest:
                raise CommandError("Duplicate/wrong-freeze M13U settlement")
            settled[key]=row
        if set(settled)-{(r["match_id"],r["outcome"]) for r in candidates}:
            raise CommandError("M13U settlement without frozen candidate")
        days=read_jsonl(root/DAYS); selections=read_jsonl(root/SELECTIONS)
        if len({r["local_date"] for r in days})!=len(days):
            raise CommandError("Duplicate M13U finalized day")
        now=datetime.now(timezone.utc)
        today=local_date(now)
        if any(r["local_date"]>=today or r.get("m13_freeze_sha256")!=digest for r in days):
            raise CommandError("Invalid M13U finalized day")
        keys=[(r["policy"],r["local_date"],r["match_id"]) for r in selections]
        if len(set(keys))!=len(keys) or any(r.get("m13_freeze_sha256")!=digest or r["local_date"]>=today or r["policy"] not in POLICIES for r in selections):
            raise CommandError("Invalid M13U daily selection ledger")
        live=json.loads((root/LIVE).read_text()) if (root/LIVE).exists() else None
        if live and (live.get("m13_freeze_sha256")!=digest or live.get("status")!="LIVE / NOT FINALIZED"):
            raise CommandError("M13U live status mismatch")
        scored=[{**row,"hit":settled[(row["match_id"],row["outcome"])]["hit"]} for row in candidates
                if (row["match_id"],row["outcome"]) in settled]
        out=self.stdout.write
        out("MAGICSCORE M13U BTTS PROSPECTIVE SHADOW v1")
        out(f"Freeze {freeze['frozen_at']} ({digest}); prospective only; M13R excluded")
        out(f"Candidates {len(candidates)}; settled {len(scored)}; pending {len(candidates)-len(scored)}; finalized days {len(days)}; live date {live['local_date'] if live else today}")
        out("PROBABILITY QUALITY — ALL settled candidates")
        out("MODEL        N    HIT  MEAN_P     CAL      LL   BRIER     AUC")
        metrics={}
        for name,key in (("MARKET","market_probability"),("M2B_BTTS","m2b_btts_probability"),("M13U","m13u_probability")):
            item=probability_metrics(scored,[r[key] for r in scored]) if scored else None
            metrics[name]=item
            out(f"{name:<10} {len(scored):4} " + (f"{item['actual_hit_rate']:.4f} {item['mean_predicted_probability']:.4f} {item['calibration_gap']:+.4f} {item['logloss']:.5f} {item['brier']:.5f} {fmt(item['roc_auc'],4)}" if item else "n/a"))
        if scored:
            for baseline in ("MARKET","M2B_BTTS"):
                out(f"M13U - {baseline}: LL {metrics['M13U']['logloss']-metrics[baseline]['logloss']:+.5f}; Brier {metrics['M13U']['brier']-metrics[baseline]['brier']:+.5f}")
        out(f"Scorer checkpoint {checkpoint(len(scored),(50,100,250,500,1000,2000))}")
        out("YES/NO CALIBRATION — no adjustment")
        out("OUTCOME N HIT MARKET_P M2B_P M13_P M13_CAL")
        for outcome in ("YES","NO"):
            subset=[r for r in scored if r["outcome"]==outcome]
            out(f"{outcome:<7} {len(subset):4} " + (f"{mean(r['hit'] for r in subset):.4f} {mean(r['market_probability'] for r in subset):.4f} {mean(r['m2b_btts_probability'] for r in subset):.4f} {mean(r['m13u_probability'] for r in subset):.4f} {mean(r['hit']-r['m13u_probability'] for r in subset):+.4f}" if subset else "n/a"))
        summaries={p:policy_summary(p,days,selections,settled) for p in POLICIES}
        out("POLICY SUMMARY — finalized selections only; ROI descriptive")
        out("POLICY         TOTAL SETTLED PENDING ACC MEAN_P CAL ODDS PROFIT ROI CHECKPOINT")
        for p,s in summaries.items():
            out(f"{p:<13} {s['total']:5} {s['settled']:7} {s['pending']:7} {fmt(s['accuracy'])} {fmt(s['mean_probability'])} {fmt(s['calibration_gap'])} {fmt(s['average_odds'])} {s['profit']:+.2f} {fmt(s['roi'])} {s['checkpoint']['progress']} {s['checkpoint']['status']}")
        out("DAILY AVAILABILITY — finalized Europe/Kyiv days, descriptive")
        out("POLICY DAYS >=1 >=3 >=5 >=10 MED P10 P25 P50 P75 P90 MIN MAX FULL_K")
        for p,s in summaries.items():
            out(f"{p:<13} {s['days']:4} {s['days_ge1']:3} {s['days_ge3']:3} {s['days_ge5']:3} {s['days_ge10']:4} "
                + " ".join(fmt(v,1) for v in (s['median_per_day'],*s['quantiles'],s['min_per_day'],s['max_per_day'],s['days_full_k'])))
        out("DAILY RELIABILITY — only days with settled selections")
        out("POLICY MEAN MED MIN MAX >=60 >=70 >=80 >=90 ==100")
        for p,s in summaries.items():
            out(f"{p:<13} " + " ".join(fmt(s[k]) for k in ("mean_daily_accuracy","median_daily_accuracy","min_daily_accuracy","max_daily_accuracy"))
                + " " + " ".join(str(s["accuracy_days"][str(t)]) for t in (60,70,80,90,100)))
        out("WORST PICK PROBABILITY — finalized Top-K days")
        for p in POLICIES[:5]:
            out(f"{p:<13} " + " ".join(fmt(v) for v in summaries[p]["weakest"]))
        m12=defaultdict(set); m12_future=defaultdict(set)
        m12_match_ids(m12,m12_future,options["m10_root"],options["m12_root"],options["candidate_root"],now)
        live_primary={r["match_id"] for r in candidates if r["band"]=="PRIMARY_140_250"
                      and local_date(r["kickoff"])==today and datetime.fromisoformat(r["kickoff"])>now}
        out(f"LIVE future inventory overlap: M12 PRIMARY matches={len(m12_future[today])}; BTTS PRIMARY matches={len(live_primary)}; BTTS matches absent from M12={len(live_primary-m12_future[today])}")
        out("INCREMENTAL BTTS VS M12 PRIMARY 1X2 — inventory only")
        out("POLICY TOTAL UNIQUE_INCREMENTAL SHARE")
        for p in ("M13U_TOP3","M13U_TOP5","M13U_TOP10","M13U_P55","M13U_P60","M13U_P65"):
            picks=[r for r in selections if r["policy"]==p]
            overlap=incremental_overlap(picks,m12)
            out(f"{p:<13} {overlap['total']:5} {overlap['unique_incremental']:18} {fmt(overlap['share'])}")
        out("WEEKDAY INVENTORY — finalized days only, descriptive")
        for weekday in ("Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"):
            subset=[d for d in days if d["local_weekday"]==weekday]
            out(f"{weekday:<10} days={len(subset)} primary={fmt(mean(d['available_match_decisions'] for d in subset) if subset else None,1)} top5={fmt(mean(d['policy_counts']['M13U_TOP5'] for d in subset) if subset else None,1)} p60={fmt(mean(d['policy_counts']['M13U_P60'] for d in subset) if subset else None,1)}")
        out("LIVE STATUS — NOT FINALIZED")
        out(str(live) if live else "none")
        out("INSUFFICIENT PROSPECTIVE SAMPLE" if len(scored)<50 else "Checkpoint reached; descriptive evidence only")
