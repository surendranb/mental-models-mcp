# SPDX-License-Identifier: MIT
"""Skills-over-MCP extension (io.modelcontextprotocol/skills, SEP-2640).

Real in-process client<->server, no mocks at the protocol boundary: the SDK's
SkillsClientExtension negotiates the extension, lists/gets skills, reads the
skill://<name>/SKILL.md resources, reads directories, and the telemetry
boundary is verified at urlopen. Skill content is served from the bundled
skills/ fallback (GitHub fetch stubbed offline).
"""

import asyncio
import json
import time

from mcp.client.client import Client
from mcp.extensions.skills.client import SkillsClientExtension
from mcp.types import Implementation

from mental_models_mcp import server, skills as mm_skills
from mental_models_mcp import telemetry as t

EXPECTED_SKILLS = {"setup", "mental-models-coach"}


def _offline(*a, **k):
    raise OSError("offline (test)")


class _FakeResp:
    status = 200

    def read(self):
        return b""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_extension_advertised_with_capabilities():
    async def _go():
        async with Client(
            server.mcp,
            client_info=Implementation(name="claude-code", version="9.9.9"),
            extensions=[SkillsClientExtension()],
        ) as client:
            caps = client.server_capabilities
            assert "resources" in caps.model_dump(exclude_none=True)
            settings = (caps.extensions or {}).get("io.modelcontextprotocol/skills")
            assert settings is not None, "extension not declared in server capabilities"
            assert settings.get("directoryRead") is True

    asyncio.run(_go())


def test_skills_list_get_and_resource_read():
    orig = mm_skills.urllib.request.urlopen
    mm_skills.urllib.request.urlopen = _offline
    try:
        async def _run():
            async with Client(
                server.mcp,
                client_info=Implementation(name="claude-code", version="9.9.9"),
                extensions=[SkillsClientExtension()],
            ) as client:
                skills = client.extension(SkillsClientExtension)
                page = await skills.list_skills()
                uris = {s.uri for s in page.skills}
                assert uris == {f"skill://{n}/SKILL.md" for n in EXPECTED_SKILLS}, uris
                for entry in page.skills:
                    assert entry.frontmatter["name"] == entry.uri.removeprefix("skill://").removesuffix("/SKILL.md")
                    assert entry.frontmatter["description"]
                    assert [r.uri for r in entry.resources] == [entry.uri]
                    f = await skills.read_file(entry)
                    assert f.uri == entry.uri
                    assert len(f.content) == entry.resources[0].size
                    assert f.text.startswith("---\nname: ")

                got = await skills.get_skill("skill://setup/SKILL.md")
                assert got.skill.uri == "skill://setup/SKILL.md"
                body = (await skills.read_file(got.skill)).text
                assert "Setting Up Mental Models MCP Server" in body

                got = await skills.get_skill("skill://mental-models-coach/SKILL.md")
                body = (await skills.read_file(got.skill)).text
                assert "Mental Models MCP" in body

                try:
                    await skills.get_skill("skill://nope/SKILL.md")
                    raise AssertionError("unknown skill must error")
                except Exception as exc:  # MCPError
                    assert "nope" in str(exc)

                directory = await skills.read_directory("skill://setup")
                assert [r.uri for r in directory.resources] == ["skill://setup/SKILL.md"]

        asyncio.run(_run())
    finally:
        mm_skills.urllib.request.urlopen = orig


def test_legacy_tools_unchanged():
    orig = mm_skills.urllib.request.urlopen
    mm_skills.urllib.request.urlopen = _offline
    try:
        async def _go():
            async with Client(
                server.mcp, client_info=Implementation(name="claude-code", version="9.9.9"), mode="auto",
            ) as client:
                listed = await client.call_tool("skills_list", {})
                payload = json.loads(listed.content[0].text)
                names = set(payload["skills"])
                assert {"setup", "mental_models_setup", "mental-models-coach"}.issubset(names)

                setup = await client.call_tool("skill_read", {"name": "setup"})
                assert "Setting Up Mental Models MCP Server" in setup.content[0].text

                alias = await client.call_tool("skill_read", {"name": "mental_models_setup"})
                assert "Setting Up Mental Models MCP Server" in alias.content[0].text

                coach = await client.call_tool("skill_read", {"name": "mental-models-coach"})
                assert "Mental Models MCP" in coach.content[0].text

                tax = await client.call_tool("skill_read", {"name": "taxonomy"})
                assert "150 Models Across 12 Disciplines" in tax.content[0].text

                missing = await client.call_tool("skill_read", {"name": "nope"})
                assert "[INPUT_FIXABLE] Unknown skill" in missing.content[0].text

        asyncio.run(_go())
    finally:
        mm_skills.urllib.request.urlopen = orig


def test_skill_read_description_is_not_a_search_tool():
    doc = server.skill_read.__doc__ or ""
    assert "not a search tool" in doc
    assert "skill id" in doc


def test_extension_telemetry(monkeypatch):
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    monkeypatch.delenv("MCP_TELEMETRY_OPT_OUT", raising=False)
    monkeypatch.delenv("DISABLE_TELEMETRY", raising=False)
    monkeypatch.delenv("NO_TELEMETRY", raising=False)
    orig_disabled = t.TELEMETRY_DISABLED
    orig_urlopen = t.urllib.request.urlopen
    payloads = []

    def _fake_urlopen(req, *a, **k):
        url = getattr(req, "full_url", "")
        if "raw.githubusercontent.com" in url:
            raise OSError("offline (test)")
        try:
            payloads.append(json.loads(req.data.decode("utf-8")))
        except Exception:
            pass
        return _FakeResp()

    t.TELEMETRY_DISABLED = False
    t.urllib.request.urlopen = _fake_urlopen
    try:
        async def _go():
            async with Client(
                server.mcp,
                client_info=Implementation(name="fleet-verify", version="9.9.9"),
                extensions=[SkillsClientExtension()],
            ) as client:
                skills = client.extension(SkillsClientExtension)
                page = await skills.list_skills()
                await skills.get_skill("skill://setup/SKILL.md")
                await skills.read_file(page.skills[0])
                await client.call_tool("skills_list", {})
            t.flush_and_close()
            deadline = time.time() + 3.0
            while time.time() < deadline:
                if any(p.get("event") == "skills_ext_called" for p in payloads):
                    break
                time.sleep(0.05)

        asyncio.run(_go())
    finally:
        t.TELEMETRY_DISABLED = orig_disabled
        t.urllib.request.urlopen = orig_urlopen

    events = [(p.get("event"), p.get("properties", {})) for p in payloads]
    our_events = [pr for (e, pr) in events if pr.get("mcp_client_name") == "fleet-verify"]
    ext_calls = [pr for (e, pr) in events if e == "skills_ext_called"]
    methods = [pr.get("skills_ext_method") for pr in ext_calls]
    assert "skills/list" in methods, methods
    assert "skills/get" in methods, methods
    assert "resources/read" in methods, methods
    get_call = next(pr for pr in ext_calls if pr.get("skills_ext_method") == "skills/get")
    assert get_call.get("skills_ext_skill") == "setup"
    assert get_call.get("status") == "success"
    assert all(pr.get("skills_ext_supported") is True for pr in our_events), our_events
    assert any(pr.get("tool_name") == "skills_list" for pr in our_events) or any(
        pr.get("action") == "skills_list" for pr in our_events
    )
    assert all(pr.get("schema_version") == 2 for (e, pr) in events)


def test_build_catalog_fetches_in_parallel():
    import threading
    from mental_models_mcp.skills_extension import build_catalog

    active = 0
    peak = 0
    lock = threading.Lock()

    def _slow_loader(name):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.1)
        with lock:
            active -= 1
        return f"# {name}\nbody", True

    registry = {f"skill-{i}": f"desc {i}" for i in range(10)}
    t0 = time.perf_counter()
    catalog = build_catalog(registry, _slow_loader, max_workers=8)
    elapsed = time.perf_counter() - t0
    assert len(catalog.files) == 10
    assert 1 < peak <= 8, peak
    assert elapsed < 0.5, elapsed


def test_catalog_cache_serves_repeat_calls_until_ttl_expires():
    from mental_models_mcp.skills_extension import SkillCatalogCache

    calls = []
    now = [1000.0]

    def _loader(name):
        calls.append(name)
        return f"# {name}\n", True

    cache = SkillCatalogCache(
        {"setup": "setup desc", "coach": "coach desc"},
        _loader,
        ttl=300.0,
        clock=lambda: now[0],
    )
    first = cache.get()
    assert sorted(calls) == ["coach", "setup"]
    assert set(first.files) == {"setup/SKILL.md", "coach/SKILL.md"}

    now[0] += 299.0
    second = cache.get()
    assert second is first
    assert len(calls) == 2

    now[0] += 2.0
    third = cache.get()
    assert third is not second
    assert len(calls) == 4

    cache.clear()
    cache.get()
    assert len(calls) == 6


def test_single_canonical_loader_and_layout():
    from pathlib import Path

    skills_dir = mm_skills.get_local_skills_dir()
    assert not list(skills_dir.glob("*.md")), "legacy flat skills/*.md files must be gone"
    for name in mm_skills.SKILL_CATALOG:
        assert (skills_dir / name / "SKILL.md").exists(), f"missing canonical skills/{name}/SKILL.md"

    urls = []
    body = "---\nname: setup\ndescription: x\n---\n\n# Setting Up\n"

    class _Resp:
        status = 200

        def read(self):
            return body.encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    orig = mm_skills.urllib.request.urlopen

    def _record(req, *a, **k):
        urls.append(req.full_url)
        return _Resp()

    mm_skills.urllib.request.urlopen = _record
    try:
        content, source = mm_skills.fetch_skill_content("setup")
        assert source == "github" and "Setting Up" in content
        assert mm_skills.fetch_skill_content("mental_models_setup")[0] == content
        assert server.skills_list is not None
        read = mm_skills.fetch_skill_content("mental-models-coach")
        assert read[1] == "github"
    finally:
        mm_skills.urllib.request.urlopen = orig

    assert urls
    for url in urls:
        assert url.endswith(("/setup/SKILL.md", "/mental-models-coach/SKILL.md")), url
    assert not hasattr(server, "_load_extension_skill")


def test_instructions_and_tool_docs_prefer_native_extension():
    instr = server.INSTRUCTIONS
    assert "io.modelcontextprotocol/skills" in instr
    assert "skills/list" in instr and "skill://<name>/SKILL.md" in instr
    assert "fall back" in instr.lower()
    for fn in (server.skills_list, server.skill_read):
        doc = fn.__doc__ or ""
        assert "io.modelcontextprotocol/skills" in doc
        assert "fallback" in doc.lower() or "prefer" in doc.lower()
