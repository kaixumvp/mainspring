"""四形态 Skill：prompt / function / flow / agent，注册后交给 Agent 调用。

要点：
- Skill 是 kind="skill" 的插件，用 `SkillManager.build(record)` 从持久化 record 构建。
- flow/agent 需要宿主在 `SkillManager` 构造时注入 `run_flow` / `run_subagent` 回调。
- LLM 看到的函数名带 `skill_` 前缀，避免与 tool 撞名。
运行：``python example/skills_example.py``
"""

import asyncio

from _shared import ScriptedLLM, finish, tool_call

from mainspring import AgentDefinition, AgentRuntime, RunContext, RuntimeDeps
from mainspring.plugins.registry import PluginRegistry
from mainspring.ports import DelegationRequest, InvokeContext, SubagentResult
from mainspring.skills.manager import SkillManager


async def run_subagent(agent_ref: str, task: str, ctx) -> str:
    return f"[subagent:{agent_ref}] 完成：{task}"


async def run_structured_subagent(
    agent_ref: str,
    request: DelegationRequest,
    ctx: InvokeContext,
) -> SubagentResult:
    return SubagentResult(
        task_id=request.task_id,
        status="completed",
        output={"agent": agent_ref, "answer": request.goal},
        summary=f"{agent_ref} 已完成结构化委派",
        child_run_id="run_child_001",
        trace_id=ctx.trace_id,
    )


async def run_flow(graph_spec: dict, ctx, kwargs: dict) -> str:
    return f"[flow:{graph_spec.get('name')}] 输入={kwargs.get('topic')}"


RECORDS = [
    {
        "name": "summarize",
        "type": "prompt",
        "description": "用三句话总结话题",
        "manifest": {
            "parameters": {"type": "object", "properties": {"topic": {"type": "string"}}, "required": ["topic"]},
        },
        "body": {"template": "请用三句话总结：{{topic}}"},
    },
    {
        "name": "make_brief",
        "type": "function",
        "description": "为某话题和受众生成任务简报",
        "manifest": {
            "parameters": {
                "type": "object",
                "properties": {"topic": {"type": "string"}, "audience": {"type": "string"}},
                "required": ["topic", "audience"],
            },
        },
        "body": {"source": "def run(**kw):\n    return f\"主题:{kw['topic']};受众:{kw['audience']}\""},
    },
    {
        "name": "quarterly",
        "type": "flow",
        "description": "跑一个预定义的季度复盘流程",
        "manifest": {
            "parameters": {"type": "object", "properties": {"topic": {"type": "string"}}, "required": ["topic"]},
        },
        "body": {"graph_spec": {"name": "quarterly-review"}},
    },
    {
        "name": "delegate",
        "type": "agent",
        "description": "把任务委派给专家子 Agent",
        "manifest": {
            "parameters": {"type": "object", "properties": {"task": {"type": "string"}}, "required": ["task"]},
        },
        "body": {"agent_ref": "research-specialist"},
    },
]


async def main() -> None:
    manager = SkillManager(
        run_subagent=run_subagent,
        run_structured_subagent=run_structured_subagent,
        run_flow=run_flow,
    )
    registry = PluginRegistry()
    for record in RECORDS:
        registry.register(manager.build(record))

    # 1. 直接调用：不经过 Agent，逐个演示四种形态
    ctx = InvokeContext(run_id="skills-demo")
    print("== 直接调用四种 Skill ==")
    for name, args in [
        ("skill_summarize", {"topic": "季度复盘"}),
        ("skill_make_brief", {"topic": "季度复盘", "audience": "产品团队"}),
        ("skill_quarterly", {"topic": "季度复盘"}),
        (
            "skill_delegate",
            {
                "request": {
                    "task_id": "task_structured_001",
                    "goal": "分析用户反馈",
                    "inputs": {"source": "客服工单"},
                }
            },
        ),
    ]:
        print(f"- {name}: {await registry.invoke(name, ctx, **args)}")

    # 2. 交给 Agent：LLM 选择 skill_make_brief
    llm = ScriptedLLM([
        tool_call("skill_make_brief", {"topic": "季度复盘", "audience": "产品团队"}),
        finish("简报已生成。"),
    ])
    definition = AgentDefinition(model="mock-model", system_prompt="你是项目助理", plugins=registry.all())
    deps = RuntimeDeps(llm=llm)
    result = await AgentRuntime().run(
        definition, "为产品团队生成季度复盘简报", RunContext(run_id="demo"), deps
    )
    print("\n== Agent 运行 ==")
    print("result:", result.result, "| steps:", [s.node for s in result.steps])


if __name__ == "__main__":
    asyncio.run(main())
