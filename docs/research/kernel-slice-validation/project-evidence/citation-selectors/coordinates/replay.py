"""Read-only 8bd05353 raw replay and counterfactual field selections from its genuine B receipt."""
from contextlib import closing
from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys

private, base, candidate, output = (Path(arg).resolve() for arg in sys.argv[1:])
archive = private / "private-runs"
mission, = json.loads((private / "B" / "shared-mission-rows.json").read_bytes())["private_group_jobs"]
state = archive / mission["mission"]
archived_release = "8bd05353353f4180ea80e75de390cf335d21230390a058616f5c2af7d4b9b675"
encoded_tree = sha256()
for file in sorted(base.rglob("*")):
    if file.is_file():
        relative = file.relative_to(base).as_posix().encode()
        encoded_tree.update(relative + b"\0" + sha256(file.read_bytes()).digest())
assert base.name == encoded_tree.hexdigest() == archived_release
loads = json.loads


def deny_external(event,args):
    if event.startswith(('socket.','subprocess.','os.spawn','os.exec','os.fork','os.system','os.posix_spawn')):
        raise AssertionError(f'external work during archive replay: {event}')
    if event=='open' and isinstance(args[0],(str,bytes)):
        path=Path(args[0].decode() if isinstance(args[0],bytes) else args[0]).resolve()
        if path.is_relative_to(private) or path.is_relative_to(base):
            mode,flags=args[1:3]
            assert not (flags & 3 or mode and any(c in mode for c in 'wax+')), 'immutable source opened for writing'


sys.dont_write_bytecode=True
sys.addaudithook(deny_external)
sys.path[:0] = [str(candidate), str(base)]
from collab_runtime.native_review import _terminal
from collab_runtime.store import digest
from private_citation_handoff import (
    repair_payload, resolve_repair, SELECTOR_COORDINATES_FLAG, SELECTOR_REPAIR_FLAG,
)
from private_evidence_handoff import EvidenceGap, capture_set
from private_mission_transport import submission_receipt_digest
from private_proposer_citation_repair import _authorization, _check_receipt, _lineage, _owner, _receipt, attempt_id

spec=importlib.util.spec_from_file_location('baseline_handoff',base/'private_citation_handoff.py')
deployed=importlib.util.module_from_spec(spec)
spec.loader.exec_module(deployed)


def pin(raw):
    return sha256(raw).hexdigest()


def files():
    return {name:pin((private/'private-runs'/name).read_bytes())
            for name in loads((private/'B/private-run-contents.json').read_bytes())}


def denied(call,reason):
    try:
        call()
    except EvidenceGap as error:
        assert reason in str(error), 'different rejection from the archived event'
        return str(error)
    raise AssertionError('ineligible selection passed')


before=files()
assert before==loads((private/'B/private-run-contents.json').read_bytes())
config=loads((state/'contract.json').read_bytes())
assert config.get(SELECTOR_REPAIR_FLAG) is True and SELECTOR_COORDINATES_FLAG not in config
with closing(sqlite3.connect((state/'mission.sqlite').as_uri()+'?immutable=1&mode=ro',uri=True)) as db:
    db.row_factory=sqlite3.Row
    mid, old, recheck=db.execute('SELECT mission,previous,successor FROM private_proposal_revisions').fetchone()
    author, proposal, original_packet, investigator, decision, packet=_lineage(db,mid,old,recheck)
    original_receipt,recheck_receipt=(_receipt(state,a) for a in (old,recheck))
    _check_receipt(db,config,mid,old,author,original_packet,proposal,original_receipt,mode='public_research')
    _check_receipt(db,config,mid,recheck,investigator,packet,decision,recheck_receipt,mode='public_research')
    correction_id=attempt_id(mid)
    actor, actual_correction, actual_packet=_terminal(db,mid,correction_id)
    actual_receipt=_receipt(state,correction_id)
    _check_receipt(db,config,mid,correction_id,actor,actual_packet,actual_correction,actual_receipt,mode='closed')
    assert _owner(actor)==_owner(author)==_owner(investigator) and actual_receipt['captures']==[]
    repaired_reason,=db.execute("SELECT json_extract(details,'$.reason') FROM journal WHERE event='proposer_source_recheck_blocked' AND subject=?", (correction_id,)).fetchone()
    missing=packet['numbered_index_urls']
    local_reader=lambda cap:(state/'investigation-sources'/cap['sha256']).read_bytes()
    captures=capture_set([url for url in proposal['sources'] if url not in missing],original_receipt,local_reader)
    captures.update(capture_set(missing,recheck_receipt,local_reader,only_listed=True))
    args=(proposal,decision,captures,recheck_receipt)
    kwargs=dict(objective=original_packet['objective'],parent_goal=packet.get('parent_goal'),allow_selector_repair=True)
    recorded={key:value for key,value in actual_packet.items() if key not in ('messages','retry_of')}
    assert _authorization(db,mid)['inputs_sha256']==digest(recorded)
    assert deployed.repair_payload(*args,**kwargs)==repair_payload(*args,**kwargs)==recorded
    for resolver in (deployed.resolve_repair,resolve_repair):
        assert denied(lambda:resolver(*args,actual_correction,actual_receipt,allow_selector_repair=True),
                      repaired_reason)==repaired_reason

    coords=repair_payload(*args,**kwargs,allow_selector_coordinates=True)
    patch_keys={name for name,value in coords.items() if value!=recorded[name]}
    assert patch_keys=={'citation_errors','response_contract'}
    affected,=coords['citation_errors']
    kept,=coords['unchanged_observations']
    view=next(item for item in coords['prior_firsthand_sources'] if item['url']==affected['url'])
    assert affected['displayed_sha256']==pin(view['excerpt'].encode())
    assert ['items',0,'title'] in affected['displayed_fields']
    assert coords['worker_limits']==dict(max_reads=0,max_turns=1,final_shapes=[['proposal_sha256','observations'],['stop_reason']])
    covered=dict(allow_selector_repair=True,allow_selector_coordinates=True)
    denied(lambda:resolve_repair(*args,actual_correction,actual_receipt,**covered),
           'requires an offered field or a range')
    denied(lambda:resolve_repair(*args,dict(actual_correction,observations=[kept,dict(
        url=affected['url'],select={'field':['items',0,'question_id']},interpretation='Test only')]),
        actual_receipt,**covered),'requires an offered field or a range')

    counterfactual= dict(proposal_sha256=actual_correction['proposal_sha256'],observations=[
        (dict(row, select={'field':['items',0,'title']}, interpretation='Test-only selection of the original published request title.')
         if row['url']==affected['url'] else row)
        for row in actual_correction['observations']])
    assert [row for row in counterfactual['observations'] if row['url']!=affected['url']]==[kept]
    simulated_receipt=dict(attempt='test-only-field-choice',captures=[])
    result=resolve_repair(*args,counterfactual,simulated_receipt,**covered)
    primary,=[row for row in result['observations'] if row['role']=='primary_request']
    assert primary['select']==dict(field=['items',0,'title'])
    assert primary['source_sha256']==view['sha256']
    assert result['counterevidence']==decision['counterevidence'] and result['unresolved']==decision['unresolved']
    assert files()==before
report=dict(archived_release=archived_release, field_observation_scope='window B first original proposal',
            archive_files_verified_unchanged=len(before), no_new_gets=True, provider_calls=0, deployment=False,
            frozen_config_coordinates_flag=False, previous_error_receipt_sha256=submission_receipt_digest(actual_receipt),
            original_recheck_receipt_sha256=submission_receipt_digest(recheck_receipt),
            legacy_payload_sha256=digest(recorded), legacy_matches_deployed_and_archived_bytes=True,
            legacy_rejected_original_native_correction=True, legacy_rejection_sha256=pin(repaired_reason.encode()),
            candidate_payload_sha256=digest(coords), candidate_config_flag=SELECTOR_COORDINATES_FLAG,
            candidate_prompt_fields_changed=sorted(patch_keys), candidate_rejected_original_native_correction=True,
            candidate_rejected_primary_metadata=True, explicit_test_only_chosen_field=primary['select']['field'],
            affected_source_sha256=view['sha256'], affected_displayed_sha256=affected['displayed_sha256'],
            test_only_counterfactual_semantically_verified_observations=len(result['observations']),
            original_valid_row_unchanged=True, verified_candidate_modules={
                name:pin((candidate/name).read_bytes()) for name in (
                    'private_citation_handoff.py','private_proposer_citation_repair.py','private_proposer_recheck.py')})
with output.open('x') as handle:
    handle.write(json.dumps(report,indent=2)+'\n')
