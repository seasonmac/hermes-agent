import hashlib
from pathlib import Path
import sys

import pytest

from private_acceptance_coverage import assess_admission, assess_release, assertion_catalog
from private_html_smoke import CHROME
from private_mission import smoke_evidence


def test_multistep_example_requires_the_same_order_and_duplicates_in_one_real_browser_case(tmp_path):
    if not Path(CHROME).is_file():
        pytest.skip("local Chrome required")
    actions = [{"op": "fill", "selector": "#entry", "value": "pear"}, {"op": "click", "selector": "#add"},
               {"op": "fill", "selector": "#entry", "value": "lime"}, {"op": "click", "selector": "#add"},
               {"op": "click", "selector": "#order"}]
    check = {"op": "assert_text", "contains": "lime, pear"}
    work = {"acceptance_conditions": [{"condition": "Order the two added labels", "inputs": actions,
                                       "expected": "lime, pear"}]}
    witness = {"actions": actions, "assertion": check}
    review = {"coverage": [{"condition": 1, "supported": True, "method": "Enter two labels then order", **witness}]}
    assert assess_admission(work, review, literal_examples=True, ordered_inputs=True)["missing"] == []
    assert assess_admission(work, review, literal_examples=True)["missing"] == [1]
    wrong = {**review["coverage"][0], "actions": actions[:-1]}
    assert assess_admission(work, {"coverage": [wrong]}, literal_examples=True, ordered_inputs=True)["missing"] == [1]

    html = b'''<input id=entry><button id=add>Add</button><button id=order>Order</button><p id=out></p>
<script>let items=[];const show=()=>out.textContent=items.join(", ");
add.onclick=()=>{items.push(entry.value);entry.value="";show()};order.onclick=()=>{items.sort();show()}</script>'''
    pin = hashlib.sha256(html).hexdigest()
    driver = Path(__file__).with_name("private_html_smoke.py")
    vote = {"coverage": [{"condition": 1, "assertion": "1.6", "reason": "Compared final order after two inserts"}]}
    for label, order, missing in (("as-specified", actions, []),
                                   ("reversed", [*actions[2:4], *actions[:2], actions[4]], [1])):
        artifact = tmp_path / label / "index.html"
        artifact.parent.mkdir()
        artifact.write_bytes(html)
        proof = smoke_evidence(sys.executable, artifact, {"steps": [*order, {**check, "selector": "#out"}], "sha256": pin},
                               script=driver)
        assert proof["status"] == "passed"
        catalog = assertion_catalog({"browser_evidence": proof}, literal_examples=True, ordered_inputs=True)
        assert assess_release(work, vote, catalog, examples={"1": witness})["missing"] == missing


def test_ordered_reviewer_receives_frozen_selector_operands_without_changing_legacy():
    from private_acceptance_coverage import enhance

    actions = [{"op": "fill", "selector": "#name", "value": "Work"}, {"op": "click", "selector": "#add"}]
    packet = {"response_contract": "Assess.", "review_packet": {"proposal": {"work_item": {
        "acceptance_conditions": [{"condition": "Add list", "inputs": actions, "expected": "Work"}]}}}}
    legacy = enhance("independent-review", packet, ordered_inputs=True)
    current = enhance("independent-review", packet, ordered_inputs=True, selector_contract=True)
    assert "frozen_ordered_actions" not in legacy
    assert current["frozen_ordered_actions"] == {"1": actions}
    assert current["review_packet"] == legacy["review_packet"]
