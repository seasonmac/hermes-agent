"""Opt-in source-to-code proof for the approved Ubuntu Gateway startup."""

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
import os
from pathlib import Path
import re
from secrets import token_hex
import stat
import sys
from unittest.mock import patch

from field_loaded_sender import HOOKS, PLUGIN_KEY, RECEIPT_METHOD, _PinnedSourceLoader, _private, _process, _sha
from field_native_start import SENDER_PLUGIN_SHA256
from field_resident_stage import _document
from field_ubuntu_activation import OLD_PLUGIN, _read
from field_ubuntu_systemd import SERVICE, observe_unit


_SCHEMA = "hermes-e3-sender-startup-observer-v1"
_OBSERVER = "e3-loader-observer"
_GRANT_FIELDS = {
    "schema", "approved", "operation", "service", "uid", "profile", "unit_sha256",
    "source_sha256", "manifest_sha256", "observer_sha256",
}


class _ObservedLoader(_PinnedSourceLoader):
    def __init__(self, name, path, pin):
        super().__init__(name, path, pin)
        self.load_id = token_hex(32)


def _approval(reference):
    path, pin = reference
    path = Path(path)
    if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{64}", pin):
        raise ValueError("sender observer requires an independently pinned approval")
    _private(path.parent, directory=True)
    if stat.S_IMODE(_private(path).st_mode) != 0o400:
        raise ValueError("sender observer requires an owner-private read-only approval")
    try:
        _, raw = _read(path, mode=0o400, expected=pin)
        grant = _document(raw)
    except (OSError, TypeError, ValueError) as error:
        raise ValueError("exact sender startup approval is missing or changed") from error
    if (not isinstance(grant, dict) or set(grant) != _GRANT_FIELDS or grant["schema"] != _SCHEMA
            or grant["approved"] is not True or grant["operation"] != "observe_e3_ubuntu_sender_startup"
            or grant["service"] != SERVICE or type(grant["uid"]) is not int or grant["uid"] != os.getuid()
            or grant["uid"] != os.geteuid() or grant["source_sha256"] not in {OLD_PLUGIN, SENDER_PLUGIN_SHA256}
            or not all(isinstance(grant[key], str) and re.fullmatch(r"[0-9a-f]{64}", grant[key]) for key in
                       ("unit_sha256", "manifest_sha256", "observer_sha256"))
            or grant["observer_sha256"] != _sha(Path(__file__).read_bytes())):
        raise ValueError("sender startup approval differs from the exact observer and release scope")
    return grant


def _manifest_pin(directory, grant):
    try:
        return _read(directory / "plugin.yaml", mode=None, expected=grant["manifest_sha256"])[0]
    except (OSError, ValueError) as error:
        raise ValueError("sender plugin manifest differs from its sealed manifest") from error


def _guard_loader(stack, manager, directory, grant):
    import hermes_cli.plugins_loader as loader
    from hermes_cli.plugins_manifest import manifest_key

    source = directory / "__init__.py"
    manifest_seal = _manifest_pin(directory, grant)
    try:
        _read(source, expected=grant["source_sha256"])
    except (OSError, ValueError) as error:
        raise ValueError("sender plugin differs from its sealed source") from error
    active = ContextVar("e3_observed_sender_import", default=False)
    original_spec = loader.importlib.util.spec_from_file_location
    original_import = manager._load_directory_module
    first_load = None

    def pinned_spec(name, location=None, **kwargs):
        nonlocal first_load
        if active.get() and location is not None and Path(location) == source:
            measured = _ObservedLoader(name, source, grant["source_sha256"])
            if first_load is None:
                first_load = measured
            kwargs["loader"] = measured
        return original_spec(name, location, **kwargs)

    def load_directory(manifest, *, module_name=None):
        if manifest_key(manifest) != PLUGIN_KEY and manifest.path != str(directory):
            return original_import(manifest, module_name=module_name)
        if (manifest_key(manifest) != PLUGIN_KEY or manifest.name != PLUGIN_KEY
                or manifest.path != str(directory) or manifest.source != "user" or manifest.kind != "standalone"
                or manifest.portable or _manifest_pin(directory, grant) != manifest_seal):
            raise ImportError("loaded sender manifest differs from its approved profile and origin")
        token = active.set(True)
        try:
            return original_import(manifest, module_name=module_name)
        finally:
            active.reset(token)

    stack.enter_context(patch.object(loader.importlib.util, "spec_from_file_location", pinned_spec))
    stack.enter_context(patch.object(manager, "_load_directory_module", load_directory))
    return source, lambda: first_load


def _registered(manager, source, pin, first_load):
    loaded = manager._plugins.get(PLUGIN_KEY)
    if not loaded or not loaded.enabled or loaded.error or loaded.module is None:
        raise ValueError("measured sender is not registered")
    module = loaded.module
    observed = module.__spec__.loader
    factories = manager.get_platform_handler_factories("feishu")
    if (type(observed) is not _ObservedLoader or observed is not first_load
            or observed.measurement != (module.__name__, pin, str(source))
            or set(loaded.hooks_registered) != HOOKS or len([owner for _, owner in factories if owner == PLUGIN_KEY]) != 1):
        raise ValueError("measured sender does not own the exact live registration")
    return loaded, observed


def _handler(manager, source, original_load, grant, pin, process):
    from hermes_constants import get_hermes_home, get_routing_process_hermes_home

    profile = manager.home_path

    def current_registration():
        if manager._plugin_rpc_methods.get(RECEIPT_METHOD) is not receive:
            raise ValueError("sender observer is no longer registered")
        return _registered(manager, source, grant["source_sha256"], original_load())

    def receive(params, *, session_id=None):
        nonce = params.get("nonce")
        if session_id or params.keys() != {"nonce"} or not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{64}", nonce):
            raise ValueError("expected a sender load challenge without a session")
        if get_hermes_home().resolve() != profile or get_routing_process_hermes_home().resolve() != profile:
            raise ValueError("sender load challenge belongs to a different profile")
        with manager._discovery_lock:
            loaded, measured = current_registration()
        unit = observe_unit()
        if (unit["state"] != "running" or unit["process"] != process or unit["uid"] != grant["uid"]
                or unit["unit_sha256"] != grant["unit_sha256"] or _process() != process):
            raise ValueError("sender load challenge has no exact current systemd process")
        with manager._discovery_lock:
            current, current_measurement = current_registration()
            if current is not loaded or current_measurement is not measured:
                raise ValueError("measured sender registration changed during the challenge")
            return {
                "schema": _SCHEMA, "method": RECEIPT_METHOD, "nonce": nonce, "approval_sha256": pin,
                "profile_sha256": _sha(str(profile).encode()), "plugin_key": PLUGIN_KEY,
                "manifest_sha256": grant["manifest_sha256"], "origin_sha256": _sha(str(source).encode()),
                "loaded_plugin_sha256": measured.measurement[1], "source_cache_safe": True,
                "unit_sha256": unit["unit_sha256"], "process": dict(process), "load_id": measured.load_id,
            }

    return receive


@contextmanager
def approved_sender_startup(approval):
    """Install the observer before plugin discovery, for this Gateway launch only."""
    from hermes_cli.plugins import PluginContext, PluginManifest, get_plugin_manager
    from hermes_constants import get_hermes_home, get_routing_process_hermes_home

    grant = _approval(approval)
    profile = Path(grant["profile"])
    if (profile != profile.resolve() or profile != get_hermes_home().resolve()
            or profile != get_routing_process_hermes_home().resolve()):
        raise ValueError("sender startup approval belongs to a different launch profile")
    directory = profile / "plugins" / PLUGIN_KEY
    for path in (profile, directory.parent, directory):
        _private(path, directory=True)
    manager = get_plugin_manager()
    process = _process()
    with ExitStack() as stack:
        with manager._discovery_lock:
            if (manager.home_path != profile or manager._discovered or PLUGIN_KEY in manager._plugins
                    or RECEIPT_METHOD in manager._plugin_rpc_methods):
                raise ValueError("sender observer must be installed before profile plugin discovery")
            if manager._runs_in_plugin_host(PluginManifest(name=PLUGIN_KEY, source="user")):
                raise ValueError("sender observer requires the approved in-process plugin scope")
            source, first_load = _guard_loader(stack, manager, directory, grant)
            receive = _handler(manager, source, first_load, grant, approval[1], process)
            registration = PluginContext(PluginManifest(name=_OBSERVER), manager).register_rpc("receipt", receive)
        try:
            yield
        finally:
            with manager._discovery_lock:
                registration.dispose()


@contextmanager
def approved_gateway_main(approval):
    """Prepare the approved observer and yield the stock Gateway entry point."""
    from gateway.status import _read_process_cmdline, looks_like_gateway_command_line

    if sys.argv[1:3] != ["gateway", "run"] or not looks_like_gateway_command_line(_read_process_cmdline(os.getpid())):
        raise ValueError("sender startup observer requires the normal Gateway run command")
    with approved_sender_startup(approval):
        from hermes_cli.main import main
        yield main


def run_approved_gateway(approval):
    """Call from a separately authorized launcher that keeps Hermes' normal Gateway argv."""
    with approved_gateway_main(approval) as main:
        return main()
