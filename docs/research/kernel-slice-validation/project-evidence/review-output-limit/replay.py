"""Exercise the exact original failed B receipt against an isolated copy of its ledger."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from unittest.mock import patch

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('bundle', type=Path, help='reproduced 8bd05353 or 2c2a12b4 release directory')
parser.add_argument('archive', type=Path, help='authorized owner-only original capability-filtered field archive')
args = parser.parse_args()
if args.bundle.name not in {
    '8bd05353353f4180ea80e75de390cf335d21230390a058616f5c2af7d4b9b675',
    '2c2a12b4a15cedf73f7160b967db0195d5f71b91d8e98da9356a23af37c11197',
}:
    parser.error('expected the sealed original or corrected release')
bundle = args.bundle.resolve()
inventory = hashlib.sha256()
for file in sorted(bundle.rglob('*')):
    if file.is_symlink():
        parser.error('expected a bundle without symlinked inputs')
    if file.is_file():
        inventory.update(file.relative_to(bundle).as_posix().encode() + b'\0' + hashlib.sha256(file.read_bytes()).digest())
if inventory.hexdigest() != args.bundle.name:
    parser.error('bundle contents differ from the sealed release')
sys.path.insert(0, str(bundle))
from collab_runtime.store import digest
from private_empty_review_retry import FLAG, ORIGINAL, STEP, _event, _facts, _id, _receipt, eligible, pin_receipt
from private_mission import Run
from private_mission_transport import NativeTurnFailed, identity, submission_receipt_digest
from private_review_receipt_wait import retry_or_stop

source = (args.archive.resolve() / 'private-runs/season-private-test-cc9b0d24a785a94d'
          / 'opportunity-round-1')
evidence = (Path(__file__).resolve().parents[2] / 'capability-filtered-2024-windows/field-evidence/B-technical-stop.json')
expected = json.loads(evidence.read_bytes())['failed_original_review']['native_receipt_sha256']
source_db = source / 'mission.sqlite'
if source_db.is_symlink() or any(source_db.with_name(source_db.name + suffix).exists() for suffix in ('-wal', '-journal')):
    parser.error('use the checkpointed original archive')
proof = {}


def guard(event, _):
    if event.startswith(('socket.', 'subprocess.', 'os.exec', 'os.fork', 'os.posix_spawn')) or event == 'os.system':
        raise AssertionError(event)


sys.addaudithook(guard)
with closing(sqlite3.connect(source_db.as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
    db.row_factory = sqlite3.Row
    original, = db.execute("SELECT mission,id,binding,payload,native_id FROM attempts WHERE step='independent-review' AND state='failed'")
    mid, aid, binding, text, native_id = original
    config = json.loads((source / 'contract.json').read_bytes())
    facts = _facts(db, mid, config, ORIGINAL)
    receipt = _receipt(db, facts)
    assert aid == _id(mid, ORIGINAL) and config[FLAG] is True and NativeTurnFailed(receipt).native_id == native_id
    assert submission_receipt_digest(receipt) == expected and len(receipt['provider_requests']) == 1
    assert not _event(db, mid, aid, 'empty_review_receipt')
    proof = dict(original_receipt_sha256=expected, bound_native_receipt=True, release=args.bundle.name,
                 retry_eligible=eligible(db, mid, config), actual_original_provider_requests=1,
                 external_gets=0, external_sends=0, actual_new_model_requests=0)

if args.bundle.name.startswith('2c2a12b4'):
    assert proof['retry_eligible']
    calls = []

    class RecordedRetry:
        def __init__(self, config):
            self.config = config

        def receipt(self, packet, *, submit):
            assert packet['mission'] == mid and packet['payload'] == json.loads(text)
            assert packet['attempt'] == _id(mid, STEP) and packet['binding'] != binding
            assert self.config['hostname'] == receipt['hostname'] and self.config['sha256'] == receipt['source_sha256']
            calls.append(submit)
            replacement_native = 'offline-simulated-review-output-limit'
            outcome = {**receipt, **identity(packet), 'native_id': replacement_native,
                       'fingerprint': digest([packet, 'closed']), 'receipt_replay': not submit,
                       'turns': [{**receipt['turns'][0], 'turn_id': replacement_native}],
                       'provider_requests': [{**receipt['provider_requests'][0], 'provider_response_id': 'offline-simulated'}]}
            raise NativeTurnFailed(outcome)

    with tempfile.TemporaryDirectory(prefix="hermes-review-output-replay-") as temp:
        state = Path(temp)
        with closing(sqlite3.connect(source_db.as_uri()+'?mode=ro&immutable=1',uri=True)) as db, closing(sqlite3.connect(state / 'mission.sqlite')) as copy:
            db.backup(copy)
        shutil.copyfile(source / 'contract.json', state / 'contract.json')
        shutil.copytree(source / 'receipts', state / 'receipts')
        with patch('private_mission.Route', RecordedRetry):
            run = Run(state, config)
            author = facts[0]['agent']
            pin_receipt(run, facts[1], receipt, run.closed_routes[author])
            outcome = retry_or_stop(run, mid)
            replay = retry_or_stop(run, mid)
        assert replay == outcome and outcome['development_starts'] == 0
        assert outcome['release_blocked'] == 'independent_review_unavailable'
        assert outcome['review_failure']['reason'] == 'retry_failed' and calls == [True, False]
        with closing(sqlite3.connect((state / 'mission.sqlite').as_uri()+'?mode=ro',uri=True)) as db:
            retry_count, = db.execute('SELECT COUNT(*) FROM attempts WHERE mission=? AND step=?', (mid,STEP)).fetchone()
            assert retry_count == 1
            for table in ('native_review_decisions', 'native_development_attempts', 'release_candidates'):
                assert not db.execute('SELECT 1 FROM '+table+' WHERE mission=?', (mid,)).fetchone()
        proof.update(simulated_retry_submissions=1, simulated_retry_readbacks=1,
                     test_outcome=outcome['review_failure']['reason'], zero_admissions_development_candidates=True,
                     repeated_same_technical_outcome=True)
else:
    assert not proof['retry_eligible']
print(json.dumps(proof, indent=2, sort_keys=True))
