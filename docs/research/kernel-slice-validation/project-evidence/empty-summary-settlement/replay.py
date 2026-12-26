"""Exercise an exact frozen empty summary on a disposable copy without any native submissions."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch


def read(path):
    return json.loads(path.read_bytes())


def deny_external(event, _):
    if event.startswith(('socket.', 'subprocess.', 'os.fork', 'os.exec', 'os.posix_spawn')) or event == 'os.system':
        raise AssertionError(event)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('controller', type=Path)
    parser.add_argument('candidate', type=Path)
    args = parser.parse_args()
    proof_path = Path(__file__).resolve().parents[2] / 'unseen-text-windows/field-evidence/A-summary-terminal.json'
    original = read(proof_path)
    installed = args.controller.resolve()
    sources = sha256()
    for file in sorted(installed.rglob('*')):
        if file.is_symlink():
            raise ValueError('expected sealed original controller files')
        if file.is_file():
            sources.update(file.relative_to(installed).as_posix().encode() + b'\0' + sha256(file.read_bytes()).digest())
    assert sources.hexdigest() == original['controller_release']
    sys.path[:0] = [str(args.candidate.resolve()), str(installed)]
    sys.addaudithook(deny_external)

    from collab_runtime.store import digest
    from private_empty_summary import EVENT, FLAG, STEP, group_result, settled
    from private_mission import Run
    from private_mission_transport import NativeTurnFailed, submission_receipt_digest

    archive = args.archive.resolve()
    mission = (archive / 'A/peer-mission').read_text().strip()
    original_state = archive / 'private-runs' / mission
    database = original_state / 'mission.sqlite'
    assert database.is_file() and not database.is_symlink()
    assert not any(database.with_name(database.name + ext).exists() for ext in ('-wal', '-journal'))
    config = read(original_state / 'contract.json')
    assert FLAG not in config and settled(original_state, config) is None
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        aid, state, binding, payload = db.execute('SELECT id,state,binding,payload FROM attempts WHERE step=?', (STEP,)).fetchone()
        assert state == 'unknown' and aid == 'turn:' + digest([mission, STEP])
    payload = json.loads(payload)
    packet = dict(mission=mission, attempt=aid, binding=binding, payload=payload)
    assert digest(packet) == original['original_worker_packet_sha256']
    receipt_path = original_state / 'receipts' / (digest(aid) + '.json')
    receipt = read(receipt_path)
    assert not NativeTurnFailed(receipt).native_id and receipt['source_sha256'] == original['worker_sha256']
    assert submission_receipt_digest(receipt) == original['normalized_controller_receipt_sha256']
    before = {file.relative_to(original_state): sha256(file.read_bytes()).hexdigest()
              for file in original_state.rglob('*') if file.is_file()}
    interactions = []

    class RecordedOriginalRoute:
        def __init__(self, route):
            self.config = route

        def receipt(self, request, *, submit):
            assert request == packet and submit is False and not interactions
            assert self.config['sha256'] == receipt['source_sha256']
            interactions.append('query_exact_original')
            raise NativeTurnFailed(receipt)

        def query_terminal(self, request, *, mode):
            assert mode == 'closed'
            return self.receipt(request, submit=False)

    with TemporaryDirectory(prefix='hermes-empty-summary-replay-') as temp:
        candidate_state = Path(temp) / 'original-copy'
        shutil.copytree(original_state, candidate_state)
        prospective = dict(config, **{FLAG: True})
        with patch('private_mission.Route', RecordedOriginalRoute):
            controller = Run(candidate_state, prospective)
            try:
                controller.turn(mission, STEP, config.get('lead', 'mac'), {k:v for k,v in payload.items() if k != 'messages'})
            except NativeTurnFailed:
                pass
            else:
                raise AssertionError('the original native turn was a failure')
            proof = settled(candidate_state, prospective)
            assert proof['receipt_sha256'] == original['original_worker_envelope_sha256']
            assert proof['development_starts'] == proof['packages'] == proof['private_preflight_passes'] == 0
            report = group_result(prospective, {'summary_failure': proof})
            assert report['native_turn_id'] == receipt['native_id'] and '未返回可见内容' in report['body']
            assert settled(candidate_state, prospective) == proof
        with closing(sqlite3.connect((candidate_state/'mission.sqlite').as_uri()+'?mode=ro', uri=True)) as db:
            assert db.execute('SELECT state FROM attempts WHERE id=?', (aid,)).fetchone() == ('failed',)
            assert db.execute('SELECT count(*) FROM attempts WHERE step=?', (STEP,)).fetchone() == (1,)
            assert db.execute('SELECT count(*) FROM journal WHERE subject=? AND event=?', (aid,EVENT)).fetchone() == (1,)
    assert interactions == ['query_exact_original']
    assert {file.relative_to(original_state): sha256(file.read_bytes()).hexdigest()
            for file in original_state.rglob('*') if file.is_file()} == before
    print(json.dumps(dict(original_controller=original['controller_release'], original_receipt_sha256=proof['receipt_sha256'],
                          original_archive_unchanged=True, archived_files=len(before), frozen_inserted_flag_only_in_copy=True,
                          historical_attempt_state='unknown', isolated_candidate_state='failed', technical_body_reconstructed=True,
                          known_builds=proof['development_starts'], actual_new_native_or_provider_calls=0,
                          recorded_original_queries=1, new_native_submits=0, external_sends=0,
                          candidate_summary_sha256=sha256((args.candidate/'private_empty_summary.py').read_bytes()).hexdigest()),indent=2))


if __name__ == '__main__':
    main()
