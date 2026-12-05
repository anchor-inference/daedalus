"""A report, ended row or stale runtime cannot stand in for physical exit evidence."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from daedalus.extensions.launch_controls import prepare_attempt
from daedalus.extensions.lifecycle import Lifecycle
from daedalus.extensions.orchestrator_domain import DomainConflict, apply_goal_revision
from daedalus.extensions.runtime_observations import (
    admit_native_run,
    adopt_surviving_cli,
    observe_exit,
    settle_previous_host,
    settle_previous_hosts,
)
from daedalus.staff_runtime import BoardTask
from daedalus.stores.control import ControlConflict, ControlDenied, ControlStore, Entity, Principal, Scope
from daedalus.stores.database import Database
from daedalus.stores.lifecycle import record_owned_exit
from daedalus.stores.outbox import OutboxStore
from daedalus.stores.staff import StaffStore
from daedalus.stores.writer_leases import WriterLeases
from tests.unit.test_execution_ownership import owner


async def native_session(db: Database) -> None:
    await db.execute("INSERT INTO sessions(id,tenant_id,project_id,title,created_at,last_message_at,metadata)"
                     " VALUES ('native','tenant','project','Work','now','now',?)",
                     (json.dumps({"staff_session_id": "staff-session"}),))
    await db.execute("INSERT INTO runs(id,tenant_id,session_id,status,created_at,updated_at)"
                     " VALUES ('run','tenant','native','running','now','now')")


async def bound_cli(db: Database, state: str = "running") -> None:
    await db.execute("UPDATE staff_sessions SET kind = 'cli',terminal_id = 'terminal' WHERE id = 'staff-session'")
    await db.execute("UPDATE execution_attempts SET runtime_kind = 'cli',provider_session_ref = 'terminal:terminal',"
                     "runtime_instance = 'daemon-one',state = ?", (state,))
    await db.execute("INSERT INTO terminals(id,env,owner_kind,cwd,status,created_at,ptyd_instance)"
                     " VALUES ('terminal','container','staff','/tmp','exited','now','daemon-one')")
    await db.execute("INSERT INTO terminal_exit_observations VALUES ('terminal','daemon-one','now')")


async def test_unexpected_cli_exit_frees_an_unreported_attempt(db: Database) -> None:
    store, identity, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store)
    try:
        await bound_cli(db)
        assert await observe_exit(app, staff_session_id="staff-session", runtime_ref="terminal",
                                  observed_status="exited", runtime_instance="daemon-one")
        row = await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,))
        session = await db.fetchone("SELECT status,ended_at FROM staff_sessions WHERE id = 'staff-session'")
        assert row is not None and row["state"] == "failed"
        assert session is not None and session["status"] == "exited" and session["ended_at"]
        assert (await db.fetchone("SELECT current_attempt_id FROM board_tasks WHERE id = 'task'"))[0] == identity.id
        assert not await db.fetchall("SELECT * FROM result_receipts")
    finally:
        store.release()


async def test_old_cli_exit_does_not_revive_a_superseded_attempt(db: Database) -> None:
    store, identity, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store)
    try:
        await bound_cli(db, "superseded")
        await db.execute("UPDATE board_tasks SET current_attempt_id = NULL WHERE id = 'task'")
        assert await observe_exit(app, staff_session_id="staff-session", runtime_ref="terminal",
                                  observed_status="exited", runtime_instance="daemon-one")
        assert (await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,)))[0] == "superseded"
        assert (await db.fetchone("SELECT current_attempt_id FROM board_tasks WHERE id = 'task'"))[0] is None
    finally:
        store.release()


async def test_cli_exit_preserves_a_completed_result(db: Database) -> None:
    store, identity, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store)
    try:
        await bound_cli(db, "completed")
        assert await observe_exit(app, staff_session_id="staff-session", runtime_ref="terminal",
                                  observed_status="exited", runtime_instance="daemon-one")
        assert (await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,)))[0] == "completed"
    finally:
        store.release()


async def test_done_report_and_ended_row_do_not_drain_owned_cancellation(db: Database) -> None:
    store, identity, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store, extensions={"effects": SimpleNamespace(notify=lambda: None)})
    lifecycle = Lifecycle(app)
    try:
        await native_session(db)
        await admit_native_run(app, "staff-session", "native", "run")
        async with db.transaction() as conn:
            await store.complete(conn, identity, outcome="complete")
        preview = await lifecycle.preview("task", "task")
        await lifecycle.cancel_command(Principal.operator({"via": "token", "user_id": 1}), "task", "task", "stop owned work",
                                       expected_entity_revision=preview["entity_revision"], expected_source_revision=1,
                                       preview_fingerprint=preview["preview_fingerprint"], client_operation_id="stop")
        await db.execute("UPDATE staff_sessions SET ended_at = 'now' WHERE id = 'staff-session'")
        async with db.transaction() as conn:
            assert not await record_owned_exit(conn, attempt_id=identity.id, staff_session_id="staff-session",
                                               host_generation=identity.host_generation, provider_session_ref="session:native")
        assert await lifecycle.drain_verified() == 0
        assert not await observe_exit(app, staff_session_id="staff-session", runtime_ref="run", observed_status="completed")
        await db.execute("UPDATE runs SET status = 'completed' WHERE id = 'run'")
        assert not await observe_exit(app, staff_session_id="staff-session", runtime_ref="different-run", observed_status="completed")
        assert await observe_exit(app, staff_session_id="staff-session", runtime_ref="run", observed_status="completed")
        assert await lifecycle.drain_verified() == 1
        assert (await lifecycle.preview("task", "task"))["cancel_state"] == "drained"
        assert (await db.fetchone("SELECT count(*) FROM runtime_exit_observations"))[0] == 1
    finally:
        store.release()


async def test_unknown_native_run_prevents_overlap_and_old_host_cannot_observe_exit(db: Database) -> None:
    store, _, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store)
    try:
        await native_session(db)
        await admit_native_run(app, "staff-session", "native", "run")
        with pytest.raises(ControlDenied, match="previous native run"):
            await admit_native_run(app, "staff-session", "native", "later-run")
        await db.execute("UPDATE runs SET status = 'completed' WHERE id = 'run'")
        store.release()
        store.acquire()
        await store.boot()
        assert not await observe_exit(app, staff_session_id="staff-session", runtime_ref="run", observed_status="completed")
        assert not await db.fetchall("SELECT * FROM runtime_exit_observations")
    finally:
        store.release()


async def test_goal_replacement_keeps_old_physical_work_owned_until_its_exact_exit(db: Database) -> None:
    store, identity, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store)
    operator = Principal.operator({"via": "cookie", "user_id": 1})
    try:
        await db.execute("INSERT INTO project_goal_revisions(project_id,goal_revision,body,origin_kind,created_at)"
                         " VALUES ('project',1,'Original objective','operator','now')")
        await native_session(db)
        await admit_native_run(app, "staff-session", "native", "run")
        control = ControlStore(db)
        revision = await control.revision(Scope("project", "project"), Entity("project", "project"))

        async def change(conn, mutation):
            return await apply_goal_revision(conn, project_id="project", expected_goal_revision=1,
                                             body="A revised objective", root_task_ids=["task"],
                                             origin_kind="operator", origin_ref="goal-edit",
                                             principal=operator, control=control, mutation=mutation)

        changed = await control.mutate(operator, Scope("project", "project"), "goal.revise", "revise",
                                       revision, Entity("project", "project"), {"body": "A revised objective"},
                                       change, effects=("lifecycle.stop",))
        stop = await db.fetchone("SELECT state,payload_json FROM effect_outbox WHERE id = ?",
                                 (changed["stop_effect_id"],))
        assert stop["state"] == "pending"
        assert json.loads(stop["payload_json"])["data"]["attempts"][0]["child_id"] == identity.id
        ownership = await db.fetchone("SELECT cancel_state FROM lifecycle_owners WHERE child_id = ?", (identity.id,))
        assert ownership["cancel_state"] == "requested"
        assert (await db.fetchone("SELECT current_attempt_id FROM board_tasks WHERE id = 'task'"))[0] is None
        assert (await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,)))[0] == "superseded"
        stopped = []
        live = SimpleNamespace(id="staff-session", staff=SimpleNamespace(id="worker"),
                               session_id="native", terminal_id=None)

        class Team:
            async def live(self, staff_session_id):
                return live if staff_session_id == live.id else None

            def execution_lock(self, staff_id):
                return asyncio.Lock()

        class Manager:
            async def stop_run(self, session_id, run_id):
                stopped.append((session_id, run_id))
                return True

        app.manager = Manager()
        app.extensions = {"staff": Team()}
        lifecycle = Lifecycle(app)
        outbox = OutboxStore(db)
        claim = await outbox.claim(("lifecycle.stop",))
        assert claim is not None and claim.id == changed["stop_effect_id"]
        assert claim.payload["attempts"][0]["runtime_ref"] == "run"
        await db.execute("UPDATE execution_attempts SET native_run_id = 'later' WHERE id = ?", (identity.id,))
        assert await lifecycle._stop_attempt(claim.payload["attempts"][0], claim, outbox.check) == "unknown"
        assert stopped == []
        await db.execute("UPDATE execution_attempts SET native_run_id = 'run' WHERE id = ?", (identity.id,))
        assert (await lifecycle.run(claim, outbox.check)).state == "unknown"
        assert await outbox.finish(claim, state="unknown", error="physical exit pending")
        assert stopped == [("native", "run")]
        staff = StaffStore(db)
        await db.execute("INSERT INTO staff(id,project_id,name,harness,created_by,created_at)"
                         " VALUES ('other-worker','project','Another worker','daedalus','operator','now')")
        await db.execute("INSERT INTO staff_sessions(id,staff_id,kind,task_id,status_at,started_at)"
                         " VALUES ('replacement','other-worker','daedalus','task','now','now')")
        member, replacement = await staff.get("other-worker"), await staff.session("replacement")
        task = BoardTask("task", "Work", "doing", project_id="project", assignee_staff_id="other-worker")
        with pytest.raises(ControlDenied, match="host-observed runtime exit"):
            await prepare_attempt(app, operator, member, task, replacement, fence_token="r" * 32)
        assert (await db.fetchone("SELECT count(*) FROM execution_attempts"))[0] == 1
        assert (await db.fetchone("SELECT count(*) FROM actor_grants"))[0] == 1
        await db.execute("UPDATE runs SET status = 'completed' WHERE id = 'run'")
        assert await observe_exit(app, staff_session_id="staff-session", runtime_ref="run", observed_status="completed")
        assert (await db.fetchone("SELECT cancel_state FROM lifecycle_owners WHERE child_id = ?", (identity.id,)))[0] == "drained"
        unknown = (await outbox.unknown(("lifecycle.stop",)))[0]
        proof = await lifecycle.reconcile(unknown)
        assert proof is not None and proof.state == "completed"
        assert await outbox.reconcile(unknown.id, generation=unknown.generation,
                                      state=proof.state, evidence=proof.evidence)
        successor = await prepare_attempt(app, operator, member, task, replacement, fence_token="r" * 32)
        assert successor.id != identity.id
        assert (await db.fetchone("SELECT current_attempt_id FROM board_tasks WHERE id = 'task'"))[0] == successor.id
        assert (await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,)))[0] == "superseded"
    finally:
        store.release()


async def test_goal_replacement_refuses_unbound_attempt_without_changing_goal(db: Database) -> None:
    store, identity, _ = await owner(db)
    operator = Principal.operator({"via": "cookie", "user_id": 1})
    try:
        await db.execute("INSERT INTO project_goal_revisions(project_id,goal_revision,body,origin_kind,created_at)"
                         " VALUES ('project',1,'Original objective','operator','now')")
        async with db.transaction() as conn:
            with pytest.raises(DomainConflict, match="no exact runtime binding"):
                await apply_goal_revision(conn, project_id="project", expected_goal_revision=1,
                                          body="A revised objective", root_task_ids=["task"],
                                          origin_kind="operator", origin_ref="goal-edit",
                                          principal=operator, control=ControlStore(db))
        assert (await db.fetchone("SELECT goal_revision FROM projects WHERE id = 'project'"))[0] == 1
        assert (await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,)))[0] == "queued"
        assert not await db.fetchall("SELECT * FROM scope_impacts")
    finally:
        store.release()


async def test_owned_cli_stop_rechecks_the_exact_terminal_inside_execution_lock(db: Database) -> None:
    store, identity, _ = await owner(db)
    try:
        await bound_cli(db)
        await db.execute("UPDATE lifecycle_owners SET cancel_state = 'requested' WHERE child_id = ?", (identity.id,))
        stopped = []
        lock = asyncio.Lock()
        live = SimpleNamespace(id="staff-session", staff=SimpleNamespace(id="worker"), terminal_id="replacement")

        class Team:
            def execution_lock(self, staff_id):
                assert staff_id == "worker"
                return lock

            async def live(self, staff_session_id):
                assert lock.locked()
                return live

            def runtime(self, staff):
                return self

            async def stop(self, current):
                assert lock.locked()
                stopped.append(current.terminal_id)

        app = SimpleNamespace(db=db, executions=store, extensions={"staff": Team()})
        lifecycle = Lifecycle(app)
        request = {"parent_kind": "task", "parent_id": "task", "generation": 1,
                   "source_revision": 1, "child_id": identity.id}
        async def check(_):
            await asyncio.sleep(0)
        assert await lifecycle._stop_attempt(request, None, check) == "unknown"
        assert stopped == []
        live.terminal_id = "terminal"
        assert await lifecycle._stop_attempt(request, None, check) == "unknown"
        assert stopped == ["terminal"]
    finally:
        store.release()


async def test_cancellation_scope_cannot_expand_after_preview(db: Database) -> None:
    store, _, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store, extensions={"effects": SimpleNamespace(notify=lambda: None)})
    lifecycle = Lifecycle(app)
    try:
        preview = await lifecycle.preview("task", "task")
        await db.execute("UPDATE lifecycle_owners SET cancel_state = 'unknown' WHERE child_id = 'attempt'")
        with pytest.raises(ControlConflict, match="changed after"):
            await lifecycle.cancel_command(Principal.operator({"via": "token", "user_id": 1}), "task", "task", "stop owned work",
                                           expected_entity_revision=preview["entity_revision"], expected_source_revision=1,
                                           preview_fingerprint=preview["preview_fingerprint"], client_operation_id="stop")
        assert (await db.fetchone("SELECT cancel_state FROM lifecycle_parents"))[0] == "active"
        assert not await db.fetchall("SELECT * FROM effect_outbox")
    finally:
        store.release()


async def test_cli_exited_row_and_different_daemon_do_not_release_attempt(db: Database) -> None:
    store, _, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store)
    try:
        await db.execute("UPDATE staff_sessions SET kind = 'cli',terminal_id = 'terminal' WHERE id = 'staff-session'")
        await db.execute("UPDATE execution_attempts SET runtime_kind = 'cli',provider_session_ref = 'terminal:terminal',"
                         "runtime_instance = 'daemon-one',state = 'recovering'")
        await db.execute("INSERT INTO terminals(id,env,owner_kind,cwd,status,created_at,ptyd_instance)"
                         " VALUES ('terminal','container','staff','/tmp','exited','now','daemon-one')")
        assert not await observe_exit(app, staff_session_id="staff-session", runtime_ref="terminal",
                                      observed_status="exited", runtime_instance="daemon-one")
        await db.execute("INSERT INTO terminal_exit_observations VALUES ('terminal','daemon-two','now')")
        assert not await observe_exit(app, staff_session_id="staff-session", runtime_ref="terminal",
                                      observed_status="exited", runtime_instance="daemon-two")
        assert (await db.fetchone("SELECT state FROM execution_attempts"))[0] == "recovering"
        await db.execute("INSERT INTO terminal_exit_observations VALUES ('terminal','daemon-one','now')")
        assert await observe_exit(app, staff_session_id="staff-session", runtime_ref="terminal",
                                  observed_status="exited", runtime_instance="daemon-one")
        assert (await db.fetchone("SELECT state FROM execution_attempts"))[0] == "cancelled"
        assert (await db.fetchone("SELECT count(*) FROM runtime_exit_observations"))[0] == 1
    finally:
        store.release()



async def restart(store) -> None:
    """Restart the host the way a deploy does: every live attempt is left recovering under the old generation."""
    store.release()
    store.acquire()
    await store.boot()


async def test_terminal_that_outlived_a_restart_still_releases_its_attempt(db: Database) -> None:
    store, identity, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store)
    try:
        await bound_cli(db, "running")
        await restart(store)
        assert (await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,)))[0] == "recovering"
        assert await observe_exit(app, staff_session_id="staff-session", runtime_ref="terminal",
                                  observed_status="exited", runtime_instance="daemon-one")
        assert (await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,)))[0] == "cancelled"
    finally:
        store.release()


async def test_settling_an_earlier_host_attempt_needs_an_ended_session_and_exit_proof(db: Database) -> None:
    store, identity, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store)
    try:
        await bound_cli(db, "recovering")
        assert not await settle_previous_host(app, "task")  # recovering under this host: not settled here
        await restart(store)
        assert not await settle_previous_host(app, "task")  # the session has not ended
        await db.execute("UPDATE staff_sessions SET ended_at = 'now',status = 'exited' WHERE id = 'staff-session'")
        await db.execute("UPDATE execution_attempts SET runtime_instance = 'daemon-two'")
        assert not await settle_previous_host(app, "task")  # the exit proof is for another daemon instance
        await db.execute("UPDATE execution_attempts SET runtime_instance = 'daemon-one'")
        assert await settle_previous_host(app, "task")
        assert (await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,)))[0] == "cancelled"
        assert (await db.fetchone("SELECT count(*) FROM runtime_exit_observations"))[0] == 1
        assert not await settle_previous_host(app, "task")
    finally:
        store.release()


async def test_a_native_run_of_an_earlier_host_is_settled_once_its_session_ended(db: Database) -> None:
    store, identity, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store)
    try:
        await restart(store)
        assert not await settle_previous_host(app, "task")
        await db.execute("UPDATE staff_sessions SET ended_at = 'now',status = 'exited' WHERE id = 'staff-session'")
        assert await settle_previous_host(app, "task")
        assert (await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,)))[0] == "cancelled"
    finally:
        store.release()


async def surviving_cli(db: Database) -> None:
    """A command-line attempt whose terminal is still running in the daemon instance it started in."""
    await db.execute("UPDATE staff_sessions SET kind = 'cli',terminal_id = 'terminal' WHERE id = 'staff-session'")
    await db.execute("UPDATE execution_attempts SET runtime_kind = 'cli',provider_session_ref = 'terminal:terminal',"
                     "runtime_instance = 'daemon-one',state = 'running'")
    await db.execute("INSERT INTO terminals(id,env,owner_kind,cwd,status,created_at,ptyd_instance)"
                     " VALUES ('terminal','container','staff','/tmp','running','now','daemon-one')")


async def test_a_terminal_alive_after_a_restart_takes_its_attempt_up_again(db: Database) -> None:
    """A member whose terminal outlived a deploy went on working, but its attempt stayed recovering
    under the old host generation, and every report it made was refused as superseded."""
    store, identity, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store)
    try:
        await surviving_cli(db)
        await restart(store)
        with pytest.raises(ControlDenied, match="superseded"):
            async with db.transaction() as conn:
                await store.check_staff(conn, "staff-session")
        assert await adopt_surviving_cli(app, "staff-session")
        row = await db.fetchone("SELECT state,host_generation FROM execution_attempts WHERE id = ?", (identity.id,))
        assert row["state"] == "running" and row["host_generation"] == store.generation
        async with db.transaction() as conn:
            assert (await store.check_staff(conn, "staff-session")).id == identity.id
        assert not await adopt_surviving_cli(app, "staff-session")
    finally:
        store.release()


@pytest.mark.parametrize("change", [
    "UPDATE terminals SET status = 'exited'",
    "UPDATE terminals SET ptyd_instance = 'daemon-two'",
    "UPDATE staff_sessions SET ended_at = 'now'",
    "UPDATE board_tasks SET current_attempt_id = NULL",
    "UPDATE board_tasks SET contract_revision = 2",
    "INSERT INTO terminal_exit_observations VALUES ('terminal','daemon-one','now')",
])
async def test_an_attempt_is_taken_up_only_on_proof_its_runtime_is_the_same_and_alive(db: Database, change: str) -> None:
    store, identity, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store)
    try:
        await surviving_cli(db)
        await restart(store)
        await db.execute(change)
        assert not await adopt_surviving_cli(app, "staff-session")
        assert (await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,)))[0] == "recovering"
    finally:
        store.release()


class FakeTerminals:
    """The terminal service as the settling sees it: which environments' daemons run which terminals."""

    def __init__(self, running: dict[str, set[str]] | None = None) -> None:
        self.running = running if running is not None else {"host": set(), "container": set()}
        self.asked: list[tuple[str, str]] = []

    async def runs_nowhere(self, env: str, terminal_id: str) -> bool:
        self.asked.append((env, terminal_id))
        return env in self.running and terminal_id not in self.running[env]


async def vanished_cli(db: Database, store) -> None:
    """The stand's attempt: a Claude Code member of an earlier host, its session ended while the host
    was away, its terminal row pruned since, and no exit the daemon ever recorded for it."""
    await db.execute("UPDATE staff_sessions SET kind = 'cli',terminal_id = 'terminal' WHERE id = 'staff-session'")
    await db.execute("UPDATE execution_attempts SET runtime_kind = 'cli',provider_session_ref = 'terminal:terminal',"
                     "runtime_instance = 'daemon-one',state = 'running'")
    await db.execute("INSERT INTO harness_launches(launch_id,staff_session_id,harness,env,terminal_id,started_at,ended_at)"
                     " VALUES ('launch','staff-session','claude','host','terminal','2026-10-26','2026-10-26')")
    await restart(store)
    await db.execute("UPDATE staff_sessions SET ended_at = 'now',status = 'exited',"
                     "end_reason = 'Claude Code ended while the host was away' WHERE id = 'staff-session'")


async def test_an_attempt_whose_terminal_vanished_stops_blocking_every_contained_writer(db: Database) -> None:
    """Forty days recovering: no terminal row, no exit observation, and every contained writer in
    every project refused because of it, until the row was closed by hand."""
    store, identity, _ = await owner(db)
    terminals = FakeTerminals()
    app = SimpleNamespace(db=db, executions=store, extensions={"terminals": terminals})
    try:
        await vanished_cli(db, store)
        with pytest.raises(ControlConflict, match='uncontained writable worker has not ended: member "Worker"'
                           ' on task "Work" in project "Work", attempt attempt started .* ago and recovering'
                           " since an earlier host start for"):
            await WriterLeases(store).acquire("project")
        assert await settle_previous_hosts(app) == 1
        assert terminals.asked == [("host", "terminal")]
        row = await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,))
        assert row["state"] == "cancelled"
        observation = await db.fetchone("SELECT runtime_ref,runtime_instance,observed_status FROM runtime_exit_observations")
        assert tuple(observation) == ("terminal", "daemon-one", "gone")
        assert (await db.fetchone("SELECT kind FROM attempt_faults WHERE attempt_id = ?", (identity.id,)))[0] == "cancelled"
        assert (await WriterLeases(store).acquire("project")).revision == 1
        assert await settle_previous_hosts(app) == 0
    finally:
        store.release()


@pytest.mark.parametrize("case", ["daemon runs it", "daemon unreachable", "row still running", "session open",
                                  "contained", "environment unknown", "this host's attempt"])
async def test_a_vanished_terminal_is_proof_only_when_the_live_daemon_says_so(db: Database, case: str) -> None:
    store, identity, _ = await owner(db)
    terminals = FakeTerminals({"host": {"terminal"}} if case == "daemon runs it" else
                              {"container": set()} if case == "daemon unreachable" else None)
    app = SimpleNamespace(db=db, executions=store, extensions={"terminals": terminals})
    try:
        await vanished_cli(db, store)
        if case == "row still running":
            await db.execute("INSERT INTO terminals(id,env,owner_kind,cwd,status,created_at,ptyd_instance)"
                             " VALUES ('terminal','host','staff','/tmp','running','now','daemon-one')")
        elif case == "session open":
            await db.execute("UPDATE staff_sessions SET ended_at = NULL WHERE id = 'staff-session'")
        elif case == "contained":
            await db.execute("PRAGMA foreign_keys = OFF")  # the folder it would name is beside the point
            await db.execute("INSERT INTO writer_attempt_bindings(attempt_id,project_id,host_generation,env,"
                             "daemon_instance,folder_id,folder_path_digest,launch_workspace_digest,state,"
                             "created_at,updated_at) VALUES ('attempt','project','1','host','daemon-one','folder',"
                             "'digest','digest','reserved','now','now')")
            await db.execute("PRAGMA foreign_keys = ON")
        elif case == "environment unknown":
            await db.execute("DELETE FROM harness_launches")
        elif case == "this host's attempt":
            await db.execute("UPDATE execution_attempts SET host_generation = ?", (store.generation,))
        assert await settle_previous_hosts(app) == 0
        assert not await settle_previous_host(app, "task")
        assert (await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,)))[0] == "recovering"
        assert (await db.fetchone("SELECT count(*) FROM runtime_exit_observations"))[0] == 0
    finally:
        store.release()


async def test_an_exited_terminal_row_settles_through_its_environment(db: Database) -> None:
    """A row kept but marked lost (its daemon was replaced) carries no exit observation either."""
    store, identity, _ = await owner(db)
    app = SimpleNamespace(db=db, executions=store, extensions={"terminals": FakeTerminals()})
    try:
        await vanished_cli(db, store)
        await db.execute("DELETE FROM harness_launches")
        await db.execute("INSERT INTO terminals(id,env,owner_kind,cwd,status,created_at,ptyd_instance)"
                         " VALUES ('terminal','container','staff','/tmp','lost','now','daemon-one')")
        assert await settle_previous_host(app, "task")
        assert app.extensions["terminals"].asked == [("container", "terminal")]
        assert (await db.fetchone("SELECT state FROM execution_attempts WHERE id = ?", (identity.id,)))[0] == "cancelled"
    finally:
        store.release()
