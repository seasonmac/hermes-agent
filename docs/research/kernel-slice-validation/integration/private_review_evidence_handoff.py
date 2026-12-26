"""Bounded quote passages from the already verified single-question response."""
import json
from html import unescape
from html.parser import HTMLParser

from private_stack_question_identity import api_key

FLAG = "group_review_evidence_handoff_v2"
LIMIT = 6500


class _QuestionBody(HTMLParser):
    # Only ordinary Stack Exchange prose is quoteable. Unknown or styled subtrees
    # cannot silently splice two otherwise unrelated fragments into a witness.
    inline = frozenset("a b code del em i kbd s small span strong sub sup u".split())
    blocks = frozenset("blockquote div h1 h2 h3 h4 h5 h6 li ol p pre ul".split())
    void = frozenset("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self):
        super().__init__()
        self.stack = []
        self.fragments = []
        self.passages = []

    def boundary(self):
        if self.fragments:
            passage = " ".join("".join(self.fragments).split())
            if passage:
                self.passages.append(passage)
            self.fragments.clear()

    def handle_starttag(self, tag, attrs):
        allowed = tag in self.inline or tag in self.blocks
        if self.stack and not self.stack[-1][1]:
            allowed = False
        if any(name not in {"href", "rel", "title", "target"} for name, _ in attrs):
            allowed = False
        if not allowed or tag not in self.inline:
            self.boundary()
        if tag not in self.void:
            self.stack.append((tag, allowed))

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1][0] == tag:
            _, allowed = self.stack.pop()
            if not allowed or tag not in self.inline:
                self.boundary()

    def handle_data(self, data):
        if not self.stack or self.stack[-1][1]:
            self.fragments.append(data)


def question_passages(binding, sources):
    """Project only the title and body of a previously identity-verified Stack Exchange item."""
    if not binding or not api_key(binding["source_url"]):
        return None
    row, = json.loads(sources[binding["source_url"]])["items"]
    title = row.get("title")
    body = row.get("body")
    fields = [" ".join(unescape(title).split())] if isinstance(title, str) else []
    if isinstance(body, str):
        view = _QuestionBody()
        try:
            view.feed(body)
            view.close()
        except (ValueError, AssertionError):
            pass  # Malformed markup cannot supply a body witness.
        else:
            view.boundary()
            fields.extend(view.passages)
    passages = []
    remaining = LIMIT
    for field in fields:
        if field:
            passages.append(field[:remaining])
            remaining -= len(passages[-1]) + 1
            if remaining <= 0:
                break
    return passages
