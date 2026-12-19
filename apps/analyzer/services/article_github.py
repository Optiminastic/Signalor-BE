"""Send a Content article to a Next.js site's repo through the Signalor GitHub App.

A draft is a pull request left open for the brand to review and merge; live also
merges it, and the site's own deploy ships the page. The file goes into the
repo's existing blog folder and copies the frontmatter keys of a post already
there, so it renders with the site's own template. GitHub can't schedule.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date

from apps.growth_agent.services.execution.publishers.github import (
    build_frontmatter,
    find_content_dir,
    frontmatter_keys,
)
from apps.integrations.github.client import GithubClient
from apps.integrations.services.publish_errors import PublishFailed

BRANCH_PREFIX = "signalor/article-"


@dataclass(frozen=True)
class RepoPage:
    title: str
    description: str
    markdown: str
    slug: str
    merge: bool


@dataclass(frozen=True)
class OpenedPage:
    number: str
    url: str
    path: str
    merged: bool


class _Meta:
    """The two fields build_frontmatter reads."""

    def __init__(self, title: str, description: str):
        self.title, self.meta_description = title, description


def page_file(keys: list[str], page: RepoPage, today: date) -> str:
    front = build_frontmatter(keys, _Meta(page.title, page.description), today)
    lines = [f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in front.items()]
    return "---\n" + "\n".join(lines) + "\n---\n\n" + page.markdown.strip() + "\n"


def open_page(installation, page: RepoPage, client: GithubClient | None = None) -> OpenedPage:
    """Add the page on a new branch and open a pull request (merged when ``page.merge``)."""
    client = client or GithubClient(installation.installation_id, installation.repo_full_name)
    try:
        return _open(client, installation.default_branch or client.get_default_branch(), page)
    except ValueError as exc:  # GithubClient raises ValueError on HTTP failures
        raise PublishFailed(
            "GitHub refused the change. Check the Signalor app still has access to the repo."
        ) from exc


def _open(client: GithubClient, base: str, page: RepoPage) -> OpenedPage:
    found = find_content_dir(client.get_tree(base))
    if found is None:
        raise PublishFailed("No blog or content folder found in the repo to add the page to.")
    directory, extension, sample = found
    path = f"{directory}/{page.slug}{extension}"
    if client.get_file(path, ref=base):
        raise PublishFailed(f"A page already exists at {path}. Rename the article or remove that file.")
    keys = frontmatter_keys((client.get_file(sample, ref=base) or {}).get("text", ""))
    branch = f"{BRANCH_PREFIX}{page.slug}"
    client.create_branch(branch, client.get_branch_sha(base))
    client.put_file(path, page_file(keys, page, date.today()), f"Add article: {page.title}", branch)
    pr = client.create_pull_request(
        title=f"Add article: {page.title}",
        head=branch,
        base=base,
        body="Article written in Signalor and sent for review. Merge to publish it.",
    )
    if page.merge:
        client.merge_pull_request(pr["number"], f"Add article: {page.title}")
    return OpenedPage(str(pr["number"]), pr.get("html_url", ""), path, page.merge)
