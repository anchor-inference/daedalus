"""Only host-owned run and daemon exit observations can release an attempt's runtime."""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import AsyncExitStack
from datetime import datetime
from typing import TYPE_CHECKING, Any

from daedalus.extensions.resource_runtime import binding, reconcile
from daedalus.stores.attempt_faults import record_fault
from daedalus.stores.comparison_funding import ComparisonFunding
from daedalus.stores.control import ControlDenied, now, one
from daedalus.stores.executions import ACTIVE, AttemptIdentity
from daedalus.stores.lifecycle import record_owned_exit
from daedalus.stores.phase_clocks import DEFAULT_TIMEOUTS, PhaseClocks

if TYPE_CHECKING:
    import aiosqlite

    from daedalus.app import Application
    from daedalus.host.events import EventBus

logger = logging.getLogger(__name__)
# Slow on purpose: what it waits for (a session that ends, a daemon that is replaced) is rare, and
# each pass asks a terminal service about every attempt it cannot settle from the database alone.
PREVIOUS_HOST_SWEEP_SECONDS = 600.0


async def enter_runtime(app: Application, identity: AttemptIdentity, *, capacity_slot_id: str | None) -> None:
    """Persist the send boundary before calling a runtime that can lose its response."""
    async with app.db.transaction() as conn:
        row, current = await app.executions._check(conn, identity.id, operation="result.submit")
        if current != identity or row["state"] != "queued" or row["runtime_entered_at"] is not None:
            raise ControlDenied("the runtime entry is no longer an unentered current launch")
        if capacity_slot_id is not None:
            await ComparisonFunding(app.db).start_launch_in(conn, capacity_slot_id, identity.id)
        cursor = await conn.execute("UPDATE execution_attempts SET runtime_entered_at = ? WHERE id = ?"
                                    " AND runtime_entered_at IS NULL AND state = 'queued'", (now(), identity.id))
        changed = cursor.rowcount
        await cursor.close()
        if changed != 1:
            raise ControlDenied("the runtime entry boundary changed")


async def observe_no_entry(app: Application, identity: AttemptIdentity, *, staff_session_id: str,
                           reason: str) -> bool:
    """Called only by the host's local pre-entry failure path, never from a worker report."""
    async with app.db.transaction() as conn:
        return await observe_no_entry_in(app, conn, identity, staff_session_id=staff_session_id, reason=reason)


async def observe_no_entry_in(app: Application, conn: aiosqlite.Connection, identity: AttemptIdentity, *,
                              staff_session_id: str, reason: str) -> bool:
    """Attest a queued send boundary as unentered in the caller's safety transaction."""
    generation = await app.executions._host(conn)
    row = await one(conn, "SELECT a.*,s.session_id,s.terminal_id FROM execution_attempts a"
                    " JOIN staff_sessions s ON s.id = a.staff_session_id WHERE a.id = ?", (identity.id,))
    if (row is None or app.executions._identity(row) != identity or identity.host_generation != generation
            or row["staff_session_id"] != staff_session_id or row["state"] != "queued"
            or row["runtime_entered_at"] is not None or row["provider_session_ref"] is not None
            or row["native_run_id"] is not None or row["session_id"] is not None or row["terminal_id"] is not None):
        return False
    if await one(conn, "SELECT 1 FROM inference_reservations WHERE execution_attempt_id = ?"
                 " OR comparison_slot_id IN (SELECT id FROM comparison_funding_slots WHERE attempt_id = ?)",
                 (identity.id, identity.id)):
        return False
    if await one(conn, "SELECT 1 FROM comparison_funding_slots WHERE attempt_id = ?"
                 " AND launch_started_at IS NOT NULL", (identity.id,)):
        return False
    await conn.execute("INSERT INTO runtime_no_entry_observations(attempt_id,staff_session_id,contract_revision,"
                       "host_generation,runtime_kind,reason,observed_at) VALUES (?,?,?,?,?,?,?)",
                       (identity.id, staff_session_id, identity.contract_revision, generation, row["runtime_kind"],
                        reason[:500], now()))
    await conn.execute("UPDATE execution_attempts SET state = 'failed',updated_at = ? WHERE id = ?", (now(), identity.id))
    await conn.execute("UPDATE staff_sessions SET ended_at = ?,status = 'exited',status_at = ?,end_reason = ?"
                       " WHERE id = ?", (now(), now(), reason[:500], staff_session_id))
    return True


async def admit_native_run(app: Application, staff_session_id: str, session_id: str, run_id: str, *,
                           first_output_s: float = DEFAULT_TIMEOUTS["first_output"]) -> None:
    """Pin a native run before its provider task is scheduled, including the first fast report.

    An admitted run is a ready one: the agent loop is running and its next sign is the model's
    output. The attempt's clock is moved on to wait for that output here, because nothing else does
    for a native run: a command-line member's terminal says when it is ready, a native run never did,
    so its "ready" phase passed its 30 s deadline in the middle of good work and the deadline sweep
    stopped the run, which the member's session showed as nothing more than a runtime exit.
    """
    async with app.db.transaction() as conn:
        identity = await app.executions.check_staff(conn, staff_session_id)
        row = await one(conn, "SELECT a.native_run_id,a.provider_session_ref,s.session_id FROM execution_attempts a"
                        " JOIN staff_sessions s ON s.id = a.staff_session_id WHERE a.id = ?", (identity.id,))
        session = await one(conn, "SELECT metadata FROM sessions WHERE id = ?", (session_id,))
        if session is None or json.loads(session["metadata"]).get("staff_session_id") != staff_session_id:
            raise ControlDenied("the native session is not owned by this worker")
        parent = await one(conn, "SELECT cancel_state FROM lifecycle_parents WHERE parent_kind = 'task' AND parent_id = ?",
                           (identity.task_id,))
        if parent is not None and parent["cancel_state"] != "active":
            raise ControlDenied("the task is cancelling and cannot start another run")
        reference = f"session:{session_id}"
        if row["session_id"] not in (None, session_id) or row["provider_session_ref"] not in (None, reference):
            raise ControlDenied("the worker's native session cannot be replaced")
        if row["native_run_id"] and row["native_run_id"] != run_id:
            prior = await one(conn, "SELECT 1 FROM runtime_exit_observations WHERE attempt_id = ? AND runtime_ref = ?",
                              (identity.id, row["native_run_id"]))
            if prior is None:
                raise ControlDenied("the previous native run has no observed exit")
        await conn.execute("UPDATE staff_sessions SET session_id = ? WHERE id = ?", (session_id, staff_session_id))
        await conn.execute("UPDATE execution_attempts SET native_run_id = ?,provider_session_ref = ?,state = 'running',"
                           "updated_at = ? WHERE id = ?", (run_id, reference, now(), identity.id))
        clocks = PhaseClocks(app.executions)
        # Admission can come before the start that binds the attempt returns, so from either phase.
        await clocks.advance(conn, identity, from_phase="spawn", to_phase="ready")
        await clocks.advance(conn, identity, from_phase="ready", to_phase="first_output", timeout_seconds=first_output_s)


async def observe_native_output(app: Application, staff_session_id: str) -> bool:
    """The model of a native run answered: its start is over, and its clock is settled.

    From here a native run is watched the way it was before phase clocks: by the session's silence
    and its own provider timeouts. An idle deadline would stop a run that is only waiting on a long
    command, which says nothing while it runs. False when there was no clock waiting for output."""
    async with app.db.transaction() as conn:
        try:
            identity = await app.executions.check_staff(conn, staff_session_id)
        except ControlDenied:
            return False
        row = await one(conn, "SELECT phase FROM attempt_phase_clocks WHERE attempt_id = ? AND outcome = 'active'",
                        (identity.id,))
        if row is None or row["phase"] not in ("ready", "first_output"):
            return False
        clocks = PhaseClocks(app.executions)
        await clocks.advance(conn, identity, from_phase="ready", to_phase="first_output")
        await clocks.output(conn, identity, idle_timeout_seconds=DEFAULT_TIMEOUTS["idle"])
        await clocks.close(conn, identity)
        return True


async def observe_exit(app: Application, *, staff_session_id: str, runtime_ref: str,
                       observed_status: str, runtime_instance: str | None = None,
                       bus: EventBus | None = None) -> bool:
    """Verify a trusted host callback against the current exact binding before persisting it."""
    event = None
    async with AsyncExitStack() as stack:
        if bus is not None:
            await stack.enter_async_context(bus.transaction_guard())
        async with app.db.transaction() as conn:
            before = await one(conn, "SELECT status,session_id FROM staff_sessions WHERE id = ?", (staff_session_id,))
            generation = await app.executions._host(conn)
            row = await one(conn, "SELECT a.*,t.current_attempt_id,t.contract_revision AS current_contract,"
                            "s.session_id,s.terminal_id,s.staff_id AS worker_staff_id,t.project_id FROM execution_attempts a"
                            " JOIN board_tasks t ON t.id = a.task_id JOIN staff_sessions s ON s.id = a.staff_session_id"
                            " WHERE a.staff_session_id = ? AND ((a.runtime_kind = 'daedalus' AND a.native_run_id = ?)"
                            " OR (a.runtime_kind = 'cli' AND a.provider_session_ref = ?))",
                            (staff_session_id, runtime_ref, f"terminal:{runtime_ref}"))
            # Projection changes refuse further worker writes, but cannot erase physical ownership.
            # The exact old run still has to release its slot before the replacement can start.
            # A terminal outlives a host restart, which leaves its attempt recovering under the old
            # generation; refusing that exit left the card behind a run nothing could ever release.
            # A native run dies with its host, so an old generation's report of one is only stale.
            if row is None or not (row["host_generation"] == generation
                                   or (row["runtime_kind"] == "cli" and row["state"] == "recovering"
                                       and row["host_generation"] < generation)):
                return False
            if row["runtime_kind"] == "daedalus":
                run = await one(conn, "SELECT session_id,status FROM runs WHERE id = ?", (runtime_ref,))
                if (runtime_ref != row["native_run_id"] or run is None or run["session_id"] != row["session_id"]
                        or observed_status not in ("completed", "error", "cancelled") or run["status"] != observed_status
                        or row["provider_session_ref"] != f"session:{row['session_id']}"):
                    return False
            else:
                terminal = await one(conn, "SELECT status,ptyd_instance FROM terminals WHERE id = ?", (runtime_ref,))
                proof = await one(conn, "SELECT 1 FROM terminal_exit_observations WHERE terminal_id = ? AND runtime_instance = ?",
                                  (runtime_ref, runtime_instance))
                if (runtime_ref != row["terminal_id"] or terminal is None or terminal["status"] != "exited"
                        or observed_status != "exited" or not runtime_instance
                        or proof is None
                        or runtime_instance != row["runtime_instance"] or terminal["ptyd_instance"] != runtime_instance
                        or row["provider_session_ref"] != f"terminal:{runtime_ref}"):
                    return False
            observation = await conn.execute("INSERT OR IGNORE INTO runtime_exit_observations(attempt_id,runtime_ref,provider_session_ref,"
                               "staff_session_id,contract_revision,host_generation,runtime_kind,runtime_instance,"
                               "observed_status,observed_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                               (row["id"], runtime_ref, row["provider_session_ref"], staff_session_id,
                                row["contract_revision"], generation, row["runtime_kind"], runtime_instance, observed_status, now()))
            fresh_observation = observation.rowcount == 1
            await observation.close()
            owner = await one(conn, "SELECT 1 FROM lifecycle_owners WHERE child_kind = 'execution_attempt' AND child_id = ?"
                              " AND cancel_state IN ('requested','acknowledged','unknown')", (row["id"],))
            if (fresh_observation and row["runtime_kind"] == "daedalus" and observed_status == "error"
                    and owner is None and row["state"] != "recovering"):
                await record_fault(conn, row["id"], "runtime_error")
            detail = "the host observed the owned runtime exit"
            if owner is not None or row["state"] == "recovering":
                # The bare "runtime exit" was all a member stopped by a deadline left behind: the
                # orchestrator read it as a crash and hired around it. The reason goes with the end.
                detail = await _stop_reason(conn, row["id"], observed_status)
                await conn.execute("UPDATE staff_sessions SET ended_at = COALESCE(ended_at,?),status = 'exited',"
                                   "status_at = ?,waiting_for = '',end_reason = CASE WHEN end_reason = '' THEN ?"
                                   " ELSE end_reason END WHERE id = ?", (now(), now(), detail[:500], staff_session_id))
                if row["state"] in (*ACTIVE, "recovering"):
                    await conn.execute("UPDATE execution_attempts SET state = 'cancelled',updated_at = ? WHERE id = ?",
                                       (now(), row["id"]))
                    if fresh_observation:
                        await record_fault(conn, row["id"], "cancelled", cancelled_by="system")
                await record_owned_exit(conn, attempt_id=row["id"], staff_session_id=staff_session_id,
                                        host_generation=generation, provider_session_ref=row["provider_session_ref"])
            elif row["runtime_kind"] == "cli" and row["state"] in ACTIVE:
                # The daemon has proved this exact terminal stopped. A missing report must not
                # strand its task behind a logically running attempt or invent a completed result.
                await conn.execute("UPDATE execution_attempts SET state = 'failed',updated_at = ? WHERE id = ?"
                                   " AND state IN ('queued','starting','running','waiting')",
                                   (now(), row["id"]))
                if fresh_observation:
                    await record_fault(conn, row["id"], "runtime_error")
                await conn.execute("UPDATE staff_sessions SET ended_at = COALESCE(ended_at,?),status = 'exited',"
                                   "status_at = ?,waiting_for = '' WHERE id = ?", (now(), now(), staff_session_id))
            elif row["runtime_kind"] == "daedalus":
                await _settle_ended_in(app, conn, staff_session_id)
            after = await one(conn, "SELECT status FROM staff_sessions WHERE id = ?", (staff_session_id,))
            if (bus is not None and row["runtime_kind"] != "cli" and before is not None
                    and before["status"] != "exited" and after["status"] == "exited"):
                event = await bus.persist_in(conn, "staff.status", {"status": "exited", "previous": before["status"],
                                             "detail": detail, "actor": "system"},
                                             project_id=row["project_id"], staff_id=row["worker_staff_id"],
                                             session_id=before["session_id"])
        if event is not None:
            bus.announce_committed(event)
        if row["runtime_kind"] == "cli":
            if await binding(app, row["id"]) is not None:
                try:
                    await reconcile(app, row["id"])
                except Exception:
                    # The terminal exit remains an exact observation; the resource slot stays
                    # held until a later probe proves the whole attempt group empty.
                    logger.exception("the exited terminal's attempt containment could not be reconciled")
        return True


async def settle_previous_host(app: Application, task_id: str) -> bool:
    """Close the card's attempt when an earlier host left it recovering and its runtime is gone."""
    row = await app.db.fetchone("SELECT current_attempt_id FROM board_tasks WHERE id = ?", (task_id,))
    if row is None or not row["current_attempt_id"]:
        return False
    return await settle_previous_attempt(app, row["current_attempt_id"])


async def settle_previous_attempt(app: Application, attempt_id: str) -> bool:
    """Close an attempt an earlier host left recovering, once its runtime is proved gone.

    A restart marks every live attempt recovering, and only an exit observed under the current
    generation used to release one. A member released after the restart, or a native run that died
    with the old process, therefore held its card for good: every reassignment was refused with
    "stop or reconcile the current execution". The attempt is closed only on proof — its session
    ended and its runtime cannot be running: a native run lives inside the host process, so an
    earlier generation's run cannot still be running; a terminal either has the daemon's recorded
    exit of that exact instance, or the one daemon that now answers for its environment does not run
    it (see ``Terminals.runs_nowhere``).

    The second proof for a terminal exists because the first can never arrive for a terminal whose
    row was pruned, or whose daemon was restarted while no host was watching: such an attempt stayed
    recovering for forty days and, being an unended writer, refused every contained writer in every
    project. A terminal whose row still says running is left to the daemon reconcile, which settles
    it within a minute; a contained attempt is left to its own containment proof.
    """
    candidate = await _previous_host_candidate(app, attempt_id)
    if candidate is None:
        return False
    if candidate["runtime_kind"] == "daedalus":
        runtime_ref, observed, proof = candidate["native_run_id"] or "", "cancelled", "its native run ended with that host"
    elif candidate["exit_proof"]:
        runtime_ref, observed, proof = candidate["terminal_id"], "exited", "its terminal's daemon recorded the exit"
    elif (candidate["contained"] or (candidate["terminal_status"] or "missing") == "running"
          or not candidate["env"] or not await _runs_nowhere(app, candidate["env"], candidate["terminal_id"])):
        return False
    else:
        runtime_ref, observed = candidate["terminal_id"], "gone"
        proof = f"the {candidate['env']} terminal service does not run its terminal"
    async with app.db.transaction() as conn:
        current = await _previous_host_candidate_in(app, conn, attempt_id)
        if (current is None or current["host_generation"] != candidate["host_generation"]
                or (observed == "gone" and current["terminal_status"] == "running")):
            return False
        await conn.execute("INSERT OR IGNORE INTO runtime_exit_observations(attempt_id,runtime_ref,provider_session_ref,"
                           "staff_session_id,contract_revision,host_generation,runtime_kind,runtime_instance,"
                           "observed_status,observed_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (current["id"], runtime_ref, current["provider_session_ref"], current["staff_session_id"],
                            current["contract_revision"], current["host_generation"], current["runtime_kind"],
                            current["runtime_instance"], observed, now()))
        changed = await conn.execute("UPDATE execution_attempts SET state = 'cancelled',updated_at = ?"
                                     " WHERE id = ? AND state = 'recovering'", (now(), current["id"]))
        if changed.rowcount != 1:
            return False
        await record_fault(conn, current["id"], "cancelled", cancelled_by="system")
    logger.info("closed attempt %s of task %s in project %s (member %s), left recovering by host generation %s"
                " since %s: %s", current["id"], current["task_id"], current["project_id"], current["staff_id"],
                current["host_generation"], current["updated_at"], proof)
    return True


async def settle_previous_hosts(app: Application) -> int:
    """Try every attempt an earlier host left recovering; returns how many were closed.

    Settling only when a card was touched left an attempt nobody reassigned recovering for good,
    and it refused contained writers in every other project while it did."""
    async with app.db.transaction() as conn:
        generation = await app.executions._host(conn)
        async with conn.execute("SELECT id FROM execution_attempts WHERE state = 'recovering' AND host_generation < ?"
                                " ORDER BY updated_at,id", (generation,)) as cursor:
            attempts = [row["id"] for row in await cursor.fetchall()]
    closed = 0
    for attempt_id in attempts:
        try:
            closed += await settle_previous_attempt(app, attempt_id)
        except Exception:
            logger.exception("the recovering attempt %s could not be settled", attempt_id)
    return closed


async def sweep_previous_hosts(app: Application, *, interval: float = PREVIOUS_HOST_SWEEP_SECONDS) -> None:
    """Settle earlier hosts' attempts at start, once the terminal services had their chance to
    connect, and then slowly: a session ends, or a daemon is replaced, long after the start."""
    terminals = getattr(app, "extensions", {}).get("terminals")
    if terminals is not None:
        for env, link in terminals.links.items():
            if link.run_dir is not None:
                await terminals.wait_available(env, timeout=60.0)
    while True:
        try:
            await settle_previous_hosts(app)
        except Exception:
            logger.exception("the sweep of earlier hosts' attempts failed")
        await asyncio.sleep(interval)


async def _runs_nowhere(app: Application, env: str, terminal_id: str) -> bool:
    terminals = getattr(app, "extensions", {}).get("terminals")
    return terminals is not None and await terminals.runs_nowhere(env, terminal_id)


async def _previous_host_candidate(app: Application, attempt_id: str) -> dict[str, Any] | None:
    async with app.db.transaction() as conn:
        return await _previous_host_candidate_in(app, conn, attempt_id)


async def _previous_host_candidate_in(app: Application, conn: aiosqlite.Connection,
                                      attempt_id: str) -> dict[str, Any] | None:
    """The attempt, when an earlier host left it recovering and its session has ended; else None."""
    generation = await app.executions._host(conn)
    row = await one(conn,
        "SELECT a.id,a.task_id,a.state,a.host_generation,a.runtime_kind,a.provider_session_ref,a.runtime_instance,"
        "a.native_run_id,a.staff_session_id,a.contract_revision,a.updated_at,s.ended_at,s.staff_id,t.project_id"
        " FROM execution_attempts a LEFT JOIN staff_sessions s ON s.id = a.staff_session_id"
        " LEFT JOIN board_tasks t ON t.id = a.task_id WHERE a.id = ?", (attempt_id,))
    if (row is None or row["state"] != "recovering" or row["host_generation"] >= generation
            or not row["staff_session_id"] or not row["ended_at"]):
        return None
    found = dict(row)
    if row["runtime_kind"] == "daedalus":
        return found
    terminal_id = (row["provider_session_ref"] or "").removeprefix("terminal:")
    if row["runtime_kind"] != "cli" or not terminal_id:
        return None
    terminal = await one(conn, "SELECT env,status FROM terminals WHERE id = ?", (terminal_id,))
    launch = await one(conn, "SELECT env FROM harness_launches WHERE staff_session_id = ? AND terminal_id = ?"
                       " ORDER BY started_at DESC LIMIT 1", (row["staff_session_id"], terminal_id))
    found.update(
        terminal_id=terminal_id,
        terminal_status=terminal["status"] if terminal is not None else None,
        env=terminal["env"] if terminal is not None else launch["env"] if launch is not None else None,
        exit_proof=bool(row["runtime_instance"]) and await one(
            conn, "SELECT 1 FROM terminal_exit_observations WHERE terminal_id = ? AND runtime_instance = ?",
            (terminal_id, row["runtime_instance"])) is not None,
        contained=await one(conn, "SELECT 1 FROM attempt_resource_bindings WHERE attempt_id = ?"
                            " UNION ALL SELECT 1 FROM writer_attempt_bindings WHERE attempt_id = ?",
                            (attempt_id, attempt_id)) is not None,
    )
    return found


async def settle_ended(app: Application, staff_session_id: str) -> bool:
    """Close the native execution of a session that has ended, once its current run is over.

    A release ended the member's session and stopped its run, but the execution stayed running:
    the run's exit, seen afterwards, closed only an execution someone had asked to stop, so the
    card stayed bound to it and dropping or blocking it was refused with "stop or reconcile the
    current execution". An ended session runs nothing more, and the observed exit of the
    execution's current run, or no run at all, is the proof that nothing runs now. Called when the
    session ends and when a run's exit is observed, since either can come last; marking the
    execution recovering before the stop instead let the exit end the session in the system's
    words, and the release's own end, with who released it, was never announced."""
    async with app.db.transaction() as conn:
        return await _settle_ended_in(app, conn, staff_session_id)


async def _settle_ended_in(app: Application, conn: aiosqlite.Connection, staff_session_id: str) -> bool:
    generation = await app.executions._host(conn)
    row = await one(conn, "SELECT a.id,a.native_run_id FROM execution_attempts a JOIN staff_sessions s ON s.id = a.staff_session_id"
                    " WHERE a.staff_session_id = ? AND a.state IN ('queued','starting','running','waiting')"
                    " AND a.runtime_kind = 'daedalus' AND a.host_generation = ? AND s.ended_at IS NOT NULL",
                    (staff_session_id, generation))
    if row is None:
        return False
    if row["native_run_id"]:
        proof = await one(conn, "SELECT 1 FROM runtime_exit_observations WHERE attempt_id = ? AND runtime_ref = ?",
                          (row["id"], row["native_run_id"]))
        if proof is None:
            return False
    changed = await conn.execute("UPDATE execution_attempts SET state = 'cancelled',updated_at = ?"
                                 " WHERE id = ? AND state IN ('queued','starting','running','waiting')", (now(), row["id"]))
    if changed.rowcount != 1:
        return False
    await record_fault(conn, row["id"], "cancelled", cancelled_by="system")
    return True


async def adopt_surviving_cli(app: Application, staff_session_id: str) -> bool:
    """Take up under this host the attempt of a command-line member whose terminal outlived a restart.

    A restart marks every live attempt recovering, which is right while nobody knows whether its
    process survived. A terminal does survive, in its daemon, and the member taken up again went on
    working; but its attempt stayed recovering under the old generation, and every report it made
    was refused as superseded (eleven of fifty-nine finished turns lost their report so). The
    attempt is taken up only on proof that it is the same live runtime: its session is open on that
    terminal, the terminal still runs in the daemon instance the attempt started in with no exit
    recorded, the card still names this attempt under the same contract, and nothing asked for it to
    stop. An attempt made recovering by a stop, a deadline or a cancellation stays as it is, and a
    contained launch, whose bindings belong to the old generation, is left to its own release.
    """
    async with app.db.transaction() as conn:
        generation = await app.executions._host(conn)
        row = await one(conn,
            "SELECT a.id,a.task_id,a.host_generation FROM execution_attempts a"
            " JOIN staff_sessions s ON s.id = a.staff_session_id"
            " JOIN board_tasks t ON t.id = a.task_id AND t.current_attempt_id = a.id"
            " AND t.contract_revision = a.contract_revision"
            " JOIN terminals m ON 'terminal:' || m.id = a.provider_session_ref AND m.id = s.terminal_id"
            " WHERE a.staff_session_id = ? AND a.runtime_kind = 'cli' AND a.state = 'recovering'"
            " AND a.host_generation < ? AND s.ended_at IS NULL AND s.pause_requested = 0"
            " AND m.status = 'running' AND a.runtime_instance IS NOT NULL AND m.ptyd_instance = a.runtime_instance"
            " AND NOT EXISTS (SELECT 1 FROM terminal_exit_observations x WHERE x.terminal_id = m.id"
            " AND x.runtime_instance = m.ptyd_instance)"
            " AND NOT EXISTS (SELECT 1 FROM runtime_exit_observations e WHERE e.attempt_id = a.id)"
            " AND NOT EXISTS (SELECT 1 FROM attempt_faults f WHERE f.attempt_id = a.id)"
            " AND NOT EXISTS (SELECT 1 FROM attempt_phase_clocks c WHERE c.attempt_id = a.id AND c.outcome = 'timed_out')"
            " AND NOT EXISTS (SELECT 1 FROM attempt_resource_bindings r WHERE r.attempt_id = a.id)"
            " AND NOT EXISTS (SELECT 1 FROM writer_attempt_bindings w WHERE w.attempt_id = a.id)"
            " AND NOT EXISTS (SELECT 1 FROM lifecycle_owners o WHERE o.child_kind = 'execution_attempt'"
            " AND o.child_id = a.id AND o.cancel_state != 'active')"
            " AND NOT EXISTS (SELECT 1 FROM lifecycle_parents p WHERE p.parent_kind = 'task'"
            " AND p.parent_id = a.task_id AND p.cancel_state != 'active')"
            " AND NOT EXISTS (SELECT 1 FROM effect_outbox o WHERE o.kind = 'task.stop'"
            " AND o.state IN ('pending','claimed','unknown')"
            " AND json_extract(o.payload_json,'$.control.task_id') = a.task_id)",
            (staff_session_id, generation))
        if row is None:
            return False
        changed = await conn.execute("UPDATE execution_attempts SET state = 'running',host_generation = ?,updated_at = ?"
                                     " WHERE id = ? AND state = 'recovering' AND host_generation = ?",
                                     (generation, now(), row["id"], row["host_generation"]))
        if changed.rowcount != 1:
            return False
    logger.info("took up attempt %s of task %s, whose terminal outlived host generation %s",
                row["id"], row["task_id"], row["host_generation"])
    return True


async def _stop_reason(conn: aiosqlite.Connection, attempt_id: str, observed_status: str) -> str:
    """Why the host stopped an owned runtime, in words for the session's end and its event."""
    clock = await one(conn, "SELECT phase,started_at,deadline_at FROM attempt_phase_clocks"
                      " WHERE attempt_id = ? AND outcome = 'timed_out'", (attempt_id,))
    if clock is not None:
        allowed = datetime.fromisoformat(clock["deadline_at"]) - datetime.fromisoformat(clock["started_at"])
        return (f"the host stopped it: its {clock['phase']} phase passed its deadline of"
                f" {round(allowed.total_seconds())} s; the run ended {observed_status}")
    return f"the host stopped it on a cancellation; the run ended {observed_status}"
