import math
import os
import uuid

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.utils import timezone

from . import plan_catalogue

# ── Plan Limits ───────────────────────────────────────────────────────────
# Public Individual plans reuse the legacy keys so live Subscription rows,
# Dodo webhook metadata, the checkout product_map, and frontend literals keep
# working unchanged — only the meaning/labels/limits/price change here:
#   starter  -> Self-Serve Brand  (£69.99, 1 brand, 10 prompts)
#   pro      -> Managed Growth Brand (£99.69, 1 brand, 25 prompts, human support)
# "business" (legacy Max) is RETAINED for grandfathered subscribers + internal
# emails, but is no longer sold publicly (removed from pricing UI). Enterprise
# is handled by the Contact Sales form and never gets a plan key / Dodo checkout.
# Both Individual plans get the full engine set — prompts + human support are the
# differentiators, not engine access.
# The same engines as analyzer AI_ENGINES: every plan tracks these four.
_ALL_ENGINES = ["chatgpt", "gemini", "perplexity", "claude"]

# Ceiling for accounts that are exempt from per-plan agency caps: internal
# emails and grandfathered "business" subscribers. Effectively "unlimited".
#
# NOTE: this is deliberately NOT the cap for paying agencies any more. It used
# to be, which meant any account typed as `agency` got 1000 brands regardless of
# plan — and because get_plan_limits() falls back to starter for accounts with no
# Subscription row at all, an agency that had never paid got them too. Paying
# agencies now come off `max_agency_projects` below; see
# subscription_utils.effective_max_projects.
AGENCY_MAX_PROJECTS = 1000

# Brands an agency may manage, per plan. Env-overridable
# (AGENCY_PROJECTS_STARTER / _PRO / _BUSINESS) so capacity can be granted to a
# specific customer without a deploy. 0 means uncapped.
#
# Interim: agency packaging is per-brand, so the honest long-term cap is a count
# of active per-brand subscriptions. Until that billing lands these are flat
# per-plan allowances, and an agency with no active subscription is held to
# AGENCY_UNPAID_MAX_PROJECTS — enough to onboard and see the product, not enough
# to run a roster for free.
AGENCY_UNPAID_MAX_PROJECTS = 1

# Plans that actually grant a multi-brand roster.
#
# Account type alone must NOT: ``AccountProfile.account_type`` is a free,
# self-service field (POST /api/account/type/), so keying capacity off it meant
# a £79.99 single-brand customer on a work domain could flip one field and
# claim 5 brands — or flip to agency first and then buy the cheapest plan. The
# roster now has to be bought: "agency" is the plan the pricing page sells for
# it, and pro/business stay listed so grandfathered rows keep their capacity.
# An agency-typed account on any other plan gets that plan's own
# ``max_projects``, i.e. exactly what it paid for.
MULTI_BRAND_PLANS = ("agency", "pro", "business", "agency_basic", "agency_plus")


def _plan_budget(plan: str, default: float) -> float:
    """Monthly LLM spend ceiling in USD for a plan, env-overridable.

    A single analysis costs real money (measured: ~$1-3 depending on how many
    prompts are tracked and whether web search is on), so an unbounded account
    can outspend its own subscription. These defaults are deliberately
    conservative starting points, not modelled margins - tune them with
    LLM_BUDGET_USD_<PLAN> once real usage is known. 0 means uncapped.
    """
    import os as _os

    raw = _os.getenv(f"LLM_BUDGET_USD_{plan}", "").strip()
    try:
        return float(raw) if raw else default
    except ValueError:
        return default


def _plan_count(env_prefix: str, plan: str, default: int) -> int:
    """Integer usage quota for a plan, env-overridable via ``<ENV_PREFIX>_<PLAN>``.

    Count quotas are the customer-legible layer of cost control (e.g. "30
    auto-fixes / 30 days"); the USD budget (``max_llm_spend_usd``) stays the
    backstop for pathological per-call costs. 0 means uncapped — internal and
    grandfathered accounts must never be blocked by a self-serve quota.
    """
    import os as _os

    raw = _os.getenv(f"{env_prefix}_{plan}", "").strip()
    try:
        return int(raw) if raw else default
    except ValueError:
        return default


PLAN_LIMITS = {
    "starter": {
        "label": "Self-Serve Brand",
        # Dodo "Signalor Brand Starter Plan" (DODO_PRODUCT_ID_STARTER).
        "price_gbp": 79.99,
        "max_projects": 1,
        "max_agency_projects": _plan_count("AGENCY_PROJECTS", "STARTER", 5),
        "max_prompts": 10,
        "max_llm_spend_usd": _plan_budget("STARTER", 25.0),
        # Count quotas — per brand, trailing 30 days (day cap: trailing 24h).
        # Sized so the count binds before the USD fuse in normal use; the fuse
        # only catches cost outliers. 0 = uncapped.
        "max_autofixes_per_month": _plan_count("AUTOFIX_MONTHLY", "STARTER", 30),
        "max_autofixes_per_day": _plan_count("AUTOFIX_DAILY", "STARTER", 10),
        "max_autofix_regens": _plan_count("AUTOFIX_REGENS", "STARTER", 3),
        "max_analyses_per_month": _plan_count("ANALYSES_MONTHLY", "STARTER", 8),
        # AI outreach pitches + forum-reply drafts per brand, trailing 30 days. 0 = uncapped.
        "max_outreach_drafts_per_month": _plan_count("OUTREACH_DRAFTS_MONTHLY", "STARTER", 5),
        "engines": _ALL_ENGINES,
        "features": [
            "1 brand / domain",
            "10 prompts to rank & track",
            "AI visibility score",
            "Prompt ranking across AI engines",
            "Competitor visibility tracking",
            "Recommendations & improvement guidance",
        ],
    },
    "agency": {
        # Dodo "Signalor Agency Starter Plan" (DODO_PRODUCT_ID_AGENCY).
        # Cheaper per brand than the individual plan — the agency discount.
        "label": "Agency Starter",
        "price_gbp": 69.99,
        # Individual base; the multi-brand allowance below is what actually
        # applies, since only agency-typed accounts can hold this plan.
        "max_projects": 1,
        "max_agency_projects": _plan_count("AGENCY_PROJECTS", "AGENCY", 5),
        "max_prompts": 10,
        "max_llm_spend_usd": _plan_budget("AGENCY", 25.0),
        "max_autofixes_per_month": _plan_count("AUTOFIX_MONTHLY", "AGENCY", 30),
        "max_autofixes_per_day": _plan_count("AUTOFIX_DAILY", "AGENCY", 10),
        "max_autofix_regens": _plan_count("AUTOFIX_REGENS", "AGENCY", 3),
        "max_analyses_per_month": _plan_count("ANALYSES_MONTHLY", "AGENCY", 8),
        # AI outreach pitches + forum-reply drafts per brand, trailing 30 days. 0 = uncapped.
        "max_outreach_drafts_per_month": _plan_count("OUTREACH_DRAFTS_MONTHLY", "AGENCY", 5),
        "engines": _ALL_ENGINES,
        "features": [
            "Multiple client brands",
            "10 prompts to rank & track per brand",
            "AI visibility score",
            "Prompt ranking across AI engines",
            "Competitor visibility tracking",
            "Recommendations & improvement guidance",
        ],
    },
    "pro": {
        # Retired from sale alongside "business" — kept so existing rows keep
        # resolving limits. Not offered at checkout or on the pricing page.
        "label": "Managed Growth Brand",
        "price_gbp": 99.69,
        "max_projects": 1,
        "max_agency_projects": _plan_count("AGENCY_PROJECTS", "PRO", 25),
        "max_prompts": 25,
        "max_llm_spend_usd": _plan_budget("PRO", 40.0),
        "max_autofixes_per_month": _plan_count("AUTOFIX_MONTHLY", "PRO", 75),
        "max_autofixes_per_day": _plan_count("AUTOFIX_DAILY", "PRO", 20),
        "max_autofix_regens": _plan_count("AUTOFIX_REGENS", "PRO", 3),
        "max_analyses_per_month": _plan_count("ANALYSES_MONTHLY", "PRO", 20),
        # AI outreach pitches + forum-reply drafts per brand, trailing 30 days. 0 = uncapped.
        "max_outreach_drafts_per_month": _plan_count("OUTREACH_DRAFTS_MONTHLY", "PRO", 5),
        "engines": _ALL_ENGINES,
        "features": [
            "1 brand / domain",
            "25 prompts to rank & track",
            "Everything in Self-Serve",
            "Daily agency-style support from our team",
            "Guidance on recommendations, fixes & actions",
        ],
    },
    "business": {
        # Legacy "Max" — grandfathered subscribers + internal emails only.
        # Not shown on the public pricing page.
        "label": "Max",
        "price_gbp": 59.99,
        "max_projects": 6,
        # 0 = uncapped: grandfathered/internal accounts are never held to a
        # self-serve agency allowance.
        "max_agency_projects": _plan_count("AGENCY_PROJECTS", "BUSINESS", 0),
        "max_prompts": 200,
        # 0 = uncapped. Internal/grandfathered accounts must never be blocked by
        # a cost ceiling meant for self-serve customers.
        "max_llm_spend_usd": _plan_budget("BUSINESS", 0.0),
        "max_autofixes_per_month": _plan_count("AUTOFIX_MONTHLY", "BUSINESS", 0),
        "max_autofixes_per_day": _plan_count("AUTOFIX_DAILY", "BUSINESS", 0),
        "max_autofix_regens": _plan_count("AUTOFIX_REGENS", "BUSINESS", 0),
        "max_analyses_per_month": _plan_count("ANALYSES_MONTHLY", "BUSINESS", 0),
        # AI outreach pitches + forum-reply drafts per brand, trailing 30 days. 0 = uncapped.
        "max_outreach_drafts_per_month": _plan_count("OUTREACH_DRAFTS_MONTHLY", "BUSINESS", 0),
        "engines": _ALL_ENGINES,
        "features": [
            "6 projects",
            "Up to 200 prompts",
            "All AI engines including Claude",
            "Everything in Pro",
            "Priority support",
            "Advanced competitor analysis",
            "Citation trend tracking",
        ],
    },
}


# Analyses a month per cadence: a daily plan needs a run every day, the others have room to spare.
_ANALYSES_BY_CADENCE = {
    plan_catalogue.CADENCE_BIWEEKLY: 8,
    plan_catalogue.CADENCE_WEEKLY: 8,
    plan_catalogue.CADENCE_DAILY: 31,
}


# What it costs to ask one prompt on every AI engine, measured in production (an analysis of
# 6 prompts averaged $0.45 over 161 runs in December 2026). Set PROMPT_CHECK_COST_USD when
# the engines or their prices change.
PROMPT_CHECK_COST_USD = float(os.getenv("PROMPT_CHECK_COST_USD", "0.075"))
MIN_AI_BUDGET_USD = 25.0
AI_BUDGET_HEADROOM = 1.25
AI_BUDGET_STEP_USD = 5


def _ai_budget_usd(spec: "plan_catalogue.PlanSpec", analyses: int) -> float:
    """A month's AI budget that the plan, used in full, fits inside.

    The flat $25 every plan had stopped a Max customer in their first week: 50 prompts checked
    every day cost about $115 a month. The budget is what the plan promises (prompts x analyses
    x brands) at the measured price, plus headroom, and never below the old floor.
    """
    full_use = (spec.prompts or 0) * analyses * (spec.brands or 1) * PROMPT_CHECK_COST_USD
    stepped = math.ceil(full_use * AI_BUDGET_HEADROOM / AI_BUDGET_STEP_USD) * AI_BUDGET_STEP_USD
    return max(MIN_AI_BUDGET_USD, float(stepped))


def _ladder_limits(spec: "plan_catalogue.PlanSpec") -> dict:
    """Limits for a paid plan of the ladder, from the catalogue so there is one source of truth.

    Every other cap (auto-fixes, spend, outreach) starts from the Self-Serve plan's, and each
    can still be tuned per plan with the same environment variables the older plans use.
    """
    key = spec.key.upper()
    agency = spec.key.startswith("agency_")
    analyses = _ANALYSES_BY_CADENCE.get(spec.cadence or "", 8)
    return {
        **PLAN_LIMITS["starter"],
        "label": f"Agency {spec.label}" if agency else spec.label,
        "price_gbp": 0.0,  # priced per currency at checkout, not in pounds here
        "price_inr": spec.price_inr,
        "max_projects": 1,
        "max_agency_projects": spec.brands if agency else 1,
        "max_prompts": spec.prompts,
        "max_llm_spend_usd": _plan_budget(key, _ai_budget_usd(spec, analyses)),
        "max_analyses_per_month": _plan_count("ANALYSES_MONTHLY", key, analyses),
        "features": [
            f"{spec.brands} client brands" if agency else "1 brand / domain",
            f"{spec.prompts} prompts to rank & track" + (" per brand" if agency else ""),
            f"{spec.pages} pages analysed" + (" per brand" if agency else ""),
            "AI visibility score",
        ],
    }


PLAN_LIMITS.update({spec.key: _ladder_limits(spec) for spec in plan_catalogue.PAID_PLANS})


class UserManager(BaseUserManager):
    def create_user(self, username, email, password=None, **extra_fields):
        if not email:
            raise ValueError("The Email field must be set")
        email = self.normalize_email(email)
        user = self.model(username=username, email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, username, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        return self.create_user(username, email, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    username = models.CharField(max_length=150, unique=True)
    email = models.EmailField(unique=True)
    first_name = models.CharField(max_length=30, blank=True)
    last_name = models.CharField(max_length=30, blank=True)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(auto_now_add=True)
    # B2 object key for a user-uploaded profile photo (e.g.
    # "profile-photos/123_a1b2c3.jpg"). Empty → frontend falls back to the
    # Google OAuth photo from the better-auth session.
    profile_photo_key = models.CharField(max_length=255, blank=True, default="")
    phone_number = models.CharField(max_length=32, blank=True, default="")
    # Dashboard product tour: shown once per user, then suppressed everywhere
    # (set true when the user Skips or finishes the tour). DB-backed so it
    # doesn't re-trigger on a new browser/device/cache-clear.
    has_seen_product_tour = models.BooleanField(default=False)

    objects = UserManager()

    USERNAME_FIELD = "username"
    REQUIRED_FIELDS = ["email"]

    class Meta:
        db_table = "accounts_user"

    def __str__(self):
        return self.username


class AccountProfile(models.Model):
    """Email-keyed account identity that exists BEFORE any payment.

    Deliberately decoupled from ``Subscription`` (billing) and the Django
    ``User`` (auth): the Individual-vs-Agency choice is made during sign-up,
    before a Subscription or a fully-populated User row necessarily exists
    (``ProfileView`` already handles missing User rows). Absence of a row is
    treated as ``individual`` everywhere — see
    ``subscription_utils.get_account_type``.

    Account type only affects the project cap (see ``effective_max_projects``);
    it is orthogonal to ``Subscription.plan`` (starter/pro/business), which
    stays the stable Dodo contract.
    """

    class AccountType(models.TextChoices):
        INDIVIDUAL = "individual", "Individual"
        BRAND = "brand", "Brand"
        AGENCY = "agency", "Agency"

    email = models.EmailField(unique=True, db_index=True)
    account_type = models.CharField(
        max_length=20,
        choices=AccountType.choices,
        default=AccountType.INDIVIDUAL,
    )
    # The agency's (or, for a brand account, the company's) own name, captured on the
    # details step of sign-up.
    # Distinct from the brand/project name entered during onboarding. Blank for
    # individuals (and agencies created before this field existed).
    agency_name = models.CharField(max_length=255, blank=True, default="")
    # The person's position at the agency (e.g. "Founder / CEO", "Marketing /
    # Growth"), captured on the same sign-up step. Free-form label from a fixed
    # dropdown; blank for individuals.
    role = models.CharField(max_length=100, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "accounts_account_profile"

    def __str__(self):
        return f"{self.email} ({self.account_type})"


class AgencyMembership(models.Model):
    """A person on an agency's team, keyed by email (consistent with the rest of
    the email-based identity model).

    The agency is identified by the owner's email (an ``AccountProfile`` with
    ``account_type=agency``); that owner is the implicit Admin and does NOT need a
    membership row. Invited teammates get one row each, with an access ``role``
    (admin/member) distinct from ``AccountProfile.role`` (a cosmetic job title).
    """

    class Role(models.TextChoices):
        ADMIN = "admin", "Admin"
        MEMBER = "member", "Member"

    class Status(models.TextChoices):
        INVITED = "invited", "Invited"
        ACTIVE = "active", "Active"

    agency_email = models.EmailField(db_index=True)
    member_email = models.EmailField(db_index=True)
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.MEMBER)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.ACTIVE)
    invited_by = models.EmailField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "accounts_agency_membership"
        unique_together = ("agency_email", "member_email")

    def __str__(self):
        return f"{self.member_email} @ {self.agency_email} ({self.role})"


class Subscription(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active"
        CANCELED = "canceled"
        PAST_DUE = "past_due"
        UNPAID = "unpaid"
        TRIALING = "trialing"

    class Plan(models.TextChoices):
        # Value strings are stable contracts (live rows, Dodo metadata, product_map);
        # only the human labels track the new packaging.
        STARTER = "starter", "Self-Serve Brand"
        AGENCY = "agency", "Agency Starter"
        PRO = "pro", "Managed Growth Brand"
        BUSINESS = "business", "Max"
        # The paid plans of the Free / Basic / Plus / Max ladder (see plan_catalogue.py).
        BASIC = "basic", "Basic"
        PLUS = "plus", "Plus"
        MAX = "max", "Max"
        BRAND_MAX = "brand_max", "Brand Max"
        AGENCY_BASIC = "agency_basic", "Agency Basic"
        AGENCY_PLUS = "agency_plus", "Agency Plus"

    email = models.EmailField(unique=True, db_index=True)
    plan = models.CharField(max_length=20, choices=Plan.choices, default=Plan.STARTER)
    payment_customer_id = models.CharField(max_length=255, blank=True, default="")
    # Looked up on every Dodo billing webhook via _find_subscription() before
    # falling back to email. Indexed so that hot path isn't a full table scan.
    payment_subscription_id = models.CharField(max_length=255, blank=True, default="", db_index=True)
    # Latest Dodo payment_id — used to download invoice PDF (webhooks update this)
    last_invoice_payment_id = models.CharField(max_length=255, blank=True, default="")
    # Keep old Stripe fields for backwards compatibility during migration
    stripe_customer_id = models.CharField(max_length=255, blank=True, default="")
    stripe_subscription_id = models.CharField(max_length=255, blank=True, default="")
    deactivated_at = models.DateTimeField(null=True, blank=True)
    # The customer cancelled: access continues to ``current_period_end`` (the end
    # of the trial or the paid period), then Dodo ends the subscription.
    cancel_at_period_end = models.BooleanField(default=False)
    # Brands the customer paid for: the quantity on an agency subscription.
    # Only the ``agency`` plan reads it; every other plan is single-brand.
    brand_quota = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.UNPAID)
    current_period_end = models.DateTimeField(null=True, blank=True)
    # Set only on the card-less free months given for a first analysis (see free_grant.py):
    # the website they were given for, which is also how one site is granted once.
    free_grant_site = models.CharField(max_length=255, blank=True, default="", db_index=True)
    currency = models.CharField(max_length=3, default="gbp")
    # Billing-email idempotency. last_billing_emails_payment_id is the
    # payment_id we last fired the success/invoice/welcome trio for, so
    # retried webhooks don't re-spam the customer. welcome_email_sent_at
    # marks the first activation — the welcome template flips copy from
    # "Welcome to Signalor" to "Thanks for renewing" once this is set.
    last_billing_emails_payment_id = models.CharField(max_length=255, blank=True, default="")
    welcome_email_sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.email} ({self.status})"

    @property
    def is_free_grant(self):
        """The card-less free months: marked by a site, and no Dodo subscription yet."""
        return bool(self.free_grant_site) and not self.payment_subscription_id

    @property
    def is_active(self):
        if self.status not in ("active", "trialing"):
            return False
        # Dodo ends paid and trial subscriptions itself; a free grant has no webhook, so it ends here.
        if self.is_free_grant and self.current_period_end:
            return self.current_period_end > timezone.now()
        return True

    @property
    def limits(self):
        return PLAN_LIMITS.get(self.plan, PLAN_LIMITS["starter"])


class ResultPreview(models.Model):
    """The days an unpaid account sees its whole results, from its first analysis.

    The row is never removed or restarted, so each account and each website gets this once.
    Rules: ``result_preview.py``.
    """

    email = models.EmailField(unique=True)
    site = models.CharField(max_length=255, unique=True)
    started_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.email} ({self.site})"


class EmailPreference(models.Model):
    """Which report emails an account wants, and when each was last sent.

    No row means everything is on, so existing customers keep their emails.
    Sign-in codes and billing emails are not optional and are not listed here.
    """

    email = models.EmailField(unique=True, db_index=True)
    weekly_report = models.BooleanField(default=True)
    analysis_finished = models.BooleanField(default=True)
    weekly_report_sent_at = models.DateTimeField(null=True, blank=True)
    analysis_finished_sent_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "accounts_email_preference"

    def __str__(self):
        return self.email


class InvoiceRecord(models.Model):
    """One row per successful Dodo payment so we can show full billing
    history without round-tripping the Dodo API on every request. Inserted
    by the webhook handler on subscription.active / subscription.renewed /
    payment.succeeded. Idempotent on payment_id."""

    email = models.EmailField(db_index=True)
    payment_id = models.CharField(max_length=255, unique=True)
    amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=3, default="gbp")
    status = models.CharField(max_length=50, default="succeeded")
    plan = models.CharField(max_length=20, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.email} {self.payment_id} {self.amount} {self.currency}"


class EnterpriseLead(models.Model):
    """A 'Contact Sales' submission from the Enterprise pricing card.

    Captured both in this table (so nothing is lost / leads are queryable) and
    emailed to the sales inbox by the create view. All fields are client-supplied
    claims — treat as untrusted; the server stamps created_at and status.
    """

    class Status(models.TextChoices):
        NEW = "new", "New"
        CONTACTED = "contacted", "Contacted"
        WON = "won", "Won"
        LOST = "lost", "Lost"

    class SupportLevel(models.TextChoices):
        SELF_SERVE = "self_serve", "Self-serve"
        MANAGED = "managed", "Managed / agency-style"
        DEDICATED = "dedicated", "Dedicated team"

    brand_name = models.CharField(max_length=255)
    website = models.CharField(max_length=255, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    prompts_required = models.PositiveIntegerField(null=True, blank=True)
    brands_count = models.PositiveIntegerField(null=True, blank=True)
    current_investment = models.TextField(blank=True, default="")
    support_level = models.CharField(max_length=20, blank=True, default="")
    preferred_currency = models.CharField(max_length=8, blank=True, default="")
    team_size = models.CharField(max_length=64, blank=True, default="")
    # AI engines the prospect wants tracked (e.g. ["chatgpt", "gemini"]).
    ai_engines = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "-created_at"])]

    def __str__(self):
        return f"{self.brand_name} <{self.email}> ({self.status})"


class GrowthLead(models.Model):
    """A 'Let's get your website growing' enquiry from the public lead form.

    Separate from EnterpriseLead: that one sizes an Enterprise plan (prompts,
    brands, engines); this one captures interest in SEO / GEO / AEO services.
    All fields are client-supplied claims; the server stamps lead_id,
    created_at, status and the derived ``services`` list.
    """

    class Status(models.TextChoices):
        NEW = "new", "New"
        CONTACTED = "contacted", "Contacted"
        QUALIFIED = "qualified", "Qualified"
        WON = "won", "Won"
        LOST = "lost", "Lost"

    class Service(models.TextChoices):
        SEO = "seo", "SEO – Google search visibility"
        GEO = "geo", "GEO – AI search visibility"
        AEO = "aeo", "AEO – Answer engine visibility"
        ALL = "all", "All of the above"

    # Public, non-guessable identifier returned to the client. The integer pk
    # stays internal so lead volume isn't exposed.
    lead_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    full_name = models.CharField(max_length=120)
    email = models.EmailField(max_length=254, db_index=True)
    company_name = models.CharField(max_length=200)
    website = models.URLField(max_length=500)
    service = models.CharField(max_length=10, choices=Service.choices)
    # Expanded from ``service`` server-side ("all" -> ["seo", "geo", "aeo"]) so
    # leads can be filtered per service without special-casing "all".
    services = models.JSONField(default=list, blank=True)
    goals = models.TextField(max_length=2000, blank=True, default="")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "-created_at"])]

    def __str__(self):
        return f"{self.company_name} <{self.email}> ({self.status})"


class UsageLimitOverride(models.Model):
    """A per-account exception to the plan's allowance for one limit.

    Plans own the default allowances (``PLAN_LIMITS``); this row lets staff raise
    or lower ONE limit for ONE account without changing the plan for everyone.
    Enforcement reads it through ``subscription_utils.get_plan_limits`` (count
    quotas and the LLM budget) and ``effective_max_projects`` (brands), so every
    existing gate honours it with no per-call-site changes.

    Semantics mirror ``PLAN_LIMITS``: the value replaces the plan's number, and
    ``0`` means uncapped. Per-brand quotas (analyses, auto-fixes) stay per brand.
    Internal accounts are already uncapped and ignore overrides.

    Written only by the admin console, which audit-logs every change.
    """

    class LimitKey(models.TextChoices):
        MAX_BRANDS = "max_brands", "Brands"
        MAX_PROMPTS = "max_prompts", "Tracked prompts"
        MAX_ANALYSES_PER_MONTH = "max_analyses_per_month", "Analyses / 30 days (per brand)"
        MAX_AUTOFIXES_PER_MONTH = "max_autofixes_per_month", "Auto-fixes / 30 days (per brand)"
        MAX_AUTOFIXES_PER_DAY = "max_autofixes_per_day", "Auto-fixes / day (per brand)"
        MAX_AUTOFIX_REGENS = "max_autofix_regens", "Regenerations per fix"
        MAX_LLM_SPEND_USD = "max_llm_spend_usd", "AI budget / 30 days (USD)"

    email = models.EmailField(db_index=True)
    limit_key = models.CharField(max_length=40, choices=LimitKey.choices)
    value = models.FloatField(help_text="Replaces the plan's allowance. 0 = uncapped.")
    reason = models.CharField(max_length=500)
    expires_at = models.DateTimeField(null=True, blank=True, help_text="Blank = never expires.")
    created_by_email = models.EmailField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "accounts_usage_limit_override"
        constraints = [
            models.UniqueConstraint(fields=["email", "limit_key"], name="uniq_usage_override_email_key"),
            models.CheckConstraint(
                condition=models.Q(value__gte=0), name="usage_override_value_non_negative"
            ),
        ]

    def __str__(self):
        return f"{self.email}: {self.limit_key}={self.value}"


class LimitBlockEvent(models.Model):
    """A customer was stopped by a plan limit or the AI budget.

    Written by ``accounts.limit_blocks.record`` at the enforcement points, at
    most once per account and limit per few minutes, so staff can see who keeps
    hitting a wall (support, or an upgrade conversation). Never read by the
    enforcement code itself.
    """

    class Limit(models.TextChoices):
        BRANDS = "brands", "Brands"
        PROMPTS = "prompts", "Tracked prompts"
        ANALYSES = "analyses", "Analyses per month"
        AUTOFIXES = "autofixes", "Auto-fixes"
        AUTOFIX_REGENS = "autofix_regens", "Auto-fix regenerations"
        AI_BUDGET = "ai_budget", "AI budget"

    email = models.EmailField(db_index=True)
    limit_key = models.CharField(max_length=20, choices=Limit.choices)
    message = models.CharField(max_length=300, blank=True, default="")
    organization_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = "accounts_limit_block_event"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["limit_key", "-created_at"], name="limit_block_key_idx")]

    def __str__(self):
        return f"{self.email} blocked by {self.limit_key}"


# ─── Credits ────────────────────────────────────────────────────────────────
# One wallet per account (keyed by the account owner's email), shared by every
# brand that account owns. The balance is a cache of the ledger: every change is
# one append-only CreditLedgerEntry, and the two are written in one transaction.


class CreditWallet(models.Model):
    email = models.EmailField(unique=True, db_index=True)
    balance = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(balance__gte=0), name="credit_wallet_balance_non_negative"
            ),
        ]

    def __str__(self):
        return f"{self.email}: {self.balance} credits"


class _CreditLedgerQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise CreditLedgerImmutableError("Credit ledger rows cannot be updated.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise CreditLedgerImmutableError("Credit ledger rows cannot be updated.")

    def delete(self):
        raise CreditLedgerImmutableError("Credit ledger rows cannot be deleted.")


class CreditLedgerImmutableError(Exception):
    pass


class CreditLedgerEntry(models.Model):
    """One change to a wallet. Insert-only.

    ``reference`` is the idempotency key for automatic entries (a Dodo payment
    id for a plan grant, an order id for a hold or a release): the unique
    constraint on (kind, reference) makes a replayed webhook or a retried
    order a no-op instead of a second credit or debit.
    """

    class Kind(models.TextChoices):
        PLAN_GRANT = "plan_grant", "Plan credits"
        ORDER_HOLD = "order_hold", "Held for an order"
        ORDER_RELEASE = "order_release", "Returned from an order"
        STAFF_ADJUSTMENT = "staff_adjustment", "Staff adjustment"

    wallet = models.ForeignKey(CreditWallet, on_delete=models.PROTECT, related_name="entries")
    kind = models.CharField(max_length=24, choices=Kind.choices, db_index=True)
    delta = models.IntegerField()
    balance_after = models.IntegerField()
    reference = models.CharField(max_length=128, blank=True, default="")
    note = models.CharField(max_length=500, blank=True, default="")
    actor_email = models.EmailField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = _CreditLedgerQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["kind", "reference"],
                condition=~models.Q(reference=""),
                name="uniq_credit_ledger_kind_reference",
            ),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise CreditLedgerImmutableError("Credit ledger rows cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise CreditLedgerImmutableError("Credit ledger rows cannot be deleted.")

    def __str__(self):
        return f"{self.wallet.email} {self.kind} {self.delta:+d}"


class DeletionCode(models.Model):
    """A one-time emailed code that must accompany an irreversible delete.

    Only a keyed hash of the code is stored. ``purpose`` names exactly what the
    code unlocks (``account`` or ``org:<id>``), so a code issued for one brand can
    never delete another brand or the account.
    """

    email = models.EmailField(db_index=True)
    purpose = models.CharField(max_length=64)
    code_hash = models.CharField(max_length=64)
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["email", "purpose", "-created_at"])]

    def __str__(self):
        return f"{self.email} {self.purpose}"
