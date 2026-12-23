from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

from mainspring.tasks.models import TaskGraph, TaskGraphResult, TaskResult, TaskSpec


TaskExecutor = Callable[[TaskSpec, dict[str, Any]], Awaitable[TaskResult | dict[str, Any]]]


class TaskGraphValidationError(ValueError):
    """Raised when a task graph is structurally invalid."""


class TaskGraphRuntime:
    """Execute a bounded declarative DAG with a host-provided task executor."""

    def __init__(self, executor: TaskExecutor) -> None:
        self._executor = executor

    def validate(self, graph: TaskGraph) -> None:
        if graph.max_concurrency < 1:
            raise TaskGraphValidationError("max_concurrency must be at least 1")
        if graph.timeout_seconds is not None and graph.timeout_seconds <= 0:
            raise TaskGraphValidationError("timeout_seconds must be positive")

        tasks = {task.id: task for task in graph.tasks}
        if len(tasks) != len(graph.tasks):
            raise TaskGraphValidationError("task ids must be unique")
        if not tasks:
            raise TaskGraphValidationError("task graph must contain at least one task")

        for task in graph.tasks:
            if not task.id:
                raise TaskGraphValidationError("task id must not be empty")
            if task.id in task.depends_on:
                raise TaskGraphValidationError(f"task {task.id} cannot depend on itself")
            for dependency in task.depends_on:
                if dependency not in tasks:
                    raise TaskGraphValidationError(
                        f"task {task.id} references missing dependency {dependency}"
                    )
            if task.timeout_seconds is not None and task.timeout_seconds <= 0:
                raise TaskGraphValidationError(
                    f"task {task.id} timeout_seconds must be positive"
                )
            if task.max_attempts < 1:
                raise TaskGraphValidationError(
                    f"task {task.id} max_attempts must be at least 1"
                )

        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(task_id: str) -> None:
            if task_id in visiting:
                raise TaskGraphValidationError("task graph contains a cycle")
            if task_id in visited:
                return
            visiting.add(task_id)
            for dependency in tasks[task_id].depends_on:
                visit(dependency)
            visiting.remove(task_id)
            visited.add(task_id)

        for task_id in tasks:
            visit(task_id)

    async def run(
        self,
        graph: TaskGraph,
        initial_context: dict[str, Any] | None = None,
    ) -> TaskGraphResult:
        self.validate(graph)
        context = dict(initial_context or {})
        tasks = {task.id: task for task in graph.tasks}
        dependents: dict[str, list[str]] = defaultdict(list)
        remaining = {task.id: set(task.depends_on) for task in graph.tasks}
        results: dict[str, TaskResult] = {}
        pending = set(tasks)

        async def execute_task(task: TaskSpec) -> TaskResult:
            task_context = self._build_task_context(task, context, results)
            attempts = max(task.max_attempts, 1)
            last_error: dict[str, Any] | None = None
            for attempt in range(1, attempts + 1):
                try:
                    call = self._executor(task, task_context)
                    if task.timeout_seconds is not None:
                        raw = await asyncio.wait_for(call, timeout=task.timeout_seconds)
                    else:
                        raw = await call
                    result = self._normalize_result(task, raw, attempt)
                    if result.status == "completed":
                        return result
                    last_error = result.error or {
                        "code": "TASK_FAILED",
                        "message": f"task {task.id} returned {result.status}",
                    }
                except asyncio.TimeoutError:
                    last_error = {
                        "code": "TASK_TIMEOUT",
                        "message": f"task {task.id} exceeded its timeout",
                    }
                except Exception as exc:
                    last_error = {
                        "code": "TASK_EXECUTION_FAILED",
                        "message": str(exc),
                    }
            return TaskResult(
                task_id=task.id,
                status="failed",
                error=last_error,
                attempt=attempts,
            )

        for task in graph.tasks:
            for dependency in task.depends_on:
                dependents[dependency].append(task.id)

        semaphore = asyncio.Semaphore(graph.max_concurrency)

        async def execute_with_limit(task: TaskSpec) -> TaskResult:
            async with semaphore:
                return await execute_task(task)

        graph_timeout = graph.timeout_seconds
        deadline = asyncio.get_running_loop().time() + graph_timeout if graph_timeout else None

        while pending:
            ready = [
                tasks[task_id]
                for task_id in sorted(pending)
                if not remaining[task_id]
            ]
            if not ready:
                for task_id in pending:
                    results[task_id] = TaskResult(
                        task_id=task_id,
                        status="blocked",
                        error={
                            "code": "TASK_BLOCKED",
                            "message": "task dependencies did not complete",
                        },
                    )
                break

            if deadline is not None:
                remaining_time = deadline - asyncio.get_running_loop().time()
                if remaining_time <= 0:
                    for task_id in pending:
                        results[task_id] = TaskResult(
                            task_id=task_id,
                            status="failed",
                            error={
                                "code": "GRAPH_TIMEOUT",
                                "message": "task graph exceeded its timeout",
                            },
                        )
                    break
            else:
                remaining_time = None

            try:
                batch = await asyncio.wait_for(
                    asyncio.gather(*(execute_with_limit(task) for task in ready)),
                    timeout=remaining_time,
                )
            except asyncio.TimeoutError:
                for task_id in pending:
                    results[task_id] = TaskResult(
                        task_id=task_id,
                        status="failed",
                        error={
                            "code": "GRAPH_TIMEOUT",
                            "message": "task graph exceeded its timeout",
                        },
                    )
                break

            for task, result in zip(ready, batch, strict=True):
                results[task.id] = result
                pending.remove(task.id)
                if result.status != "completed":
                    continue
                for dependent in dependents[task.id]:
                    remaining[dependent].discard(task.id)

        for task_id in pending:
            if task_id not in results:
                results[task_id] = TaskResult(
                    task_id=task_id,
                    status="blocked",
                    error={
                        "code": "TASK_BLOCKED",
                        "message": "task dependencies did not complete",
                    },
                )

        status = "completed"
        if any(result.status != "completed" for result in results.values()):
            status = "failed"

        output = self._build_graph_output(graph, context, results)
        error = None
        if status != "completed":
            error = {
                "code": "TASK_GRAPH_FAILED",
                "message": "one or more tasks did not complete",
            }
        return TaskGraphResult(
            graph_id=graph.id,
            status=status,
            task_results=results,
            output=output,
            error=error,
        )

    def _build_task_context(
        self,
        task: TaskSpec,
        context: dict[str, Any],
        results: dict[str, TaskResult],
    ) -> dict[str, Any]:
        mapped: dict[str, Any] = {}
        for target, reference in task.input_mapping.items():
            mapped[target] = self._resolve_reference(reference, context, results)
        return mapped

    def _resolve_reference(
        self,
        reference: str,
        context: dict[str, Any],
        results: dict[str, TaskResult],
    ) -> Any:
        if reference.startswith("$.input."):
            return self._read_path(context, reference[len("$.input."):])
        if reference.startswith("$.tasks."):
            parts = reference[len("$.tasks."):].split(".", 2)
            task_id = parts[0]
            result = results.get(task_id)
            if result is None:
                raise ValueError(f"task reference {task_id} is unavailable")
            if len(parts) == 1:
                return result.output
            if parts[1] != "output":
                raise ValueError(f"unsupported task reference {reference}")
            if len(parts) == 2:
                return result.output
            return self._read_path(result.output, parts[2])
        raise ValueError(f"unsupported reference {reference}")

    @staticmethod
    def _read_path(value: Any, path: str) -> Any:
        current = value
        for part in path.split("."):
            if isinstance(current, dict):
                current = current[part]
            else:
                raise ValueError(f"cannot read path {path}")
        return current

    @staticmethod
    def _normalize_result(
        task: TaskSpec,
        raw: TaskResult | dict[str, Any],
        attempt: int,
    ) -> TaskResult:
        if isinstance(raw, TaskResult):
            result = raw
        elif isinstance(raw, dict):
            result = TaskResult.model_validate(raw)
        else:
            raise TypeError("task executor must return TaskResult or dict")
        if result.task_id != task.id:
            raise ValueError(
                f"task executor returned task_id {result.task_id}, expected {task.id}"
            )
        return result.model_copy(update={"attempt": attempt})

    def _build_graph_output(
        self,
        graph: TaskGraph,
        context: dict[str, Any],
        results: dict[str, TaskResult],
    ) -> Any:
        if not graph.output_mapping:
            return {
                task_id: result.output
                for task_id, result in results.items()
                if result.status == "completed"
            }
        return {
            target: self._resolve_reference(reference, context, results)
            for target, reference in graph.output_mapping.items()
        }
