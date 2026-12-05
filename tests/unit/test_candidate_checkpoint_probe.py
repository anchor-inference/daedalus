"""A pinned candidate must read the exact parked bytes before its predecessor exits.

The candidate is a bot commit and the core version its lock pins. The core is a wheel, so the decoder
that has to read the parked bytes is the one installed in the preflight environment, held to the bytes
the wheel's RECORD says it shipped."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

import protocore.contracts.snapshot as snapshot_contract
import pytest

from launcher import update_drain
from launcher.update_drain import DrainRefused, verify_candidate_checkpoints

VERSION = '2.0.0b9'
RUNNING = Path(sys.executable).parents[1]
"""The environment the tests run in: it holds the real core wheel, installed by uv like any other."""


def candidate(repo: Path, version: str = VERSION) -> str:
    """A bot commit whose lock pins the core at ``version``."""
    repo.mkdir()
    (repo / 'uv.lock').write_text(f'version = 1\n\n[[package]]\nname = "protocore-rust"\nversion = "{version}"\n',
                                  encoding='utf-8')
    environment = dict(os.environ, GIT_AUTHOR_NAME='someone', GIT_AUTHOR_EMAIL='someone@example.invalid',
                       GIT_COMMITTER_NAME='someone', GIT_COMMITTER_EMAIL='someone@example.invalid')
    for args in (['init', '-q'], ['add', '.'], ['commit', '-qm', 'Candidate pinning the core']):
        subprocess.run(['git', '-C', str(repo), *args], check=True, env=environment, capture_output=True)
    return subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'], check=True,
                          capture_output=True, text=True).stdout.strip()


def preflight_env(venv: Path, decoder: Path, version: str = VERSION) -> Path:
    """A preflight environment holding a core wheel whose decoder is ``decoder``, recorded as shipped.

    The interpreter is the running one, linked the way uv links it, so the sandbox mounts the same runtime."""
    site = venv / 'lib' / 'python3.12' / 'site-packages'
    target = site / update_drain.CORE_DECODER
    target.parent.mkdir(parents=True)
    shutil.copyfile(decoder, target)
    dist = site / f'protocore_rust-{version}.dist-info'
    dist.mkdir()
    (dist / 'METADATA').write_text(f'Metadata-Version: 2.4\nName: protocore-rust\nVersion: {version}\n\n', encoding='utf-8')
    digest = base64.urlsafe_b64encode(hashlib.sha256(target.read_bytes()).digest()).rstrip(b'=').decode()
    (dist / 'RECORD').write_text(f'{update_drain.CORE_DECODER},sha256={digest},{target.stat().st_size}\n', encoding='utf-8')
    (venv / 'bin').mkdir()
    os.symlink(os.readlink(RUNNING / 'bin' / 'python'), venv / 'bin' / 'python')
    return venv


def saved_run(state: Path, saved: dict) -> tuple[list[dict], str]:
    state.mkdir()
    db_path = state / 'daedalus.sqlite'
    raw = json.dumps(saved)
    with sqlite3.connect(db_path) as conn:
        conn.execute('CREATE TABLE runs(id TEXT,tenant_id TEXT,session_id TEXT,status TEXT)')
        conn.execute('CREATE TABLE snapshots(run_id TEXT,session_id TEXT,snapshot TEXT,updated_at TEXT)')
        conn.execute("INSERT INTO runs VALUES ('parked','tenant','session','paused')")
        conn.execute('INSERT INTO snapshots VALUES (?,?,?,?)', ('parked', 'session', raw, 'when'))
    return ([{'run_id': 'parked', 'session_id': 'session', 'updated_at': 'when',
              'sha256': hashlib.sha256(raw.encode()).hexdigest()}], raw)


def test_candidate_decoder_reads_pinned_bytes_without_writing_state(tmp_path: Path) -> None:
    bot, state = tmp_path / 'bot', tmp_path / 'state'
    installed = update_drain.installed_core_version(RUNNING)
    assert installed, 'the test environment holds the core wheel'
    bot_sha = candidate(bot, installed)
    saved = {'schema_version': 7, 'run_id': 'parked', 'tenant_id': 'tenant',
             'session_id': 'session', 'model_name': 'model', 'history': []}
    references, _ = saved_run(state, saved)
    before = (state / 'daedalus.sqlite').read_bytes()
    # The real wheel, as uv installed it: its RECORD vouches for the decoder that reads the bytes.
    digest = verify_candidate_checkpoints(state, bot, RUNNING, bot_sha, installed, references)
    assert len(digest) == 64
    assert (state / 'daedalus.sqlite').read_bytes() == before
    with pytest.raises(DrainRefused, match='candidate checkout changed'):
        verify_candidate_checkpoints(state, bot, RUNNING, 'a' * 40, installed, references)
    with pytest.raises(DrainRefused, match='saved checkpoint changed'):
        verify_candidate_checkpoints(state, bot, RUNNING, bot_sha, installed,
                                     [{**references[0], 'sha256': '0' * 64}])
    with pytest.raises(DrainRefused, match='does not hold the candidate core'):
        verify_candidate_checkpoints(state, bot, tmp_path / 'missing-venv', bot_sha, installed, references)


def test_the_decoder_must_be_the_one_the_lock_pins_and_the_wheel_shipped(tmp_path: Path) -> None:
    """An environment last synced for another candidate, a lock that names another version, or a decoder
    edited after the wheel was installed would each answer for a core that is not the one about to run."""
    bot, state = tmp_path / 'bot', tmp_path / 'state'
    bot_sha = candidate(bot)
    references, _ = saved_run(state, {'schema_version': 7, 'run_id': 'parked', 'tenant_id': 'tenant',
                                      'session_id': 'session', 'model_name': 'model', 'history': []})
    venv = preflight_env(tmp_path / 'venv', Path(snapshot_contract.__file__))
    assert len(verify_candidate_checkpoints(state, bot, venv, bot_sha, VERSION, references)) == 64
    with pytest.raises(DrainRefused, match='lock does not name'):
        verify_candidate_checkpoints(state, bot, venv, bot_sha, '2.0.1', references)
    other = preflight_env(tmp_path / 'other-venv', Path(snapshot_contract.__file__), '2.0.0b8')
    with pytest.raises(DrainRefused, match='does not hold the candidate core'):
        verify_candidate_checkpoints(state, bot, other, bot_sha, VERSION, references)
    decoder = venv / 'lib' / 'python3.12' / 'site-packages' / update_drain.CORE_DECODER
    with decoder.open('a', encoding='utf-8') as handle:
        handle.write('\n# A decoder edited in place must not stand in for the one the wheel shipped.\n')
    with pytest.raises(DrainRefused, match='differs from the bytes its wheel shipped'):
        verify_candidate_checkpoints(state, bot, venv, bot_sha, VERSION, references)
    twice = preflight_env(tmp_path / 'twice', Path(snapshot_contract.__file__))
    shutil.copytree(next(twice.glob('lib/python3.12/site-packages/*.dist-info')),
                    twice / 'lib' / 'python3.12' / 'site-packages' / 'protocore_rust-2.0.0b8.dist-info')
    with pytest.raises(DrainRefused, match='does not hold the candidate core'):
        verify_candidate_checkpoints(state, bot, twice, bot_sha, VERSION, references)


@pytest.mark.parametrize('change', [
    {'session_id': 'different'},
    {'schema_version': 999},
    {'background_task_ids': ['unconfirmed']},
    {'open_intents': [{'state': 'DISPATCHED', 'outcome': 'pending'}]},
])
def test_candidate_decoder_refuses_incompatible_or_unsafe_snapshot(tmp_path: Path, change: dict) -> None:
    bot, state = tmp_path / 'bot', tmp_path / 'state'
    bot_sha = candidate(bot)
    venv = preflight_env(tmp_path / 'venv', Path(snapshot_contract.__file__))
    saved = {'schema_version': 7, 'run_id': 'parked', 'tenant_id': 'tenant',
             'session_id': 'session', 'model_name': 'model', 'history': [], **change}
    references, _ = saved_run(state, saved)
    with pytest.raises(DrainRefused, match='pinned candidate cannot read'):
        verify_candidate_checkpoints(state, bot, venv, bot_sha, VERSION, references)


def test_candidate_decoder_refuses_import_time_effect_before_it_runs(tmp_path: Path) -> None:
    bot, state = tmp_path / 'bot', tmp_path / 'state'
    marker = tmp_path / 'unexpected-effect'
    modified = tmp_path / 'snapshot.py'
    modified.write_text(Path(snapshot_contract.__file__).read_text(encoding='utf-8')
                        + f"\nopen({str(marker)!r}, 'w').write('bad')\n", encoding='utf-8')
    bot_sha = candidate(bot)
    # A wheel that shipped these bytes: the RECORD vouches for them, and the probe still refuses them.
    venv = preflight_env(tmp_path / 'venv', modified)
    references, _ = saved_run(state, {'schema_version': 7, 'run_id': 'parked',
                                      'tenant_id': 'tenant', 'session_id': 'session',
                                      'model_name': 'model', 'history': []})
    with pytest.raises(DrainRefused, match='pinned candidate cannot read'):
        verify_candidate_checkpoints(state, bot, venv, bot_sha, VERSION, references)
    assert not marker.exists()


@pytest.mark.parametrize('body', ['write', 'read', 'network'])
def test_candidate_function_cannot_reach_host_files_or_network(tmp_path: Path, body: str) -> None:
    bot, state = tmp_path / 'bot', tmp_path / 'state'
    marker = tmp_path / 'outside-sandbox'
    if body == 'read':
        marker.write_text('secret', encoding='utf-8')
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    listener.listen(1)
    try:
        statement = {
            'write': f"open({str(marker)!r}, 'w').write('bad')",
            'read': f"open({str(marker)!r}).read()",
            'network': f"__import__('socket').create_connection(('127.0.0.1', {listener.getsockname()[1]}), 1)",
        }[body]
        modified = tmp_path / 'snapshot.py'
        modified.write_text('from __future__ import annotations\n'
                            'def migrate_snapshot(saved):\n'
                            f'    {statement}\n'
                            '    return saved\n', encoding='utf-8')
        bot_sha = candidate(bot)
        venv = preflight_env(tmp_path / 'venv', modified)
        references, _ = saved_run(state, {'schema_version': 7, 'run_id': 'parked',
                                          'tenant_id': 'tenant', 'session_id': 'session',
                                          'model_name': 'model', 'history': []})
        with pytest.raises(DrainRefused, match='pinned candidate cannot read'):
            verify_candidate_checkpoints(state, bot, venv, bot_sha, VERSION, references)
        if body == 'write':
            assert not marker.exists()
        elif body == 'read':
            assert marker.read_text(encoding='utf-8') == 'secret'
    finally:
        listener.close()


def test_checkpoint_verification_stays_closed_without_sandbox(tmp_path: Path, monkeypatch) -> None:
    bot, state = tmp_path / 'bot', tmp_path / 'state'
    bot_sha = candidate(bot)
    venv = preflight_env(tmp_path / 'venv', Path(snapshot_contract.__file__))
    references, _ = saved_run(state, {'schema_version': 7, 'run_id': 'parked',
                                      'tenant_id': 'tenant', 'session_id': 'session',
                                      'model_name': 'model', 'history': []})
    monkeypatch.setattr(update_drain.shutil, 'which', lambda _: None)
    with pytest.raises(DrainRefused, match='read-only network-isolated sandbox'):
        verify_candidate_checkpoints(state, bot, venv, bot_sha, VERSION, references)
