"""Cross-layer ports shared by the agent framework and its host (business layer).

The framework depends ONLY on these protocols/types (plus its own modules); the business
layer implements them. This keeps the framework free of any import of the host's storage,
HTTP, or configuration.

V0.3 consolidates *all* framework↔host contracts here so that ``import mainspring.ports``
is the single place to read the ABI. Concrete implementations (LiteLLM gateway/embedder,
Redis working memory, …) stay in their own modules and re-export the protocol for
backward compatibility.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from enum import Enum
from typing import Any, Protocol

from pydantic import BaseModel, Field


# --------------------------------------------------------------------------- LLM
class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ToolCall(BaseModel):
    id: str = ""
    name: str
    arguments: dict = Field(default_factory=dict)


class LLMResponse(BaseModel):
    content: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    parsed: Any | None = None
    """Content validated against the requested `schema` (structured output), else None."""


class StructuredOutputError(RuntimeError):
    """LLM content failed to parse or validate against the requested `schema`."""


class LLMGateway(Protocol):
    """The LLM backend. A host may supply LiteLLM, a mock, or a multi-vendor router.

    ``schema`` requests structured output: the gateway hints the provider via its native
    ``response_format`` (best-effort) and guarantees the contract by validating the returned
    content against the Pydantic model, exposing the instance as ``LLMResponse.parsed``.
    """

    async def chat(
        self,
        messages: list[dict],
        model: str | None = None,
        tools: list[dict] | None = None,
        schema: type[BaseModel] | None = None,
    ) -> LLMResponse: ...


# --------------------------------------------------------------------------- streaming
class ToolCallDelta(BaseModel):
    """A fragment of one streamed tool call; `index` keys fragments across chunks."""

    index: int = 0
    id: str | None = None
    name: str | None = None
    arguments_delta: str = ""


class ChatChunk(BaseModel):
    """One normalized streaming chunk: content and/or tool-call deltas, final usage on the last chunk."""

    content_delta: str = ""
    tool_call_deltas: list[ToolCallDelta] = Field(default_factory=list)
    usage: Usage | None = None


class StreamingLLMGateway(Protocol):
    """Optional streaming extension of ``LLMGateway``.

    A gateway may implement both; the runtime streams only when ``chat_stream`` exists
    *and* an ``EventSink`` is injected, and falls back to ``chat()`` otherwise.
    """

    def chat_stream(
        self,
        messages: list[dict],
        model: str | None = None,
        tools: list[dict] | None = None,
    ) -> AsyncIterator[ChatChunk]: ...


# --------------------------------------------------------------------------- context
class ContextManager(Protocol):
    """Compacts the conversation history before each Decide call (long-run context governance).

    Implementations must be side-effect free and return a new list; the runtime replaces
    ``state["messages"]`` with the result, so dropped turns are permanently forgotten (this
    is what keeps hundred-step runs inside the model window). A summarizing implementation
    may capture its own ``LLMGateway`` at construction time.
    """

    def fit(self, messages: list[dict]) -> list[dict]: ...


class TokenEstimator(Protocol):
    """Estimates the input-token cost of a candidate request (messages + tool schemas).

    The framework default is a conservative character heuristic; hosts wanting provider
    accuracy inject a tokenizer-backed implementation (e.g. ``litellm.token_counter``).
    Estimates are advisory — the budget check reports them as estimates, never exact.
    """

    def estimate(self, messages: list[dict], tools: list[dict] | None = None) -> int: ...


# --------------------------------------------------------------------------- embedder
class Embedder(Protocol):
    """Text → vector, used by long-term memory for semantic recall."""

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


# --------------------------------------------------------------------------- plugin
def _default_json_schema() -> dict:
    return {"type": "object", "properties": {}, "required": []}


class PluginManifest(BaseModel):
    """Declarative metadata for a plugin: what it is, its parameters, and its required permission."""

    name: str
    resource_id: str | None = None
    version: str = "1"
    kind: str  # tool | skill | knowledge | model | memory | node
    description: str = ""
    parameters: dict = Field(default_factory=_default_json_schema)
    permission: str = "read"  # read | write | admin
    requires_approval: bool = False
    dependencies: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)

    @property
    def function_name(self) -> str:
        """OpenAI function-calling name. Tools keep their bare name; other kinds are
        namespaced so they never collide with a tool of the same name."""
        return self.name if self.kind == "tool" else f"{self.kind}_{self.name}"


class InvokeContext(BaseModel):
    """Cross-cutting context handed to every plugin invocation."""

    tenant_id: str = "default"
    user_id: str | None = None
    run_id: str | None = None
    trace_id: str | None = None
    session_id: str | None = None
    subagent_depth: int = 0
    task_id: str | None = None
    parent_task_id: str | None = None
    correlation_id: str | None = None


class Plugin(Protocol):
    """Unified plugin protocol. Tool/Skill/Knowledge/etc. all implement this."""

    kind: str
    manifest: PluginManifest

    async def invoke(self, ctx: InvokeContext, **kw: Any) -> Any: ...


# --------------------------------------------------------------------------- permission
class PermissionDecision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class Principal(BaseModel):
    user_id: str
    tenant_id: str
    roles: list[str] = Field(default_factory=list)
    is_admin: bool = False


class PermissionContext(BaseModel):
    permission_codes: set[str] = Field(default_factory=set)
    grant_keys: set[tuple[str, str, str]] = Field(default_factory=set)  # legacy: (resource_type, resource_id, effect)
    grant_actions: set[tuple[str, str, str, str]] = Field(default_factory=set)  # (resource_type, resource_id, action, effect)
    is_admin: bool = False


def check_permission(
    ctx: PermissionContext,
    action: str,
    resource_type: str,
    resource_id: str,
    resource_permission: str = "read",
    requires_approval: bool = False,
    approved: set[str] | None = None,
) -> PermissionDecision:
    """Pure authorization decision over a pre-loaded context (spec §10.3)."""
    if ctx.is_admin:
        return PermissionDecision.ALLOW
    if action == "execute" and "run:execute" not in ctx.permission_codes:
        return PermissionDecision.DENY
    resource_action_grants = {
        (grant_action, effect)
        for grant_type, grant_id, grant_action, effect in ctx.grant_actions
        if grant_type == resource_type and grant_id == resource_id
    }
    if (action, "deny") in resource_action_grants:
        return PermissionDecision.DENY
    if resource_action_grants:
        if (action, "allow") not in resource_action_grants:
            return PermissionDecision.DENY
    else:
        if (resource_type, resource_id, "deny") in ctx.grant_keys:
            return PermissionDecision.DENY
        if resource_permission != "read" and (resource_type, resource_id, "allow") not in ctx.grant_keys:
            return PermissionDecision.DENY
    if resource_permission == "read" and not requires_approval:
        return PermissionDecision.ALLOW
    if resource_permission == "admin" or requires_approval:
        approved = approved or set()
        if resource_id not in approved:
            return PermissionDecision.REQUIRE_APPROVAL
    return PermissionDecision.ALLOW


class PermissionChecker(Protocol):
    def check(
        self,
        ctx: PermissionContext,
        action: str,
        resource_type: str,
        resource_id: str,
        resource_permission: str = "read",
        requires_approval: bool = False,
        approved: set[str] | None = None,
    ) -> PermissionDecision: ...


def check_plugin_permission(
    checker: PermissionChecker,
    ctx: PermissionContext,
    manifest: PluginManifest,
    *,
    action: str = "execute",
    approved: set[str] | None = None,
) -> PermissionDecision:
    """Check a stable resource ID, falling back to its name for unmigrated legacy grants."""
    resource_id = manifest.resource_id or manifest.name
    has_stable_grant = any(
        grant_type == manifest.kind and grant_id == resource_id
        for grant_type, grant_id, _ in ctx.grant_keys
    ) or any(
        grant_type == manifest.kind and grant_id == resource_id
        for grant_type, grant_id, _, _ in ctx.grant_actions
    )
    use_legacy_name = resource_id != manifest.name and not has_stable_grant
    checked_resource_id = manifest.name if use_legacy_name else resource_id
    legacy_approved = set(approved or ())
    if use_legacy_name and resource_id in legacy_approved:
        legacy_approved.add(manifest.name)
    return checker.check(
        ctx,
        action,
        manifest.kind,
        checked_resource_id,
        resource_permission=manifest.permission,
        requires_approval=manifest.requires_approval,
        approved=legacy_approved if use_legacy_name else approved,
    )


# --------------------------------------------------------------------------- memory
class MemoryEntry(BaseModel):
    id: str
    tenant_id: str
    user_id: str | None = None
    session_id: str | None = None
    content: str
    importance: float = 0.5
    confidence: float = 0.5
    source: str = "vector"
    similarity: float | None = None
    created_at: datetime | None = None


class WorkingMemory(Protocol):
    async def get_history(self, session_id: str) -> list[dict]: ...
    async def append(self, session_id: str, message: dict) -> None: ...


class LongTermMemory(Protocol):
    async def add(
        self,
        db: Any,
        *,
        tenant_id: str,
        user_id: str | None,
        session_id: str | None,
        content: str,
        importance: float = 0.5,
        confidence: float = 0.5,
    ) -> str: ...

    async def recall(
        self,
        db: Any,
        tenant_id: str,
        user_id: str | None,
        query: str,
        top_k: int = 5,
    ) -> list[MemoryEntry]: ...


# --------------------------------------------------------------------------- knowledge
class KnowledgeEntry(BaseModel):
    """A single retrieved knowledge document."""

    id: str
    content: str
    source: str | None = None
    metadata: dict = Field(default_factory=dict)
    similarity: float | None = None


class Retriever(Protocol):
    """Low-level retrieval primitive (embedding + top-k over an index)."""

    async def retrieve(self, query: str, top_k: int = 5) -> list[KnowledgeEntry]: ...


class Knowledge(Protocol):
    """Higher-level knowledge port: search + ingest (the host owns the RAG pipeline)."""

    async def search(self, query: str, top_k: int = 5) -> list[KnowledgeEntry]: ...
    async def add(
        self,
        *,
        content: str,
        source: str | None = None,
        metadata: dict | None = None,
    ) -> str: ...


# --------------------------------------------------------------------------- events
class EventSink(Protocol):
    """Sink for runtime events. The event is a ``mainspring.events.events.RuntimeEvent``;
    typed as Any here to avoid a ports↔events import cycle."""

    async def __call__(self, event: Any) -> None: ...


# --------------------------------------------------------------------------- subgraph runners
class DelegationRequest(BaseModel):
    """Structured request passed from a parent agent to a specialist agent."""

    task_id: str
    goal: str
    inputs: dict[str, Any] = Field(default_factory=dict)
    constraints: list[str] = Field(default_factory=list)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    context_refs: list[str] = Field(default_factory=list)
    deadline_seconds: float | None = None
    budget: dict[str, Any] = Field(default_factory=dict)
    correlation_id: str | None = None


class SubagentResult(BaseModel):
    """Structured result returned by a specialist agent to its caller."""

    task_id: str
    status: str
    output: Any = None
    summary: str = ""
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    error: dict[str, Any] | None = None
    usage: Usage = Field(default_factory=Usage)
    child_run_id: str | None = None
    trace_id: str | None = None
    next_actions: list[str] = Field(default_factory=list)


SubagentRunner = Callable[[str, str, InvokeContext], Awaitable[str]]  # (agent_ref, task, ctx)
StructuredSubagentRunner = Callable[
    [str, DelegationRequest, InvokeContext], Awaitable[SubagentResult]
]  # (agent_ref, request, ctx)
FlowRunner = Callable[[dict, InvokeContext, dict], Awaitable[str]]  # (graph_spec, ctx, kw)


# --------------------------------------------------------------------------- evaluation
class JudgeVerdict(BaseModel):
    """A judge's verdict on a single output."""

    score: float = 0.0  # 0..1
    passed: bool = False
    reason: str = ""


class Judge(Protocol):
    """LLM-as-judge (or heuristic) for offline evaluation. Implemented by the host."""

    async def judge(self, *, task: str, output: str, reference: str | None = None) -> JudgeVerdict: ...


# --------------------------------------------------------------------------- metrics
class Metrics(Protocol):
    """Observability metrics sink (V0.4). Hosts implement to push to Prometheus etc."""

    def incr(self, name: str, value: int = 1, labels: dict[str, str] | None = None) -> None: ...
    def observe(self, name: str, value: float, labels: dict[str, str] | None = None) -> None: ...


# --------------------------------------------------------------------------- checkpointer
class Checkpointer(Protocol):
    """Persists a run's pre-execute state so a paused run can be resumed (human-in-the-loop).

    The framework checkpoints only right before each execute step; that snapshot lets
    ``resume`` re-run the exact blocked step after approvals are granted. Where the state
    dict is stored is the host's concern (Redis, Postgres, S3, …).
    ``mainspring.core.checkpointer.InMemoryCheckpointer`` is the zero-dependency default.
    """

    async def save(self, run_id: str, state: dict) -> None: ...
    async def load(self, run_id: str) -> dict | None: ...
    async def delete(self, run_id: str) -> None: ...
