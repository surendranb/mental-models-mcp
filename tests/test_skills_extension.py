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
