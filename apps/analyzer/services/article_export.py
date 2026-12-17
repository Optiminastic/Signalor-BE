"""Export articles as a WordPress import file (WXR 1.2) for sites we can't publish
to directly. Squarespace imports this format (Settings, Import & export, WordPress),
as do WordPress itself and many other blog tools.

Posts are exported as drafts, so nothing goes live on import.
"""

from __future__ import annotations

from django.utils import timezone

from ..models import ContentDraft
from .article_html import markdown_to_html
from .article_publishing import slug_for

MAX_ARTICLES = 50
FINISHED = (ContentDraft.Status.READY, ContentDraft.Status.PUBLISHED)


def _cdata(text: str) -> str:
    """CDATA that survives a literal "]]>" inside the text."""
    return "<![CDATA[" + (text or "").replace("]]>", "]]]]><![CDATA[>") + "]]>"


def _esc(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _item(draft: ContentDraft, post_id: int) -> str:
    when = draft.created_at
    title = draft.title or draft.topic
    return "\n".join(
        [
            "<item>",
            f"<title>{_esc(title)}</title>",
            f"<pubDate>{when.strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate>",
            "<dc:creator><![CDATA[signalor]]></dc:creator>",
            f'<guid isPermaLink="false">signalor-article-{draft.pk}</guid>',
            f"<description>{_cdata(draft.meta_description)}</description>",
            f"<content:encoded>{_cdata(markdown_to_html(draft.markdown))}</content:encoded>",
            f"<excerpt:encoded>{_cdata(draft.meta_description)}</excerpt:encoded>",
            f"<wp:post_id>{post_id}</wp:post_id>",
            f"<wp:post_date>{_cdata(when.strftime('%Y-%m-%d %H:%M:%S'))}</wp:post_date>",
            f"<wp:post_date_gmt>{_cdata(when.strftime('%Y-%m-%d %H:%M:%S'))}</wp:post_date_gmt>",
            "<wp:comment_status><![CDATA[closed]]></wp:comment_status>",
            "<wp:ping_status><![CDATA[closed]]></wp:ping_status>",
            f"<wp:post_name>{_cdata(slug_for(draft))}</wp:post_name>",
            "<wp:status><![CDATA[draft]]></wp:status>",
            "<wp:post_parent>0</wp:post_parent>",
            "<wp:menu_order>0</wp:menu_order>",
            "<wp:post_type><![CDATA[post]]></wp:post_type>",
            "<wp:post_password><![CDATA[]]></wp:post_password>",
            "<wp:is_sticky>0</wp:is_sticky>",
            "</item>",
        ]
    )


def wxr(org, drafts: list[ContentDraft]) -> str:
    """The file's text: a channel for the brand with one draft post per article."""
    site = org.url or ""
    items = "\n".join(_item(d, i + 1) for i, d in enumerate(drafts))
    return "\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8" ?>',
            "<!-- generator: Signalor Content export, WordPress eXtended RSS 1.2 -->",
            '<rss version="2.0" xmlns:excerpt="http://wordpress.org/export/1.2/excerpt/"'
            ' xmlns:content="http://purl.org/rss/1.0/modules/content/"'
            ' xmlns:wfw="http://wellformedweb.org/CommentAPI/"'
            ' xmlns:dc="http://purl.org/dc/elements/1.1/"'
            ' xmlns:wp="http://wordpress.org/export/1.2/">',
            "<channel>",
            f"<title>{_esc(org.name)}</title>",
            f"<link>{_esc(site)}</link>",
            f"<pubDate>{timezone.now().strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate>",
            "<language>en</language>",
            "<wp:wxr_version>1.2</wp:wxr_version>",
            f"<wp:base_site_url>{_esc(site)}</wp:base_site_url>",
            f"<wp:base_blog_url>{_esc(site)}</wp:base_blog_url>",
            "<wp:author><wp:author_id>1</wp:author_id><wp:author_login><![CDATA[signalor]]></wp:author_login>"
            "<wp:author_display_name><![CDATA[Signalor]]></wp:author_display_name></wp:author>",
            items,
            "</channel>",
            "</rss>",
            "",
        ]
    )


def finished(org, ids: list[int]) -> list[ContentDraft]:
    """The brand's finished articles among ``ids`` (others are skipped), oldest first."""
    rows = ContentDraft.objects.filter(organization=org, pk__in=ids[:MAX_ARTICLES], status__in=FINISHED)
    return list(rows.order_by("created_at", "id"))
