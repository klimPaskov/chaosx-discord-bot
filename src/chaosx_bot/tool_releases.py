"""Latest GitHub release of each modding tool, cached, for `/status` and `/modding`.

Hoops, 2026-11-29: `/status` and `/modding` covered only the mod. Both now end with a compact section listing each tool
in `projects.PROJECTS` (kind "tool") with its newest release and a link. GitHub is asked at most once an hour; a stale
cache is served immediately while a background refresh runs, so the commands stay fast.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable

from . import projects

CACHE_TTL_SECONDS = 3600.0
COLD_FETCH_TIMEOUT_SECONDS = 6.0

Fetcher = Callable[[str], Awaitable[dict[str, Any] | None]]


def tool_projects() -> list[projects.Project]:
    return [project for project in projects.PROJECTS if project.kind == "tool"]


def _short_name(project: projects.Project) -> str:
    return project.name.split(" (")[0]


def render_section(releases: dict[str, dict[str, Any] | None] | None, *, heading: str = "### Modding tools") -> str:
    """Compact list: one line per tool, the release tag linked, the date, or the repo when there is no release."""
    lines = [heading]
    releases = releases or {}
    for project in tool_projects():
        release = releases.get(project.key)
        repo_url = f"https://github.com/{project.repo}"
        name = _short_name(project)
        if release and release.get("tag"):
            url = release.get("url") or f"{repo_url}/releases"
            date = str(release.get("published_at") or "")[:10]
            when = f" · {date}" if date else ""
            lines.append(f"- **{name}** — [{release['tag']}](<{url}>){when}")
        elif project.key in releases:
            lines.append(f"- **{name}** — no release yet · [repo](<{repo_url}>)")
        else:
            lines.append(f"- **{name}** — [releases](<{repo_url}/releases>)")
    return "\n".join(lines)


class ToolReleaseCache:
    """Hour-long cache of the tools' latest releases with stale-while-revalidate."""

    def __init__(self, fetch: Fetcher | None = None, *, ttl: float = CACHE_TTL_SECONDS, clock: Callable[[], float] = time.monotonic):
        if fetch is None:
            from .routine_posts import github_latest_release

            fetch = github_latest_release
        self._fetch = fetch
        self._ttl = ttl
        self._clock = clock
        self._data: dict[str, dict[str, Any] | None] | None = None
        self._fetched_at = 0.0
        self._refresh: asyncio.Task | None = None

    def fresh(self) -> bool:
        return self._data is not None and (self._clock() - self._fetched_at) < self._ttl

    async def _load(self) -> dict[str, dict[str, Any] | None]:
        tools = tool_projects()
        results = await asyncio.gather(*(self._fetch(project.repo) for project in tools), return_exceptions=True)
        data: dict[str, dict[str, Any] | None] = {}
        for project, result in zip(tools, results):
            if isinstance(result, BaseException):
                # Keep the last good answer for this tool rather than claiming it has no release.
                if self._data and project.key in self._data:
                    data[project.key] = self._data[project.key]
                continue
            data[project.key] = result
        self._data = data
        self._fetched_at = self._clock()
        return data

    def refresh_in_background(self) -> asyncio.Task:
        if self._refresh is None or self._refresh.done():
            self._refresh = asyncio.create_task(self._load(), name="chaosx-tool-releases")
        return self._refresh

    async def get(self, *, timeout: float = COLD_FETCH_TIMEOUT_SECONDS) -> dict[str, dict[str, Any] | None] | None:
        """Cached releases. Stale → returned now and refreshed in the background. Empty → wait up to `timeout`."""
        if self.fresh():
            return self._data
        task = self.refresh_in_background()
        if self._data is not None:
            return self._data
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        except (asyncio.TimeoutError, Exception):
            return None

    async def section(self, **kwargs: Any) -> str:
        return render_section(await self.get(), **kwargs)
