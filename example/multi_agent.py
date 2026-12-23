"""通用多 Agent：结构化委派 + 可选任务图调度。

这个示例完全离线运行，不需要模型、数据库或外部服务：
- StructuredSubagentRunner 演示结构化委派请求与结果。
- TaskGraphRuntime 演示并行前置任务、依赖映射和汇总。
运行：``python example/multi_agent.py``
"""

import asyncio

from mainspring import (
    AgentDefinition,
    AgentRuntime,
    RunContext,
    RuntimeDeps,
    TaskGraph,
    TaskGraphRuntime,
    TaskResult,
    TaskSpec,
)
from mainspring.ports import DelegationRequest, InvokeContext, SubagentResult
from mainspring.skills.manager import SkillManager

from _shared import ScriptedLLM, finish, tool_call


async def structured_subagent(
    agent_ref: str,
    request: DelegationRequest,
    ctx: InvokeContext,
) -> SubagentResult:
    """宿主侧实现：解析 Agent，并返回结构化结果。"""
    return SubagentResult(
        task_id=request.task_id,
        status="completed",
        output={
            "agent": agent_ref,
            "goal": request.goal,
            "answer": f"{agent_ref} 已完成：{request.goal}",
        },
        summary=f"{agent_ref} 已完成结构化委派",
        usage={"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
        child_run_id="run_child_001",
        trace_id=ctx.trace_id,
    )


async def structured_delegation_example() -> None:
    print("== 结构化子 Agent 委派 ==")
    manager = SkillManager(run_structured_subagent=structured_subagent)
    skill = manager.build(
        {
            "name": "delegate",
            "type": "agent",
            "description": "委派给专业 Agent",
            "manifest": {
                "parameters": {
                    "type": "object",
                    "properties": {"request": {"type": "object"}},
                    "required": ["request"],
                }
            },
            "body": {"agent_ref": "research-specialist"},
        }
    )

    result = await skill.invoke(
        InvokeContext(
            run_id="run_parent_001",
            task_id="task_001",
            correlation_id="corr_001",
            trace_id="trace_001",
        ),
        request={
            "task_id": "task_001",
            "goal": "分析客户反馈",
            "inputs": {"topic": "退款体验"},
            "output_schema": {
                "type": "object",
                "required": ["answer"],
            },
        },
    )
    print(result)


async def task_graph_example() -> None:
    print("\n== 并行任务图 ==")

    async def executor(task: TaskSpec, context: dict) -> TaskResult:
        if task.id == "research_a":
            return TaskResult(task_id=task.id, status="completed", output={"score": 82})
        if task.id == "research_b":
            return TaskResult(task_id=task.id, status="completed", output={"score": 91})
        if task.id == "compare":
            return TaskResult(
                task_id=task.id,
                status="completed",
                output={
                    "winner": "B" if context["score_b"] > context["score_a"] else "A",
                    "gap": context["score_b"] - context["score_a"],
                },
            )
        raise RuntimeError(f"unknown task: {task.id}")

    graph = TaskGraph(
        id="compare-research",
        max_concurrency=2,
        tasks=[
            TaskSpec(
                id="research_a",
                description="研究方案 A",
                executor={"kind": "agent", "ref": "research-a"},
                parallel_safe=True,
            ),
            TaskSpec(
                id="research_b",
                description="研究方案 B",
                executor={"kind": "agent", "ref": "research-b"},
                parallel_safe=True,
            ),
            TaskSpec(
                id="compare",
                description="比较两个方案",
                depends_on=["research_a", "research_b"],
                executor={"kind": "agent", "ref": "comparison"},
                input_mapping={
                    "score_a": "$.tasks.research_a.output.score",
                    "score_b": "$.tasks.research_b.output.score",
                },
            ),
        ],
        output_mapping={"comparison": "$.tasks.compare.output"},
    )

    result = await TaskGraphRuntime(executor).run(graph)
    print("status:", result.status)
    print("output:", result.output)
    print("tasks:", list(result.task_results))


async def agent_runtime_integration_example() -> None:
    """展示结构化委派也可通过现有 AgentRuntime 的 AgentSkill 调用。"""
    print("\n== AgentRuntime 集成 ==")
    manager = SkillManager(run_structured_subagent=structured_subagent)
    skill = manager.build(
        {
            "name": "delegate",
            "type": "agent",
            "description": "委派给专业 Agent",
            "manifest": {
                "parameters": {
                    "type": "object",
                    "properties": {"request": {"type": "object"}},
                    "required": ["request"],
                }
            },
            "body": {"agent_ref": "research-specialist"},
        }
    )

    llm = ScriptedLLM(
        [
            tool_call(
                "skill_delegate",
                {
                    "request": {
                        "task_id": "task_runtime_001",
                        "goal": "分析客户反馈",
                        "inputs": {"topic": "退款体验"},
                    }
                },
            ),
            finish("结构化委派已完成。"),
        ]
    )
    definition = AgentDefinition(
        model="mock-model",
        system_prompt="你是协调 Agent",
        plugins=[skill],
    )
    result = await AgentRuntime().run(
        definition,
        "把客户反馈交给专业 Agent",
        RunContext(run_id="run_parent_runtime", tenant_id="tenant_1", user_id="user_1"),
        RuntimeDeps(llm=llm),
    )
    print("result:", result.result)
    print("steps:", [step.node for step in result.steps])


async def main() -> None:
    await structured_delegation_example()
    await task_graph_example()
    await agent_runtime_integration_example()


if __name__ == "__main__":
    asyncio.run(main())
