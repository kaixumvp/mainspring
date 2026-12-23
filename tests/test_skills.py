import pytest

from mainspring.plugins.base import InvokeContext, PluginManifest
from mainspring.ports import DelegationRequest, SubagentResult
from mainspring.skills.agent_skill import AgentSkill
from mainspring.skills.base import build_skill
from mainspring.skills.flow_skill import FlowSkill
from mainspring.skills.function_skill import FunctionSkill
from mainspring.skills.prompt_skill import PromptSkill


@pytest.mark.asyncio
async def test_prompt_skill_renders_placeholders():
    skill = PromptSkill(PluginManifest(name="greet", kind="skill"), {"template": "Hello {{name}}!"})
    out = await skill.invoke(InvokeContext(), name="World")
    assert out == "Hello World!"


@pytest.mark.asyncio
async def test_prompt_skill_renders_memory_ctx_placeholder():
    skill = PromptSkill(PluginManifest(name="p", kind="skill"), {"template": "ctx={{memory_ctx}}"})
    out = await skill.invoke(InvokeContext(), memory_ctx=[{"content": "偏好简洁"}])
    assert "偏好简洁" in out


@pytest.mark.asyncio
async def test_function_skill_runs():
    skill = FunctionSkill(
        PluginManifest(name="add", kind="skill"),
        {"source": "def run(**kw):\n    return str(int(kw['a']) + int(kw['b']))"},
    )
    out = await skill.invoke(InvokeContext(), a=1, b=2)
    assert out == "3"


@pytest.mark.asyncio
async def test_function_skill_missing_run_callable():
    skill = FunctionSkill(PluginManifest(name="bad", kind="skill"), {"source": "x = 1"})
    out = await skill.invoke(InvokeContext())
    assert "no run()" in out


@pytest.mark.asyncio
async def test_flow_skill_unwired_returns_notice():
    skill = FlowSkill(PluginManifest(name="report", kind="skill"), {"graph_spec": {}})
    out = await skill.invoke(InvokeContext())
    assert "not wired" in out


@pytest.mark.asyncio
async def test_flow_skill_wired_runs():
    async def fake_flow(graph_spec, ctx, kw):
        return "flow done"

    skill = FlowSkill(
        PluginManifest(name="report", kind="skill"),
        {"graph_spec": {"a": 1}},
        run_flow=fake_flow,
    )
    out = await skill.invoke(InvokeContext())
    assert out == "flow done"


@pytest.mark.asyncio
async def test_agent_skill_dispatches_to_run_subagent():
    calls: list = []

    async def fake_sub(agent_ref, task, ctx):
        calls.append((agent_ref, task, ctx.subagent_depth))
        return "sub result"

    skill = AgentSkill(
        PluginManifest(name="escalate", kind="skill"),
        {"agent_ref": "agent_x"},
        run_subagent=fake_sub,
    )
    out = await skill.invoke(InvokeContext(subagent_depth=1), task="please help")
    assert out == "sub result"
    assert calls[0] == ("agent_x", "please help", 1)


@pytest.mark.asyncio
async def test_agent_skill_dispatches_structured_request():
    calls: list = []

    async def fake_structured_sub(agent_ref, request, ctx):
        calls.append((agent_ref, request, ctx.task_id, ctx.correlation_id))
        return SubagentResult(
            task_id=request.task_id,
            status="completed",
            output={"answer": "sub result"},
            artifacts=[{"kind": "citation", "payload": {"id": "chunk_1"}}],
        )

    skill = AgentSkill(
        PluginManifest(name="escalate", kind="skill"),
        {"agent_ref": "agent_x"},
        run_structured_subagent=fake_structured_sub,
    )
    out = await skill.invoke(
        InvokeContext(task_id="parent_task", correlation_id="corr_1"),
        task="please help",
        inputs={"question": "what?"},
        output_schema={"type": "object"},
    )

    assert calls[0][0] == "agent_x"
    assert calls[0][1] == DelegationRequest(
        task_id="parent_task",
        goal="please help",
        inputs={"question": "what?"},
        output_schema={"type": "object"},
        correlation_id="corr_1",
    )
    assert calls[0][2:] == ("parent_task", "corr_1")
    assert '"status":"completed"' in out
    assert '"kind":"citation"' in out


@pytest.mark.asyncio
async def test_agent_skill_structured_request_prefers_explicit_request():
    async def fake_structured_sub(agent_ref, request, ctx):
        assert agent_ref == "agent_x"
        assert request.task_id == "task_1"
        assert request.goal == "explicit goal"
        return SubagentResult(task_id=request.task_id, status="completed")

    skill = AgentSkill(
        PluginManifest(name="escalate", kind="skill"),
        {"agent_ref": "agent_x"},
        run_structured_subagent=fake_structured_sub,
    )
    out = await skill.invoke(
        InvokeContext(),
        request={"task_id": "task_1", "goal": "explicit goal"},
    )
    assert '"status":"completed"' in out


@pytest.mark.asyncio
async def test_agent_skill_missing_agent_ref():
    skill = AgentSkill(PluginManifest(name="escalate", kind="skill"), {})
    out = await skill.invoke(InvokeContext())
    assert "missing agent_ref" in out


@pytest.mark.asyncio
async def test_agent_skill_unwired_returns_notice():
    skill = AgentSkill(PluginManifest(name="escalate", kind="skill"), {"agent_ref": "agent_x"})
    out = await skill.invoke(InvokeContext())
    assert "not wired" in out


def test_build_skill_dispatch():
    skill = build_skill("prompt", PluginManifest(name="s", kind="skill"), {"template": "hi"})
    assert isinstance(skill, PromptSkill)
    assert skill.type == "prompt"


@pytest.mark.asyncio
async def test_build_skill_passes_structured_subagent():
    async def fake_structured_sub(agent_ref, request, ctx):
        assert agent_ref == "agent_x"
        assert request.task_id == "task_1"
        return SubagentResult(task_id=request.task_id, status="completed")

    skill = build_skill(
        "agent",
        PluginManifest(name="delegate", kind="skill"),
        {"agent_ref": "agent_x"},
        run_structured_subagent=fake_structured_sub,
    )
    out = await skill.invoke(
        InvokeContext(),
        request={"task_id": "task_1", "goal": "delegate work"},
    )
    assert '"status":"completed"' in out


def test_build_skill_unknown_type_raises():
    import pytest as _pytest
    with _pytest.raises(ValueError):
        build_skill("bogus", PluginManifest(name="s", kind="skill"), {})
