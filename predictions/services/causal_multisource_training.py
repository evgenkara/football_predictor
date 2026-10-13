"""Bitemporal-safe, replayable pre-match features; no model auto-promotion.

A training row is permitted to use only completed *earlier* matches whose
canonical result existed in our database before the target T24 cutoff.
Provider histories are excluded unless their own capture and identity pass.
This avoids backfilling current team statistics into historical decisions.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from statistics import mean

from django.db.models import Q
from django.utils import timezone

from football.models import Match

VERSION = "magicscore_causal_team_form_t24_v1"
LOOKBACK_DAYS = 365
RESULT_LAG_HOURS = 6


def team_form(prior, team_id, *, as_of, venue=None, n=8):
    """Score-based form visible at the cutoff, with immutable time ordering."""
    relevant = []
    for row in prior:
        if row["start_timestamp"] >= as_of-timedelta(hours=RESULT_LAG_HOURS):
            continue
        if row["updated_at"] > as_of:
            continue  # provider may have backfilled this result afterwards
        if row["home_team_id"]==team_id:
            side="home"; gf=row["home_score"]; ga=row["away_score"]
        elif row["away_team_id"]==team_id:
            side="away"; gf=row["away_score"]; ga=row["home_score"]
        else:
            continue
        if venue and side!=venue:
            continue
        if gf is None or ga is None:
            continue
        relevant.append((gf,ga))
        if len(relevant)>=n:
            break
    if not relevant:
        return {"n":0,"gf":None,"ga":None,"win_rate":None,
                "draw_rate":None}
    return {
        "n":len(relevant),
        "gf":round(mean(x[0] for x in relevant),4),
        "ga":round(mean(x[1] for x in relevant),4),
        "win_rate":round(sum(x[0]>x[1] for x in relevant)/len(relevant),4),
        "draw_rate":round(sum(x[0]==x[1] for x in relevant)/len(relevant),4),
    }


def build_training_rows(*, limit=1000, horizon_hours=24, now=None):
    """Return strictly T-h historical examples, no network or DB writes."""
    if not 1<=limit<=5000 or not 1<=horizon_hours<=168:
        raise ValueError("unsafe training cohort arguments")
    now=now or timezone.now()
    settled = list(
        Match.objects.filter(
            status="finished", start_timestamp__lte=now-timedelta(hours=6),
            home_score__isnull=False,away_score__isnull=False,
        ).order_by("-start_timestamp","-pk").values(
            "pk","start_timestamp","updated_at",
            "home_team_id","away_team_id","home_score","away_score",
        )[:limit]
    )
    if not settled:
        return []
    earliest = min(x["start_timestamp"] for x in settled)
    start = earliest-timedelta(hours=horizon_hours,days=LOOKBACK_DAYS)
    involved = {tid for row in settled
                for tid in (row["home_team_id"],row["away_team_id"])}
    prior = list(
        Match.objects.filter(
            Q(home_team_id__in=involved)|Q(away_team_id__in=involved),
            status="finished",
            start_timestamp__gte=start,
            start_timestamp__lt=now,
            home_score__isnull=False,away_score__isnull=False,
        ).order_by("-start_timestamp","-pk").values(
            "pk","home_team_id","away_team_id","start_timestamp",
            "updated_at","home_score","away_score"
        ).iterator(chunk_size=1500)
    )
    by_team=defaultdict(list)
    for m in prior:
        by_team[m["home_team_id"]].append(m)
        by_team[m["away_team_id"]].append(m)
    result=[]
    for target in sorted(settled,key=lambda x:(x["start_timestamp"],x["pk"])):
        cutoff=target["start_timestamp"]-timedelta(hours=horizon_hours)
        home=target["home_team_id"]; away=target["away_team_id"]
        if home==away:
            continue
        f={
            "home_all":team_form(by_team[home],home,as_of=cutoff),
            "away_all":team_form(by_team[away],away,as_of=cutoff),
            "home_venue":team_form(by_team[home],home,as_of=cutoff,venue="home"),
            "away_venue":team_form(by_team[away],away,as_of=cutoff,venue="away"),
        }
        goals_home=target["home_score"]
        goals_away=target["away_score"]
        result.append({
            "version":VERSION,"match_id":target["pk"],
            "kickoff":target["start_timestamp"].isoformat(),
            "as_of":cutoff.isoformat(),"horizon_hours":horizon_hours,
            "home_team_id":home,"away_team_id":away,
            "features":f,
            "label":{"goals_home":goals_home,"goals_away":goals_away,
                "1x2":"H" if goals_home>goals_away else "D" if goals_home==goals_away else "A",
                "over_2_5":int(goals_home+goals_away>=3),
                "btts":int(goals_home>0 and goals_away>0)},
            "training_allowed":False,
            "gate":"RESEARCH_UNTIL_FROZEN_TEMPORAL_VALIDATION",
            "source":"canonical_completed_scores_with_updated_at_before_cutoff",
        })
    return result
