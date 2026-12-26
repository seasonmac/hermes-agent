"""Identify a single Stack Exchange question by the site, numeric ID and its published link."""
import re
from urllib.parse import urlsplit

from private_fixed_sample import ORIGIN, parts

FLAG = "group_stack_question_identity_v1"
MISMATCH = "Stack Exchange question evidence does not identify the exact frozen primary request"
NAMED_SITES = {
    "stackoverflow.com": "stackoverflow", "serverfault.com": "serverfault",
    "superuser.com": "superuser", "askubuntu.com": "askubuntu",
    "mathoverflow.net": "mathoverflow", "stackapps.com": "stackapps",
}
SITE = r"[a-z0-9]+(?:-[a-z0-9]+)*"
NUMBER = r"([1-9][0-9]*)"


def api_key(url):
    if not isinstance(url, str) or not url.startswith("https://" + ORIGIN + "/") or re.search(r"[\\#\x00-\x20\x7f]", url):
        return None
    try:
        path, query = parts(url)
    except ValueError:
        return None
    match = re.fullmatch(r"/2\.3/questions/" + NUMBER, path)
    site = query.get("site", "")
    if match and re.fullmatch(SITE, site):
        return site, match[1]
    return None


def web_key(url):
    if not isinstance(url, str) or not url.startswith("https://") or re.search(r"[\\\s?#]", url):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    site = NAMED_SITES.get(parsed.netloc)
    if not site:
        host = re.fullmatch("(" + SITE + r")\.stackexchange\.com", parsed.netloc)
        if not host or parsed.netloc == ORIGIN:
            return None
        site = host[1]
    path = re.fullmatch(r"/(?:questions|q)/" + NUMBER + r"(?:/[^/]+)?", parsed.path)
    return (site, path[1]) if path else None


def candidate(proposal):
    primary, sources = proposal.get("primary_request_url"), proposal.get("sources")
    if not isinstance(primary, str) or not isinstance(sources, list):
        return None
    try:
        host = urlsplit(primary).hostname
    except ValueError:
        return None
    if host == ORIGIN:
        key = api_key(primary)
        if not key or primary not in sources:
            raise ValueError(MISMATCH)
        return primary, primary, key[1]
    web = web_key(primary)
    if web:
        for url in sources:
            if api_key(url) == web:
                return url, primary, web[1]
    return None


def matches(data, url, primary, number):
    if not isinstance(data, dict) or data.get("has_more", False) is not False:
        return False
    rows = data.get("items")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return False
    item = rows[0]
    link = item.get("link")
    return (type(item.get("question_id")) is int and str(item["question_id"]) == number
            and "answer_id" not in item and web_key(link) == api_key(url) and (primary == url or link == primary))
