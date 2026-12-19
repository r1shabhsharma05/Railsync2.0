"""
benchmark_baseline.py - CP-SAT vs a simple greedy baseline on synthetic scenarios.

Purpose: evidence, not marketing. The Layer 3 optimizer is compared against a
plain risk-ordered greedy scheduler under nearly the same hard rules (task
duration must fit the window, no passenger-train conflict on the segment, at
most one task per segment per window). One rule differs on purpose: CP-SAT
also enforces the strict high-risk next-window lock
(ENFORCE_STRICT_HIGH_RISK_NEXT_WINDOW), greedy does not. Scenarios are
synthetic and seeded, so anyone can reproduce the numbers:

    python Optimization/benchmark_baseline.py

What this does NOT prove: anything about real railway operations. The
constraints are the ones modeled in optimizer.py, the data is generated here,
and no railway-domain expert has validated the model yet. Treat the output as
"CP-SAT vs greedy on modeled constraints", nothing more.
"""

import os
import random
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from Optimization.config import OptimizerConfig
from Optimization.models import BlockWindow, MaintenanceTask
from Optimization.optimizer import optimize_schedule

SEGMENTS = [f"SEG-{i:03d}" for i in range(1, 51)]
HIGH_RISK_THRESHOLD = 0.70


def make_scenario(seed: int, n_tasks: int = 200, n_windows: int = 14):
    """One seeded synthetic week: 200 tasks, 14 night-block windows."""
    rng = random.Random(seed)
    tasks = []
    for i in range(n_tasks):
        # Skewed risk: most tasks low, a minority genuinely urgent.
        r = rng.random()
        if r < 0.10:
            risk = rng.uniform(0.70, 1.0)
        elif r < 0.35:
            risk = rng.uniform(0.30, 0.70)
        else:
            risk = rng.uniform(0.0, 0.30)
        criticality = (
            "CRITICAL" if risk > 0.70
            else "HIGH" if risk > 0.45
            else "MEDIUM" if risk > 0.20
            else "LOW"
        )
        tasks.append(MaintenanceTask(
            task_id=f"TASK-{seed}-{i:03d}",
            segment=rng.choice(SEGMENTS),
            claimed_criticality=criticality,
            min_duration_hrs=round(rng.uniform(1.5, 6.0), 1),
            risk_30d=round(risk, 3),
            day_index=rng.randrange(7),
        ))
    blocks = []
    for w in range(n_windows):
        passenger = {}
        freight = {}
        for seg in SEGMENTS:
            if rng.random() < 0.25:  # passenger train passes: hard block
                passenger[seg] = rng.randint(1, 3)
            if rng.random() < 0.40:  # freight passes: soft penalty
                freight[seg] = rng.randint(1, 4)
        blocks.append(BlockWindow(
            block_id=f"BLK-{w:02d}",
            start_time=f"day{w // 2} 01:00",
            end_time=f"day{w // 2} 05:00",
            duration_hrs=4.0,
            window_index=w,
            passenger_conflicts=passenger,
            freight_conflicts=freight,
            day_index=w // 2,
        ))
    return tasks, blocks


def greedy_schedule(tasks, blocks):
    """Risk-ordered earliest-fit. Same hard rules as the CP-SAT model."""
    ordered = sorted(tasks, key=lambda t: t.risk_30d, reverse=True)
    used = {b.block_id: set() for b in blocks}  # segments taken per window
    scheduled, freight_delayed, active = [], 0, set()
    for task in ordered:
        placed = False
        for block in sorted(blocks, key=lambda b: b.window_index):
            if task.min_duration_hrs > block.duration_hrs:
                continue
            if block.has_passenger_conflict(task.segment):
                continue
            if task.segment in used[block.block_id]:
                continue
            used[block.block_id].add(task.segment)
            scheduled.append(task)
            freight_delayed += block.get_freight_conflict_count(task.segment)
            active.add(block.block_id)
            placed = True
            break
        if not placed:
            pass  # unassigned
    return scheduled, freight_delayed, len(active)


def summarize(name, tasks, scheduled_ids, freight_delayed, active_blocks, runtime):
    by_id = {t.task_id: t for t in tasks}
    unassigned = [t for t in tasks if t.task_id not in scheduled_ids]
    unassigned_high = [t for t in unassigned if t.is_high_risk_critical(HIGH_RISK_THRESHOLD)]
    return {
        "method": name,
        "scheduled": len(scheduled_ids),
        "unassigned": len(unassigned),
        "unassigned_high_risk": len(unassigned_high),
        "freight_delayed": freight_delayed,
        "active_blocks": active_blocks,
        "runtime_s": runtime,
    }


def run_one(seed):
    tasks, blocks = make_scenario(seed)
    rows = []

    t0 = time.perf_counter()
    scheduled, freight, active = greedy_schedule(tasks, blocks)
    rows.append(summarize(
        "greedy (risk-ordered)", tasks,
        {t.task_id for t in scheduled}, freight, active,
        time.perf_counter() - t0,
    ))

    for label, cfg in [
        ("cp-sat safety_first", OptimizerConfig.safety_first()),
        ("cp-sat balanced", OptimizerConfig.balanced()),
        ("cp-sat throughput_first", OptimizerConfig.throughput_first()),
    ]:
        t0 = time.perf_counter()
        result = optimize_schedule(tasks, blocks, config=cfg)
        runtime = time.perf_counter() - t0
        scheduled_ids = {
            t.task_id for t in result.scheduled_tasks if t.status == "SCHEDULED"
        }
        row = summarize(
            label, tasks, scheduled_ids,
            result.total_freight_trains_delayed, result.active_blocks_count,
            runtime,
        )
        row["solver_status"] = result.solver_status
        rows.append(row)
    return rows


def main(seeds=(11, 22, 33, 44, 55)):
    print("CP-SAT vs greedy baseline - synthetic seeded scenarios")
    print("200 tasks, 50 segments, 14 windows per scenario; hard rules identical.\n")
    all_rows = []
    for seed in seeds:
        rows = run_one(seed)
        all_rows.extend(rows)
        print(f"seed {seed}:")
        for r in rows:
            print(
                f"  {r['method']:<24} scheduled {r['scheduled']:>3}  "
                f"unassigned {r['unassigned']:>3}  "
                f"unassigned high-risk {r['unassigned_high_risk']:>2}  "
                f"freight delayed {r['freight_delayed']:>3}  "
                f"active blocks {r['active_blocks']:>2}  "
                f"runtime {r['runtime_s']:.2f}s"
                + (f"  [{r['solver_status'].lower()}]" if r.get("solver_status") else "")
            )
    print(f"\nmeans over {len(seeds)} seeds:")
    methods = []
    for r in all_rows:
        if r["method"] not in methods:
            methods.append(r["method"])
    for m in methods:
        rs = [r for r in all_rows if r["method"] == m]
        mean = lambda k: sum(r[k] for r in rs) / len(rs)
        print(
            f"  {m:<24} scheduled {mean('scheduled'):.1f}  "
            f"unassigned {mean('unassigned'):.1f}  "
            f"unassigned high-risk {mean('unassigned_high_risk'):.1f}  "
            f"freight delayed {mean('freight_delayed'):.1f}  "
            f"active blocks {mean('active_blocks'):.1f}  "
            f"runtime {mean('runtime_s'):.2f}s"
        )
    print(
        "\nNote: synthetic data, modeled constraints only. This compares two "
        "schedulers;\nit is not evidence about real railway operations."
    )


if __name__ == "__main__":
    main()
