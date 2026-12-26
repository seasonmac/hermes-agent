import json
import sqlite3
from unittest.mock import patch
import pytest
from collab_runtime.store import digest
from private_market_lead import read_lead


def test_relay_requires_frozen_native_proposal_and_only_transfers_its_own_content(tmp_path):
    proposal={"proposal":"Original, unchanged.", "work_item":{"scope":"Original item"}, "criteria":"Original criteria", "sources":[]}
    author={"agent":"left","native_id":"native:1","harness":"hermes"}
    packet={"mission":"old","proposal_attempt":"first","author":author,"proposal":proposal,"sources":[],"version":1}
    revision=digest(packet)
    packet["revision"]=revision
    with sqlite3.connect(tmp_path/"mission.sqlite") as db:
        db.execute("CREATE TABLE native_review_revisions(mission, revision, packet)")
        db.execute("INSERT INTO native_review_revisions VALUES(?,?,?)",("old",revision,json.dumps(packet)))
    with patch("private_market_lead._terminal",return_value=(author,proposal,None)):
        lead=read_lead(tmp_path,"old","first",revision)
        assert lead["proposal"]==proposal and lead["native_id"]=="native:1"
        assert "decision" not in lead and "build" not in lead
        with pytest.raises(ValueError):
            read_lead(tmp_path,"old","other",revision)
    with patch("private_market_lead._terminal",return_value=(author,{"proposal":"replaced"},None)), pytest.raises(ValueError):
        read_lead(tmp_path,"old","first",revision)
