"""Apply only strong BSD fixture identity, not inferred score equality.

Two independently verified native team IDs, orientation, unique canonical
fixture and tight kickoff agreement establish fixture identity BEFORE kickoff.
Source scores may be absent/stale; when both providers explicitly have FINAL
scores, a contradiction blocks identity. No guessed scores are ever stored.
Legacy name-only proposals are never imported by this gate.
"""
from __future__ import annotations

import json
from collections import Counter
from datetime import timedelta
from pathlib import Path

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from football.models import ExternalTeamId, Match, Team, Tournament
from provider_data.management.commands.resolve_bsd_global_identity import parse_dt
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink

RULE = "bsd_api_native_two_teams_kickoff_v2"

BSD_FINAL_STATUSES = frozenset({
    "finished", "completed", "ended", "ft", "fulltime", "full_time",
    "afterpenalties", "after_penalties", "aet", "ap",
})


def _native(value):
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and value.isdecimal() and int(value) > 0:
        return str(int(value))
    return ""


def _proposals(directory, *, max_rows):
    """Read the full accepted pool to catch cross-category ID collisions."""
    paths = sorted(directory.glob("pass_*/accepted.jsonl"))
    if not paths:
        raise CommandError("No completed BSD accepted.jsonl in state-dir")
    result = []
    for path in paths:
        with path.open(encoding="utf-8") as handle:
            for raw in handle:
                if not raw.strip():
                    continue
                if len(result) >= max_rows:
                    raise CommandError("Accepted proposal limit exceeded; no changes")
                try:
                    obj = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise CommandError("Malformed BSD accepted file") from exc
                if not isinstance(obj, dict):
                    raise CommandError("Non-object BSD accepted proposal")
                result.append(obj)
    return result


def _validate(item, provider, *, team_ct, league_ct):
    """Validate source claims again; preview JSON is NOT itself trusted."""
    eid = _native(item.get("external_match_id"))
    mid = item.get("canonical_match_id")
    h = _native(item.get("external_home_team_id"))
    a = _native(item.get("external_away_team_id"))
    if (not eid or type(mid) is not int or mid <= 0
            or not h or not a or h == a):
        return "invalid_native_id", None
    if item.get("team_pair_verified") is not True or item.get("id_hits") != 2:
        return "not_verified_team_pair", None
    if (item.get("score_match") is False
            or item.get("kickoff_delta_seconds", 301) > 300):
        return "preview_contradiction", None

    match = Match.objects.filter(pk=mid).first()
    if match is None:
        return "missing_canonical_match", None
    if match.start_timestamp is None:
        return "missing_canonical_kickoff", None

    source = ProviderEntityLink.objects.filter(
        provider=provider, entity_type="match", external_id=eid,
    ).first()
    if source is None or not isinstance(source.evidence, dict):
        return "missing_native_fixture", None
    if source.decision in ("rejected", "ambiguous"):
        return "manual_identity_block", None
    if (source.canonical_object_id is not None
            and (source.canonical_content_type_id !=
                 ContentType.objects.get_for_model(Match).pk
                 or source.canonical_object_id != mid)):
        return "conflicting_source_link", None

    evidence = source.evidence
    if (h != _native(evidence.get("home_team_id"))
            or a != _native(evidence.get("away_team_id"))
            or _native(item.get("external_tournament_id")) !=
               _native(evidence.get("league_id"))):
        return "source_identity_changed", None
    when = parse_dt(evidence.get("kickoff"))
    accepted_when = parse_dt(item.get("source_kickoff"))
    if when is None or accepted_when is None or when != accepted_when:
        return "source_kickoff_changed", None
    delta = abs((match.start_timestamp - when).total_seconds())
    if delta > 300 or abs(delta - item["kickoff_delta_seconds"]) > 1:
        return "kickoff_conflict", None

    source_scores = (evidence.get("home_score"), evidence.get("away_score"))
    try:
        parsed_scores = tuple(
            int(x) if type(x) in (str, int) and str(x).isdigit() else None
            for x in source_scores
        )
    except (TypeError, ValueError):
        return "invalid_source_score", None
    if any(x is not None and x > 99 for x in parsed_scores):
        return "invalid_source_score", None

    # Preview claims about BSD scores must agree with what is actually
    # preserved in the source-native fixture catalog, even when missing.
    preview_scores = tuple(
        item.get(k) for k in ("source_home_score", "source_away_score")
    )
    if tuple(
        int(x) if type(x) in (str, int) and str(x).isdigit() else None
        for x in preview_scores
    ) != parsed_scores:
        return "source_score_changed", None
    source_status = str(evidence.get("status") or "").strip().lower()
    canonical_final = match.status == "finished"
    source_final = source_status in BSD_FINAL_STATUSES
    final_score_proven = (
        source_final and canonical_final
        and None not in parsed_scores
        and all(type(x) is int and x >= 0
                for x in (match.home_score, match.away_score))
    )
    if final_score_proven and parsed_scores != (
            match.home_score, match.away_score):
        return "final_score_conflict", None

    # Match identity is not the final result. A past immutable
    # notstarted snapshot does not refute a later finished canonical match.
    score_confirmation = (
        "confirmed_final" if final_score_proven else "not_confirmed"
    )
    # The BSD catalog often holds pre-kickoff 0:0 snapshots. They are not
    # factual match results; preserve RAW separately and do not promote
    # their provisional values into ProviderMatchLink source scores.
    stored_source_scores = (
        parsed_scores if source_final else (None, None)
    )

    teams = {
        row.external_id: row
        for row in ProviderEntityLink.objects.filter(
            provider=provider, entity_type="team",
            external_id__in=(h, a), is_verified=True, decision="accepted",
            canonical_content_type_id=team_ct.pk,
        )
    }
    if (len(teams) != 2
            or teams[h].canonical_object_id != match.home_team_id
            or teams[a].canonical_object_id != match.away_team_id
            or item.get("canonical_home_team_id") != match.home_team_id
            or item.get("canonical_away_team_id") != match.away_team_id):
        return "team_anchor_conflict", None

    if (ExternalTeamId.objects.filter(
            provider="api_football",
            team_id__in=(match.home_team_id, match.away_team_id),
        ).values("team_id").distinct().count() != 2):
        return "missing_api_team_anchor", None

    source_league_id = _native(evidence.get("league_id"))
    league = ProviderEntityLink.objects.filter(
        provider=provider, entity_type="tournament",
        external_id=source_league_id, is_verified=True,
        decision="accepted",
    ).first() if source_league_id else None
    if league is not None and (
            league.canonical_content_type_id != league_ct.pk
            or league.canonical_object_id != match.tournament_id):
        return "verified_league_conflict", None

    # Only ONE same-pair canonical match in this +/- 5 min window.
    if Match.objects.filter(
        home_team_id=match.home_team_id,
        away_team_id=match.away_team_id,
        start_timestamp__gte=when - timedelta(minutes=5),
        start_timestamp__lte=when + timedelta(minutes=5),
    ).count() != 1:
        return "ambiguous_canonical_fixture", None

    # Never usurp or reopen existing (even unverified) fixture links.
    if ProviderMatchLink.objects.filter(
        provider=provider, external_match_id=eid,
    ).exists():
        return "already_claimed_bsd_event", None
    if ProviderMatchLink.objects.filter(
        provider=provider, match_id=mid,
    ).exists():
        return "already_claimed_canonical_fixture", None

    return "ready", {
        "provider": provider, "match": match,
        "external_match_id": eid, "external_home_team_id": h,
        "external_away_team_id": a,
        "external_tournament_id": source_league_id,
        "external_home_name": str(evidence.get("home_name") or "")[:255],
        "external_away_name": str(evidence.get("away_name") or "")[:255],
        "source_kickoff": when,
        "source_home_score": stored_source_scores[0],
        "source_away_score": stored_source_scores[1],
        "resolution_method": "provider_id",
        "confidence": 1.0,
        "kickoff_delta_seconds": round(delta),
        "is_safe": True, "is_verified": True,
        "evidence": {
            "verified_rule": RULE,
            "verification_is_offline": True,
            "model_eligible": False,
            "bsd_native_team_ids": [h, a],
            "source_verification": "confirmed_teams_unique_fixture_kickoff",
            "kickoff_delta_seconds": round(delta),
            "fixture_identity_verified": True,
            "score_confirmation": score_confirmation,
            "canonical_status_at_link": match.status,
            "bsd_status_at_link": source_status,
        },
    }


def import_verified_pairs(state_dir, *, apply=False, max_rows=20000):
    if type(max_rows) is not int or not 1 <= max_rows <= 100000:
        raise ValueError("max_rows must be 1..100000")
    records = _proposals(Path(state_dir), max_rows=max_rows)
    ids = Counter(_native(row.get("external_match_id")) for row in records)
    match_ids = Counter(row.get("canonical_match_id") for row in records
                        if type(row.get("canonical_match_id")) is int)
    bsd = Provider.objects.get(slug="bsd_football")
    tct = ContentType.objects.get_for_model(Team)
    lct = ContentType.objects.get_for_model(Tournament)
    out = Counter()
    out["accepted_rows"] = len(records)
    for item in records:
        if item.get("team_pair_verified") is not True:
            out["legacy_unverified_skipped"] += 1
            continue
        eid = _native(item.get("external_match_id"))
        mid = item.get("canonical_match_id")
        if not eid or type(mid) is not int or ids[eid] != 1 or match_ids[mid] != 1:
            out["global_collision"] += 1
            continue
        if not apply:
            decision, _ = _validate(item, bsd, team_ct=tct, league_ct=lct)
            out[decision] += 1
            continue

        # No unguarded preview-to-apply gap: lock provider then revalidate.
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            decision, attrs = _validate(item, bsd, team_ct=tct, league_ct=lct)
            if decision != "ready":
                out[decision] += 1
                continue
            ProviderMatchLink.objects.create(**attrs)
            out["inserted_verified"] += 1
    out["http"] = 0
    out["model_promotions"] = 0
    return dict(sorted(out.items()))


class Command(BaseCommand):
    help = "Safely import ONLY proven BSD pair matches. Preview by default."

    def add_arguments(self, parser):
        parser.add_argument("--state-dir", required=True)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--max-rows", type=int, default=20000)

    def handle(self, *args, **opts):
        try:
            result = import_verified_pairs(
                opts["state_dir"], apply=opts["apply"],
                max_rows=opts["max_rows"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            "BSD VERIFIED TEAM PAIR IMPORT " +
            ("APPLY" if opts["apply"] else "PREVIEW") + ": " +
            " ".join(f"{key}={value}" for key, value in result.items())
        )
        if not opts["apply"]:
            self.stdout.write("DB_WRITES=0 PROVIDER_HTTP=0")
