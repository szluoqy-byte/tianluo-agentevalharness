"""Two separately bounded lanes. A trial retains its capacity slot through cleanup."""

import asyncio
from collections import Counter, deque
from time import monotonic

from ..adapters import catalog
from .store import now, write


async def schedule(job, config, trials):
    targets = config["target_concurrency"]
    judges = config["judge_concurrency"]
    # A shared workspace must never expose an active Judge's rules to another Target.
    runtime = config["runtime_type"]
    serial = runtime != "local-python" and catalog()[runtime].serial
    capacity = 1 if serial else targets + 2 * judges
    incoming, ready = deque(), deque()
    active = {}
    blocked = []

    for trial in trials:
        if trial.phase == "TERMINAL":
            continue
        if trial.phase in ("EVALUATION_QUEUED", "EVALUATING", "PERSISTING", "CLEANING"):
            ready.append(trial)
        elif trial.phase == "PENDING":
            incoming.append(trial)
        else:
            incoming.appendleft(trial)

    def cancelled():
        return (job / "cancel.json").exists()

    def update(state):
        phases = Counter(t.phase for t in trials)
        finished = [t.result for t in trials if t.phase == "TERMINAL"]
        status = {
            "job_id": job.name,
            "state": state,
            "planned": len(trials),
            "terminal": len(finished),
            "result_counts": dict(Counter(r["verdict"] or r["outcome"] for r in finished)),
            "cleanup_failures": sum(r["cleanup_status"] == "failed" for r in finished),
            "phase_counts": dict(phases),
            "updated_at": now(),
            "target_waiting": len(incoming),
            "judge_waiting": len(ready),
            "target_active": sum(lane == "target" for _, lane in active.values()),
            "judge_active": sum(lane == "judge" for _, lane in active.values()),
        }
        if "parent_planned" in config:
            status["parent_planned"] = config["parent_planned"]
        if blocked:
            status["blocked"] = blocked
        write(job / "status.json", status)
        return status

    def launch(queue, lane):
        trial = queue.popleft()
        active[asyncio.create_task(trial.resume())] = (trial, lane)

    previous = 0
    while active or incoming or ready:
        if not blocked:
            running = Counter(lane for _, lane in active.values())
            for _ in range(min(len(ready), judges - running["judge"], capacity - len(active))):
                launch(ready, "judge")
            available = min(targets - running["target"], capacity - len(active) - len(ready))
            for _ in range(min(len(incoming), available)):
                launch(incoming, "target")
        if not active:
            break
        if monotonic() - previous >= 0.5:
            update("CANCELLING" if cancelled() else "RUNNING")
            previous = monotonic()
        done, _ = await asyncio.wait(active, timeout=0.5, return_when=asyncio.FIRST_COMPLETED)
        for worker in done:
            trial, _ = active.pop(worker)
            exc = worker.exception()
            if exc is not None:
                # Do not discard the durable phase. Stop admission and drain other in-flight work.
                message = str(exc) or type(exc).__name__
                trial.result.update(cleanup_status="blocked", recovery_reason=message)
                trial.save(trial.phase)
                blocked.append(
                    {"task_id": trial.task.task_id, "trial_id": trial.id, "reason": message}
                )
                continue
            if trial.phase == "EVALUATION_QUEUED":
                ready.append(trial)
    if blocked or any(t.phase != "TERMINAL" for t in trials):
        return update("RECOVERY_REQUIRED")
    return update("CANCELLED" if cancelled() else "FINISHED")
