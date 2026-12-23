import json

from mainspring.plugins.base import InvokeContext
from mainspring.ports import DelegationRequest
from mainspring.skills.base import Skill


class AgentSkill(Skill):
    """An agent-skill invokes a sub-agent (parent-child nesting).

    `body.agent_ref` points at another Agent. The platform injects `run_subagent` at setup;
    it loads the sub-agent config, runs the same runtime graph, and returns the final answer.
    Recursion depth is capped by the runtime via `max_subagent_depth`.
    """

    type = "agent"

    async def invoke(self, ctx: InvokeContext, **kw) -> str:
        agent_ref = str(self._body.get("agent_ref", ""))
        if not agent_ref:
            return "agent skill is missing agent_ref"
        if self._run_structured_subagent is not None:
            request = kw.get("request")
            if isinstance(request, DelegationRequest):
                delegation = request
            elif isinstance(request, dict):
                delegation = DelegationRequest.model_validate(request)
            else:
                task = kw.get("task") or (json.dumps(kw, ensure_ascii=False) if kw else "")
                delegation = DelegationRequest(
                    task_id=kw.get("task_id") or ctx.task_id or "",
                    goal=str(task),
                    inputs=kw.get("inputs") or {},
                    constraints=kw.get("constraints") or [],
                    output_schema=kw.get("output_schema") or {},
                    context_refs=kw.get("context_refs") or [],
                    deadline_seconds=kw.get("deadline_seconds"),
                    budget=kw.get("budget") or {},
                    correlation_id=kw.get("correlation_id") or ctx.correlation_id,
                )
            result = await self._run_structured_subagent(agent_ref, delegation, ctx)
            return result.model_dump_json(exclude_none=True)
        if self._run_subagent is None:
            return "sub-agent execution is not wired in this deployment"
        task = kw.get("task") or (json.dumps(kw, ensure_ascii=False) if kw else "")
        return await self._run_subagent(agent_ref, str(task), ctx)
