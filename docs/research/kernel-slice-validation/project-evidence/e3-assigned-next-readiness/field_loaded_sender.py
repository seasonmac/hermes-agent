"""Measure the exact source compiled by the Hermes loader in an isolated profile."""

from hashlib import sha256
from importlib.machinery import SourceFileLoader
import os
from pathlib import Path
import re
from secrets import token_hex
import stat
from unittest.mock import patch

from field_native_start import SENDER_PLUGIN_SHA256
from field_ubuntu_activation import OLD_PLUGIN


PLUGIN_KEY = "mission-feishu-gateway"
RECEIPT_METHOD = "plugin.e3-loader-observer.receipt"
HOOKS = frozenset(("pre_gateway_dispatch", "pre_llm_call", "transform_llm_output", "post_llm_call", "on_session_end"))


def _sha(raw):
    return sha256(raw).hexdigest()


def _private(path, *, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if path.resolve(strict=True) != path or not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("sender load proof requires a canonical owner-private path")
    return info


def _private_bytes(path):
    expected = _private(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
        if not os.path.samestat(os.fstat(file.fileno()), expected):
            raise ValueError("sender source file changed before reading")
        return file.read()


def _process():
    from gateway.status import get_process_start_time

    pid = os.getpid()
    start = get_process_start_time(pid)
    invocation = os.environ.get("INVOCATION_ID", "")
    if type(start) is not int or start <= 0 or not re.fullmatch(r"[0-9a-f]{32}", invocation) or invocation == "0" * 32:
        raise ValueError("sender load proof requires a bound process start and invocation")
    return {"pid": pid, "start_time": start, "invocation_sha256": _sha(invocation.encode())}


class _PinnedSourceLoader(SourceFileLoader):
    def __init__(self, name, path, pin):
        super().__init__(name, str(path))
        self.expected = pin
        self.measurement = None

    def get_code(self, fullname):
        raw = _private_bytes(Path(self.path))
        pin = _sha(raw)
        if pin != self.expected or fullname != self.name:
            raise ImportError("plugin bytes differ from the sealed source")
        code = self.source_to_code(raw, self.path)
        self.measurement = (fullname, pin, code.co_filename)
        return code


def _load(manager, manifest, source, pin):
    import hermes_cli.plugins_loader as loader

    original = loader.importlib.util.spec_from_file_location

    def pinned_spec(name, location=None, **kwargs):
        if location is not None and Path(location) == source:
            kwargs["loader"] = _PinnedSourceLoader(name, source, pin)
        return original(name, location, **kwargs)

    # Scope the replacement to one directory entry during isolated loading.
    with patch.object(loader.importlib.util, "spec_from_file_location", pinned_spec):
        manager._load_plugin(manifest)
    loaded = manager._plugins[PLUGIN_KEY]
    if loaded.error:
        raise ValueError(f"could not load the sealed source: {loaded.error}")
    module = loaded.module
    proof_loader = module.__spec__.loader if module is not None else None
    if (not loaded.enabled or not isinstance(proof_loader, _PinnedSourceLoader)
            or proof_loader.measurement != (module.__name__, pin, str(source))
            or set(loaded.hooks_registered) != HOOKS
            or len(manager.get_platform_handler_factories("feishu")) != 1
            or manager.get_platform_handler_factories("feishu")[0][1] != PLUGIN_KEY):
        raise ValueError("original measured sender registrations are unavailable")
    return loaded


def load_sender_proof(manager, *, source_sha256, manifest_sha256):
    """Load a sealed sender in a fresh private fixture and return a nonce readback.

    This helper must run in a dedicated offline process. It starts no gateway
    and exposes no RPC. The resulting measurement has isolated scope.
    """
    from hermes_cli.plugins import PluginManager
    from hermes_cli.plugins_loader import _plugin_home_scope
    from hermes_cli.plugins_manifest import parse_manifest_file

    if type(manager) is not PluginManager or source_sha256 not in {OLD_PLUGIN, SENDER_PLUGIN_SHA256}:
        raise ValueError("sender load proof requires the sealed source and original Hermes loader")
    profile = manager.home_path
    directory = profile / "plugins" / PLUGIN_KEY
    for path in (profile, directory.parent, directory):
        _private(path, directory=True)
    journal = (directory / "gateway.sqlite", profile / "gateway.pid", profile / "gateway_state.json")
    source, manifest_file = directory / "__init__.py", directory / "plugin.yaml"
    with manager._discovery_lock, _plugin_home_scope(profile):
        if manager._plugins or any(os.path.lexists(path) for path in journal):
            raise ValueError("sender load proof requires a fresh isolated profile")
        _private(directory / "gateway.json")
        if _sha(_private_bytes(manifest_file)) != manifest_sha256:
            raise ValueError("plugin manifest differs from the sealed manifest")
        manifest = parse_manifest_file(manifest_file, directory, "user", "")
        if (manifest is None or manifest.name != PLUGIN_KEY or manifest.key != PLUGIN_KEY
                or manifest.kind != "standalone" or manifest.portable or manager._runs_in_plugin_host(manifest)):
            raise ValueError("sealed manifest does not select the original in-process sender")
        process = _process()
        loaded = _load(manager, manifest, source, source_sha256)
        load_id = token_hex(32)

    def observe(*, nonce):
        with manager._discovery_lock:
            if manager._plugins.get(PLUGIN_KEY) is not loaded or not loaded.enabled or loaded.error:
                raise ValueError("measured sender is no longer registered")
            if not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{64}", nonce) or _process() != process:
                raise ValueError("sender readback differs from its original invocation or challenge")
            return {
                "scope": "isolated_source_to_code", "method": RECEIPT_METHOD, "nonce": nonce, "load_id": load_id,
                "plugin_key": PLUGIN_KEY, "source_sha256": source_sha256, "manifest_sha256": manifest_sha256,
                "origin_sha256": _sha(str(source).encode()), "profile_sha256": _sha(str(profile).encode()),
                "process": dict(process),
            }

    return observe
