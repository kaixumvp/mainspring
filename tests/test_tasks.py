import asyncio

import pytest

from mainspring.tasks import (
    TaskGraph,
    TaskGraphRuntime,
    TaskGraphValidationError,
    TaskResult,
    TaskSpec,
)


@pytest.mark.asyncio
async def test_task_graph_runs_dependencies_and_maps_outputs():
    started: list[str] = []

    async def executor(task, context):
        started.append(task.id)
        await asyncio.sleep(0)
        if task.id == "research_a":
            return TaskResult(task_id=task.id, status="completed", output={"value": 2})
        if task.id == "research_b":
            return TaskResult(task_id=task.id, status="completed", output={"value": 3})
        assert context == {"a": 2, "b": 3}
        return TaskResult(
            task_id=task.id,
            status="completed",
            output={"total": context["a"] + context["b"]},
        )

    graph = TaskGraph(
        id="compare",
        tasks=[
            TaskSpec(id="research_a", executor={"kind": "agent", "ref": "a"}),
            TaskSpec(id="research_b", executor={"kind": "agent", "ref": "b"}),
            TaskSpec(
                id="combine",
                depends_on=["research_a", "research_b"],
                executor={"kind": "agent", "ref": "combine"},
                input_mapping={
                    "a": "$.tasks.research_a.output.value",
                    "b": "$.tasks.research_b.output.value",
                },
            ),
        ],
        output_mapping={"total": "$.tasks.combine.output.total"},
    )

    result = await TaskGraphRuntime(executor).run(graph)

    assert result.status == "completed"
    assert result.output == {"total": 5}
    assert set(started[:2]) == {"research_a", "research_b"}
    assert started[-1] == "combine"


@pytest.mark.asyncio
async def test_task_graph_enforces_max_concurrency():
    active = 0
    peak = 0

    async def executor(task, context):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return {"task_id": task.id, "status": "completed", "output": task.id}

    graph = TaskGraph(
        id="concurrency",
        max_concurrency=2,
        tasks=[
            TaskSpec(id=f"task_{index}", executor={"kind": "agent", "ref": "x"})
            for index in range(5)
        ],
    )

    result = await TaskGraphRuntime(executor).run(graph)

    assert result.status == "completed"
    assert peak == 2


@pytest.mark.asyncio
async def test_task_graph_failed_task_blocks_dependents():
    async def executor(task, context):
        if task.id == "bad":
            return TaskResult(
                task_id=task.id,
                status="failed",
                error={"code": "BAD", "message": "failed"},
            )
        return TaskResult(task_id=task.id, status="completed", output={})

    graph = TaskGraph(
        id="failure",
        tasks=[
            TaskSpec(id="bad", executor={"kind": "agent", "ref": "bad"}),
            TaskSpec(
                id="downstream",
                depends_on=["bad"],
                executor={"kind": "agent", "ref": "downstream"},
            ),
        ],
    )

    result = await TaskGraphRuntime(executor).run(graph)

    assert result.status == "failed"
    assert result.task_results["bad"].status == "failed"
    assert result.task_results["downstream"].status == "blocked"


@pytest.mark.asyncio
async def test_task_graph_timeout_returns_failed_task():
    async def executor(task, context):
        await asyncio.sleep(0.05)
        return TaskResult(task_id=task.id, status="completed")

    graph = TaskGraph(
        id="timeout",
        tasks=[
            TaskSpec(
                id="slow",
                executor={"kind": "agent", "ref": "slow"},
                timeout_seconds=0.01,
            )
        ],
    )

    result = await TaskGraphRuntime(executor).run(graph)

    assert result.status == "failed"
    assert result.task_results["slow"].status == "failed"
    assert result.task_results["slow"].error["code"] == "TASK_TIMEOUT"


@pytest.mark.asyncio
async def test_task_graph_level_timeout_cancels_pending_batch():
    async def executor(task, context):
        await asyncio.sleep(0.05)
        return TaskResult(task_id=task.id, status="completed")

    graph = TaskGraph(
        id="graph_timeout",
        timeout_seconds=0.01,
        tasks=[
            TaskSpec(id="slow", executor={"kind": "agent", "ref": "slow"}),
        ],
    )

    result = await TaskGraphRuntime(executor).run(graph)

    assert result.status == "failed"
    assert result.task_results["slow"].status == "failed"
    assert result.task_results["slow"].error["code"] == "GRAPH_TIMEOUT"


def test_task_graph_validation_rejects_cycle_and_missing_dependency():
    runtime = TaskGraphRuntime(lambda *_: None)

    with pytest.raises(TaskGraphValidationError, match="cycle"):
        runtime.validate(
            TaskGraph(
                id="cycle",
                tasks=[
                    TaskSpec(id="a", depends_on=["b"]),
                    TaskSpec(id="b", depends_on=["a"]),
                ],
            )
        )

    with pytest.raises(TaskGraphValidationError, match="missing dependency"):
        runtime.validate(
            TaskGraph(
                id="missing",
                tasks=[TaskSpec(id="a", depends_on=["unknown"])],
            )
        )
