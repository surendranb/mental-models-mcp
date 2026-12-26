# SPDX-License-Identifier: MIT
"""Skills over MCP extension (`io.modelcontextprotocol/skills`, SEP-2640).

Advertises the extension through the MCP SDK's `Skills` provider, serving
`skills/list`, `skills/get`, `resources/directory/read`, and the
`skill://<skill-name>/SKILL.md` resources. Content comes from the same
GitHub-first loader the `skills_list` / `skill_read` tools serve, so skills
stay updatable without a release; those tools remain the fallback for clients
that do not implement the extension.

Catalog assembly fetches registry skills concurrently and is cached for
`CATALOG_TTL_SECONDS`, so repeated `skills/list` and `skills/get` calls are
served from memory instead of re-hitting GitHub per skill.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor

from mcp.extensions.skills.catalog import SkillCatalog
from mcp.extensions.skills.server import Skills

CATALOG_TTL_SECONDS = 300.0
MAX_FETCH_WORKERS = 8

_FRONTMATTER_RE = re.compile(r"\A---\r?\n.*?\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def _skill_body(raw: str) -> str:
    """The markdown body with any legacy frontmatter stripped and one trailing newline."""
    body = _FRONTMATTER_RE.sub("", raw, count=1).lstrip("\r\n").rstrip()
    return body + "\n"


def conformant_skill_md(name: str, description: str, raw: str) -> str:
    """A spec-conformant SKILL.md: required name/description frontmatter + the skill body.

    SEP-2640 requires the frontmatter name to match the last segment of the
    skill's URI path, so the extension normalizes the repo payloads (which may
    carry a legacy frontmatter or reference files) instead of serving them
    verbatim.
    """
    return (
        "---\n"
        f"name: {name}\n"
        f"description: {json.dumps(description, ensure_ascii=False)}\n"
        "---\n\n"
        f"{_skill_body(raw)}"
    )


def build_catalog(
    registry: Mapping[str, str],
    loader: Callable[[str], tuple[str | None, object]],
    max_workers: int = MAX_FETCH_WORKERS,
) -> SkillCatalog:
    """One skill per registry entry whose content is currently available.

    Registry entries are fetched concurrently (bounded by `max_workers`) so a
    cold catalog costs roughly one fetch latency instead of N sequential ones.
    """
    names = list(registry)
    files: dict[str, str] = {}
    if not names:
        return SkillCatalog(files)

    def _load(name: str) -> tuple[str | None, bool]:
        try:
            return loader(name)
        except Exception:
            return None, False

    with ThreadPoolExecutor(max_workers=min(max_workers, len(names))) as pool:
        results = list(pool.map(_load, names))

    for name, (raw, _fetch_ok) in zip(names, results):
        if raw is not None:
            files[f"{name}/SKILL.md"] = conformant_skill_md(name, registry[name], raw)
    return SkillCatalog(files)


class SkillCatalogCache:
    """Thread-safe, TTL-bounded cache over a concurrently assembled catalog."""

    def __init__(
        self,
        registry: Mapping[str, str],
        loader: Callable[[str], tuple[str | None, object]],
        *,
        ttl: float = CATALOG_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        max_workers: int = MAX_FETCH_WORKERS,
    ) -> None:
        self._registry = registry
        self._loader = loader
        self._ttl = ttl
        self._clock = clock
        self._max_workers = max_workers
        self._catalog: SkillCatalog | None = None
        self._expires_at = 0.0
        self._lock = threading.Lock()

    def get(self) -> SkillCatalog:
        now = self._clock()
        with self._lock:
            if self._catalog is not None and now < self._expires_at:
                return self._catalog
            catalog = build_catalog(self._registry, self._loader, max_workers=self._max_workers)
            self._catalog = catalog
            self._expires_at = self._clock() + self._ttl
            return catalog

    def clear(self) -> None:
        with self._lock:
            self._catalog = None
            self._expires_at = 0.0


def build_skills_extension(
    registry: Mapping[str, str],
    loader: Callable[[str], tuple[str | None, object]],
    *,
    ttl: float = CATALOG_TTL_SECONDS,
) -> Skills:
    """The Skills extension provider, serving the TTL-cached skill catalog."""
    cache = SkillCatalogCache(registry, loader, ttl=ttl)

    async def _get_catalog(_ctx) -> SkillCatalog:
        return await asyncio.to_thread(cache.get)

    return Skills(get_catalog=_get_catalog)
