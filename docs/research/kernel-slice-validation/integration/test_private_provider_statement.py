import pytest

import private_mission_observation as observation


def test_matches_only_sent_responses_from_this_mission_by_provider_and_currency(tmp_path):
    path = tmp_path / "st.csv"
    path.write_text("provider,provider_response_id,currency,amount\n"
                    "custom,same,USD,0.0051\nalibaba-cn,same,CNY,0.0167\ncustom,other,USD,99\n")
    receipts = [dict(provider=name, provider_requests=[dict(body_sent=True, provider_response_id="same"),
                                                        dict(body_sent=False)]) for name in ("custom", "alibaba-cn")]
    matched = observation.reconcile_statement(receipts, path, incomplete=False)
    assert matched["amounts"] == {"USD":"0.0051","CNY":"0.0167"} and matched["matched_requests"] == 2
    assert matched["unrelated_statement_rows"] == 1 and matched["status"] == "reconciled"
    for partial in (receipts+[dict(provider="custom", provider_requests=[dict(body_sent=True)])],
                    receipts+[dict(provider="custom", provider_requests=[dict(body_sent=True, provider_response_id="missing")])]):
        checked = observation.reconcile_statement(partial, path, incomplete=False)
        assert checked["status"] == "partial" and checked["amounts"] is None
        assert checked["matched_subtotal"] == matched["amounts"]
    assert observation.reconcile_statement(receipts, path, incomplete=True)["amounts"] is None
    assert observation.reconcile_statement(receipts, None, incomplete=False)["amounts"] is None
    repeated = observation.reconcile_statement(receipts+receipts, path, incomplete=False)
    assert repeated["ambiguous_response_ids"] == 2 and repeated["amounts"] is None


@pytest.mark.parametrize("bad_line", ["custom,r,CNY,2", "custom,z,usd,10", "custom,z,USD,NaN"])
def test_statement_rejects_duplicate_or_invalid_amount_and_currency(tmp_path, bad_line):
    path = tmp_path/"st.csv"
    path.write_text("provider,provider_response_id,currency,amount\ncustom,r,CNY,1\n"+bad_line+"\n")
    with pytest.raises(ValueError):
        observation.reconcile_statement([], path, incomplete=False)
