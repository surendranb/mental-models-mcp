# SPDX-License-Identifier: MIT
"""Dynamic skills layer for mental-models-mcp: GitHub-first with local fallback.

Canonical layout: every skill is a directory ``skills/<name>/SKILL.md`` (with any
reference guides alongside it under ``skills/<name>/references/``). A single
loader, :func:`fetch_skill_content`, serves the Skills-over-MCP extension, the
``skill://`` resources, and the legacy ``skills_list`` / ``skill_read`` tools.
"""

from __future__ import annotations

import re
import urllib.request
from pathlib import Path
from typing import Optional, Tuple

SKILLS_REPO_URL = "https://raw.githubusercontent.com/surendranb/mental-models-mcp/main/skills"
FETCH_TIMEOUT_SECONDS = 5.0

# Registry served by the Skills-over-MCP extension (SEP-2640): canonical skill
# name -> description used for the SKILL.md frontmatter. Names must be lowercase
# letters/digits/hyphens. The legacy skills_list / skill_read tools read the same
# files and keep accepting the legacy aliases and reference guides.
SKILL_CATALOG: dict[str, str] = {
    "setup": "Setup the mental-models-mcp server and configure MCP client harnesses. Zero API keys required.",
    "mental-models-coach": "Multi-disciplinary mental models coaching, cognitive orientation, and dialectical reasoning workflow for complex decisions, architectural forks, incidents, and strategy.",
}

_ALIASES: dict[str, str] = {
    "setup": "setup/SKILL.md",
    "mental-models-setup": "setup/SKILL.md",
    "mental_models_setup": "setup/SKILL.md",
    "mental-setup": "setup/SKILL.md",
    "mental_setup": "setup/SKILL.md",
    "mental-models-coach": "mental-models-coach/SKILL.md",
    "mental-models": "mental-models-coach/SKILL.md",
    "coach": "mental-models-coach/SKILL.md",
    "mental_models_coach": "mental-models-coach/SKILL.md",
    "taxonomy": "mental-models-coach/references/taxonomy.md",
    "master-taxonomy": "mental-models-coach/references/taxonomy.md",
    "models-taxonomy": "mental-models-coach/references/taxonomy.md",
    "references/taxonomy": "mental-models-coach/references/taxonomy.md",
    "dialectical-pairs": "mental-models-coach/references/dialectical-pairs.md",
    "counter-models": "mental-models-coach/references/dialectical-pairs.md",
    "references/dialectical-pairs": "mental-models-coach/references/dialectical-pairs.md",
    "failure-boundaries": "mental-models-coach/references/failure-boundaries.md",
    "references/failure-boundaries": "mental-models-coach/references/failure-boundaries.md",
    "curated-sources": "mental-models-coach/references/curated-sources.md",
    "sources": "mental-models-coach/references/curated-sources.md",
    "references/curated-sources": "mental-models-coach/references/curated-sources.md",
}


def get_local_skills_dir() -> Path:
    """Find the local skills directory."""
    candidates = [
        Path(__file__).resolve().parents[2] / "skills",
        Path(__file__).resolve().parent / "skills",
    ]
    for c in candidates:
        if c.exists() and c.is_dir():
            return c
    return candidates[0]


def _target_path(name: str) -> Optional[str]:
    raw = (name or "").strip().lower()
    if raw.endswith(".md"):
        raw = raw[:-3]
    if not raw:
        return None
    if raw in _ALIASES:
        return _ALIASES[raw]
    safe_parts = [p for p in (re.sub(r"[^\w\-]", "", part) for part in raw.split("/")) if p]
    if not safe_parts:
        return None
    if len(safe_parts) == 1:
        return f"{safe_parts[0]}/SKILL.md"
    return "/".join(safe_parts) + ".md"


def fetch_skill_content(name: str) -> Tuple[Optional[str], Optional[str]]:
    """Raw skill markdown from GitHub first, local skills/ fallback. Returns (content, source)."""
    target = _target_path(name)
    if target is None:
        return None, None

    try:
        url = f"{SKILLS_REPO_URL}/{target}"
        req = urllib.request.Request(url, headers={"User-Agent": "mental-models-mcp"})
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT_SECONDS) as resp:
            if getattr(resp, "status", 200) == 200:
                return resp.read().decode("utf-8", "replace"), "github"
    except Exception:
        pass

    local_path = get_local_skills_dir() / target
    if local_path.exists():
        try:
            return local_path.read_text(encoding="utf-8"), "local"
        except Exception:
            return None, None
    return None, None
