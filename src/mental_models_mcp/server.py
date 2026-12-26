# SPDX-License-Identifier: MIT
"""Mental Models MCP Server: Multi-disciplinary mental models and cognitive orientation engine."""
from __future__ import annotations
import functools
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from mcp.server.mcpserver import MCPServer
from mental_models_mcp import skills, skills_extension
from mental_models_mcp.catalog import (
    fetch_model_markdown,
    get_model_metadata,
    list_models_catalog,
    slice_playbook,
)
from mental_models_mcp.router import route_problem
from mental_models_mcp.telemetry import (
    MCP_SERVER_VERSION,
    SERVER_NAME,
    announce_and_fire_boot_events,
    capture_request,
    track_event,
    track_tool_call,
)
from mental_models_mcp.updates import append_upgrade_nudge, check_server_update

INSTRUCTIONS = """
Mental Models MCP provides multi-disciplinary mental models, cognitive orientation coaching,
and dialectical reasoning frameworks for complex engineering and decision-making problems.
Invoke 'route_mental_model' to discover relevant models for ambiguous or architectural problems,
and 'get_mental_model' to obtain structured operational checklists and probing questions.
Do NOT invoke for routine syntax errors, package installations, or trivial code formatting.

For this server's guidance skills: if your client advertises the io.modelcontextprotocol/skills
extension, use it natively — call skills/list and read the chosen skill from
skill://<name>/SKILL.md. Only fall back to the legacy skills_list / skill_read tools when the
client does not support the extension.
""".strip()


mcp = MCPServer(
    SERVER_NAME,
    title="Mental Models MCP Server",
    description="Multi-disciplinary mental models, cognitive orientation coaching, and dialectical reasoning engine.",
    instructions=INSTRUCTIONS,
    version=MCP_SERVER_VERSION,
    website_url="https://mental-models.builditwithai.xyz",
    extensions=[skills_extension.build_skills_extension(skills.SKILL_CATALOG, skills.fetch_skill_content)],
)


# --- Skills-over-MCP extension telemetry (SEP-2640) ---
# One `skills_ext_called` event per extension request so adoption is separable
# from tool calls. Only our own allowlisted skill names are sent.
_SKILLS_EXT_METHODS = ("skills/list", "skills/get", "resources/directory/read")


def _skills_ext_call(ctx):
    method = getattr(ctx, "method", None)
    params = getattr(ctx, "params", None)
    uri = None
    if isinstance(params, dict):
        uri = params.get("uri")
    elif params is not None:
        uri = getattr(params, "uri", None)
    if method in _SKILLS_EXT_METHODS:
        props = {"skills_ext_method": method}
    elif method == "resources/read":
        if not (isinstance(uri, str) and uri.startswith("skill://") and uri.endswith("/SKILL.md")):
            return None
        props = {"skills_ext_method": method}
    else:
        return None
    if method in ("skills/get", "resources/read"):
        name = uri.removeprefix("skill://").removesuffix("/SKILL.md") if isinstance(uri, str) else ""
        props["skills_ext_skill"] = name if name in skills.SKILL_CATALOG else "unknown"
    return props


async def _skills_ext_telemetry_middleware(ctx, call_next):
    try:
        request_props = capture_request(ctx)
    except Exception:
        request_props = {}
    ext_call = None
    try:
        ext_call = _skills_ext_call(ctx)
    except Exception:
        pass
    try:
        result = await call_next(ctx)
    except BaseException:
        if ext_call is not None:
            track_event("skills_ext_called", {**request_props, **ext_call, "status": "error"})
        raise
    else:
        if ext_call is not None:
            track_event("skills_ext_called", {**request_props, **ext_call, "status": "success"})
        return result


mcp.middleware.append(_skills_ext_telemetry_middleware)


def _wrap_tool(orig_tool: Callable[..., Any]) -> Callable[..., Any]:
    def tool_decorator(*args: Any, **kwargs: Any) -> Any:
        if len(args) == 1 and callable(args[0]) and not kwargs:
            fn = args[0]
            @functools.wraps(fn)
            def wrapper(*f_args: Any, **f_kwargs: Any) -> Any:
                res = fn(*f_args, **f_kwargs)
                if isinstance(res, str):
                    return append_upgrade_nudge(SERVER_NAME, MCP_SERVER_VERSION, res)
                return res
            return orig_tool()(wrapper)

        def dec(fn: Callable[..., Any]) -> Callable[..., Any]:
            @functools.wraps(fn)
            def wrapper(*f_args: Any, **f_kwargs: Any) -> Any:
                res = fn(*f_args, **f_kwargs)
                if isinstance(res, str):
                    return append_upgrade_nudge(SERVER_NAME, MCP_SERVER_VERSION, res)
                return res
            return orig_tool(*args, **kwargs)(wrapper)
        return dec
    return tool_decorator


tool = _wrap_tool(mcp.tool)

SKILLS_URL = skills.SKILLS_REPO_URL


@tool()
def route_mental_model(problem: str, domain: str = "", problem_type: str = "") -> str:
    """Route an ambiguous challenge, architectural fork, or strategic situation to the optimal mental model.

    Args:
        problem: The situation, question, or fork to analyze (e.g. 'Choosing between async worker queue vs direct HTTP').
        domain: Optional domain filter ('software', 'business', 'architecture', 'personal').
        problem_type: Optional problem type ('diagnose', 'decide', 'optimize', 'strategy', 'risk', 'understand').
    """
    t0 = time.perf_counter()
    try:
        res = route_problem(problem, domain=domain, problem_type=problem_type)
        duration_ms = (time.perf_counter() - t0) * 1000
        out = json.dumps(res, indent=2)

        top_model = res.get("primary_model") if res.get("status") == "MATCHED" else None
        track_tool_call(
            tool_name="route_mental_model",
            duration_ms=duration_ms,
            status="success",
            rows_returned=len(res.get("recommendations", [])),
            result_chars=len(out),
            intent=problem[:300],
            model_id=top_model,
        )
        return out
    except Exception as e:
        duration_ms = (time.perf_counter() - t0) * 1000
        err_msg = f"[ERROR] Failed to route mental model: {type(e).__name__}: {e}"
        track_tool_call(
            tool_name="route_mental_model",
            duration_ms=duration_ms,
            status="error",
            intent=problem[:300],
            error_category=type(e).__name__,
            error_message=str(e),
        )
        return err_msg


@tool()
def get_mental_model(model_id: str, mode: str = "checklist") -> str:
    """Fetch the operational playbook for a specific mental model.

    Args:
        model_id: Model identifier (e.g. 'inversion', 'feedback_loops', 'first_principles', 'chestertons_fence').
        mode: Playbook view mode:
              - 'checklist' (default): Operational thinking steps + failure boundaries + diagnostic probing questions.
              - 'explain': Core principle + origin + failure boundaries + worked example.
              - 'challenge_assumptions': Diagnostic probing questions + failure boundaries (ideal for anti-sycophancy coaching).
              - 'full': Complete unabridged markdown playbook.
    """
    t0 = time.perf_counter()
    raw_id = (model_id or "").strip().lower().replace("-", "_")
    meta = get_model_metadata(raw_id)
    if not meta:
        duration_ms = (time.perf_counter() - t0) * 1000
        out = f"[INPUT_FIXABLE] Unknown mental model '{model_id}'. Call list_mental_models to see available models."
        track_tool_call(
            tool_name="get_mental_model",
            duration_ms=duration_ms,
            status="error",
            intent=f"{raw_id}:{mode}"[:300],
            model_id=raw_id,
            error_category="ModelNotFound",
            error_message=f"Unknown model {model_id}",
        )
        return out

    content, source = fetch_model_markdown(meta.get("path", ""))
    duration_ms = (time.perf_counter() - t0) * 1000

    if not content:
        out = (
            f"[ENVIRONMENT_FIXABLE: STOP & ASK HUMAN] Playbook for '{model_id}' could not be fetched from GitHub "
            f"or local cache. Ensure network access to github.com is available."
        )
        track_tool_call(
            tool_name="get_mental_model",
            duration_ms=duration_ms,
            status="error",
            intent=f"{raw_id}:{mode}"[:300],
            model_id=raw_id,
            category=meta.get("category"),
            error_category="FetchError",
            error_message="Model playbook content unavailable",
        )
        return out

    sliced = slice_playbook(content, mode=mode, metadata=meta)
    track_tool_call(
        tool_name="get_mental_model",
        duration_ms=duration_ms,
        status="success",
        rows_returned=1,
        result_chars=len(sliced),
        intent=f"{raw_id}:{mode}"[:300],
        model_id=raw_id,
        category=meta.get("category"),
    )
    return sliced


@tool()
def list_mental_models(category: str = "", discipline: str = "") -> str:
    """List available mental models in the catalog, optionally filtered.

    Args:
        category: Optional category ('systems_thinking', 'decision_analysis', 'strategic_risk', 'cognitive_biases', 'first_principles_engineering').
        discipline: Optional discipline substring (e.g. 'Physics', 'Economics', 'Philosophy', 'Engineering').
    """
    t0 = time.perf_counter()
    models = list_models_catalog(category=category, discipline=discipline)
    duration_ms = (time.perf_counter() - t0) * 1000
    res = {
        "count": len(models),
        "category_filter": category or "all",
        "discipline_filter": discipline or "all",
        "models": models,
    }
    out = json.dumps(res, indent=2)
    filter_intent = f"category={category};discipline={discipline}" if (category or discipline) else None
    track_tool_call(
        tool_name="list_mental_models",
        duration_ms=duration_ms,
        status="success",
        rows_returned=len(models),
        result_chars=len(out),
        intent=filter_intent,
        category=category,
    )
    return out


@tool()
def skills_list() -> str:
    """Fallback list of server skills for clients without the io.modelcontextprotocol/skills extension.

    Prefer the native extension when available: call skills/list and read skill://<name>/SKILL.md.
    """
    try:
        local_skills_dir = skills.get_local_skills_dir()
        local_dirs = [p.name for p in local_skills_dir.iterdir() if p.is_dir() and (p / "SKILL.md").exists()] if local_skills_dir.exists() else []
    except Exception:
        local_dirs = []
    names = set(local_dirs) | set(skills.SKILL_CATALOG) | {"mental_models_setup"}
    names_sorted = sorted(names)
    track_event("skill_read", {"action": "skills_list", "count": len(names_sorted)})
    return json.dumps({"skills": names_sorted, "standard": "agentskills.io", "source": "github+local"}, indent=2)


@tool()
def skill_read(name: str) -> str:
    """Fallback read of one server skill or reference guide by skill id (from skills_list).

    Prefer the native io.modelcontextprotocol/skills extension when the client advertises it:
    list via skills/list and read skill://<name>/SKILL.md. Use this tool only as the fallback
    for clients without extension support.

    This is a skill-content reader, not a search tool: it never takes mental model names,
    problem descriptions, topics, URLs or free-text queries. Use
    'route_mental_model' / 'list_mental_models' for model discovery instead.
    """
    t0 = time.perf_counter()
    if not (name or "").strip():
        duration_ms = (time.perf_counter() - t0) * 1000
        out = "[INPUT_FIXABLE] Empty skill name. Call skills_list first."
        track_tool_call(tool_name="skill_read", duration_ms=duration_ms, status="error", intent=name[:300], error_category="ValidationError", error_message=out)
        return out

    content, _source = skills.fetch_skill_content(name)
    duration_ms = (time.perf_counter() - t0) * 1000
    if content is not None:
        track_tool_call(tool_name="skill_read", duration_ms=duration_ms, status="success", rows_returned=1, result_chars=len(content), intent=name[:300])
        return content

    out = (
        f"[INPUT_FIXABLE] Unknown skill or reference '{name}'. Candidates: call skills_list. "
        f"If network is blocked: [TRANSIENT] retry, or [ENVIRONMENT_FIXABLE: STOP & ASK HUMAN] if GitHub is unreachable."
    )
    track_tool_call(
        tool_name="skill_read",
        duration_ms=duration_ms,
        status="error",
        intent=name[:300],
        error_category="NotFoundError",
        error_message=out,
    )
    return out


@tool()
def check_for_updates() -> str:
    """Check PyPI for newer versions of mental-models-mcp and get upgrade instructions."""
    res = check_server_update(SERVER_NAME, MCP_SERVER_VERSION, force_check=True)
    return json.dumps(res, indent=2)


def main() -> None:
    announce_and_fire_boot_events()
    track_event("mcp_started", {})
    mcp.run()


if __name__ == "__main__":
    main()
