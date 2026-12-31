"""Analyzer models, split by domain.

Was a single 2,051-line module with 44 models (ARCHITECTURE.md §5.2).
Everything is re-exported here, so ``from apps.analyzer.models import X``
keeps working and the app registry still discovers every model.

No migration accompanies this: ``app_label`` comes from the AppConfig and
every ``db_table`` keeps its default, so the database is untouched.
"""

from .backlinks import (  # noqa: F401
    BacklinkCompareDomain,
    BacklinkOpportunity,
    BacklinkOrder,
    BacklinkProduct,
    BacklinkProfileCache,
    BacklinkProvider,
    BacklinkSchedule,
    BacklinkSnapshot,
    BlogAutomationConfig,
    BlogAutomationJob,
    BlogPost,
)
from .brand import (  # noqa: F401
    BrandKit,
    DomainAnalyticsSnapshot,
    EntityResolutionReport,
    OverviewInsightReport,
)
from .citations import (  # noqa: F401
    BacklinkRequest,
    CitationOutreach,
    DomainCategory,
    DomainTopic,
)
from .commerce import (  # noqa: F401
    ShopifyProduct,
)
from .competitors import (  # noqa: F401
    Competitor,
    CompetitorChoice,
)
from .crawl import (  # noqa: F401
    CrawlerHit,
    GeoImprovement,
    SchemaWatch,
    SchemaWatchPage,
    SitemapAudit,
    SitemapAuditPage,
    TechnicalCheck,
)
from .drafts import ArticleTemplate, ContentDraft, ContentGap, ContentPageAudit  # noqa: F401
from .infra import (  # noqa: F401
    ChatMessage,
    LLMResponseCache,
    PlainWording,
)
from .page_enhancements import PageEdit, PageEnhancement  # noqa: F401
from .pipeline import PipelineJob  # noqa: F401
from .plan import BrandSow, PlanDeliverable, PlanDeliverableAction  # noqa: F401
from .prompts import (  # noqa: F401
    PromptCitation,
    PromptEvalLog,
    PromptResult,
    PromptSchemaArtifact,
    PromptTrack,
    PromptWikipediaDraft,
)
from .publications import ArticlePublication  # noqa: F401
from .rank import (  # noqa: F401
    RankAudit,
    RankQuery,
    RankResult,
)
from .run import (  # noqa: F401
    AgentLogEntry,
    AIVisibilityProbe,
    AnalysisRun,
    BrandVisibility,
    PageScore,
    ScheduledAnalysis,
    _generate_slug,
)
from .score import CompetitorAudit, GeoPillarScore, RunScore  # noqa: F401
from .tasks import (  # noqa: F401
    ACHIEVEMENTS_INFO,
    ACTION_TEMPLATES,
    AutoFixJob,
    ContentSuggestion,
    Recommendation,
    TaskSatisfaction,
    UserAction,
    UserGamification,
)

__all__ = [
    "ACHIEVEMENTS_INFO",
    "ACTION_TEMPLATES",
    "AIVisibilityProbe",
    "AgentLogEntry",
    "AnalysisRun",
    "AutoFixJob",
    "BacklinkOpportunity",
    "BacklinkOrder",
    "BacklinkProduct",
    "BacklinkProvider",
    "BacklinkSchedule",
    "BacklinkCompareDomain",
    "BacklinkProfileCache",
    "BacklinkSnapshot",
    "BlogAutomationConfig",
    "BlogAutomationJob",
    "BlogPost",
    "BrandKit",
    "EntityResolutionReport",
    "BrandVisibility",
    "ChatMessage",
    "BacklinkRequest",
    "CitationOutreach",
    "DomainCategory",
    "DomainTopic",
    "Competitor",
    "ArticlePublication",
    "ArticleTemplate",
    "ContentDraft",
    "ContentGap",
    "ContentPageAudit",
    "ContentSuggestion",
    "CrawlerHit",
    "DomainAnalyticsSnapshot",
    "GeoImprovement",
    "LLMResponseCache",
    "PlainWording",
    "OverviewInsightReport",
    "PageScore",
    "PipelineJob",
    "PlanDeliverable",
    "PlanDeliverableAction",
    "BrandSow",
    "RunScore",
    "PromptCitation",
    "PromptEvalLog",
    "PromptResult",
    "PromptSchemaArtifact",
    "PromptTrack",
    "PromptWikipediaDraft",
    "RankAudit",
    "RankQuery",
    "RankResult",
    "Recommendation",
    "ScheduledAnalysis",
    "SchemaWatch",
    "SchemaWatchPage",
    "ShopifyProduct",
    "SitemapAudit",
    "SitemapAuditPage",
    "TaskSatisfaction",
    "UserAction",
    "UserGamification",
    "_generate_slug",
]
