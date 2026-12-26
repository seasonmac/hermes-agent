"""Verify the original A quote failure and the selector contract on the same source bytes."""
import argparse
from contextlib import closing
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys


def read(path):
    return json.loads(path.read_bytes())


def file_hash(path):
    return sha256(path.read_bytes()).hexdigest()


def deny_external(event, _):
    if event.startswith(('socket.', 'subprocess.', 'os.fork', 'os.exec', 'os.posix_spawn')) or event == 'os.system':
        raise AssertionError(event)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('sealed_release', type=Path)
    parser.add_argument('candidate_module', type=Path)
    args = parser.parse_args()
    evidence = Path(__file__).resolve().parents[2] / 'file-processing-windows/field-evidence/A-review-quote-audit.json'
    original = read(evidence)
    bundle = args.sealed_release.resolve()
    inventory = sha256()
    for path in sorted(bundle.rglob('*')):
        if path.is_symlink():
            raise ValueError('sealed release contains a link')
        if path.is_file():
            inventory.update(path.relative_to(bundle).as_posix().encode() + b'\0' + bytes.fromhex(file_hash(path)))
    if inventory.hexdigest() != original['release']:
        raise ValueError('expected the original controller release')
    sys.path.insert(0, str(bundle))
    sys.addaudithook(deny_external)

    from collab_runtime.native_results import goal_result
    from collab_runtime.native_review import _raw_source
    from collab_runtime.store import digest
    import private_review_quote_repair as sealed
    from private_mission_transport import submission_receipt_digest

    spec = importlib.util.spec_from_file_location('candidate_quote_coordinates', args.candidate_module.resolve())
    candidate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(candidate)
    root = args.archive.resolve()
    mid = (root / 'A/peer-mission').read_text().strip()
    source = root / 'private-runs' / mid / 'mission.sqlite'
    if source.is_symlink() or any(source.with_name(source.name + suffix).exists() for suffix in ('-wal', '-journal')):
        raise ValueError('expected a checkpointed original archive')
    with closing(sqlite3.connect(source.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        db.row_factory = sqlite3.Row
        row, = db.execute("SELECT mission,id,payload FROM attempts WHERE step='independent-review-quote' AND state='completed'")
        mission, attempt, raw = row
        payload = json.loads(raw)
        revision = payload['revision']
        initial = payload['original_review_attempt']
        receipt = sealed._receipt(db, mission, attempt)
        assert submission_receipt_digest(receipt) == original['checked_repair_receipt_sha256']
        parts = sealed._payload(db, mission, revision, initial)[1]
        assert parts == candidate._payload(db, mission, revision, initial)[1]
        before = sealed.audit_proof(db, mission, revision, initial)
        assert before == candidate.audit_proof(db, mission, revision, initial)
        assert before['outcome'] == 'invalid' and before['reason'] == original['reason']
        source_at = next(item for item in parts['review_packet']['sources'] if item['url'] == parts['primary_source']['url'])
        raw_source = _raw_source(db, source_at)
        assert sha256(raw_source).hexdigest() == original['source_sha256']
        witness = goal_result(dict(receipt, wire_format='json-or-single-fence'), 'hermes')
        quote = witness['request_quote']
        assert sha256(quote.encode()).hexdigest() == original['rejected_quote_sha256']
        fragments = candidate._bounded_passages(candidate.material(source_at['url'], raw_source))
        assert len(fragments) >= 2 and not any(quote in part for part in fragments)
        versioned = dict(parts, primary_source=dict(url=source_at['url'], sha256=source_at['sha256'], passages=fragments),
                         **{candidate.COORDINATES_FLAG: True})
        ids = {k:witness[k] for k in ('revision','original_vote_sha256','verdict')}
        example = quote[:original['component_passage_lengths'][0]]
        i, fragment = next((i, part) for i, part in enumerate(fragments) if example in part)
        start = fragment.index(example)
        span = [i, start, start + len(example)]
        correct, answer = candidate._classify(versioned, dict(ids, request_quote_span=span), {})
        assert correct['outcome'] == 'pass' and answer['request_quote'] == example
        spliced, _ = candidate._classify(versioned, dict(ids, request_quote_span=[span, span]), {})
        assert spliced['outcome'] == 'invalid'
        direct, _ = candidate._classify(versioned, witness, {})
        assert direct['outcome'] == 'invalid'
    print(json.dumps({
        'original_release_sha256': original['release'], 'original_repair_receipt_sha256': original['checked_repair_receipt_sha256'],
        'original_source_sha256': original['source_sha256'], 'legacy_outcome_and_input_unchanged': True,
        'candidate_module_sha256': file_hash(args.candidate_module), 'frozen_material_sha256': digest(fragments),
        'historical_response_rejected_in_both_contracts': True, 'spliced_coordinates_rejected': True,
        'test_only_contiguous_subselection_verified': True, 'original_vote_changed': False,
        'actual_builds_or_admissions': 0, 'native_queries_or_model_calls': 0, 'external_sends': 0,
    }, indent=2))


if __name__ == '__main__':
    main()
