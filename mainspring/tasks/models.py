from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class TaskSpec(BaseModel):
    """A single task in a declarative task graph."""

    id: str
    description: str = ""
    depends_on: list[str] = Field(default_factory=list)
    executor: dict[str, Any] = Field(default_factory=dict)
    input_mapping: dict[str, str] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    parallel_safe: bool = False
    timeout_seconds: float | None = None
    max_attempts: int = 1


class TaskGraph(BaseModel):
    """A declarative DAG of tasks. The graph is validated before execution."""

    id: str
    tasks: list[TaskSpec]
    output_mapping: dict[str, str] = Field(default_factory=dict)
    max_concurrency: int = 10
    timeout_seconds: float | None = None


class TaskResult(BaseModel):
    """Structured result returned by one task executor."""

    task_id: str
    status: str
    output: Any = None
    error: dict[str, Any] | None = None
    usage: dict[str, Any] = Field(default_factory=dict)
    run_id: str | None = None
    trace_id: str | None = None
    attempt: int = 1


class TaskGraphResult(BaseModel):
    """Graph-level result with stable task_id keyed results."""

    graph_id: str
    status: str
    task_results: dict[str, TaskResult] = Field(default_factory=dict)
    output: Any = None
    error: dict[str, Any] | None = None
