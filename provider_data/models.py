from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone


# =============================================================================
# ENUMS
# =============================================================================


class ProviderSourceKind(models.TextChoices):
    OFFICIAL = "official", "Official"
    OFFICIAL_FANTASY = "official_fantasy", "Official Fantasy"
    AGGREGATOR = "aggregator", "Aggregator"
    BOOKMAKER = "bookmaker", "Bookmaker"
    DATA_VENDOR = "data_vendor", "Data Vendor"
    OTHER = "other", "Other"


class ProviderCapabilityCode(models.TextChoices):
    FIXTURES = "fixtures", "Fixtures"
    RESULTS = "results", "Results"
    ODDS = "odds", "Odds"

    TEAM_MATCH_STATS = "team_match_stats", "Team Match Statistics"
    PLAYER_MATCH_STATS = "player_match_stats", "Player Match Statistics"
    HISTORICAL_PLAYER_STATS = (
        "historical_player_stats",
        "Historical Player Statistics",
    )

    LINEUPS = "lineups", "Lineups"
    EVENTS = "events", "Events"
    INJURIES = "injuries", "Injuries"
    STANDINGS = "standings", "Standings"
    H2H = "h2h", "Head to Head"

    TEAM_IDENTITY = "team_identity", "Team Identity"
    PLAYER_IDENTITY = "player_identity", "Player Identity"
    TOURNAMENT_IDENTITY = "tournament_identity", "Tournament Identity"
    SEASON_IDENTITY = "season_identity", "Season Identity"

    PREMATCH_CONTEXT = "prematch_context", "Prematch Context"


class CapabilityStatus(models.TextChoices):
    ACTIVE = "active", "Active"
    RESEARCH = "research", "Research"
    DISABLED = "disabled", "Disabled"


class ObservationPhase(models.TextChoices):
    UNKNOWN = "unknown", "Unknown"
    PREMATCH = "prematch", "Prematch"
    LIVE = "live", "Live"
    POSTMATCH = "postmatch", "Postmatch"


class SemanticStatus(models.TextChoices):
    SUCCESS = "success", "Success"
    PARTIAL = "partial", "Partial"
    EMPTY = "empty", "Empty"
    ERROR = "error", "Error"
    FORBIDDEN = "forbidden", "Forbidden"
    RATE_LIMITED = "rate_limited", "Rate Limited"


class FetchRunStatus(models.TextChoices):
    RUNNING = "running", "Running"
    SUCCESS = "success", "Success"
    PARTIAL = "partial", "Partial"
    FAILED = "failed", "Failed"


class ResolutionMethod(models.TextChoices):
    EXACT = "exact", "Exact"
    FUZZY = "fuzzy", "Fuzzy"
    PROVIDER_ID = "provider_id", "Provider ID"
    OPTA_ID = "opta_id", "Opta ID"
    ALIAS = "alias", "Alias"
    MANUAL = "manual", "Manual"
    IMPORTED = "imported", "Imported"
    OTHER = "other", "Other"


class ResolutionDecision(models.TextChoices):
    ACCEPTED = "accepted", "Accepted"
    REJECTED = "rejected", "Rejected"
    AMBIGUOUS = "ambiguous", "Ambiguous"
    UNRESOLVED = "unresolved", "Unresolved"


class ProviderEntityType(models.TextChoices):
    TEAM = "team", "Team"
    TOURNAMENT = "tournament", "Tournament"
    SEASON = "season", "Season"
    MATCH = "match", "Match"
    PLAYER = "player", "Player"


# =============================================================================
# PROVIDER REGISTRY
# =============================================================================


class Provider(models.Model):
    """
    Dynamic provider registry.

    New providers do NOT require a Django migration merely to register
    another provider.
    """

    slug = models.SlugField(
        max_length=64,
        unique=True,
    )

    name = models.CharField(
        max_length=128,
    )

    source_kind = models.CharField(
        max_length=32,
        choices=ProviderSourceKind.choices,
        default=ProviderSourceKind.OTHER,
    )

    base_url = models.URLField(
        max_length=500,
        blank=True,
    )

    is_enabled = models.BooleanField(
        default=True,
        db_index=True,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        ordering = ["slug"]

    def __str__(self):
        return self.slug


class ProviderCapability(models.Model):
    provider = models.ForeignKey(
        Provider,
        on_delete=models.CASCADE,
        related_name="capabilities",
    )

    capability = models.CharField(
        max_length=40,
        choices=ProviderCapabilityCode.choices,
    )

    status = models.CharField(
        max_length=16,
        choices=CapabilityStatus.choices,
        default=CapabilityStatus.RESEARCH,
        db_index=True,
    )

    priority = models.PositiveSmallIntegerField(
        default=100,
        help_text="Lower number = preferred provider.",
    )

    supports_history = models.BooleanField(
        default=False,
    )

    supports_prematch = models.BooleanField(
        default=False,
    )

    supports_live = models.BooleanField(
        default=False,
    )

    supports_postmatch = models.BooleanField(
        default=False,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "capability"],
                name="pdf_unique_provider_cap",
            ),
        ]

        indexes = [
            models.Index(
                fields=["capability", "status", "priority"],
            ),
        ]

    def __str__(self):
        return f"{self.provider.slug}:{self.capability}"


# =============================================================================
# FETCH RUN
# =============================================================================


class ProviderFetchRun(models.Model):
    """
    One logical collector execution.

    Example:
        Promiedos /games/26-09-2026
        Saudi SPL fixtures/
        BETON current events sweep
    """

    provider = models.ForeignKey(
        Provider,
        on_delete=models.PROTECT,
        related_name="fetch_runs",
    )

    capability = models.CharField(
        max_length=40,
        choices=ProviderCapabilityCode.choices,
        db_index=True,
    )

    scope_key = models.CharField(
        max_length=255,
        blank=True,
        db_index=True,
    )

    scope = models.JSONField(
        default=dict,
        blank=True,
    )

    status = models.CharField(
        max_length=16,
        choices=FetchRunStatus.choices,
        default=FetchRunStatus.RUNNING,
        db_index=True,
    )

    started_at = models.DateTimeField(
        default=timezone.now,
        db_index=True,
    )

    finished_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    request_count = models.PositiveIntegerField(
        default=0,
    )

    success_count = models.PositiveIntegerField(
        default=0,
    )

    empty_count = models.PositiveIntegerField(
        default=0,
    )

    error_count = models.PositiveIntegerField(
        default=0,
    )

    error = models.TextField(
        blank=True,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    class Meta:
        indexes = [
            models.Index(
                fields=["provider", "capability", "started_at"],
            ),
        ]


# =============================================================================
# APPEND-ONLY RAW SNAPSHOT
# =============================================================================


class ProviderRawSnapshot(models.Model):
    """
    Immutable-by-policy raw observation.

    Never overwrite a previous provider response.

    Payload may live directly in PostgreSQL or later in object/file storage
    through payload_ref.
    """

    provider = models.ForeignKey(
        Provider,
        on_delete=models.PROTECT,
        related_name="raw_snapshots",
    )

    fetch_run = models.ForeignKey(
        ProviderFetchRun,
        on_delete=models.SET_NULL,
        related_name="snapshots",
        null=True,
        blank=True,
    )

    capability = models.CharField(
        max_length=40,
        choices=ProviderCapabilityCode.choices,
        db_index=True,
    )

    phase = models.CharField(
        max_length=16,
        choices=ObservationPhase.choices,
        default=ObservationPhase.UNKNOWN,
        db_index=True,
    )

    endpoint = models.CharField(
        max_length=500,
        blank=True,
    )

    request_key = models.CharField(
        max_length=255,
        blank=True,
        db_index=True,
    )

    request_params = models.JSONField(
        default=dict,
        blank=True,
    )

    # Provider-native identity. None of these require successful resolution.
    external_match_id = models.CharField(
        max_length=128,
        blank=True,
        db_index=True,
    )

    external_team_id = models.CharField(
        max_length=128,
        blank=True,
        db_index=True,
    )

    external_tournament_id = models.CharField(
        max_length=128,
        blank=True,
        db_index=True,
    )

    external_player_id = models.CharField(
        max_length=128,
        blank=True,
        db_index=True,
    )

    source_event_time = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Timestamp supplied by provider, if available.",
    )

    fetched_at = models.DateTimeField(
        default=timezone.now,
        db_index=True,
    )

    http_status = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
    )

    semantic_status = models.CharField(
        max_length=20,
        choices=SemanticStatus.choices,
        default=SemanticStatus.SUCCESS,
        db_index=True,
    )

    payload = models.JSONField(
        null=True,
        blank=True,
    )

    payload_ref = models.CharField(
        max_length=1000,
        blank=True,
        help_text="Future filesystem/object-storage reference.",
    )

    payload_size_bytes = models.PositiveBigIntegerField(
        null=True,
        blank=True,
    )

    content_sha256 = models.CharField(
        max_length=64,
        blank=True,
        db_index=True,
    )

    response_headers = models.JSONField(
        default=dict,
        blank=True,
        help_text="Sanitized headers only. Never store credentials.",
    )

    collector_version = models.CharField(
        max_length=64,
        blank=True,
    )

    schema_version = models.CharField(
        max_length=32,
        blank=True,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    class Meta:
        ordering = ["-fetched_at"]

        indexes = [
            models.Index(
                fields=["provider", "capability", "fetched_at"],
            ),
            models.Index(
                fields=["provider", "external_match_id", "fetched_at"],
            ),
            models.Index(
                fields=["capability", "phase", "fetched_at"],
            ),
        ]


# =============================================================================
# MUTABLE PROCESSING STATE
# =============================================================================


class ProviderSnapshotProcessing(models.Model):
    """
    Mutable processing state separated from immutable raw payload.
    """

    class ProcessingStatus(models.TextChoices):
        PENDING = "pending", "Pending"
        SUCCESS = "success", "Success"
        EMPTY = "empty", "Empty"
        ERROR = "error", "Error"

    snapshot = models.OneToOneField(
        ProviderRawSnapshot,
        on_delete=models.CASCADE,
        related_name="processing",
    )

    normalization_status = models.CharField(
        max_length=16,
        choices=ProcessingStatus.choices,
        default=ProcessingStatus.PENDING,
    )

    resolution_status = models.CharField(
        max_length=16,
        choices=ProcessingStatus.choices,
        default=ProcessingStatus.PENDING,
    )

    attempts = models.PositiveIntegerField(
        default=0,
    )

    last_attempt_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    processed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    error = models.TextField(
        blank=True,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )


# =============================================================================
# GENERIC ENTITY IDENTITY GRAPH
# =============================================================================


class ProviderEntityLink(models.Model):
    """
    Provider-native entity -> canonical Django object.

    canonical_* may be NULL while the external entity is still unresolved.
    This lets us retain every provider ID before resolution exists.
    """

    provider = models.ForeignKey(
        Provider,
        on_delete=models.PROTECT,
        related_name="entity_links",
    )

    entity_type = models.CharField(
        max_length=20,
        choices=ProviderEntityType.choices,
        db_index=True,
    )

    external_id = models.CharField(
        max_length=128,
    )

    external_name = models.CharField(
        max_length=255,
        blank=True,
    )

    parent_external_id = models.CharField(
        max_length=128,
        blank=True,
    )

    canonical_content_type = models.ForeignKey(
        ContentType,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )

    canonical_object_id = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        db_index=True,
    )

    canonical_object = GenericForeignKey(
        "canonical_content_type",
        "canonical_object_id",
        for_concrete_model=False,
    )

    decision = models.CharField(
        max_length=16,
        choices=ResolutionDecision.choices,
        default=ResolutionDecision.UNRESOLVED,
        db_index=True,
    )

    resolution_method = models.CharField(
        max_length=20,
        choices=ResolutionMethod.choices,
        blank=True,
    )

    confidence = models.FloatField(
        null=True,
        blank=True,
    )

    is_verified = models.BooleanField(
        default=False,
        db_index=True,
    )

    evidence = models.JSONField(
        default=dict,
        blank=True,
    )

    first_seen_at = models.DateTimeField(
        default=timezone.now,
    )

    last_seen_at = models.DateTimeField(
        default=timezone.now,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "provider",
                    "entity_type",
                    "external_id",
                ],
                name="pdf_unique_external_entity",
            ),
        ]

        indexes = [
            models.Index(
                fields=[
                    "provider",
                    "entity_type",
                    "decision",
                ],
            ),
            models.Index(
                fields=[
                    "canonical_content_type",
                    "canonical_object_id",
                ],
            ),
        ]


# =============================================================================
# MATCH IDENTITY — SPECIALIZED LINK
# =============================================================================


class ProviderMatchLink(models.Model):
    provider = models.ForeignKey(
        Provider,
        on_delete=models.PROTECT,
        related_name="match_links",
    )

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.CASCADE,
        related_name="provider_foundation_links",
    )

    external_match_id = models.CharField(
        max_length=128,
    )

    external_home_team_id = models.CharField(
        max_length=128,
        blank=True,
    )

    external_away_team_id = models.CharField(
        max_length=128,
        blank=True,
    )

    external_tournament_id = models.CharField(
        max_length=128,
        blank=True,
    )

    external_home_name = models.CharField(
        max_length=255,
        blank=True,
    )

    external_away_name = models.CharField(
        max_length=255,
        blank=True,
    )

    source_kickoff = models.DateTimeField(
        null=True,
        blank=True,
    )

    source_home_score = models.IntegerField(
        null=True,
        blank=True,
    )

    source_away_score = models.IntegerField(
        null=True,
        blank=True,
    )

    resolution_method = models.CharField(
        max_length=20,
        choices=ResolutionMethod.choices,
        blank=True,
    )

    confidence = models.FloatField(
        null=True,
        blank=True,
    )

    direct_score = models.FloatField(
        null=True,
        blank=True,
    )

    reverse_score = models.FloatField(
        null=True,
        blank=True,
    )

    margin = models.FloatField(
        null=True,
        blank=True,
    )

    kickoff_delta_seconds = models.IntegerField(
        null=True,
        blank=True,
    )

    is_safe = models.BooleanField(
        default=False,
        db_index=True,
    )

    is_verified = models.BooleanField(
        default=False,
        db_index=True,
    )

    evidence = models.JSONField(
        default=dict,
        blank=True,
    )

    first_seen_at = models.DateTimeField(
        default=timezone.now,
    )

    last_seen_at = models.DateTimeField(
        default=timezone.now,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "provider",
                    "external_match_id",
                ],
                name="pdf_unique_provider_match",
            ),
        ]

        indexes = [
            models.Index(
                fields=["provider", "match"],
            ),
            models.Index(
                fields=["provider", "is_safe", "is_verified"],
            ),
        ]


# =============================================================================
# RESOLUTION FORENSICS
# =============================================================================


class ProviderResolutionAudit(models.Model):
    """
    Append-only candidate/decision history.

    This is where threshold sweeps and forensic evidence survive.
    """

    provider = models.ForeignKey(
        Provider,
        on_delete=models.PROTECT,
        related_name="resolution_audits",
    )

    snapshot = models.ForeignKey(
        ProviderRawSnapshot,
        on_delete=models.SET_NULL,
        related_name="resolution_audits",
        null=True,
        blank=True,
    )

    entity_type = models.CharField(
        max_length=20,
        choices=ProviderEntityType.choices,
        db_index=True,
    )

    external_id = models.CharField(
        max_length=128,
        db_index=True,
    )

    external_name = models.CharField(
        max_length=255,
        blank=True,
    )

    candidate_content_type = models.ForeignKey(
        ContentType,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
    )

    candidate_object_id = models.PositiveBigIntegerField(
        null=True,
        blank=True,
        db_index=True,
    )

    candidate_object = GenericForeignKey(
        "candidate_content_type",
        "candidate_object_id",
        for_concrete_model=False,
    )

    candidate_label = models.CharField(
        max_length=500,
        blank=True,
    )

    decision = models.CharField(
        max_length=16,
        choices=ResolutionDecision.choices,
        default=ResolutionDecision.UNRESOLVED,
        db_index=True,
    )

    resolution_method = models.CharField(
        max_length=20,
        choices=ResolutionMethod.choices,
        blank=True,
    )

    score = models.FloatField(
        null=True,
        blank=True,
    )

    direct_score = models.FloatField(
        null=True,
        blank=True,
    )

    reverse_score = models.FloatField(
        null=True,
        blank=True,
    )

    margin = models.FloatField(
        null=True,
        blank=True,
    )

    kickoff_delta_seconds = models.IntegerField(
        null=True,
        blank=True,
    )

    evidence = models.JSONField(
        default=dict,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        db_index=True,
    )

    class Meta:
        indexes = [
            models.Index(
                fields=[
                    "provider",
                    "entity_type",
                    "external_id",
                    "created_at",
                ],
            ),
        ]


# =============================================================================
# COVERAGE LEDGER
# =============================================================================


class ProviderCoverageLedger(models.Model):
    """
    Append-only measurements of provider usefulness.

    Routing can later learn:
        provider x league x capability -> empirical coverage.
    """

    provider = models.ForeignKey(
        Provider,
        on_delete=models.PROTECT,
        related_name="coverage_rows",
    )

    capability = models.CharField(
        max_length=40,
        choices=ProviderCapabilityCode.choices,
        db_index=True,
    )

    scope_date = models.DateField(
        null=True,
        blank=True,
        db_index=True,
    )

    tournament = models.ForeignKey(
        "football.Tournament",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="provider_coverage_rows",
    )

    country_code = models.CharField(
        max_length=3,
        blank=True,
        db_index=True,
    )

    external_competition_id = models.CharField(
        max_length=128,
        blank=True,
    )

    attempted_count = models.PositiveIntegerField(
        default=0,
    )

    available_count = models.PositiveIntegerField(
        default=0,
    )

    useful_count = models.PositiveIntegerField(
        default=0,
    )

    missing_count = models.PositiveIntegerField(
        default=0,
    )

    error_count = models.PositiveIntegerField(
        default=0,
    )

    rescued_count = models.PositiveIntegerField(
        default=0,
    )

    measured_at = models.DateTimeField(
        default=timezone.now,
        db_index=True,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    class Meta:
        indexes = [
            models.Index(
                fields=[
                    "provider",
                    "capability",
                    "scope_date",
                ],
            ),
            models.Index(
                fields=[
                    "tournament",
                    "capability",
                    "measured_at",
                ],
            ),
        ]


# =============================================================================
# SNAPSHOT CAPABILITIES
# =============================================================================


class ProviderSnapshotCapability(models.Model):
    """
    Semantic capability discovered inside one raw snapshot.

    One provider response may simultaneously contain:
        TEAM_MATCH_STATS
        LINEUPS
        EVENTS
        RESULTS
        PLAYER_MATCH_STATS
        ...

    Raw payload remains stored only once.
    """

    snapshot = models.ForeignKey(
        ProviderRawSnapshot,
        on_delete=models.CASCADE,
        related_name="capability_rows",
    )

    capability = models.CharField(
        max_length=40,
        choices=ProviderCapabilityCode.choices,
        db_index=True,
    )

    semantic_status = models.CharField(
        max_length=20,
        choices=SemanticStatus.choices,
        default=SemanticStatus.SUCCESS,
        db_index=True,
    )

    item_count = models.PositiveIntegerField(
        null=True,
        blank=True,
    )

    quality_score = models.FloatField(
        null=True,
        blank=True,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["snapshot", "capability"],
                name="pdf_unique_snapshot_cap",
            ),
        ]

        indexes = [
            models.Index(
                fields=[
                    "capability",
                    "semantic_status",
                ],
            ),
        ]

    def __str__(self):
        return (
            f"{self.snapshot_id}:"
            f"{self.capability}:"
            f"{self.semantic_status}"
        )


# =============================================================================
# PROVIDER PLAYER-MATCH PERFORMANCE
# =============================================================================


class ProviderPlayerMatchObservation(models.Model):
    """
    Immutable normalized player performance derived from one raw snapshot.

    Player identity remains provider-native until a canonical Player model /
    cross-provider player graph is introduced.

    One row represents one player in one provider fixture as observed in one
    immutable raw snapshot.
    """

    snapshot = models.ForeignKey(
        ProviderRawSnapshot,
        on_delete=models.CASCADE,
        related_name="player_match_observations",
    )

    provider = models.ForeignKey(
        Provider,
        on_delete=models.PROTECT,
        related_name="player_match_observations",
    )

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.SET_NULL,
        related_name="provider_player_observations",
        null=True,
        blank=True,
    )

    external_match_id = models.CharField(
        max_length=128,
        db_index=True,
    )

    external_player_id = models.CharField(
        max_length=128,
        db_index=True,
    )

    external_player_code = models.CharField(
        max_length=128,
        blank=True,
    )

    external_player_opta_code = models.CharField(
        max_length=128,
        blank=True,
        db_index=True,
    )

    gameweek = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        db_index=True,
    )

    played = models.BooleanField(
        default=False,
    )

    minutes = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
    )

    modified = models.BooleanField(
        default=False,
    )

    is_complete = models.BooleanField(
        default=True,
        db_index=True,
        help_text=(
            "True when stats represent one complete provider fixture; "
            "False when only fixture-specific partial stats are available."
        ),
    )

    stats = models.JSONField(
        default=dict,
        blank=True,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "snapshot",
                    "external_match_id",
                    "external_player_id",
                ],
                name="pdf_unique_player_match_obs",
            ),
        ]

        indexes = [
            models.Index(
                fields=[
                    "provider",
                    "external_player_id",
                ],
            ),
            models.Index(
                fields=[
                    "provider",
                    "external_match_id",
                ],
            ),
            models.Index(
                fields=[
                    "match",
                    "gameweek",
                ],
            ),
        ]

    def __str__(self):
        return (
            f"{self.provider.slug}:"
            f"{self.external_player_id}:"
            f"{self.external_match_id}"
        )


# =============================================================================
# PROVIDER ENTITY IDENTIFIER NAMESPACES
# =============================================================================


class ProviderEntityIdentifier(models.Model):
    """
    Additional provider-native identifiers for one ProviderEntityLink.

    A provider entity may expose multiple identity namespaces, e.g.:

        GOAL player:
            goal_internal_id = cmr7fopyq2kshrx06qhilzt45
            api_id           = 4232228368
            player_key       = 4232228368

    ProviderEntityLink.external_id remains the primary provider-native
    identifier. This model preserves all additional namespaces without
    creating fake providers or hiding IDs inside JSON evidence.
    """

    provider = models.ForeignKey(
        Provider,
        on_delete=models.PROTECT,
        related_name="entity_identifiers",
    )

    entity_type = models.CharField(
        max_length=20,
        choices=ProviderEntityType.choices,
        db_index=True,
    )

    entity_link = models.ForeignKey(
        ProviderEntityLink,
        on_delete=models.CASCADE,
        related_name="identifiers",
    )

    namespace = models.CharField(
        max_length=64,
        db_index=True,
    )

    external_id = models.CharField(
        max_length=128,
        db_index=True,
    )

    is_primary = models.BooleanField(
        default=False,
        db_index=True,
    )

    first_seen_at = models.DateTimeField(
        default=timezone.now,
    )

    last_seen_at = models.DateTimeField(
        default=timezone.now,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "provider",
                    "entity_type",
                    "namespace",
                    "external_id",
                ],
                name="pdf_unique_provider_entity_identifier",
            ),
        ]

        indexes = [
            models.Index(
                fields=[
                    "provider",
                    "entity_type",
                    "namespace",
                    "external_id",
                ],
                name="pdf_entity_ident_lookup_idx",
            ),
            models.Index(
                fields=[
                    "entity_link",
                    "namespace",
                ],
                name="pdf_entity_ident_link_idx",
            ),
        ]

    def __str__(self):
        return (
            f"{self.provider.slug}:"
            f"{self.entity_type}:"
            f"{self.namespace}:"
            f"{self.external_id}"
        )


# =============================================================================
# NORMALIZED PROVIDER MATCH OBSERVATIONS
# =============================================================================


class ProviderMatchStatisticsObservation(models.Model):
    """
    Canonical provider-agnostic team match statistics derived from one
    immutable ProviderRawSnapshot.

    `stats` uses football.MatchStatistics-style canonical keys, while
    conflicts preserve ambiguous provider values instead of guessing.
    """

    snapshot = models.ForeignKey(
        ProviderRawSnapshot,
        on_delete=models.CASCADE,
        related_name="normalized_statistics_versions",
    )

    provider = models.ForeignKey(
        Provider,
        on_delete=models.PROTECT,
        related_name="normalized_match_statistics",
    )

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.CASCADE,
        related_name="provider_match_statistics",
    )

    external_match_id = models.CharField(
        max_length=128,
        db_index=True,
    )

    normalization_version = models.CharField(
        max_length=32,
        db_index=True,
    )

    stats = models.JSONField(
        default=dict,
        blank=True,
    )

    conflicts = models.JSONField(
        default=dict,
        blank=True,
    )

    source_types = models.JSONField(
        default=dict,
        blank=True,
    )

    provenance = models.JSONField(
        default=dict,
        blank=True,
        help_text="Per canonical field source/version/availability metadata.",
    )

    source_available_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )

    available_pair_count = models.PositiveSmallIntegerField(
        default=0,
    )

    conflict_count = models.PositiveSmallIntegerField(
        default=0,
    )

    is_complete = models.BooleanField(
        default=False,
        db_index=True,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["snapshot", "normalization_version"],
                name="pdf_unique_stats_norm_version",
            ),
        ]
        indexes = [
            models.Index(
                fields=["provider", "match"],
                name="pdf_pmso_prov_match_idx",
            ),
            models.Index(
                fields=[
                    "provider",
                    "normalization_version",
                    "is_complete",
                ],
                name="pdf_pmso_norm_idx",
            ),
        ]


class ProviderMatchLineupObservation(models.Model):
    """
    Canonical summary of one provider lineup snapshot.
    """

    snapshot = models.ForeignKey(
        ProviderRawSnapshot,
        on_delete=models.CASCADE,
        related_name="normalized_lineup_versions",
    )

    provider = models.ForeignKey(
        Provider,
        on_delete=models.PROTECT,
        related_name="normalized_lineups",
    )

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.CASCADE,
        related_name="provider_lineups",
    )

    external_match_id = models.CharField(
        max_length=128,
        db_index=True,
    )

    normalization_version = models.CharField(
        max_length=32,
        db_index=True,
    )

    home_formation = models.CharField(
        max_length=32,
        blank=True,
    )

    away_formation = models.CharField(
        max_length=32,
        blank=True,
    )

    home_starter_count = models.PositiveSmallIntegerField(
        default=0,
    )

    away_starter_count = models.PositiveSmallIntegerField(
        default=0,
    )

    home_squad_count = models.PositiveSmallIntegerField(
        default=0,
    )

    away_squad_count = models.PositiveSmallIntegerField(
        default=0,
    )

    is_complete = models.BooleanField(
        default=False,
        db_index=True,
    )

    provenance = models.JSONField(default=dict, blank=True)

    source_available_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["snapshot", "normalization_version"],
                name="pdf_unique_lineup_norm_version",
            ),
        ]
        indexes = [
            models.Index(
                fields=["provider", "match"],
                name="pdf_pmlo_prov_match_idx",
            ),
        ]


class ProviderLineupPlayerObservation(models.Model):

    class Side(models.TextChoices):
        HOME = "home", "Home"
        AWAY = "away", "Away"

    lineup = models.ForeignKey(
        ProviderMatchLineupObservation,
        on_delete=models.CASCADE,
        related_name="players",
    )

    provider = models.ForeignKey(
        Provider,
        on_delete=models.PROTECT,
        related_name="lineup_player_observations",
    )

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.CASCADE,
        related_name="provider_lineup_players",
    )

    player_entity_link = models.ForeignKey(
        ProviderEntityLink,
        on_delete=models.PROTECT,
        related_name="lineup_observations",
        null=True,
        blank=True,
    )

    external_match_id = models.CharField(
        max_length=128,
        db_index=True,
    )

    external_team_id = models.CharField(
        max_length=128,
        blank=True,
        db_index=True,
    )

    external_player_id = models.CharField(
        max_length=128,
        blank=True,
        db_index=True,
    )

    external_player_code = models.CharField(
        max_length=128,
        blank=True,
        db_index=True,
        help_text="Secondary provider player ID, e.g. GOAL playerKey.",
    )

    player_name = models.CharField(
        max_length=255,
        blank=True,
    )

    side = models.CharField(
        max_length=8,
        choices=Side.choices,
        db_index=True,
    )

    row_index = models.PositiveSmallIntegerField()

    starter = models.BooleanField(
        default=False,
        db_index=True,
    )

    shirt_number = models.CharField(
        max_length=16,
        blank=True,
    )

    lineup_position = models.CharField(
        max_length=32,
        blank=True,
    )

    position_group = models.CharField(
        max_length=64,
        blank=True,
    )

    metadata = models.JSONField(
        default=dict,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["lineup", "side", "row_index"],
                name="pdf_unique_lineup_row",
            ),
        ]
        indexes = [
            models.Index(
                fields=["provider", "external_player_id", "match"],
                name="pdf_plpo_player_match_idx",
            ),
        ]


# =============================================================================
# PROVIDER PIPELINE V2 — ENDPOINTS, QUOTAS AND SCHEDULER
# =============================================================================


class CollectionLane(models.TextChoices):
    LIVE = "live", "Live"
    PREMATCH = "prematch", "Prematch"
    HISTORICAL = "historical", "Historical backfill"


class ProviderEndpoint(models.Model):
    """Declarative endpoint metadata consumed by adapters and the scheduler."""

    provider = models.ForeignKey(
        Provider,
        on_delete=models.CASCADE,
        related_name="endpoints",
    )
    key = models.SlugField(max_length=96)
    capability = models.CharField(
        max_length=40,
        choices=ProviderCapabilityCode.choices,
        db_index=True,
    )
    path_template = models.CharField(max_length=500)
    quota_cost = models.PositiveIntegerField(default=1)
    is_enabled = models.BooleanField(default=True, db_index=True)
    retry_policy = models.JSONField(default=dict, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "key"],
                name="pdf_unique_provider_endpoint",
            ),
        ]
        indexes = [
            models.Index(
                fields=["provider", "capability", "is_enabled"],
                name="pdf_endpoint_cap_idx",
            ),
        ]

    def __str__(self):
        return f"{self.provider.slug}:{self.key}"


class QuotaWindowKind(models.TextChoices):
    CALENDAR_MINUTE = "calendar_minute", "Calendar minute"
    CALENDAR_HOUR = "calendar_hour", "Calendar hour"
    CALENDAR_DAY = "calendar_day", "Calendar day"
    ROLLING = "rolling", "Rolling window"


class ProviderQuotaPolicy(models.Model):
    """
    One independently enforced quota boundary.

    A request must pass every applicable provider/endpoint/lane policy.  A
    daily unlimited policy therefore does not disable minute or rolling caps.
    """

    provider = models.ForeignKey(
        Provider,
        on_delete=models.CASCADE,
        related_name="quota_policies",
    )
    endpoint = models.ForeignKey(
        ProviderEndpoint,
        on_delete=models.CASCADE,
        related_name="quota_policies",
        null=True,
        blank=True,
        help_text="Blank applies to every endpoint for this provider.",
    )
    name = models.CharField(max_length=128)
    lane = models.CharField(
        max_length=16,
        choices=CollectionLane.choices,
        blank=True,
        help_text="Blank applies to all collection lanes.",
    )
    window_kind = models.CharField(
        max_length=24,
        choices=QuotaWindowKind.choices,
    )
    limit_units = models.PositiveBigIntegerField(null=True, blank=True)
    is_unlimited = models.BooleanField(default=False)
    window_seconds = models.PositiveIntegerField(null=True, blank=True)
    timezone_name = models.CharField(max_length=64, default="UTC")
    reserve_units = models.PositiveBigIntegerField(default=0)
    trust_headers = models.BooleanField(default=False)
    header_mapping = models.JSONField(default=dict, blank=True)
    is_enabled = models.BooleanField(default=True, db_index=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "provider", "endpoint", "name", "lane",
                ],
                name="pdf_unique_quota_policy",
                nulls_distinct=False,
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(is_unlimited=True, limit_units__isnull=True)
                    | models.Q(is_unlimited=False, limit_units__isnull=False)
                ),
                name="pdf_quota_limit_shape",
            ),
            models.CheckConstraint(
                condition=(
                    ~models.Q(window_kind=QuotaWindowKind.ROLLING)
                    | models.Q(window_seconds__isnull=False)
                ),
                name="pdf_rolling_window_seconds",
            ),
        ]
        indexes = [
            models.Index(
                fields=["provider", "endpoint", "lane", "is_enabled"],
                name="pdf_quota_policy_lookup_idx",
            ),
        ]

    def __str__(self):
        return f"{self.provider.slug}:{self.name}"


class QuotaWindowStatus(models.TextChoices):
    OPEN = "open", "Open"
    EXHAUSTED = "exhausted", "Exhausted"
    COOLDOWN = "cooldown", "Cooldown"


class ProviderQuotaWindow(models.Model):
    policy = models.ForeignKey(
        ProviderQuotaPolicy,
        on_delete=models.CASCADE,
        related_name="windows",
    )
    window_start = models.DateTimeField(db_index=True)
    window_end = models.DateTimeField(db_index=True)
    configured_limit = models.PositiveBigIntegerField(null=True, blank=True)
    used_units = models.PositiveBigIntegerField(default=0)
    observed_remaining = models.PositiveBigIntegerField(null=True, blank=True)
    status = models.CharField(
        max_length=16,
        choices=QuotaWindowStatus.choices,
        default=QuotaWindowStatus.OPEN,
        db_index=True,
    )
    cooldown_until = models.DateTimeField(null=True, blank=True, db_index=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["policy", "window_start"],
                name="pdf_unique_quota_window",
            ),
        ]
        indexes = [
            models.Index(
                fields=["policy", "window_end"],
                name="pdf_quota_window_lookup_idx",
            ),
        ]


class ReservationStatus(models.TextChoices):
    RESERVED = "reserved", "Reserved"
    SUCCEEDED = "succeeded", "Succeeded"
    EMPTY = "empty", "Empty"
    FAILED = "failed", "Failed"
    RATE_LIMITED = "rate_limited", "Rate limited"
    ABANDONED = "abandoned", "Abandoned"


class ProviderRequestReservation(models.Model):
    provider = models.ForeignKey(
        Provider,
        on_delete=models.PROTECT,
        related_name="request_reservations",
    )
    endpoint = models.ForeignKey(
        ProviderEndpoint,
        on_delete=models.PROTECT,
        related_name="request_reservations",
    )
    lane = models.CharField(max_length=16, choices=CollectionLane.choices)
    idempotency_key = models.CharField(max_length=255)
    attempt = models.PositiveSmallIntegerField(default=1)
    cost_units = models.PositiveIntegerField()
    is_critical = models.BooleanField(default=False)
    status = models.CharField(
        max_length=16,
        choices=ReservationStatus.choices,
        default=ReservationStatus.RESERVED,
        db_index=True,
    )
    reserved_at = models.DateTimeField(default=timezone.now, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "endpoint", "idempotency_key", "attempt"],
                name="pdf_unique_request_reservation",
            ),
        ]
        indexes = [
            models.Index(
                fields=["provider", "lane", "reserved_at"],
                name="pdf_reservation_lane_idx",
            ),
        ]


class ProviderQuotaDebit(models.Model):
    reservation = models.ForeignKey(
        ProviderRequestReservation,
        on_delete=models.PROTECT,
        related_name="debits",
    )
    window = models.ForeignKey(
        ProviderQuotaWindow,
        on_delete=models.PROTECT,
        related_name="debits",
    )
    units = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["reservation", "window"],
                name="pdf_unique_reservation_debit",
            ),
        ]


class ProviderRequestMetric(models.Model):
    reservation = models.OneToOneField(
        ProviderRequestReservation,
        on_delete=models.PROTECT,
        related_name="metric",
    )
    http_status = models.PositiveSmallIntegerField(null=True, blank=True)
    latency_ms = models.PositiveIntegerField(null=True, blank=True)
    semantic_status = models.CharField(
        max_length=20,
        choices=SemanticStatus.choices,
        blank=True,
    )
    response_size_bytes = models.PositiveBigIntegerField(null=True, blank=True)
    error_code = models.CharField(max_length=64, blank=True)
    response_headers = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


class CollectionTaskStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    LEASED = "leased", "Leased"
    COMPLETE = "complete", "Complete"
    RETRY = "retry", "Retry"
    BLOCKED = "blocked", "Blocked"


class ProviderCollectionTask(models.Model):
    provider = models.ForeignKey(
        Provider,
        on_delete=models.CASCADE,
        related_name="collection_tasks",
    )
    endpoint = models.ForeignKey(
        ProviderEndpoint,
        on_delete=models.CASCADE,
        related_name="collection_tasks",
    )
    match = models.ForeignKey(
        "football.Match",
        on_delete=models.CASCADE,
        related_name="provider_collection_tasks",
        null=True,
        blank=True,
    )
    capability = models.CharField(
        max_length=40,
        choices=ProviderCapabilityCode.choices,
        db_index=True,
    )
    lane = models.CharField(max_length=16, choices=CollectionLane.choices)
    dedupe_key = models.CharField(max_length=255)
    request_params = models.JSONField(default=dict, blank=True)
    due_at = models.DateTimeField(default=timezone.now, db_index=True)
    freshness_deadline = models.DateTimeField(null=True, blank=True)
    expected_gain = models.FloatField(default=0.0)
    base_priority = models.PositiveSmallIntegerField(default=100)
    status = models.CharField(
        max_length=16,
        choices=CollectionTaskStatus.choices,
        default=CollectionTaskStatus.PENDING,
        db_index=True,
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    lease_owner = models.CharField(max_length=128, blank=True)
    lease_until = models.DateTimeField(null=True, blank=True, db_index=True)
    checkpoint = models.JSONField(default=dict, blank=True)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["provider", "endpoint", "dedupe_key"],
                name="pdf_unique_collection_task",
            ),
        ]
        indexes = [
            models.Index(
                fields=["status", "due_at", "lane"],
                name="pdf_task_queue_idx",
            ),
        ]


class NormalizationAttemptStatus(models.TextChoices):
    SUCCESS = "success", "Success"
    PARTIAL = "partial", "Partial"
    EMPTY = "empty", "Empty"
    REJECTED = "rejected", "Rejected"
    ERROR = "error", "Error"


class ProviderNormalizationAttempt(models.Model):
    snapshot = models.ForeignKey(
        ProviderRawSnapshot,
        on_delete=models.CASCADE,
        related_name="normalization_attempt_versions",
    )
    capability = models.CharField(
        max_length=40,
        choices=ProviderCapabilityCode.choices,
        db_index=True,
    )
    normalization_version = models.CharField(max_length=32, db_index=True)
    status = models.CharField(
        max_length=16,
        choices=NormalizationAttemptStatus.choices,
        db_index=True,
    )
    accepted_count = models.PositiveIntegerField(default=0)
    rejected_count = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["snapshot", "capability", "normalization_version"],
                name="pdf_unique_normalization_attempt",
            ),
        ]
        indexes = [
            models.Index(
                fields=["capability", "normalization_version", "status"],
                name="pdf_norm_attempt_status_idx",
            ),
        ]


class ProviderMatchEventObservation(models.Model):
    snapshot = models.ForeignKey(
        ProviderRawSnapshot,
        on_delete=models.CASCADE,
        related_name="normalized_event_versions",
    )
    provider = models.ForeignKey(
        Provider,
        on_delete=models.PROTECT,
        related_name="normalized_match_events",
    )
    match = models.ForeignKey(
        "football.Match",
        on_delete=models.CASCADE,
        related_name="provider_match_events",
    )
    external_match_id = models.CharField(max_length=128, db_index=True)
    external_event_id = models.CharField(max_length=128, blank=True, db_index=True)
    normalization_version = models.CharField(max_length=32, db_index=True)
    event_index = models.PositiveSmallIntegerField()
    minute = models.PositiveSmallIntegerField(null=True, blank=True, db_index=True)
    added_time = models.PositiveSmallIntegerField(null=True, blank=True)
    event_type = models.CharField(max_length=40, db_index=True)
    event_subtype = models.CharField(max_length=80, blank=True)
    side = models.CharField(max_length=8, blank=True)
    external_team_id = models.CharField(max_length=128, blank=True)
    external_player_id = models.CharField(max_length=128, blank=True)
    player_name = models.CharField(max_length=255, blank=True)
    related_player_id = models.CharField(max_length=128, blank=True)
    related_player_name = models.CharField(max_length=255, blank=True)
    home_score = models.SmallIntegerField(null=True, blank=True)
    away_score = models.SmallIntegerField(null=True, blank=True)
    details = models.JSONField(default=dict, blank=True)
    provenance = models.JSONField(default=dict, blank=True)
    source_event_time = models.DateTimeField(null=True, blank=True)
    source_available_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["snapshot", "normalization_version", "event_index"],
                name="pdf_unique_event_norm_row",
            ),
        ]
        indexes = [
            models.Index(
                fields=["provider", "match", "event_type"],
                name="pdf_event_provider_match_idx",
            ),
        ]


class ProviderProductProjection(models.Model):
    """Compact, RAW-independent and temporally versioned product record."""

    match = models.ForeignKey(
        "football.Match",
        on_delete=models.CASCADE,
        related_name="provider_product_projections",
    )
    capability = models.CharField(
        max_length=40,
        choices=ProviderCapabilityCode.choices,
        db_index=True,
    )
    projection_version = models.CharField(max_length=32, db_index=True)
    provider_slug = models.CharField(max_length=64, db_index=True)
    normalization_version = models.CharField(max_length=32, blank=True)
    source_snapshot_id = models.PositiveBigIntegerField(null=True, blank=True)
    source_available_at = models.DateTimeField(db_index=True)
    data_cutoff = models.DateTimeField(db_index=True)
    payload = models.JSONField(default=dict)
    content_sha256 = models.CharField(max_length=64, db_index=True)
    quality_status = models.CharField(max_length=20, default="accepted", db_index=True)
    is_current = models.BooleanField(default=True, db_index=True)
    projected_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "match", "capability", "projection_version", "content_sha256",
                ],
                name="pdf_unique_product_projection",
            ),
        ]
        indexes = [
            models.Index(
                fields=["match", "capability", "is_current"],
                name="pdf_product_projection_idx",
            ),
            models.Index(
                fields=["capability", "source_available_at"],
                name="pdf_product_available_idx",
            ),
        ]
