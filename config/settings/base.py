import os
from pathlib import Path

from corsheaders.defaults import default_headers as default_cors_headers
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent

# Load .env from project root. override=True so values in this file win over empty
# or stale variables already in the process environment (a common cause of "missing" API keys).
_env_path = BASE_DIR / ".env"
_env_local = BASE_DIR / ".env.local"
if _env_path.exists():
    load_dotenv(_env_path, override=True)
if _env_local.exists():
    load_dotenv(_env_local, override=True)

# ── Sentry (error monitoring) ──────────────────────────────────────────────
# No-op unless SENTRY_DSN is set, so local/dev/tests never report. Set the DSN
# in the staging/prod environment to capture unhandled exceptions + DRF 500s.
SENTRY_DSN = os.getenv("SENTRY_DSN", "")
if SENTRY_DSN:
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[DjangoIntegration()],
        traces_sample_rate=float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.0")),
        # Attach request headers and user IP to events. See
        # https://docs.sentry.io/platforms/python/data-management/data-collected/
        send_default_pii=True,
        environment=os.getenv("SENTRY_ENVIRONMENT", "production"),
    )

# ── Sentry -> GitHub issue bridge ──────────────────────────────────────────
# Sentry's native "create a GitHub issue" alert action needs a Team plan; this
# org is on Developer, so apps/integrations/sentry_bridge.py does it instead.
# SENTRY_WEBHOOK_SECRET is the internal integration's Client Secret and is what
# authenticates the webhook — unset disables the endpoint rather than trusting
# anyone who finds the URL. SENTRY_GITHUB_REPO is the "owner/name" issues are
# filed against; it must match an active GithubInstallation.repo_full_name.
SENTRY_WEBHOOK_SECRET = os.getenv("SENTRY_WEBHOOK_SECRET", "").strip()
SENTRY_GITHUB_REPO = os.getenv("SENTRY_GITHUB_REPO", "").strip()

LOGS_DIR = BASE_DIR / "logs"
LOGS_DIR.mkdir(exist_ok=True)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "corsheaders",
    # TOTP for superusers: step-up for safety reviews and recovery commands (Phase 1).
    "django_otp",
    "django_otp.plugins.otp_totp",
    "apps.accounts.apps.AccountsConfig",
    "apps.organizations.apps.OrganizationsConfig",
    "apps.analyzer.apps.AnalyzerConfig",
    "apps.drip.apps.DripConfig",
    "apps.integrations.apps.IntegrationsConfig",
    "apps.github_agent.apps.GithubAgentConfig",
    "apps.growth_agent.apps.GrowthAgentConfig",
    "apps.signals.apps.SignalsConfig",
    "apps.visibility.apps.VisibilityConfig",
    "apps.recommendation.apps.RecommendationConfig",
    "apps.referrals.apps.ReferralsConfig",
    "apps.partners.apps.PartnersConfig",
    "apps.public_api.apps.PublicApiConfig",
    "apps.remediation.apps.RemediationConfig",
    "apps.webhooks.apps.WebhooksConfig",
    "apps.admin_console.apps.AdminConsoleConfig",
    "core",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    # Global per-IP rate limit. Runs before view dispatch so admin / oauth /
    # non-DRF paths are also bounded. No-op in dev (DEBUG=True) unless
    # IP_RATE_LIMIT_ENABLED is overridden.
    "core.permissions.middleware.GlobalIPRateLimitMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Ties each AI call made while serving a request to the signed-in account
    # (admin console AI usage). Also isolates that attribution per request.
    "core.llm.usage.AIUsageContextMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Hides blurred and locked result sections from an unpaid account (apps.accounts.result_access).
    "apps.analyzer.result_gate.ResultGateMiddleware",
]

# Per-IP global rate limit knobs. Defaults are tuned for a single-user-per-IP
# pattern; raise IP_RATE_LIMIT_PER_MINUTE if you have NATed corporate users.
# Per-call AI usage records for the admin console (core.llm.usage). Never
# affects an AI call; set to 0 to stop recording.
AI_USAGE_TRACKING = os.getenv("AI_USAGE_TRACKING", "1") == "1"
AI_USAGE_SYNC = False

IP_RATE_LIMIT_PER_MINUTE = int(os.getenv("IP_RATE_LIMIT_PER_MINUTE", 240))
IP_RATE_LIMIT_BURST = int(os.getenv("IP_RATE_LIMIT_BURST", 40))
# TRUSTED_PROXY_IPS: comma-separated IPs of proxies whose forwarding headers we
# believe. Unset (the default) means "any private/loopback peer", which matches
# the containerised deploy — the app is only reachable through the reverse proxy
# on the internal network, so a private REMOTE_ADDR is proof the request came
# via it. A public peer's forwarding headers are ignored outright.
#
# This comment used to claim the unset case meant "loopback only" while
# core.permissions.middleware actually trusted X-Forwarded-For from ANY peer.
# One header then bought a fresh rate-limit bucket per request. Set this
# explicitly if you ever put the app behind a proxy on a public address.
_TRUSTED_PROXIES = os.getenv("TRUSTED_PROXY_IPS", "")
TRUSTED_PROXY_IPS = (
    {ip.strip() for ip in _TRUSTED_PROXIES.split(",") if ip.strip()} if _TRUSTED_PROXIES else None
)

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]
AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {
            "min_length": 8,
        },
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# Discovery-engine PDF reports directory (override via env if needed)
DISCOVERY_REPORTS_DIR = os.getenv(
    "DISCOVERY_REPORTS_DIR",
    str(BASE_DIR.parent / "discovery-engine" / "reports"),
)

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"

# Request-size guardrails. Defends against memory-exhaustion attacks via giant
# JSON bodies or form payloads. Largest legitimate POST today is the content
# editor save (raw HTML files) at ~500 KB; 1 MB gives 2x headroom.
# Override per-deploy with env vars if a specific endpoint needs more.
DATA_UPLOAD_MAX_MEMORY_SIZE = int(os.getenv("DATA_UPLOAD_MAX_MEMORY_SIZE", 1024 * 1024))  # 1 MB
FILE_UPLOAD_MAX_MEMORY_SIZE = int(os.getenv("FILE_UPLOAD_MAX_MEMORY_SIZE", 5 * 1024 * 1024))  # 5 MB
DATA_UPLOAD_MAX_NUMBER_FIELDS = int(os.getenv("DATA_UPLOAD_MAX_NUMBER_FIELDS", 1000))
DATA_UPLOAD_MAX_NUMBER_FILES = int(os.getenv("DATA_UPLOAD_MAX_NUMBER_FILES", 10))

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
    ],
    "DEFAULT_AUTHENTICATION_CLASSES": [
        # Verifies a better-auth JWT (JWKS) and sets request.user when the FE sends one.
        # Dormant until BETTER_AUTH_JWKS_URL is set; never raises, so this is non-breaking.
        "core.auth.jwt.BetterAuthJWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 20,
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    # Global ceilings act as defense-in-depth. Per-route limits are applied
    # via ScopedRateThrottle on the views themselves — see scopes below.
    "DEFAULT_THROTTLE_RATES": {
        # Global ceiling for any AllowAny view that doesn't pick a scoped throttle.
        #
        # This was 60/hour, sized for "a visitor opening a few pages". It is the
        # wrong shape for this API: the dashboard makes 10-20 calls per page load
        # and the frontend does not yet send a Bearer token, so *every* signed-in
        # customer is keyed as anon — and the bucket is per IP, so an office
        # shares one. 60/hour meant roughly four page loads before a hard lockout,
        # and one analysing screen (polling every 3.5s) drained it in about three
        # minutes and took the whole dashboard down with it.
        #
        # Raising this does not open the expensive surface: LLM calls, analyses,
        # auto-fix, blog generation, vendor-billed routes and auth sends all carry
        # their own tighter scopes below. This ceiling only governs cheap reads.
        # Tighten it once the frontend authenticates and real users key as `user`.
        "anon": "600/hour",
        # Authed user ceiling. Per-route scoped throttles below override these.
        "user": "600/hour",
        # Cost-incurring routes (LLM, full re-analysis, auto-fix, blog gen).
        "expensive": "10/minute",
        # The "Built with" label in onboarding: reads one homepage, asked while typing.
        "site_stack": "30/minute",
        # Signals tracker collect endpoint (public): per visitor IP, and per site key
        # (one request carries up to 20 events). See apps/signals/collect/throttles.py.
        "signals_collect_ip": "120/minute",
        "signals_collect_site": "600/minute",
        # Server-to-server collect from a site's middleware (every page request).
        "signals_server_collect": "3000/minute",
        # AI chat — per-message Gemini cost; allow burst for normal convo.
        "ai_chat": "30/minute",
        # DataForSEO-backed routes (domain analytics, citation enrich,
        # audit starts that hit the vendor). Bounds vendor credit burn.
        "dataforseo": "20/minute",
        # Free public tools that cost a vendor lookup (Domain Rating), per visitor IP.
        "free_tool_daily": "30/day",
        # Audit "start" endpoints — kick off background tasks, expensive
        # to spawn but not as costly as full analyze.
        "audit_start": "15/minute",
        # Status / list / detail polls. High enough that legit clients
        # never hit it; low enough that a runaway frontend loop is capped.
        "polling": "120/minute",
        # Auth-adjacent: email/OTP sends, password resets. Per-IP.
        "auth_send": "10/minute",
        # Public lead forms (Contact sales): per visitor IP. Real prospects send one;
        # a bot looping the form gets cut off after a handful.
        "lead_form": "5/hour",
        # Onboarding write — per-email cap on /organizations/onboard/. Stops
        # rotating-IP attackers from creating dupes for a single email.
        "onboard_email": "5/hour",
        # Public API (Bearer-token) — per-key ceilings; plan tiers can refine later.
        "public_api_read": "300/minute",
        "public_api_write": "30/minute",
        # Growth Agent API, per signed user (chat polling included).
        "growth_agent": "120/minute",
        # Internal admin console: per staff user, and per IP for sign-in.
        "admin_console": "300/minute",
        "admin_console_export": "30/hour",
        "admin_console_action": "30/minute",
        "admin_login": "10/minute",
        # Vendors filling in a work request through its private link (per IP).
        "vendor_request": "60/minute",
    },
    "EXCEPTION_HANDLER": "shared.exceptions.custom_exception_handler",
}

# ── better-auth JWT verification (FE identity → verified request.user) ─────
# The FE runs better-auth; with its JWT plugin enabled it sends
# `Authorization: Bearer <jwt>`. The backend verifies that token against
# better-auth's published public keys (JWKS). All optional: with JWKS_URL unset the
# auth class is a no-op and the app behaves exactly as before. Flip
# REQUIRE_VERIFIED_IDENTITY=true only AFTER the FE reliably sends tokens.
BETTER_AUTH_JWKS_URL = os.getenv("BETTER_AUTH_JWKS_URL", "").strip()
BETTER_AUTH_ISSUER = os.getenv("BETTER_AUTH_ISSUER", "").strip()
BETTER_AUTH_AUDIENCE = os.getenv("BETTER_AUTH_AUDIENCE", "").strip()
BETTER_AUTH_EMAIL_CLAIM = os.getenv("BETTER_AUTH_EMAIL_CLAIM", "email").strip()

# Signalor staff accounts that may open ANY customer's dashboard, read-only. Comma-separated
# emails; empty (the default) means nobody. Set only in the server's environment so the
# power can't be granted from inside the app. See core/auth/platform_viewer.py.
PLATFORM_VIEWER_EMAILS = [
    e.strip().lower() for e in os.getenv("PLATFORM_VIEWER_EMAILS", "").split(",") if e.strip()
]
BETTER_AUTH_JWT_ALGORITHMS = [
    a.strip() for a in os.getenv("BETTER_AUTH_JWT_ALGORITHMS", "EdDSA").split(",") if a.strip()
]
REQUIRE_VERIFIED_IDENTITY = os.getenv("REQUIRE_VERIFIED_IDENTITY", "false").strip().lower() == "true"

# Developer API explorer at /api/_explorer/ (lists every API route and calls it).
# Off by default; development.py turns it on. Never enable in production: it
# publishes the full route list.
API_EXPLORER_ENABLED = os.getenv("API_EXPLORER_ENABLED", "false").strip().lower() == "true"

# Analysis speed (docs/implementation/ANALYSIS_PIPELINE_PLAN.md). The slowest engine
# answered in 22s on real runs; past this an engine counts as "no answer".
PROMPT_ENGINE_TIMEOUT_SEC = int(os.getenv("PROMPT_ENGINE_TIMEOUT_SEC", "30"))
# Tracked prompts asked at once (each fans out to every engine). 10 at once (70
# connections) dropped every engine call on some runs; 5 is the long-proven setting.
PROMPT_PARALLELISM = int(os.getenv("PROMPT_PARALLELISM", "5"))
# Jobs mode: the run completes at the score and Actions follow as a background job.
# Off until proven on real brands (the old one-process path runs).
PIPELINE_JOBS_ENABLED = os.getenv("PIPELINE_JOBS_ENABLED", "false").strip().lower() == "true"

# ── Brand endpoint observation (SEC-1a-0) ───────────────────────────────────
# Fallback channel for unauthorized-attempt alerts on the brand edit/delete
# endpoint (apps/organizations/observation.py). Sentry is the primary channel;
# these addresses also get a direct email. Comma-separated. Empty disables the
# email only, never the error-level log. See docs/runbooks/ORG_ENDPOINT_ALERTS.md.
ORG_ENDPOINT_ALERT_EMAILS = [
    address.strip() for address in os.getenv("ORG_ENDPOINT_ALERT_EMAILS", "").split(",") if address.strip()
]

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {module} {process:d} {thread:d} {message}",
            "style": "{",
        },
        "simple": {
            "format": "{levelname} {message}",
            "style": "{",
        },
    },
    "filters": {
        "require_debug_false": {
            "()": "django.utils.log.RequireDebugFalse",
        },
        "require_debug_true": {
            "()": "django.utils.log.RequireDebugTrue",
        },
    },
    "handlers": {
        "console": {"level": "INFO", "class": "logging.StreamHandler", "formatter": "simple"},
        "file": {
            "level": "INFO",
            # ConcurrentRotatingFileHandler (not stdlib RotatingFileHandler) so
            # rotation is multiprocess-safe. On Windows the stdlib handler's
            # os.rename() during rollover fails with WinError 32 whenever a second
            # process (dev-server autoreloader) or the analyzer thread-pool still
            # holds django.log open, which then errors on every log emit.
            "class": "concurrent_log_handler.ConcurrentRotatingFileHandler",
            "filename": LOGS_DIR / "django.log",
            "maxBytes": 1024 * 1024 * 15,  # 15MB
            "backupCount": 10,
            "formatter": "verbose",
        },
    },
    "loggers": {
        "django": {
            "handlers": ["console", "file"],
            "level": "INFO",
            "propagate": False,
        },
        "core": {
            "handlers": ["console", "file"],
            "level": "INFO",
            "propagate": False,
        },
        "apps": {
            "handlers": ["console", "file"],
            "level": "INFO",
            "propagate": False,
        },
    },
}

GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
GOOGLE_ANALYTICS_REDIRECT_URI = os.getenv(
    "GOOGLE_ANALYTICS_REDIRECT_URI",
    "http://localhost:3000/settings/integrations/callback/google-analytics",
)
# Search Console uses a server-side OAuth callback (the backend exchanges the
# code, then redirects the browser back to the frontend) — point this at the
# backend endpoint, not the frontend.
GOOGLE_SEARCH_CONSOLE_REDIRECT_URI = os.getenv(
    "GOOGLE_SEARCH_CONSOLE_REDIRECT_URI",
    "http://localhost:8000/api/integrations/google-search-console/callback/",
)
ENCRYPTION_KEY = os.getenv("ENCRYPTION_KEY", "")

# Analysis engine (docs/site-audit/PLAN.md). "site_audit": analyses run on the Site Audit
# service (SITE_AUDIT_URL, internal, bearer SITE_AUDIT_TOKEN). "legacy": the in-backend
# pipeline. Defaults to legacy so nothing changes until the service is deployed.
SIGNALOR_ANALYSIS_ENGINE = os.getenv("SIGNALOR_ANALYSIS_ENGINE", "legacy").strip().lower()
SITE_AUDIT_URL = os.getenv("SITE_AUDIT_URL", "").strip()
SITE_AUDIT_TOKEN = os.getenv("SITE_AUDIT_TOKEN", "").strip()

# GitHub App — autonomous GEO fixer (apps.github_agent). Empty defaults so the
# server still boots before the App is registered; services/auth.py raises a
# clear error at call time if these are missing. GITHUB_APP_PRIVATE_KEY may be a
# raw PEM or base64-encoded PEM (base64 survives single-line .env files).
GITHUB_APP_ID = os.getenv("GITHUB_APP_ID", "")
GITHUB_APP_SLUG = os.getenv("GITHUB_APP_SLUG", "")
GITHUB_APP_PRIVATE_KEY = os.getenv("GITHUB_APP_PRIVATE_KEY", "")
GITHUB_WEBHOOK_SECRET = os.getenv("GITHUB_WEBHOOK_SECRET", "")

# Growth Agent (apps.growth_agent). HMAC secret shared ONLY with the
# ai-agent-signalor Next.js server, which signs every request after checking
# the user's Signalor session. Empty = the API rejects every request.
GROWTH_AGENT_SIGNING_SECRET = os.getenv("GROWTH_AGENT_SIGNING_SECRET", "")
# Keys the owner's emailed confirmation codes (safety changes). At least 32 random
# bytes, separate from every other secret. Empty = codes can't be issued (503).
GROWTH_CONFIRMATION_HMAC_KEY = os.getenv("GROWTH_CONFIRMATION_HMAC_KEY", "")
GROWTH_CONFIRMATION_KEY_ID = os.getenv("GROWTH_CONFIRMATION_KEY_ID", "k1")
# Brands the Growth Agent runs at once; workers and the load test are sized for 50.
GROWTH_MAX_ACTIVE_PROGRAMS = int(os.getenv("GROWTH_MAX_ACTIVE_PROGRAMS", 50))
# Google Business Profile photos: a private S3-compatible bucket (endpoint optional, e.g. R2).
GBP_S3_BUCKET = os.getenv("GBP_S3_BUCKET", "")
GBP_S3_REGION = os.getenv("GBP_S3_REGION", "")
GBP_S3_ENDPOINT_URL = os.getenv("GBP_S3_ENDPOINT_URL", "")
GBP_S3_ACCESS_KEY_ID = os.getenv("GBP_S3_ACCESS_KEY_ID", "")
GBP_S3_SECRET_ACCESS_KEY = os.getenv("GBP_S3_SECRET_ACCESS_KEY", "")
# Scheduler round interval and the ops alert recipients (comma-separated).
GROWTH_SCHEDULER_INTERVAL_SECONDS = int(os.getenv("GROWTH_SCHEDULER_INTERVAL_SECONDS", 900))
GROWTH_OPS_ALERT_EMAILS = [
    a.strip() for a in os.getenv("GROWTH_OPS_ALERT_EMAILS", "").split(",") if a.strip()
]
# Parallel prompt re-checks per weekly snapshot (each one calls every AI engine).
GROWTH_RECHECK_WORKERS = int(os.getenv("GROWTH_RECHECK_WORKERS", 4))
# Autonomous Growth Agent features, off until switched on per deployment:
# - routines: the agent's scheduled runs (the weekly content review). The owner's own
#   "Run now" works either way.
# - findings: site and setup problems become "Website fix" to-dos on the Calendar.
GROWTH_AGENT_ROUTINES_ENABLED = os.getenv("GROWTH_AGENT_ROUTINES_ENABLED", "false").lower() == "true"
GROWTH_FINDINGS_ENABLED = os.getenv("GROWTH_FINDINGS_ENABLED", "false").lower() == "true"
# More apps (Webflow, Notion, Google Docs, HubSpot, ...) through Composio, which holds
# every OAuth token. Unset: the "More apps" section and the agent's app tools are not offered.
COMPOSIO_API_KEY = os.getenv("COMPOSIO_API_KEY", "")
# Gmail outreach (server-side OAuth callback on this backend; add it to the Google
# Cloud OAuth client's redirect URIs). The app URL is where the browser returns.
GROWTH_GMAIL_REDIRECT_URI = os.getenv(
    "GROWTH_GMAIL_REDIRECT_URI", "http://localhost:8000/api/growth/oauth/gmail/callback/"
)
GROWTH_AGENT_APP_URL = os.getenv("GROWTH_AGENT_APP_URL", "http://localhost:3100")

# Knowledge base ingestion (Epic 3). Each analysis run chunks + embeds the pages
# it already crawled into BrandCorpusChunk rows (org-scoped, fail-soft). Bounds
# keep per-run embedding cost predictable; skip-unchanged keeps steady state cheap.
SIGNALOR_ENABLE_INGESTION = os.getenv("SIGNALOR_ENABLE_INGESTION", "true").lower() != "false"
CORPUS_EMBED_MODEL = os.getenv("CORPUS_EMBED_MODEL", "models/text-embedding-004")
CORPUS_CHUNK_MAX_CHARS = int(os.getenv("CORPUS_CHUNK_MAX_CHARS", 2800))
CORPUS_CHUNK_OVERLAP_CHARS = int(os.getenv("CORPUS_CHUNK_OVERLAP_CHARS", 200))
CORPUS_CHUNK_MIN_CHARS = int(os.getenv("CORPUS_CHUNK_MIN_CHARS", 40))
CORPUS_MAX_PAGES = int(os.getenv("CORPUS_MAX_PAGES", 25))
CORPUS_MAX_CHUNKS_PER_RUN = int(os.getenv("CORPUS_MAX_CHUNKS_PER_RUN", 300))

# Semantic response cache (Epic 7). Opt-in per call site via ask_llm(cache=True); this
# flag is the kill-switch. The similarity floor is deliberately conservative -- only
# near-identical prompts may reuse a response, and only within the same
# (purpose, model, organization) scope.
SIGNALOR_ENABLE_SEMANTIC_CACHE = os.getenv("SIGNALOR_ENABLE_SEMANTIC_CACHE", "true").lower() != "false"
SEMANTIC_CACHE_SIMILARITY = float(os.getenv("SEMANTIC_CACHE_SIMILARITY", 0.97))
SEMANTIC_CACHE_TTL_SECONDS = int(os.getenv("SEMANTIC_CACHE_TTL_SECONDS", 7 * 24 * 3600))

# Measure the ten GEO pillars after each analysis (services/geo_pillars/).
GEO_PILLARS_ENABLED = os.getenv("GEO_PILLARS_ENABLED", "1") == "1"
DATAFORSEO_LOGIN = os.getenv("DATAFORSEO_LOGIN", "")
DATAFORSEO_PASSWORD = os.getenv("DATAFORSEO_PASSWORD", "")
# Local development only: made-up backlink data instead of paid Backlinks API calls.
# Ignored unless DEBUG is on, so it can never switch on in production.
DATAFORSEO_DEMO = os.getenv("DATAFORSEO_DEMO", "") == "1"
# Ceiling on paid DataForSEO lookups the free Domain Rating tool may make per day,
# across all visitors. Domains already looked up this week are free and don't count.
FREE_DOMAIN_RATING_DAILY_LOOKUPS = int(os.getenv("FREE_DOMAIN_RATING_DAILY_LOOKUPS", "300"))

# Open PageRank — free, Common Crawl–based domain authority metric powering the
# public Domain Rating tool. Free key from domcop.com/openpagerank.
OPENPAGERANK_API_KEY = os.getenv("OPENPAGERANK_API_KEY", "")

# Ahrefs API v3 (PAID, consumes API units) — real Domain Rating + backlink stats
# for the dashboard "Domain Authority" card. Optional: when the token is unset the
# card falls back to the free Open PageRank DR (no backlinks). Token from an Ahrefs
# API subscription (ahrefs.com/api).
AHREFS_API_TOKEN = os.getenv("AHREFS_API_TOKEN", "")
AHREFS_API_BASE_URL = os.getenv("AHREFS_API_BASE_URL", "https://api.ahrefs.com/v3")

# Scraping-API fallback for the crawler. When a direct crawl is hard-blocked
# (e.g. 403 from a Cloudflare/WAF against our datacenter IPs), the crawler
# re-fetches via this API from residential IPs. Disabled (no behavior change)
# until SCRAPER_API_KEY is set. Provider: "scrapingbee" (default) or "scraperapi".
# SCRAPER_RENDER_JS toggles JS rendering (more expensive; off by default since
# the common block is IP-reputation based, not a JS challenge).
# SCRAPER_STEALTH (on by default) routes the fallback through the provider's
# anti-bot proxy with JS rendering (ScrapingBee stealth_proxy / ScraperAPI
# ultra_premium) so Cloudflare managed challenges / Turnstile are solved
# server-side. Costs more provider credits, but only fires on blocked sites.
SCRAPER_API_KEY = os.getenv("SCRAPER_API_KEY", "")
SCRAPER_API_PROVIDER = os.getenv("SCRAPER_API_PROVIDER", "scrapingbee")
SCRAPER_RENDER_JS = os.getenv("SCRAPER_RENDER_JS", "false").lower() == "true"
SCRAPER_STEALTH = os.getenv("SCRAPER_STEALTH", "true").lower() == "true"

# Cloudflare Turnstile (anti-bot for public AI endpoints). When unset the
# server-side check is skipped — useful for dev/staging without a CF account.
# The frontend respects NEXT_PUBLIC_TURNSTILE_SITE_KEY independently.
TURNSTILE_SECRET = os.getenv("TURNSTILE_SECRET", "")

AMPLITUDE_API_KEY = os.getenv("AMPLITUDE_API_KEY", "")

# Every email leaves through Resend, the same provider the frontend already uses
# for sign-in OTPs. This was split across two vendors and three code paths
# (SendGrid's HTTP API for welcome/weekly, SendGrid SMTP for digest/drip/billing/
# enterprise, Resend for OTPs), so a delivery problem had to be diagnosed three
# times over. `ResendEmailBackend` adapts django.core.mail onto the same
# transport, which is why no send_mail/EmailMessage call site needed changing.
RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")

EMAIL_BACKEND = "core.email.resend.ResendEmailBackend"
# Retained: the SMTP settings below are unused by the Resend backend, but a
# console backend in local dev still reads DEFAULT_FROM_EMAIL, and dropping
# EMAIL_PORT/EMAIL_USE_TLS would break any operator override that sets
# EMAIL_BACKEND back to SMTP for a one-off.
EMAIL_HOST = os.getenv("EMAIL_HOST", "")
EMAIL_HOST_USER = os.getenv("SMTP_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("SMTP_PASS", "")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", 587))
EMAIL_USE_TLS = True
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "noreply@example.com")
FOUNDER_FROM_EMAIL = os.getenv("FOUNDER_FROM_EMAIL", "rishi@signalor.ai")
FOUNDER_FROM_NAME = os.getenv("FOUNDER_FROM_NAME", "Rishi")

# Branding used by drip + welcome HTML email templates.
FRONTEND_BASE_URL = os.getenv("FRONTEND_BASE_URL", "http://localhost:3000").rstrip("/")
# Public base URL of this API (e.g. https://api.signalor.ai). Written into brand sites by the
# GitHub Agent's Signals install (tracker script + crawler ingest); unset = install is skipped.
SIGNALS_PUBLIC_API_URL = os.getenv("SIGNALS_PUBLIC_API_URL", "").rstrip("/")

# Signals > AI mentions (DataForSEO LLM Mentions): refreshes stop for the day once
# the day's recorded spend, across all brands, reaches this many US dollars.
AI_MENTIONS_DAILY_BUDGET_USD = float(os.getenv("AI_MENTIONS_DAILY_BUDGET_USD", "10"))

# Shopping > Google Shopping checks (DataForSEO Merchant): own daily cap, and how many
# audited products per brand are checked (best-scoring first).
SHOPPING_CHECKS_DAILY_BUDGET_USD = float(os.getenv("SHOPPING_CHECKS_DAILY_BUDGET_USD", "5"))
SHOPPING_CHECK_MAX_PRODUCTS = int(os.getenv("SHOPPING_CHECK_MAX_PRODUCTS", "20"))
# Shopping > Reviews (DataForSEO Business Data: Google and Trustpilot): own daily cap.
REVIEWS_DAILY_BUDGET_USD = float(os.getenv("REVIEWS_DAILY_BUDGET_USD", "2"))
BACKEND_BASE_URL = os.getenv("BACKEND_BASE_URL", "http://localhost:8000").rstrip("/")
# Cloudinary-hosted with f_auto so email clients that don't render SVG
# (Outlook etc.) get a PNG fallback automatically.
SIGNALOR_LOGO_URL = (
    os.getenv("SIGNALOR_LOGO_URL")
    or "https://res.cloudinary.com/dui7h1n3d/image/upload/q_auto/f_auto/v1779273045/icon_mitiu2.svg"
)
SIGNALOR_BRAND_PRIMARY = "#e04a3d"

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 1209600  # 2 weeks

CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SAMESITE = "Lax"

CORS_ALLOW_CREDENTIALS = True
CORS_ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOWED_ORIGINS", "http://localhost:3000").split(",")
    if origin.strip()
]
# The onboarding gate sends a custom X-Onboarding-Token header. It isn't in
# django-cors-headers' default allow-list, so without this the browser passes
# the preflight (OPTIONS 200) but blocks the actual request — the FE then shows
# "Cannot reach the server." Extend the defaults rather than replace them.
# X-Outreach-Key is the same story for the public benchmark page (views/outreach).
CORS_ALLOW_HEADERS = (
    *default_cors_headers,
    "x-onboarding-token",
    "x-outreach-key",
    "x-vendor-token",
    "x-view-as-owner",
)

# ── Satellite blog network (shared Neon DB) ───────────────────────────────────
# Domains of our 5 external Next.js blog sites (category == site). Used to build
# the live backlink URL (``<domain>/blog/<slug>``) shown in "Our backlinks".
# Our commission on every backlink domain: customer price = our cost x (1 + this / 100).
BACKLINK_COMMISSION_PCT = int(os.getenv("BACKLINK_COMMISSION_PCT", "30"))

SATELLITE_SITES = {
    "research": os.getenv("SATELLITE_SITE_RESEARCH_URL", "https://brightsfindings.com").rstrip("/"),
    "listicals": os.getenv("SATELLITE_SITE_LISTICALS_URL", "https://thepickpost.com").rstrip("/"),
    "market_trends": os.getenv("SATELLITE_SITE_MARKET_TRENDS_URL", "https://trendledgers.com").rstrip("/"),
    "comparison": os.getenv("SATELLITE_SITE_COMPARISON_URL", "https://betterversus.com").rstrip("/"),
    "step_guide": os.getenv("SATELLITE_SITE_STEP_GUIDE_URL", "https://guidefactories.com").rstrip("/"),
}
# Shared blog DB (Signalor writes BlogPost rows; the satellite sites read it).
# The "blog" connection is added per-env (development/production/staging) where
# DATABASES is defined. Router sends the BlogPost model to it.
BLOG_DATABASE_URL = os.getenv("BLOG_DATABASE_URL", "")

# ── Admin console ────────────────────────────────────────────────────────
# Optional read-only DSN for the frontend's better-auth database (user +
# session tables), so the console can list every sign-up and last activity.
# Use a read-only DB role. Unset → the console uses backend data only.
AUTH_DIRECTORY_DATABASE_URL = os.getenv("AUTH_DIRECTORY_DATABASE_URL", "")
# Lifetime of a staff console token (seconds). Default 12 hours.
ADMIN_CONSOLE_TOKEN_TTL_SECONDS = int(os.getenv("ADMIN_CONSOLE_TOKEN_TTL_SECONDS", str(12 * 60 * 60)))
# Fixed conversion rates the console uses to put revenue (charged in the
# customer's currency) and provider costs (USD) side by side in GBP. Approximate
# by design and labelled as such in the UI; update when rates move materially.
# Who gets emailed when the console's alert checker opens a warning or critical
# alert (comma-separated). Empty: alerts are only shown in the console.
ADMIN_CONSOLE_ALERT_EMAILS = [
    e.strip() for e in os.getenv("ADMIN_CONSOLE_ALERT_EMAILS", "").split(",") if e.strip()
]
# Slack incoming webhook for the same alerts (a secret; empty = no Slack).
# Where invite links point: the admin console's public URL. It's part of the
# website's Next app, served on the admin host (admin.localhost in development).
# production.py defaults it to https://admin.signalor.ai.
ADMIN_CONSOLE_URL = os.getenv("ADMIN_CONSOLE_URL", "http://admin.localhost:3000").rstrip("/")
ADMIN_CONSOLE_INVITE_TTL_DAYS = int(os.getenv("ADMIN_CONSOLE_INVITE_TTL_DAYS", "7"))
# "Continue with Google" on the console: the OAuth client id(s) whose Google sign-in
# tokens are accepted (the website's Google client). Empty switches Google sign-in off.
ADMIN_CONSOLE_GOOGLE_CLIENT_IDS = [
    c.strip() for c in os.getenv("ADMIN_CONSOLE_GOOGLE_CLIENT_IDS", "").split(",") if c.strip()
]
ADMIN_CONSOLE_SLACK_WEBHOOK_URL = os.getenv("ADMIN_CONSOLE_SLACK_WEBHOOK_URL", "").strip()
ADMIN_CONSOLE_FX_TO_GBP = {
    "gbp": 1.0,
    "usd": float(os.getenv("ADMIN_CONSOLE_USD_TO_GBP", "0.79")),
    "eur": float(os.getenv("ADMIN_CONSOLE_EUR_TO_GBP", "0.85")),
    "inr": float(os.getenv("ADMIN_CONSOLE_INR_TO_GBP", "0.0094")),
}
DATABASE_ROUTERS = ["config.db_router.BlogRouter"]
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
    }
}

# The commit the running image was built from (Dockerfile GIT_SHA); empty outside an image.
APP_VERSION = os.getenv("APP_VERSION", "")

# ── Celery ───────────────────────────────────────────────────────────────
# Today only the sitemap audit task (workers.crawling.tasks) is on
# Celery; everything else still uses threading.Thread. When CELERY_BROKER_URL
# is unset, tasks run eagerly in-process so dev / tests don't need a worker.
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", os.getenv("REDIS_URL", ""))
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", "")
CELERY_TASK_ALWAYS_EAGER = not bool(CELERY_BROKER_URL)
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_TASK_ACKS_LATE = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_TIME_LIMIT = 60 * 30  # 30-minute hard ceiling per task
CELERY_TASK_SOFT_TIME_LIMIT = 60 * 25
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = "UTC"

# ── Outreach benchmark (public, no login) ─────────────────────────────────
# Shared access key for the founder-facing benchmark page. Generating a report
# spends LLM credits per call, so the create endpoint is gated on this value;
# leaving it unset disables generation entirely (the safe default). Reads are
# open so a finished report can be shared by link.
OUTREACH_BENCHMARK_KEY = os.getenv("OUTREACH_BENCHMARK_KEY", "").strip()


# Hours a finished outreach benchmark is served back instead of regenerating an
# identical one (see views/outreach._reusable_benchmark). Each generation costs
# ~18 search-enabled answer-engine calls. 0 disables reuse; a caller can always
# bypass it per-request with force=true.
def _env_number(name: str, default, cast):
    """Parse an optional numeric env var without letting a typo take down boot.

    These are cost knobs, not correctness settings. A bare ``float(os.getenv(...))``
    raises at import time, so ``OUTREACH_REUSE_HOURS=1d`` would stop the web
    process and both workers from starting over a cosmetic mistake in an optional
    value. Falling back to the default and logging is the proportionate response.
    """
    raw = (os.getenv(name, "") or "").strip()
    if not raw:
        return default
    try:
        return cast(raw)
    except (TypeError, ValueError):
        import warnings

        warnings.warn(f"{name}={raw!r} is not a number; using {default}", stacklevel=2)
        return default


OUTREACH_REUSE_HOURS = _env_number("OUTREACH_REUSE_HOURS", 24.0, float)
# Seconds an answer-engine reply to one buyer question is reused across
# benchmarks. The engines never see the brand (it is matched against the reply),
# so the same question yields the same answer for every prospect and paying
# twice buys identical words. 0 disables.
OUTREACH_ANSWER_CACHE_SECONDS = _env_number("OUTREACH_ANSWER_CACHE_SECONDS", 86400, int)

# ── Contact finders (Growth Agent outreach) ─────────────────────────────────
# Used only when a site publishes no contact email and the owner clicks
# "Find contacts". A finder without a key is skipped. Hunter's documented
# "test-api-key" returns dummy data, which is useful locally.
HUNTER_API_KEY = os.getenv("HUNTER_API_KEY", "")
APOLLO_API_KEY = os.getenv("APOLLO_API_KEY", "")
# IndexNow key hosted on signalor.ai's own satellite sites (one key file per
# site). When set, each satellite article the Growth Agent publishes is sent to
# Bing the same day; when empty, publishing still works and Bing isn't told.
SATELLITE_INDEXNOW_KEY = os.getenv("SATELLITE_INDEXNOW_KEY", "")
# Slug of signalor.ai's own brand in Signalor. Its Search Console connection
# (the Google account that owns the satellite domains as properties) is used to
# check satellite articles' indexing, position and clicks every week.
SATELLITE_GSC_ORG_SLUG = os.getenv("SATELLITE_GSC_ORG_SLUG", "")
# Social presence score (Growth Agent): public YouTube channel numbers and
# Reddit brand mentions. Each part is skipped (shown as "not measured") when unset.
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "")
REDDIT_CLIENT_ID = os.getenv("REDDIT_CLIENT_ID", "")
REDDIT_CLIENT_SECRET = os.getenv("REDDIT_CLIENT_SECRET", "")
# The old daily batch (5 AI articles per brand per day on the satellite sites,
# scheduled or via the "add" button). Replaced by the Growth Agent's satellite
# articles (one every 3 days, owner-approved, sponsored links); off unless set.
SATELLITE_DAILY_BATCH_ENABLED = os.getenv("SATELLITE_DAILY_BATCH_ENABLED", "false").lower() in (
    "1",
    "true",
    "yes",
)
# Frontend origins a "Sign in with Hunter/Apollo" may send the browser back to
# (comma separated, e.g. "https://signalor.ai,http://localhost:3002").
GROWTH_APP_ORIGINS = [
    origin.strip().rstrip("/")
    for origin in os.getenv("GROWTH_APP_ORIGINS", FRONTEND_BASE_URL).split(",")
    if origin.strip()
]

# ─── Credits (backlink marketplace) ─────────────────────────────────────────
# Product decisions still open; these are the safe defaults until they're made.
# Value of one credit in rupees (₹0.40 = 1 credit).
CREDIT_VALUE_INR = float(os.getenv("CREDIT_VALUE_INR", "0.40"))
# Rupees per unit of each catalogue currency, to price products in credits.
CREDIT_FX_TO_INR = {
    "INR": 1.0,
    "USD": float(os.getenv("CREDIT_FX_USD_INR", "85")),
    "GBP": float(os.getenv("CREDIT_FX_GBP_INR", "108")),
    "EUR": float(os.getenv("CREDIT_FX_EUR_INR", "92")),
}
# Credits added on each successful plan payment. 0 = none until decided.
from apps.accounts import plan_catalogue as _plan_catalogue  # noqa: E402  (plain data, no Django)

PLAN_MONTHLY_CREDITS = {
    "starter": int(os.getenv("CREDITS_PLAN_STARTER", "0")),
    "agency": int(os.getenv("CREDITS_PLAN_AGENCY", "0")),
    "pro": int(os.getenv("CREDITS_PLAN_PRO", "0")),
    "business": int(os.getenv("CREDITS_PLAN_BUSINESS", "0")),
    # The ladder plans grant what the catalogue says; CREDITS_PLAN_<PLAN> overrides it.
    **{
        plan.key: int(os.getenv(f"CREDITS_PLAN_{plan.key.upper()}", plan.credits or 0))
        for plan in (*_plan_catalogue.LADDER, *_plan_catalogue.AGENCY_PLANS)
        if plan.price_inr
    },
}
