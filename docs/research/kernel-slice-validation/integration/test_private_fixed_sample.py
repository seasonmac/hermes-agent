from copy import deepcopy

import pytest

from private_fixed_sample import BASE, coverage, eligible_url


def fixture():
    query = "site=softwarerecs&fromdate=1&todate=10&sort=creation&order=desc&pagesize=1&page=1"
    urls = [BASE + "/questions/no-answers?" + query, BASE + "/search/advanced?accepted=true&" + query]
    channels = [{"url": url} for url in urls]

    def cap(url, rows, *, original=False, more=False):
        return dict(node="lead" if original else "peer", original_plan=original, ok=True, url=url,
                    requested_url=url, document={"items": rows, "has_more": more})

    first = dict(question_id=47, creation_date=4, answer_count=0)
    second = dict(question_id=92, creation_date=7, answer_count=4, accepted_answer_id=100)
    answers = [dict(question_id=92, answer_id=100+i, body="Answer text.") for i in range(4)]
    reads = [cap(urls[0], [first], original=True), cap(urls[1], [second], original=True),
             cap(eligible_url(47), [{**first, "body": "Question 47."}]),
             cap(eligible_url(47, True), []), cap(eligible_url(92), [{**second, "body": "Question 92."}]),
             cap(eligible_url(92, True), answers[:3], more=True),
             cap(eligible_url(92, True) + "&page=2", answers[3:])]
    return channels, reads


def test_exact_members_and_complete_pages_are_admitted():
    channels, reads = fixture()
    assert coverage(channels, reads)["claim_admitted"]
    assert not coverage(channels, reads[:-1])["claim_admitted"]
    reads.pop(2)
    result = coverage(channels, reads)
    assert [r["question_id"] for r in result["records"] if r["body_read"]] == [92]
    assert not result["claim_admitted"]


@pytest.mark.parametrize("edit", [
    lambda u: u.replace("accepted=true&", ""),
    lambda u: u.replace("fromdate=1&", ""),
    lambda u: u + "&accepted=true",
    lambda u: u.replace("softwarerecs", "stackoverflow"),
    lambda u: u.replace("api.stackexchange.com", "example.org"),
    lambda u: eligible_url(999),
    lambda u: eligible_url(47).replace("withbody", "default"),
])
def test_drift_or_outside_record_blocks_even_if_every_record_has_other_valid_reads(edit):
    channels, reads = fixture()
    extra = deepcopy(reads[1])
    extra.update(original_plan=False, url=edit(extra["url"]), requested_url=edit(extra["url"]))
    result = coverage(channels, [*reads, extra])
    assert not result["claim_admitted"] and len(result["rejected_reads"]) == 1


def test_unauthorized_index_and_other_question_answer_cannot_establish_membership():
    channels, reads = fixture()
    reads[0]["original_plan"] = False
    with pytest.raises(ValueError, match="missing complete exact original index"):
        coverage(channels, reads)
    reads[0]["original_plan"] = True
    reads[-1]["document"]["items"][0]["question_id"] = 47
    result = coverage(channels, reads)
    assert not result["claim_admitted"]
    assert result["rejected_reads"][0]["reason"] == "source body does not belong to requested record"
