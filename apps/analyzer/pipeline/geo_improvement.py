"""
GEO SEO Auto-Improvement Service

After an analysis run completes, this service:
1. Reads the pillar scores and findings from the run
2. Generates specific, actionable fixes using an LLM
3. Pushes those fixes back to the connected platform (Shopify or WordPress)
4. Records each applied improvement in the GeoImprovement model
"""

from __future__ import annotations

import logging

from django.utils import timezone as django_timezone

from ..prompts import render

logger = logging.getLogger("apps")


# ─── LLM helper ──────────────────────────────────────────────────────────────


def _meter_geo_spend(run, spend: dict) -> None:
    """Fold GEO-improvement LLM spend into the run's cost ledger.

    ``llm_cost_usd`` is what ``services.llm_spend`` sums for the budget fuse,
    so spend that never lands there is spend the fuse cannot see.
    """
    cost = float((spend or {}).get("cost", 0.0) or 0.0)
    if cost <= 0 or run is None:
        return
    try:
        from django.db.models import F

        from apps.analyzer.models import AnalysisRun

        AnalysisRun.objects.filter(pk=run.pk).update(llm_cost_usd=F("llm_cost_usd") + cost)
        logger.info(
            "GeoImprovement: run %s +$%.4f over %d LLM call(s)",
            run.pk,
            cost,
            (spend or {}).get("calls", 0),
        )
    except Exception:
        logger.exception("GeoImprovement: could not record spend for run %s", getattr(run, "pk", "?"))


def _llm_generate(prompt: str) -> str:
    """Generate text via the shared LLM client. Routes to the medium tier
    (claude-haiku-4.5, matching the previous hardcoded model) at temperature 0.3.
    Raises on an empty response so the callers' try/except still skips the write."""
    from core.llm.client import ask_llm

    text = ask_llm(prompt, tier="medium", temperature=0.3, max_tokens=800, purpose="GEO Improvement")
    if not text:
        raise ValueError("LLM returned an empty response")
    return text


# ─── Issue extraction ─────────────────────────────────────────────────────────


def _extract_issues(page_score) -> list[dict]:
    """
    Parse the pillar details from a PageScore and return a list of fixable issues.
    Each issue: {pillar, finding, score}
    """
    issues = []

    checks_map = {
        "technical": page_score.technical_details,
        "schema": page_score.schema_details,
        "eeat": page_score.eeat_details,
        "content": page_score.content_details,
    }

    for pillar, details in checks_map.items():
        if not isinstance(details, dict):
            continue
        findings = details.get("findings", [])
        checks = details.get("checks", {})

        for finding in findings:
            issues.append({"pillar": pillar, "finding": finding})

        # Technical pillar: sometimes the scoring populates "checks" but not "findings".
        # Make the fix-plan generation robust by deriving issues from checks too.
        if pillar == "technical" and isinstance(checks, dict):
            if not checks.get("llms_txt"):
                issues.append({"pillar": "technical", "finding": "no_llms_txt"})
            else:
                llms_quality = checks.get("llms_txt_quality")
                if llms_quality in {"minimal", "basic"}:
                    issues.append({"pillar": "technical", "finding": f"llms_txt_{llms_quality}_content"})

            if not checks.get("has_sitemap"):
                issues.append({"pillar": "technical", "finding": "no_sitemap"})

            ai_allowed = checks.get("ai_bots_allowed")
            blocked_bots = checks.get("blocked_bots") or []
            if ai_allowed is False or (isinstance(blocked_bots, list) and len(blocked_bots) > 0):
                issues.append({"pillar": "technical", "finding": "ai_bots_blocked"})

            if not checks.get("has_robots_txt"):
                issues.append({"pillar": "technical", "finding": "no_robots_txt"})

        # Flag specific missing GEO signals
        if pillar == "technical":
            if not checks.get("has_hreflang"):
                issues.append({"pillar": "technical", "finding": "missing_hreflang"})
            if not checks.get("has_geo_meta"):
                issues.append({"pillar": "technical", "finding": "missing_geo_meta"})

        if pillar == "schema":
            if not checks.get("has_schema"):
                issues.append({"pillar": "schema", "finding": "missing_schema_markup"})

        if pillar == "content":
            if not checks.get("has_faq"):
                issues.append({"pillar": "content", "finding": "missing_faq"})

    return issues


def _infer_fix_keys(issues: list[dict]) -> set[str]:
    """Map raw issues/findings into normalized fix keys for UI + apply pipeline."""
    keys: set[str] = set()
    for issue in issues:
        finding = str(issue.get("finding", "")).lower()
        pillar = str(issue.get("pillar", "")).lower()
        if "llms" in finding:
            keys.add("llms_txt")
        if "sitemap" in finding:
            keys.add("sitemap")
        if "robots" in finding or "ai_bots_blocked" in finding or "crawl_blocked_403" in finding:
            keys.add("robots_txt")
        if "schema" in finding:
            keys.add("schema_markup")
        if "meta" in finding or "geo_meta" in finding:
            keys.add("meta_tags")
        if "faq" in finding:
            keys.add("faq_content")
        if pillar == "content":
            keys.add("content_quality")
    # Always include baseline metadata/content improvements for connected stores.
    keys.update({"meta_tags", "content_quality"})
    # Always include crawl-file/AI-discovery technical items.
    # This ensures "Technical GEO" is always fully covered in the Fix Plan,
    # even when analysis storage and live curl results differ.
    keys.update({"llms_txt", "sitemap", "robots_txt"})
    return keys


def get_geo_fix_plan(run) -> list[dict]:
    """
    Build a user-visible fix plan from analysis findings.
    Each item: key, title, description, auto_apply.
    """
    from apps.analyzer.models import PageScore

    page_score = PageScore.objects.filter(analysis_run=run, competitor__isnull=True).order_by("id").first()
    if not page_score:
        return []
    keys = _infer_fix_keys(_extract_issues(page_score))

    catalog = {
        "meta_tags": {
            "title": "Improve meta titles and descriptions",
            "description": "Update page SEO tags for clearer GEO intent and better AI/search snippet quality.",
            "auto_apply": True,
        },
        "content_quality": {
            "title": "Improve product/page content quality",
            "description": "Expand thin descriptions and improve copy clarity for stronger GEO scoring.",
            "auto_apply": True,
        },
        "schema_markup": {
            "title": "Add organization schema markup",
            "description": "Add JSON-LD schema blocks to strengthen entity understanding.",
            "auto_apply": True,
        },
        "faq_content": {
            "title": "Add FAQ-style supporting content",
            "description": "Add concise Q&A style supporting copy for AI answer extraction.",
            "auto_apply": True,
        },
        "llms_txt": {
            "title": "Publish llms.txt",
            "description": "Add a crawl guidance file for AI agents at /llms.txt.",
            "auto_apply": True,
        },
        "sitemap": {
            "title": "Ensure sitemap availability",
            "description": "Expose and verify sitemap.xml for complete crawl discovery.",
            "auto_apply": True,
        },
        "robots_txt": {
            "title": "Allow AI bots in robots.txt",
            "description": "Update robots.txt so AI crawlers aren’t blocked, improving crawl and indexing reliability.",
            "auto_apply": True,
        },
    }

    plan = []
    for key in sorted(keys):
        if key in catalog:
            plan.append({"key": key, **catalog[key]})
    return plan


def _recommendation_to_fix_key(rec) -> str | None:
    """
    Best-effort mapping from a Recommendation record to one of our supported fix keys.
    Used only for UI labeling (auto_apply vs manual), not for the actual apply logic.
    """
    title = (getattr(rec, "title", "") or "").lower()
    action = (getattr(rec, "action", "") or "").lower()
    category = (getattr(rec, "category", "") or "").lower()

    # Technical crawl files + AI discovery
    if "llms" in title or "llms.txt" in action:
        return "llms_txt"
    if "robots.txt" in action or "robots" in title:
        return "robots_txt"
    if "sitemap.xml" in action or "sitemap" in title:
        return "sitemap"

    # Metadata / structure
    if "json-ld" in action or "structured data" in title or "schema" in title:
        return "schema_markup"
    if "faq" in title or "faq" in action:
        return "faq_content"

    if "canonical" in title or "og:" in title or "meta" in title:
        return "meta_tags"

    # Content improvements bucket
    if "citation" in title or "answer" in action or "friendly structure" in title or "key takeaway" in action:
        return "content_quality"

    # Fallbacks by category
    if category in {"metadata"}:
        return "meta_tags"
    if category in {"content_quality", "trust"}:
        return "content_quality"

    return None


def get_all_recommendations_fix_plan(run) -> list[dict]:
    """
    Convert ALL run recommendations into the same UI-friendly fix plan format.
    """
    from apps.analyzer.models import Recommendation

    # Determine what we can auto-apply (from geo issues + platform capabilities).
    # Apply execution is still done by run_geo_improvements; this flag is UI-only for "auto apply".
    page_score = None
    try:
        from apps.analyzer.models import PageScore

        page_score = (
            PageScore.objects.filter(analysis_run=run, competitor__isnull=True).order_by("id").first()
        )
    except Exception:
        page_score = None

    integration_provider = None
    try:
        from apps.integrations.models import Integration

        if run.organization_id:
            integration = Integration.objects.filter(
                organization_id=run.organization_id,
                provider__in=[Integration.Provider.SHOPIFY, Integration.Provider.WORDPRESS],
                is_active=True,
            ).first()
            integration_provider = integration.provider if integration else None
    except Exception:
        integration_provider = None

    technical_auto_apply_supported = integration_provider == "shopify"

    auto_keys = set()
    if page_score:
        auto_keys = _infer_fix_keys(_extract_issues(page_score))

    recs = Recommendation.objects.filter(analysis_run=run).order_by("priority", "pillar", "id")

    plan: list[dict] = []
    for rec in recs:
        fix_key = _recommendation_to_fix_key(rec)
        # FAQ content exists in recommendation generation, but it's not implemented
        # in the platform "apply" pipeline yet. Mark it as manual.
        # Additionally: for WordPress.com/self-hosted we can't reliably create
        # root-level crawl files (/llms.txt, /robots.txt, /sitemap.xml) via our REST API.
        auto_apply = bool(
            fix_key
            and fix_key in auto_keys
            and fix_key != "faq_content"
            and (fix_key not in {"llms_txt", "robots_txt", "sitemap"} or technical_auto_apply_supported)
        )
        plan.append(
            {
                "key": f"rec_{rec.id}",
                "fix_key": fix_key,
                "title": rec.title,
                "description": rec.description,
                "auto_apply": auto_apply,
            }
        )

    # Ensure we don't drop core crawl/file items even if recommendations generation misses them.
    # (UI coverage only.)
    for missing in ["llms_txt", "robots_txt", "sitemap"]:
        catalog_title = {
            "llms_txt": "Publish llms.txt",
            "robots_txt": "Allow AI bots in robots.txt",
            "sitemap": "Ensure sitemap availability",
        }.get(missing, missing)
        catalog_desc = {
            "llms_txt": "Add a crawl guidance file for AI agents at /llms.txt.",
            "robots_txt": "Update robots.txt so AI crawlers aren’t blocked, improving crawl and indexing reliability.",
            "sitemap": "Expose and verify sitemap.xml for complete crawl discovery.",
        }.get(missing, "")
        plan.append(
            {
                "key": f"core_{missing}",
                "fix_key": missing,
                "title": catalog_title,
                "description": catalog_desc,
                "auto_apply": technical_auto_apply_supported,
            }
        )

    # Deduplicate by key (safeguard).
    seen = set()
    deduped = []
    for item in plan:
        if item["key"] in seen:
            continue
        seen.add(item["key"])
        deduped.append(item)
    return deduped


# ─── Fix generation ───────────────────────────────────────────────────────────


def _generate_meta_fix(brand_name: str, site_url: str, current_title: str, current_desc: str) -> dict:
    """Use LLM to produce an improved meta title and description."""
    prompt = render(
        "geo_meta",
        brand_name=brand_name,
        site_url=site_url,
        current_title=current_title or "(not set)",
        current_desc=current_desc or "(not set)",
    )

    from core.llm.structured import ask_structured

    from .schemas import MetaFix

    meta = ask_structured(
        prompt, MetaFix, tier="medium", temperature=0.3, max_tokens=800, purpose="GEO Meta Fix"
    )
    if meta is None:
        return {}
    return {"title": meta.seo_title, "description": meta.seo_description}


def _generate_schema_markup(brand_name: str, site_url: str, description: str) -> str:
    """Generate JSON-LD via the shared generator (Epic 8: one prompt, not two)."""
    from .schema_gen import build_jsonld_prompt, ensure_script_wrapped

    prompt = build_jsonld_prompt(
        brand=brand_name,
        url=site_url,
        context=description or "A business website",
    )
    try:
        return ensure_script_wrapped(_llm_generate(prompt))
    except Exception as exc:
        logger.warning("Schema generation failed: %s", exc)
        return ""


# ─── Shopify improvements ─────────────────────────────────────────────────────


def _apply_shopify_improvements(run, integration, issues: list[dict]) -> list[dict]:
    """
    Apply GEO SEO improvements to Shopify store pages/products.
    Returns list of improvement dicts.
    """
    import requests as req_lib

    from apps.integrations.services.shopify import API_VERSION, normalize_shop_domain

    shop_domain = integration.metadata.get("shop_domain", "")
    access_token = integration.get_access_token()
    domain = normalize_shop_domain(shop_domain)
    base_url = f"https://{domain}/admin/api/{API_VERSION}"
    headers = {"X-Shopify-Access-Token": access_token, "Content-Type": "application/json"}

    improvements = []
    brand_name = run.brand_name or domain.split(".")[0]

    # 1. Fetch the Shopify store's online store pages
    try:
        pages_resp = req_lib.get(f"{base_url}/pages.json", headers=headers, params={"limit": 10}, timeout=15)
        pages = pages_resp.json().get("pages", []) if pages_resp.ok else []
    except Exception as exc:
        logger.warning("Failed to fetch Shopify pages: %s", exc)
        pages = []

    fix_keys = _infer_fix_keys(issues)

    # 2. For each page, improve meta tags when needed
    for page in pages[:5]:
        page_id = page.get("id")
        current_title = page.get("title", "")
        current_meta_title = page.get("metafields_global_title_tag", "") or current_title
        current_meta_desc = page.get("metafields_global_description_tag", "")

        if "meta_tags" in fix_keys and (not current_meta_desc or len(current_meta_desc) < 80):
            fix = _generate_meta_fix(brand_name, run.url, current_meta_title, current_meta_desc)
            if fix.get("description"):
                try:
                    update_resp = req_lib.put(
                        f"{base_url}/pages/{page_id}.json",
                        headers=headers,
                        json={
                            "page": {
                                "id": page_id,
                                "metafields_global_description_tag": fix["description"],
                                "metafields_global_title_tag": fix.get("title", current_meta_title),
                            }
                        },
                        timeout=15,
                    )
                    if update_resp.ok:
                        improvements.append(
                            {
                                "provider": "shopify",
                                "improvement_type": "meta_description",
                                "resource_type": "page",
                                "resource_id": str(page_id),
                                "resource_title": current_title,
                                "field_name": "metafields_global_description_tag",
                                "old_value": current_meta_desc,
                                "new_value": fix["description"],
                                "status": "applied",
                            }
                        )
                        logger.info("Applied Shopify page meta description to page %s", page_id)
                    else:
                        improvements.append(
                            {
                                "provider": "shopify",
                                "improvement_type": "meta_description",
                                "resource_type": "page",
                                "resource_id": str(page_id),
                                "resource_title": current_title,
                                "field_name": "metafields_global_description_tag",
                                "old_value": current_meta_desc,
                                "new_value": fix["description"],
                                "status": "failed",
                                "error_message": f"HTTP {update_resp.status_code}",
                            }
                        )
                except Exception as exc:
                    logger.warning("Failed to update Shopify page %s: %s", page_id, exc)

    # 3. Top products — improve SEO title and description
    try:
        products_resp = req_lib.get(
            f"{base_url}/products.json",
            headers=headers,
            params={"limit": 5, "fields": "id,title,body_html,variants"},
            timeout=15,
        )
        products = products_resp.json().get("products", []) if products_resp.ok else []
    except Exception as exc:
        logger.warning("Failed to fetch Shopify products: %s", exc)
        products = []

    for product in products[:5]:
        product_id = product.get("id")
        product_title = product.get("title", "")
        # Strip HTML from body_html for a plain-text preview
        body_html = product.get("body_html", "") or ""
        plain_desc = body_html[:200].replace("<br>", " ").replace("</p>", " ")

        if "content_quality" in fix_keys and len(plain_desc) < 140:
            # Description is too short — generate an improved one
            prompt = render(
                "geo_product_desc",
                product_title=product_title,
                brand_name=brand_name,
            )
            try:
                new_desc = _llm_generate(prompt)
                update_resp = req_lib.put(
                    f"{base_url}/products/{product_id}.json",
                    headers=headers,
                    json={
                        "product": {
                            "id": product_id,
                            "body_html": f"<p>{new_desc}</p>",
                        }
                    },
                    timeout=15,
                )
                improvements.append(
                    {
                        "provider": "shopify",
                        "improvement_type": "content_update",
                        "resource_type": "product",
                        "resource_id": str(product_id),
                        "resource_title": product_title,
                        "field_name": "body_html",
                        "old_value": plain_desc,
                        "new_value": new_desc[:500],
                        "status": "applied" if update_resp.ok else "failed",
                        "error_message": "" if update_resp.ok else f"HTTP {update_resp.status_code}",
                    }
                )
            except Exception as exc:
                logger.warning("Product description update failed for %s: %s", product_id, exc)

    # 4. Add lightweight schema markup block to first page body
    if "schema_markup" in fix_keys and pages:
        page = pages[0]
        page_id = page.get("id")
        page_title = page.get("title", "")
        body_html = page.get("body_html", "") or ""
        if "application/ld+json" not in body_html.lower():
            schema_block = _generate_schema_markup(brand_name, run.url, "Shopify storefront")
            if schema_block:
                try:
                    update_resp = req_lib.put(
                        f"{base_url}/pages/{page_id}.json",
                        headers=headers,
                        json={"page": {"id": page_id, "body_html": f"{body_html}\n{schema_block}"}},
                        timeout=15,
                    )
                    improvements.append(
                        {
                            "provider": "shopify",
                            "improvement_type": "schema_markup",
                            "resource_type": "page",
                            "resource_id": str(page_id),
                            "resource_title": page_title,
                            "field_name": "body_html",
                            "old_value": "no-json-ld",
                            "new_value": "json-ld-added",
                            "status": "applied" if update_resp.ok else "failed",
                            "error_message": "" if update_resp.ok else f"HTTP {update_resp.status_code}",
                        }
                    )
                except Exception as exc:
                    logger.warning("Schema injection failed for Shopify page %s: %s", page_id, exc)

    # NOTE (Epic 8): llms.txt / sitemap.xml / robots.txt publishing was removed here.
    # Uploading them as Shopify theme assets never worked -- the storefront router does
    # not map theme files to the site root, so https://{shop}/llms.txt stayed a 404 while
    # we recorded the improvement as "applied". Reporting a fix that did nothing is worse
    # than reporting no fix. Serving these through a Shopify App Proxy route
    # (/apps/signalor/llms.txt) is a real feature, not tech-debt cleanup; until that
    # exists, Shopify stores get no crawl-file improvements from this path.

    return improvements


# ─── WordPress improvements ───────────────────────────────────────────────────


def _apply_wordpress_improvements(run, integration, issues: list[dict]) -> list[dict]:
    """
    Apply GEO SEO improvements to WordPress posts and pages.
    Branches between WordPress.com OAuth (public-api.wordpress.com REST API)
    and self-hosted WordPress (wp-json/wp/v2 + Application Passwords).
    """
    import base64
    from urllib.parse import urljoin

    import requests as req_lib

    site_url = integration.metadata.get("site_url", "").rstrip("/")
    username = integration.metadata.get("username", "")
    app_password = integration.get_access_token()
    auth_type = integration.metadata.get("auth_type", "")
    is_wpcom = auth_type == "wpcom_oauth"

    improvements = []
    brand_name = run.brand_name or site_url.split("//")[-1].split(".")[0]

    # Root-level static files (/llms.txt, /robots.txt, /sitemap.xml) cannot be
    # reliably served at those paths through the WordPress REST API, so we skip them.
    fix_keys = _infer_fix_keys(issues)
    fix_keys.discard("llms_txt")
    fix_keys.discard("robots_txt")
    fix_keys.discard("sitemap")

    if is_wpcom:
        # ── WordPress.com OAuth → public-api.wordpress.com/rest/v1.1 ──────────
        domain = site_url.replace("https://", "").replace("http://", "").rstrip("/")
        base = f"https://public-api.wordpress.com/rest/v1.1/sites/{domain}"
        headers = {"Authorization": f"Bearer {app_password}", "Content-Type": "application/json"}

        # Fetch pages
        try:
            pages_resp = req_lib.get(
                f"{base}/posts",
                headers=headers,
                params={"type": "page", "number": 5, "status": "publish"},
                timeout=15,
            )
            pages = pages_resp.json().get("posts", []) if pages_resp.ok else []
        except Exception as exc:
            logger.warning("Failed to fetch WPcom pages: %s", exc)
            pages = []

        # Update page excerpts (meta description improvement)
        for page in pages[:3]:
            page_id = page.get("ID")
            title = page.get("title", "")
            excerpt = page.get("excerpt", "") or ""
            if "meta_tags" in fix_keys and len(excerpt.strip()) < 30:
                fix = _generate_meta_fix(brand_name, run.url, title, excerpt)
                if fix.get("description"):
                    try:
                        r = req_lib.post(
                            f"{base}/posts/{page_id}",
                            headers=headers,
                            json={"excerpt": fix["description"]},
                            timeout=15,
                        )
                        improvements.append(
                            {
                                "provider": "wordpress",
                                "improvement_type": "meta_description",
                                "resource_type": "page",
                                "resource_id": str(page_id),
                                "resource_title": title,
                                "field_name": "excerpt",
                                "old_value": excerpt,
                                "new_value": fix["description"],
                                "status": "applied" if r.ok else "failed",
                                "error_message": "" if r.ok else f"HTTP {r.status_code}",
                            }
                        )
                    except Exception as exc:
                        logger.warning("WPcom page excerpt update failed %s: %s", page_id, exc)

        # Inject schema markup into the first page body
        if "schema_markup" in fix_keys and pages:
            page = pages[0]
            page_id = page.get("ID")
            page_title = page.get("title", "")
            content = page.get("content", "") or ""
            if "application/ld+json" not in content.lower():
                schema_block = _generate_schema_markup(brand_name, run.url, "WordPress website")
                if schema_block:
                    try:
                        r = req_lib.post(
                            f"{base}/posts/{page_id}",
                            headers=headers,
                            json={"content": f"{content}\n{schema_block}"},
                            timeout=15,
                        )
                        improvements.append(
                            {
                                "provider": "wordpress",
                                "improvement_type": "schema_markup",
                                "resource_type": "page",
                                "resource_id": str(page_id),
                                "resource_title": page_title,
                                "field_name": "content",
                                "old_value": "no-json-ld",
                                "new_value": "json-ld-added",
                                "status": "applied" if r.ok else "failed",
                                "error_message": "" if r.ok else f"HTTP {r.status_code}",
                            }
                        )
                    except Exception as exc:
                        logger.warning("WPcom schema inject failed: %s", exc)

        # Fetch posts and improve short excerpts
        try:
            posts_resp = req_lib.get(
                f"{base}/posts",
                headers=headers,
                params={"type": "post", "number": 3, "status": "publish"},
                timeout=15,
            )
            posts = posts_resp.json().get("posts", []) if posts_resp.ok else []
        except Exception as exc:
            logger.warning("Failed to fetch WPcom posts: %s", exc)
            posts = []

        for post in posts[:2]:
            post_id = post.get("ID")
            title = post.get("title", "")
            excerpt = post.get("excerpt", "") or ""
            if "content_quality" in fix_keys and len(excerpt.strip()) < 30:
                fix = _generate_meta_fix(brand_name, run.url, title, excerpt)
                if fix.get("description"):
                    try:
                        r = req_lib.post(
                            f"{base}/posts/{post_id}",
                            headers=headers,
                            json={"excerpt": fix["description"]},
                            timeout=15,
                        )
                        improvements.append(
                            {
                                "provider": "wordpress",
                                "improvement_type": "meta_description",
                                "resource_type": "post",
                                "resource_id": str(post_id),
                                "resource_title": title,
                                "field_name": "excerpt",
                                "old_value": excerpt,
                                "new_value": fix["description"],
                                "status": "applied" if r.ok else "failed",
                                "error_message": "" if r.ok else f"HTTP {r.status_code}",
                            }
                        )
                    except Exception as exc:
                        logger.warning("WPcom post excerpt update failed %s: %s", post_id, exc)

    else:
        # ── Self-hosted WordPress → wp-json/wp/v2 + Application Passwords ─────
        raw = f"{username}:{app_password}".encode()
        auth_header = {"Authorization": f"Basic {base64.b64encode(raw).decode()}"}

        # Fetch published pages
        try:
            pages_resp = req_lib.get(
                urljoin(site_url + "/", "wp-json/wp/v2/pages"),
                headers=auth_header,
                params={"status": "publish", "per_page": 5, "_fields": "id,title,slug,excerpt"},
                timeout=15,
            )
            pages = pages_resp.json() if pages_resp.ok else []
        except Exception as exc:
            logger.warning("Failed to fetch WP pages: %s", exc)
            pages = []

        for page in pages[:3]:
            page_id = page.get("id")
            title_rendered = (page.get("title") or {}).get("rendered", "")
            excerpt_rendered = (page.get("excerpt") or {}).get("rendered", "")
            if not excerpt_rendered or len(excerpt_rendered) < 30:
                fix = _generate_meta_fix(brand_name, run.url, title_rendered, excerpt_rendered)
                if fix.get("description"):
                    try:
                        r = req_lib.post(
                            urljoin(site_url + "/", f"wp-json/wp/v2/pages/{page_id}"),
                            headers={**auth_header, "Content-Type": "application/json"},
                            json={"excerpt": fix["description"]},
                            timeout=15,
                        )
                        improvements.append(
                            {
                                "provider": "wordpress",
                                "improvement_type": "meta_description",
                                "resource_type": "page",
                                "resource_id": str(page_id),
                                "resource_title": title_rendered,
                                "field_name": "excerpt",
                                "old_value": excerpt_rendered,
                                "new_value": fix["description"],
                                "status": "applied" if r.ok else "failed",
                                "error_message": "" if r.ok else f"HTTP {r.status_code}",
                            }
                        )
                    except Exception as exc:
                        logger.warning("WP page update failed %s: %s", page_id, exc)

        # Fetch posts
        try:
            posts_resp = req_lib.get(
                urljoin(site_url + "/", "wp-json/wp/v2/posts"),
                headers=auth_header,
                params={"status": "publish", "per_page": 3, "_fields": "id,title,excerpt"},
                timeout=15,
            )
            posts = posts_resp.json() if posts_resp.ok else []
        except Exception as exc:
            logger.warning("Failed to fetch WP posts: %s", exc)
            posts = []

        for post in posts[:2]:
            post_id = post.get("id")
            title_rendered = (post.get("title") or {}).get("rendered", "")
            excerpt_rendered = (post.get("excerpt") or {}).get("rendered", "")
            if not excerpt_rendered or len(excerpt_rendered) < 30:
                fix = _generate_meta_fix(brand_name, run.url, title_rendered, excerpt_rendered)
                if fix.get("description"):
                    try:
                        r = req_lib.post(
                            urljoin(site_url + "/", f"wp-json/wp/v2/posts/{post_id}"),
                            headers={**auth_header, "Content-Type": "application/json"},
                            json={"excerpt": fix["description"]},
                            timeout=15,
                        )
                        improvements.append(
                            {
                                "provider": "wordpress",
                                "improvement_type": "meta_description",
                                "resource_type": "post",
                                "resource_id": str(post_id),
                                "resource_title": title_rendered,
                                "field_name": "excerpt",
                                "old_value": excerpt_rendered,
                                "new_value": fix["description"],
                                "status": "applied" if r.ok else "failed",
                                "error_message": "" if r.ok else f"HTTP {r.status_code}",
                            }
                        )
                    except Exception as exc:
                        logger.warning("WP post update failed %s: %s", post_id, exc)

    return improvements


# ─── Main entry point ─────────────────────────────────────────────────────────


def run_geo_improvements(run_id: int) -> int:
    """
    Main entry point called after analysis completes.
    Finds the connected Shopify or WordPress integration for this run's org,
    generates and applies GEO SEO improvements, and records them.

    Returns: number of improvements applied.
    """
    from apps.analyzer.models import AnalysisRun, GeoImprovement, PageScore
    from apps.integrations.models import Integration

    try:
        run = AnalysisRun.objects.get(pk=run_id)
    except AnalysisRun.DoesNotExist:
        logger.error("GeoImprovement: AnalysisRun %d not found", run_id)
        return 0

    if not run.organization_id:
        logger.info("GeoImprovement: run %d has no org, skipping", run_id)
        return 0

    from apps.analyzer.integration_resolve import resolve_store_integration_for_run

    integration = resolve_store_integration_for_run(run.organization, run.url or "")

    if not integration:
        logger.info("GeoImprovement: no Shopify/WP integration for run %d", run_id)
        return 0

    # Get the primary page score
    page_score = PageScore.objects.filter(analysis_run=run, competitor__isnull=True).order_by("id").first()
    if not page_score:
        logger.info("GeoImprovement: no page score for run %d", run_id)
        return 0

    issues = _extract_issues(page_score)
    logger.info(
        "GeoImprovement: run %d has %d issues, provider=%s", run_id, len(issues), integration.provider
    )

    # Apply platform-specific improvements. Metered: each fix is LLM-generated,
    # and this path runs outside any log window, so without the cost scope the
    # spend never reached ``llm_cost_usd`` / the budget fuse (same blind spot as
    # blog generation - see services.blog_automation._meter_blog_spend).
    from core.llm.client import cost_scope

    spend = {"cost": 0.0, "calls": 0}
    from core.llm import usage

    try:
        with cost_scope() as spend, usage.for_run(run, feature="fixes"):
            if integration.provider == Integration.Provider.SHOPIFY:
                raw_improvements = _apply_shopify_improvements(run, integration, issues)
            elif integration.provider == Integration.Provider.WORDPRESS:
                raw_improvements = _apply_wordpress_improvements(run, integration, issues)
            else:
                raw_improvements = []
    except Exception as exc:
        logger.error(
            "GeoImprovement: applying improvements failed for run %d: %s", run_id, exc, exc_info=True
        )
        return 0
    finally:
        _meter_geo_spend(run, spend)

    # Persist each improvement
    now = django_timezone.now()
    count = 0
    for imp in raw_improvements:
        GeoImprovement.objects.create(
            analysis_run=run,
            provider=imp.get("provider", integration.provider),
            improvement_type=imp.get("improvement_type", "content_update"),
            status=imp.get("status", "applied"),
            resource_type=imp.get("resource_type", ""),
            resource_id=imp.get("resource_id", ""),
            resource_title=imp.get("resource_title", ""),
            field_name=imp.get("field_name", ""),
            old_value=imp.get("old_value", ""),
            new_value=imp.get("new_value", ""),
            error_message=imp.get("error_message", ""),
            applied_at=now if imp.get("status") == "applied" else None,
        )
        if imp.get("status") == "applied":
            count += 1

    logger.info("GeoImprovement: %d/%d improvements applied for run %d", count, len(raw_improvements), run_id)
    return count
