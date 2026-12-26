"""Read-only reproduction and counterfactual citation selection for archived Window A."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys


def read(path):
    return json.loads(path.read_bytes())


def files(root):
    return {str(p.relative_to(root)): sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


archive, baseline, integration, runtime, output = map(lambda p: Path(p).resolve(), sys.argv[1:])


def no_external(event, args):
    if event.startswith(('socket.', 'subprocess.', 'os.spawn', 'os.exec', 'os.system', 'os.fork', 'os.posix_spawn')):
        raise AssertionError(f'external operation attempted: {event}')
    if event == 'open' and isinstance(args[0], (str, bytes)):
        path = Path(args[0].decode() if isinstance(args[0], bytes) else args[0]).resolve()
        if path.is_relative_to(archive) or path.is_relative_to(baseline):
            mode, flags = args[1:3]
            assert not (flags & 3 or mode and any(c in mode for c in 'wax+')), 'write to sealed evidence'


sys.dont_write_bytecode = True
sys.addaudithook(no_external)
sys.path[:0] = [str(integration), str(runtime)]
from collab_runtime.native_results import goal_result
from collab_runtime.native_review import _terminal
from collab_runtime.store import digest
from private_citation_handoff import SELECTOR_REPAIR_FLAG, repair_payload, resolve, resolve_repair
from private_evidence_handoff import EvidenceGap, capture_set
from private_mission_transport import submission_receipt_digest
from private_proposer_citation_repair import _check_receipt, _lineage, _owner, _receipt

spec = importlib.util.spec_from_file_location('deployed_private_citation_handoff', baseline/'private_citation_handoff.py')
deployed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deployed)
from private_citation_handoff import REPAIR_INSTRUCTION
assert REPAIR_INSTRUCTION == deployed.REPAIR_INSTRUCTION
before = files(archive)
rounds = []
for index, state in enumerate((archive, archive/'opportunity-round-1'), 1):
    config = read(state/'contract.json')
    assert config.get(SELECTOR_REPAIR_FLAG) is None
    with closing(sqlite3.connect((state/'mission.sqlite').as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
        db.row_factory = sqlite3.Row
        child, result = db.execute('SELECT child,result FROM private_child_assignments').fetchone()
        recorded = json.loads(result)
        original, recheck, reason = db.execute('SELECT previous,successor,reason FROM private_proposal_revisions WHERE mission=?', (child,)).fetchone()
        assert reason == 'missing_proposer_captures'
        author, proposal, original_input, investigator, answer, request = _lineage(db, child, original, recheck)
        original_receipt, receipt = (_receipt(state, attempt) for attempt in (original, recheck))
        _check_receipt(db, config, child, original, author, original_input, proposal, original_receipt, mode='public_research')
        _check_receipt(db, config, child, recheck, investigator, request, answer, receipt, mode='public_research')
        assert _owner(author) == _owner(investigator)
        assert goal_result(dict(receipt, wire_format='json-or-single-fence'), 'hermes') == answer
        assert answer['proposal_sha256'] == request['proposal_sha256'] == digest(proposal)
        assert request['original_proposal'] == proposal
        missing = request['numbered_index_urls']
        prior = [url for url in proposal['sources'] if url not in missing]
        def read_capture(cap):
            return (state/'investigation-sources'/cap['sha256']).read_bytes()
        captures = capture_set(prior, original_receipt, read_capture)
        captures.update(capture_set(missing, receipt, read_capture, only_listed=True))
        for attempt in (original, recheck):
            details, = db.execute("SELECT details FROM journal WHERE mission=? AND subject=? AND event='investigation_reads'", (child, attempt)).fetchone()
            reads = json.loads(details)
            bound = original_receipt if attempt == original else receipt
            assert reads['receipt_sha256'] == submission_receipt_digest(bound)
            accepted = prior if attempt == original else missing
            for url in accepted:
                raw, cap = captures[url]
                assert dict(url=url, sha256=cap['sha256'], length=len(raw)) in reads['captures']
        count = Counter(row['url'] for row in answer['observations'])
        assert list(count.values()) == [1] * len(proposal['sources']) and set(count) == set(proposal['sources'])
        assert recorded['development_starts'] == 0 and recorded['release_blocked'] == 'unverified_proposer_sources'
        assert recorded['recheck_attempt'] == recheck and recorded['recheck_receipt_sha256'] == submission_receipt_digest(receipt)
        assert not db.execute("SELECT 1 FROM attempts WHERE mission=? AND step IN ('proposal-citation-repair','independent-review')", (child,)).fetchone()
        assert not db.execute("SELECT 1 FROM journal WHERE mission=? AND event='proposer_citation_repair_authorized'", (child,)).fetchone()
        for verifier in (deployed.resolve, resolve):
            try:
                verifier(proposal, answer, captures, receipt)
            except EvidenceGap as error:
                assert str(error) == recorded['reason']
            else:
                raise AssertionError('archived invalid selection was accepted')

        kw = dict(objective=original_input['objective'], parent_goal=request.get('parent_goal'))
        try:
            repair_payload(proposal, answer, captures, receipt, **kw)
        except EvidenceGap as error:
            assert str(error) == 'original evidence does not require citation correction'
        else:
            raise AssertionError('archival contract allowed a new correction')
        payload = repair_payload(proposal, answer, captures, receipt, **kw, allow_selector_repair=True)
        assert payload['worker_limits']['max_reads'] == 0 and payload['worker_limits']['max_turns'] == 1
        assert payload['original_proposal'] == proposal
        assert payload['source_recheck_receipt_sha256'] == recorded['recheck_receipt_sha256']
        invalid = {item['url']: item for item in payload['citation_errors']}
        assert len(invalid) == (1 if index == 1 else 3)
        rows = []
        for row in answer['observations']:
            if row['url'] in invalid:
                raw, cap = captures[row['url']]
                assert cap['presentation'] == 'github_discussion'
                selection = {'literal':'[]'} if raw == b'[]' else {'field':['title']}
                row = dict(row, select=selection,
                           interpretation='The returned comments page was empty.' if raw == b'[]'
                           else 'This is the title of the cited issue.')
            rows.append(row)
        correction = dict(proposal_sha256=answer['proposal_sha256'], observations=rows)
        synthetic_receipt = dict(attempt='test-only-selector-correction', captures=[])
        checked = resolve_repair(proposal, answer, captures, receipt, correction, synthetic_receipt,
                                 allow_selector_repair=True)
        def rejects(call, expected):
            try:
                call()
            except EvidenceGap as error:
                assert expected in str(error), (expected, str(error))
            else:
                raise AssertionError('invalid correction was accepted: '+expected)

        for tampered, message in (
            (dict(correction, observations=[dict(rows[0], url='https://example.invalid/new'), *rows[1:]]), 'citation mismatch'),
            (dict(correction, proposal_sha256='f'*64), 'differs from the original proposal'),
            (dict(correction, counterevidence=['altered']), 'only proposal_sha256 and observations'),
        ):
            rejects(lambda: resolve_repair(proposal, answer, captures, receipt, tampered, synthetic_receipt,
                                           allow_selector_repair=True), message)
        rejects(lambda: resolve_repair(proposal, answer, captures, receipt, correction,
                                       dict(synthetic_receipt, captures=[{'url':rows[0]['url']}]),
                                       allow_selector_repair=True), 'unexpected recheck GET')
        forged_primary = dict(proposal, primary_request_url='https://github.com/example/other/issues/1')
        rejects(lambda: repair_payload(forged_primary, dict(answer, proposal_sha256=digest(forged_primary)),
                                       captures, receipt, **kw, allow_selector_repair=True), 'verified firsthand request')
        rejects(lambda: repair_payload(proposal, dict(answer, unresolved=['']), captures, receipt, **kw,
                                       allow_selector_repair=True), 'unresolved must list bounded nonempty observations')
        bound_receipt = receipt if missing else original_receipt
        rejects(lambda: capture_set([missing[0] if missing else prior[0]], bound_receipt, lambda cap: b'forged'),
                'capture bytes differ from receipt')
        assert len(checked['observations']) == len(count)
        assert checked['counterevidence'] == answer['counterevidence'] and checked['unresolved'] == answer['unresolved']
        assert all(row['source_sha256'] == captures[row['url']][1]['sha256'] for row in checked['observations'])
        assert [row for row in rows if row['url'] not in invalid] == payload['unchanged_observations']
        original_primary, = [row for row in checked['observations'] if row['role'] == 'primary_request']
        assert original_primary['url'] in proposal['sources']
        rounds.append(dict(round=index, exact_receipt_bound_sources=len(captures),
            source_counts=[count[url] for url in proposal['sources']],
            original_proposal_sha256=digest(proposal), original_native_receipt_sha256=submission_receipt_digest(original_receipt),
            recheck_native_receipt_sha256=submission_receipt_digest(receipt),
            original_outcome=recorded['release_blocked'], original_rejection=recorded['reason'],
            original_development_starts=recorded['development_starts'],
            original_correction_attempts=0, original_independent_reviews=0,
            original_contract_allows_same_count_repair=False, test_only=dict(
                payload_sha256=digest(payload), correction_sha256=digest(correction),
                max_reads=payload['worker_limits']['max_reads'], max_turns=payload['worker_limits']['max_turns'],
                unchanged_observations=len(payload['unchanged_observations']),
                selector_errors=[row['error'] for row in payload['citation_errors']],
                verified_observations=len(checked['observations']))))
assert files(archive) == before
output.write_text(json.dumps(dict(archive_files_unchanged=len(before), legacy_quota_prompt_bytes_unchanged=True,
    network_or_process_calls=0, rounds=rounds, test_only_native_turns=0,
    rejected_tampering=['citation_url', 'original_proposal_digest', 'correction_envelope', 'new_capture',
                        'primary_identity', 'original_notes', 'capture_bytes']), indent=2)+'\n')
