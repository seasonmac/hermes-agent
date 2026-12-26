"""Freeze independently reviewed document fixtures for the opt-in file QA lane."""

import builtins
from collections.abc import Mapping
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from types import MappingProxyType, ModuleType
from typing import NamedTuple

from collab_runtime.store import digest
from private_browser_replay import _archive
import private_office_file_semantics as office
import private_office_fixture as fixtures
from private_primary_evidence_identity import _unique_fields


FLAG = "private_office_acceptance_v1"
DRIVER_PATHS = {
    "office_parser_sha256": Path(office.__file__),
    "office_fixture_sha256": Path(fixtures.__file__),
}
_PACKAGE_BOUNDS = {
    "office package exceeds the uncompressed size bound",
    "office package exceeds the compressed size bound",
}


class OfficeTools(NamedTuple):
    parser: ModuleType
    writer: ModuleType
    pins: Mapping[str, str]
    example_pins: Mapping[str, list[str] | None] | None = None


def freeze_tools(state):
    """Archive the controller's installed document tooling before reviewer custody."""
    state = Path(state)
    return {key: _archive(state, path.read_bytes()).stem for key, path in DRIVER_PATHS.items()}


def _archived_source(directory, pin):
    path = directory / (pin + ".py")
    try:
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory_fd)
            with os.fdopen(fd, "rb") as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise ValueError("office tool archive must be a regular file")
                raw = source.read()
        finally:
            os.close(directory_fd)
    except OSError as error:
        raise ValueError("office tool archive unavailable") from error
    if sha256(raw).hexdigest() != pin:
        raise ValueError("office tool archive differs from its frozen digest")
    return path, raw


def _execute_module(name, source, *, importer=builtins.__import__):
    path, raw = source
    module = ModuleType(name)
    module.__file__ = str(path)
    module.__dict__["__builtins__"] = dict(vars(builtins), __import__=importer)
    exec(compile(raw, str(path), "exec", dont_inherit=True), module.__dict__)
    return module


def load_tools(state, pins):
    """Load only exact bytes named by a trusted controller's original custody pins."""
    if not isinstance(pins, Mapping):
        raise ValueError("invalid office tool archive pins")
    pins = dict(pins)
    if pins.keys() != DRIVER_PATHS.keys() or any(
        not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin) for pin in pins.values()
    ):
        raise ValueError("invalid office tool archive pins")
    directory = Path(state) / "browser-drivers"
    parser_source = _archived_source(directory, pins["office_parser_sha256"])
    writer_source = _archived_source(directory, pins["office_fixture_sha256"])
    parser = _execute_module(office.__name__, parser_source)

    def paired_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level == 0 and name == office.__name__:
            return parser
        return builtins.__import__(name, globals, locals, fromlist, level)

    writer = _execute_module(fixtures.__name__, writer_source, importer=paired_import)
    return OfficeTools(parser, writer, MappingProxyType(pins))


def formats(item, *, parser=office):
    if "office_formats" not in item:
        return None
    pair = item["office_formats"]
    if not (
        item.get("file_io") is True and isinstance(pair, list) and len(pair) == 2
        and all(isinstance(fmt, str) and fmt in parser.MIME_TYPES for fmt in pair)
    ):
        raise ValueError("office formats must name a frozen DOCX/ODT input and output")
    return pair


def _pack_verified(fmt, value, parser, writer):
    projected = writer.projection(value)
    try:
        raw = writer.pack(fmt, projected)
    except ValueError as error:
        # The archived writer signals these prospective profile rejections with ValueError too.
        if str(error) in _PACKAGE_BOUNDS:
            raise
        raise RuntimeError("office fixture writer failed to create a bounded package") from error
    try:
        inspected = parser.inspect(raw, fmt)
    except ValueError as error:
        raise RuntimeError("office fixture writer constructed an invalid package") from error
    if inspected != projected:
        raise RuntimeError("office fixture writer produced a different native projection")
    return raw, digest(inspected)


def examples(item, *, tools=None):
    parser, writer = (office, fixtures) if tools is None else (tools.parser, tools.writer)
    pair = formats(item, parser=parser)
    values = []
    for key in ("input", "expected"):
        if not isinstance(item.get(key), str) or len(item[key]) > 16384:
            raise ValueError("office condition requires a literal document projection example")
        values.append(json.loads(item[key], object_pairs_hook=_unique_fields))
    if tools is not None and tools.example_pins is not None:
        sealed = tools.example_pins.get(digest(item))
        projected = [digest(writer.projection(value)) for value in values]
        if sealed != projected:
            raise ValueError("office example differs from its original bounded evidence")
        return projected
    return [_pack_verified(fmt, value, parser, writer)[1]
            for fmt, value in zip(pair, values, strict=True)]


def freeze_examples(work, tools):
    """Remember which advertised projections met both package bounds at admission."""
    sealed = {}
    for item in work.get("acceptance_conditions") or ():
        if isinstance(item, dict) and "office_formats" in item:
            try:
                pins = examples(item, tools=tools)
            except (ValueError, RecursionError):
                pins = None
            sealed[digest(item)] = pins
    return sealed


def fixture_case(row, pair, advertised, *, tools, original_input=None):
    input_fmt, output_fmt = pair
    if original_input is None:
        source, original = _pack_verified(input_fmt, row["input"], tools.parser, tools.writer)
        _, expected = _pack_verified(output_fmt, row["expected"], tools.parser, tools.writer)
    else:
        source = original_input
        original = digest(tools.parser.inspect(source, input_fmt))
        if original != digest(tools.writer.projection(row["input"])):
            raise ValueError("office fixture archive differs from the original native input structure")
        expected = digest(tools.writer.projection(row["expected"]))
    if original in advertised:
        raise ValueError("private document case repeats an author-visible example")
    if input_fmt == output_fmt and original == expected:
        raise ValueError("private document transform oracle may not echo the input")
    authority = {
        "case_id": row["case_id"],
        "fixture": {"id": row["fixture_id"], "mime": tools.parser.MIME_TYPES[input_fmt],
                    "bytes": len(source), "sha256": sha256(source).hexdigest()},
        "expected": {"format": output_fmt, "projection_sha256": expected,
                     "parser_sha256": tools.pins["office_parser_sha256"]},
    }
    return source, authority, (original, expected)
