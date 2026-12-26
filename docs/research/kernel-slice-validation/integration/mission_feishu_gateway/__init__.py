"""Opt-in Hermes plugin for a two-member Feishu mission."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from contextlib import closing, contextmanager
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import threading
from urllib.error import HTTPError, URLError
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID, uuid4

LOG = logging.getLogger("mission_feishu_gateway")
BRIDGE_FRAME = "[MissionBridge "
FRAMES = (BRIDGE_FRAME, "[Mission ")
WIRE_FRAMES = tuple(f"{frame[:-1]}:" for frame in FRAMES)
LEGACY_FRAME = object()
LEGACY_PLUGIN = "mission-feishu-gateway"
SILENT = "[SILENT]"
SKIP = {"action": "skip", "reason": "mission bridge consumed the marked input"}
DIRECTED = "agent_directed"
INVALID = "协作回合返回的决定格式无效，任务已暂停。"
PEER_STATUSES = {"answered", "accepted", "declined", "needs_evidence"}
ROLES = {
    "plan": "你是牵头人。本次任务明确要求一轮同伴协作。请把目标转成给同伴的一条简洁、具体、可回答的工作请求。",
    "peer": "你是协作同伴。请直接回答牵头人的请求，给出具体依据。将尚未验证的判断标为假设。",
    "continue": "你是牵头人。结合原目标与同伴的答复，给出面向发起人的最终结论。",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class BridgeClient:
    def __init__(self, settings):
        self.url = settings["endpoint"].rstrip("/")
        url = urlsplit(self.url)
        if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "::1"}
                or url.username or url.password or url.path or url.query or url.fragment or not url.port):
            raise ValueError("controller endpoint must be a loopback HTTP origin with a port")
        self.token = settings["token"]
        self.http = build_opener(ProxyHandler({}), NoRedirect())

    def __call__(self, route, packet):
        req = Request(self.url + "/v1/" + route, data=json.dumps(packet).encode(), headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + self.token,
        })
        with self.http.open(req, timeout=5) as response:
            return json.load(response)


def in_configured_room(event, settings):
    src = event.source
    return (getattr(src.platform, "value", src.platform) == "feishu"
            and src.chat_id == settings["chat_id"] and not getattr(event, "internal", False))


def native_envelope(event, settings):
    raw = getattr(event, "raw_message", None)
    header = getattr(raw, "header", None)
    msg = getattr(getattr(raw, "event", None), "message", None)
    if (getattr(header, "app_id", None) != settings["app_id"]
            or getattr(header, "event_type", None) != "im.message.receive_v1"
            or getattr(msg, "chat_type", None) != "group" or getattr(msg, "chat_id", None) != settings["chat_id"]
            or not event.message_id
            or getattr(msg, "message_id", None) != event.message_id):
        return None
    from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
    return raw if isinstance(raw, P2ImMessageReceiveV1) else None


def wire_namespace(settings):
    if "wire_namespace" not in settings:
        return ""
    namespace = settings["wire_namespace"]
    if not isinstance(namespace, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", namespace):
        raise ValueError("wire_namespace must be a lowercase ASCII name of 1 to 32 characters")
    return namespace


def wire_prefix(frame, namespace):
    return f"{frame[:-1]}:{namespace} "


def guarded_frame(event, namespace, legacy_active):
    markers = FRAMES
    if namespace:
        markers = WIRE_FRAMES if legacy_active else FRAMES + WIRE_FRAMES
    return any(tag in (event.text or "") for tag in markers)


def native_packet(event, settings, *, legacy_active=False):
    """Read a native packet, or classify ordinary, unusable, or legacy-owned input."""
    if not in_configured_room(event, settings):
        return None
    namespace = wire_namespace(settings)
    guarded = guarded_frame(event, namespace, legacy_active)
    raw = native_envelope(event, settings)
    if raw is None or raw.event.message.message_type != "text":
        return False if guarded else None
    msg, sender = raw.event.message, raw.event.sender
    content = json.loads(msg.content).get("text")
    if not isinstance(content, str):
        return False if guarded else None
    mentions = []
    for mention in msg.mentions or ():
        identifier = getattr(mention.id, "open_id", None) or getattr(mention.id, "user_id", None)
        if identifier:
            mentions.append(identifier)
        # Feishu replaces the at-tag with this native placeholder on receive.
        # Strip only the leading addressed mention(s), never text inside the ledger body.
        key = getattr(mention, "key", None)
        if key and content.lstrip().startswith(key):
            content = content.lstrip()[len(key):].lstrip()
    content = content.strip()
    if namespace:
        if content.startswith(FRAMES):
            return LEGACY_FRAME if legacy_active else False
        if not content.startswith(WIRE_FRAMES):
            return None
        for frame in FRAMES:
            prefix = wire_prefix(frame, namespace)
            if content.startswith(prefix):
                content = frame + content[len(prefix):]
                break
        else:
            return False
    elif not content.startswith(FRAMES):
        return None
    thread_id = None
    if namespace:
        thread_id = getattr(msg, "thread_id", None) or None
        source_thread = getattr(event.source, "thread_id", None) or None
        if thread_id != source_thread or (thread_id and not re.fullmatch(r"omt_[a-zA-Z0-9]+", thread_id)):
            return False
    parent_id = getattr(msg, "parent_id", None)
    if (namespace and parent_id and not thread_id
            and getattr(sender, "sender_type", None) in {"app", "bot"}):
        # A namespaced projection is a top-level send or belongs to its own native topic.
        # The legacy hook owns ordinary replies to its own outbox messages.
        return False
    sender_ids = getattr(sender, "sender_id", None)
    sender_id = getattr(sender_ids, "open_id", None) or getattr(sender_ids, "user_id", None)
    if not sender_id or not ({settings["own_open_id"], settings["app_id"]} & set(mentions)):
        return False
    packet = {"receiving_app_id": raw.header.app_id, "chat_id": msg.chat_id, "message_id": msg.message_id,
            "sender_id": sender_id, "sender_type": sender.sender_type, "mentions": mentions,
            "text": content, "parent_id": parent_id}
    if thread_id:
        packet["thread_id"] = thread_id
    return packet


def require_feishu_credentials(settings):
    from gateway.platforms._shared import get_scoped_secret

    secret = get_scoped_secret("FEISHU_APP_SECRET", "")
    if get_scoped_secret("FEISHU_APP_ID") != settings["app_id"] or not secret.strip():
        raise ValueError("Feishu credentials do not match the configured receiving app")
    return secret


def feishu_client(settings):
    import lark_oapi as lark

    return lark.Client.builder().app_id(settings["app_id"]).app_secret(require_feishu_credentials(settings)).build()


def verified_app_author(settings, packet):
    # A bot's callback open_id varies with the receiving app. The canonical message lookup
    # returns the authoring app_id under the recipient's own Feishu credentials.
    from lark_oapi.api.im.v1 import GetMessageRequest
    request = GetMessageRequest.builder().message_id(packet["message_id"]).user_id_type("open_id").build()
    result = feishu_client(settings).im.v1.message.get(request)
    if not result.success():
        raise RuntimeError(f"Feishu message lookup returned code {result.code}")
    rows = result.data.items or []
    if len(rows) != 1:
        raise ValueError("expected one native message receipt")
    row = rows[0]
    thread_id = packet.get("thread_id")
    if (row.message_id != packet["message_id"] or row.chat_id != settings["chat_id"]
            or (thread_id and getattr(row, "thread_id", None) != thread_id)
            or row.sender.sender_type != "app" or row.sender.id_type != "app_id"
            or not re.fullmatch(r"cli_[a-zA-Z0-9]+", row.sender.id or "")):
        raise ValueError("native message author binding mismatch")
    return row.sender.id


def _projection_text(settings, projection):
    if (projection["chat_id"] != settings["chat_id"] or projection["mention_id"] != settings["peer_open_id"]
            or str(UUID(projection["uuid"])) != projection["projection_id"]
            or not projection["text"].startswith(f"[MissionBridge {projection['uuid']}]\n")):
        raise ValueError("projection binding mismatch")
    text = projection["text"]
    if re.search(r"<\s*at\b|@_all\b", text, re.IGNORECASE):
        raise ValueError("projection body contains an additional native mention")
    return text


def send_projection(settings, projection):
    """One native SDK send under the receiving profile's existing bot credentials."""
    from lark_oapi.api.im.v1 import (
        CreateMessageRequest, CreateMessageRequestBody, ReplyMessageRequest, ReplyMessageRequestBody,
    )

    text = _projection_text(settings, projection)
    namespace = wire_namespace(settings)
    if namespace:
        text = wire_prefix(BRIDGE_FRAME, namespace) + text[len(BRIDGE_FRAME):]
    content = json.dumps({"text": f'<at user_id="{settings["peer_open_id"]}">协作同伴</at> ' + text},
                         ensure_ascii=False)
    client = feishu_client(settings)
    thread_id = projection.get("thread_id")
    if thread_id:
        parent_id = projection.get("reply_to_message_id") or ""
        if not re.fullmatch(r"omt_[a-zA-Z0-9]+", thread_id) or not re.fullmatch(r"om_[a-zA-Z0-9]+", parent_id):
            raise ValueError("invalid native projection topic or reply anchor")
        body = (ReplyMessageRequestBody.builder().reply_in_thread(True).msg_type("text")
                .content(content).uuid(projection["uuid"]).build())
        request = ReplyMessageRequest.builder().message_id(parent_id).request_body(body).build()
        response = client.im.v1.message.reply(request)
    else:
        body = (CreateMessageRequestBody.builder().receive_id(settings["chat_id"]).msg_type("text")
                .content(content).uuid(projection["uuid"]).build())
        request = CreateMessageRequest.builder().receive_id_type("chat_id").request_body(body).build()
        response = client.im.v1.message.create(request)
    if not response.success():
        raise RuntimeError(f"Feishu projection returned code {response.code}")
    message_id = response.data.message_id
    if not isinstance(message_id, str) or not re.fullmatch(r"om_[a-zA-Z0-9]+", message_id):
        raise ValueError("Feishu send has no native receipt")
    if thread_id and (getattr(response.data, "chat_id", None), getattr(response.data, "thread_id", None)) != (
            settings["chat_id"], thread_id):
        raise ValueError("Feishu projection receipt does not match the observed topic")
    return message_id


def unique_fields(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate decision field")
        obj[key] = value
    return obj


def parse_decision(kind, text, *, wire_namespace=""):
    if not isinstance(text, str) or len(text) > 131072:
        raise ValueError("invalid decision size")
    obj = json.loads(text, object_pairs_hook=unique_fields)
    fields = {"action", "body", "response_status"} if kind in {"peer", "fulfill"} else {"action", "body"}
    if not isinstance(obj, dict) or set(obj) != fields or any(not isinstance(v, str) for v in obj.values()):
        raise ValueError("invalid decision fields")
    body = obj["body"]
    if (not body.strip() or len(body) > 65536 or any(ord(c) < 32 and c not in "\n\r\t" for c in body)):
        raise ValueError("invalid body")
    frames = FRAMES + WIRE_FRAMES if wire_namespace else FRAMES
    if (body.strip().upper() in {"SILENT", "[SILENT]", "NO_REPLY", "NO REPLY", "静默", "沉默", "[静默]", "[沉默]"}
            or body.lstrip().startswith(frames) or re.search(r"<\s*at\b|@_all\b", body, re.IGNORECASE)):
        raise ValueError("reserved delivery content")
    # Unpaired surrogate code points cannot become a UTF-8 native delivery.
    body.encode("utf-8")
    if kind in {"peer", "fulfill"}:
        statuses = PEER_STATUSES - {"accepted"} if kind == "fulfill" else PEER_STATUSES
        if obj["action"] != "reply" or obj["response_status"] not in statuses:
            raise ValueError("invalid peer decision")
    elif kind not in {"plan", "continue"} or obj["action"] not in {"request", "complete"}:
        raise ValueError("invalid lead decision")
    return obj


def directed_output_safe(gateway, event):
    """The Feishu sender must show only final rendered content for a structured native turn."""
    if gateway is None:
        return False
    from gateway.display_config import resolve_display_setting
    from gateway.run_config_loaders import streaming_config_for_source
    from hermes_cli.config import load_config_readonly

    config = load_config_readonly()
    streaming = resolve_display_setting(config, "feishu", "streaming")
    if streaming_config_for_source(gateway, event.source).enabled_for(streaming):
        return False
    if getattr(event.source, "is_bot", False):
        # Hermes's ordinary bot path mutes interim assistant messages.
        return True
    # A human-addressed gateway turn also needs permission to end silently when the
    # controller's projection is the sole delivery. Use this chat's own override.
    interim = resolve_display_setting(config, "feishu", "interim_assistant_messages", True)
    return interim is False and gateway._room_allow_silence(event.source) is True


def shared_topic_route(gateway, source):
    """Both adapter intake and SessionStore key native topics without the sender."""
    store = getattr(gateway, "session_store", None)
    config = getattr(store, "config", None) or getattr(gateway, "config", None)
    if config is None:
        return False
    if config.group_sessions_per_user and config.thread_sessions_per_user:
        return False
    intake_adapter_for = getattr(gateway, "_intake_adapter_for", None)
    adapter = intake_adapter_for(source) if intake_adapter_for else None
    extra = adapter.config.extra if adapter is not None else {}
    return not (extra.get("group_sessions_per_user", True) and extra.get("thread_sessions_per_user", False))


def prompt(admission):
    kind = admission["kind"]
    policy = admission.get("policy", "one_round")
    if policy == "one_round":
        components = [ROLES[kind], "只写要交付的正文。网关会转交，请勿生成 @ 提及、路由标记或自行发送消息。"]
    elif policy == DIRECTED:
        if kind == "fulfill":
            instruction = ('你已受理下方原请求。现在请执行并说明实际发现，或说明不能完成的原因及缺少的证据。'
                           '只返回一个含 action（reply）、response_status（answered、declined 或 needs_evidence）'
                           '和 body（实际答复）的 JSON 对象。')
        elif kind == "peer":
            instruction = ('你是协作同伴。请自行判断是否能回答、接受、拒绝或需要更多证据。返回且只返回一个 JSON 对象。'
                           '字段为 action（固定为 reply）、response_status（answered、accepted、declined 或 needs_evidence）'
                           '和 body（说明事实、理由或所需证据）。accepted 仅确认受理，原请求仍未解决。')
        else:
            instruction = ('你是牵头人。自行判断现有证据是否足以完成目标，或需要向同伴提出一个具体问题。'
                           '返回且只返回一个含 action 和 body 的 JSON 对象。action 为 request 或 complete。'
                           'request 的 body 是同伴要收到的请求，complete 的 body 是给发起人的最终答复。')
        components = [instruction, "网关负责转交。正文不要添加原生提及、路由标记或控制指令。"]
        available = admission["remaining_reservations"]
        if type(available) is not int or available < 0:
            raise ValueError("invalid reservation budget")
        if kind == "peer" and available < 2:
            components.append("没有预算另起履约回合，请在本轮回答、拒绝或说明缺少的证据。")
        if kind in {"plan", "continue"}:
            components.append(f"剩余可预留 {available} 个回合。再次请求同伴需要至少两个回合，不足时请基于现有证据完成。")
        if kind == "continue" and admission.get("response_status"):
            components.append("同伴回复状态\n" + admission["response_status"])
    else:
        raise ValueError("unknown mission policy")
    if kind == "continue":
        components.append("原目标\n" + admission["goal"])
    components.append({"plan": "目标", "peer": "同伴请求", "fulfill": "已受理的原请求", "continue": "同伴答复"}[kind] + "\n" + admission["body"])
    return "\n\n".join(components)


@dataclass
class PendingDecision:
    raw: str
    rendered: str
    value: dict
    post_seen: bool = False


class GatewayBridge:
    def __init__(self, directory, settings, api=None, send=send_projection):
        self.namespace = wire_namespace(settings)
        self.path = Path(directory) / "gateway.sqlite"
        self.path.touch(mode=0o600, exist_ok=True)
        self.settings = settings.copy()
        self.api = api or BridgeClient(settings)
        self.send = send
        self.lock = threading.Lock()
        self.recovery_requested = threading.Event()
        # Only successful post_llm_call may commit the model's original native JSON.
        self.candidates = {}
        self.candidate_lock = threading.Lock()
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS turns (
                    trigger TEXT PRIMARY KEY, attempt TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
                    request_id TEXT, native_session TEXT, native_turn TEXT, result TEXT, registered INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS directed_turns (
                    trigger TEXT PRIMARY KEY REFERENCES turns(trigger), remaining_reservations INTEGER NOT NULL, native_output TEXT
                );
                CREATE TABLE IF NOT EXISTS projection_answers (
                    trigger TEXT PRIMARY KEY REFERENCES turns(trigger), answer TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS observed (
                    trigger TEXT PRIMARY KEY, packet TEXT NOT NULL, nonce TEXT NOT NULL, envelope TEXT NOT NULL, ready INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS accepted_work (
                    trigger TEXT PRIMARY KEY REFERENCES observed(trigger), state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS outbox (
                    id TEXT PRIMARY KEY, projection TEXT NOT NULL, first_send REAL,
                    native_message TEXT, recorded INTEGER NOT NULL DEFAULT 0
                );
            """)
            self.bind_wire_namespace(db)

    def bind_wire_namespace(self, db):
        # The outbox retains canonical text and provider UUIDs. A retry must render
        # the same wire header that was used when the delivery was prepared.
        db.execute("BEGIN IMMEDIATE")
        exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='wire_binding'").fetchone()
        if exists:
            row = db.execute("SELECT namespace FROM wire_binding WHERE id=1").fetchone()
            if row is None or row["namespace"] != self.namespace:
                raise ValueError("wire_namespace does not match the durable journal binding")
        elif self.namespace:
            if db.execute("""SELECT 1 FROM turns UNION ALL SELECT 1 FROM directed_turns
                UNION ALL SELECT 1 FROM projection_answers UNION ALL SELECT 1 FROM observed
                UNION ALL SELECT 1 FROM accepted_work UNION ALL SELECT 1 FROM outbox LIMIT 1""").fetchone():
                raise ValueError("wire_namespace requires an empty unbound journal")
            db.execute("CREATE TABLE wire_binding (id INTEGER PRIMARY KEY CHECK(id=1), namespace TEXT NOT NULL)")
            db.execute("INSERT INTO wire_binding VALUES(1,?)", (self.namespace,))

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=6)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def journal(self, packet, raw):
        from lark_oapi.core.json import JSON
        envelope = json.loads(JSON.marshal(raw))
        # Store all native event evidence, excluding the obsolete transport verification secret.
        envelope.get("header", {}).pop("token", None)
        envelope.pop("token", None)
        encoded = json.dumps(packet, sort_keys=True)
        with self.db() as db:
            db.execute("INSERT OR IGNORE INTO observed(trigger, packet, nonce, envelope) VALUES(?,?,?,?)",
                       (packet["message_id"], encoded, uuid4().hex, json.dumps(envelope)))
            row = db.execute("SELECT * FROM observed WHERE trigger=?", (packet["message_id"],)).fetchone()
            if row["ready"] or row["packet"] != encoded:
                return None
            return row["nonce"]

    async def receive_decision(self, packet):
        delay = .2
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                decision = await asyncio.to_thread(self.api, "inbound", packet)
            except HTTPError as exc:
                if exc.code < 500:
                    raise
            except (TimeoutError, URLError, ConnectionError):
                pass
            else:
                if decision["action"] != "retry":
                    return decision
            # Hold the original authenticated ingress while the other node records its native ACK.
            await asyncio.sleep(delay)
            delay = min(delay * 2, 5)
        raise TimeoutError("held callback needs native reconciliation")

    def ordinary_mission_reply(self, event):
        # The gateway may separately display a normal model reply. Even when that
        # reply mentions us, only an independently registered projection can wake us.
        raw = getattr(event, "raw_message", None)
        header = getattr(raw, "header", None)
        if (getattr(getattr(event.source, "platform", None), "value", None) != "feishu"
                or event.source.chat_id != self.settings["chat_id"]
                or getattr(header, "app_id", None) != self.settings["app_id"]
                or getattr(header, "event_type", None) != "im.message.receive_v1"):
            return False
        data = getattr(raw, "event", None)
        sender, message = getattr(data, "sender", None), getattr(data, "message", None)
        anchor = getattr(message, "parent_id", None)
        if (not anchor or getattr(sender, "sender_type", None) not in {"app", "bot"}
                or getattr(message, "chat_id", None) != self.settings["chat_id"]):
            return False
        with self.db() as db:
            return db.execute("SELECT 1 FROM outbox WHERE native_message=?", (anchor,)).fetchone() is not None

    async def ingress(self, event, gateway=None, *, legacy_active=False, delivery_ready=True, **kwargs):
        try:
            packet = native_packet(event, self.settings, legacy_active=legacy_active)
            if packet is LEGACY_FRAME:
                return None
            if packet is None:
                return SKIP if self.ordinary_mission_reply(event) else None
            if packet is False or not delivery_ready:
                return SKIP
            if packet.get("thread_id") and not shared_topic_route(gateway, event.source):
                return SKIP
            if packet["sender_type"] in {"bot", "app"}:
                packet["sender_callback_id"] = packet["sender_id"]
                packet["sender_id"] = await asyncio.to_thread(verified_app_author, self.settings, packet)
            nonce = self.journal(packet, event.raw_message)
            if not nonce:
                return SKIP
            can_direct = directed_output_safe(gateway, event)
            decision = await self.receive_decision({**packet, "delivery_nonce": nonce, "directed_output_safe": can_direct})
            if decision["action"] != "turn":
                accepted = decision.get("response_status") == "accepted"
                with self.db() as db:
                    if accepted:
                        db.execute("""INSERT INTO accepted_work VALUES(?, 'pending') ON CONFLICT(trigger)
                            DO UPDATE SET state='pending'""", (packet["message_id"],))
                    db.execute("UPDATE observed SET ready=1 WHERE trigger=?", (packet["message_id"],))
                if accepted:
                    self.start_delivery()
                return SKIP
            directed = decision.get("policy") == DIRECTED
            if directed and not can_direct:
                return SKIP
            text = prompt(decision)
            with self.db() as db:
                inserted = db.execute(
                    "INSERT OR IGNORE INTO turns(trigger,attempt,kind,request_id) VALUES(?,?,?,?)",
                    (packet["message_id"], decision["attempt_id"], decision["kind"], decision.get("request_id")),
                ).rowcount
                if inserted and directed:
                    db.execute("INSERT INTO directed_turns(trigger,remaining_reservations) VALUES(?,?)",
                               (packet["message_id"], decision["remaining_reservations"]))
                db.execute("UPDATE observed SET ready=1 WHERE trigger=?", (packet["message_id"],))
            return {"action": "rewrite", "text": text} if inserted else SKIP
        except Exception as exc:
            LOG.warning("Mission gateway refused inbound frame (%s)", type(exc).__name__)
            return SKIP

    def trigger(self, session_id):
        from gateway.session_context import get_session_env
        if (get_session_env("HERMES_SESSION_PLATFORM") == "feishu"
                and get_session_env("HERMES_SESSION_CHAT_ID") == self.settings["chat_id"] and session_id
                and get_session_env("HERMES_SESSION_ID") == session_id):
            return get_session_env("HERMES_SESSION_MESSAGE_ID")
        return None

    def begin(self, session_id=None, turn_id=None, parent_session_id="", **kwargs):
        trigger = self.trigger(session_id)
        if trigger and turn_id and not parent_session_id:
            with self.db() as db:
                db.execute("""UPDATE turns SET native_session=?,native_turn=?
                    WHERE trigger=? AND native_session IS NULL""", (session_id, turn_id, trigger))

    def project_only(self, session_id=None, turn_id=None, response_text=None, **kwargs):
        trigger = self.trigger(session_id)
        if not trigger or not turn_id or not isinstance(response_text, str):
            return None
        with self.db() as db:
            row = db.execute("""SELECT t.kind,o.packet,d.trigger AS directed,d.remaining_reservations FROM turns AS t
                JOIN observed AS o ON o.trigger=t.trigger LEFT JOIN directed_turns AS d ON d.trigger=t.trigger
                WHERE t.trigger=? AND t.native_session=? AND t.native_turn=?""",
                (trigger, session_id, turn_id)).fetchone()
            if row is None:
                return None
            if row["directed"]:
                try:
                    decision = parse_decision(row["kind"], response_text, wire_namespace=self.namespace)
                    if decision["action"] == "request" and row["remaining_reservations"] < 2:
                        raise ValueError("peer consultation exceeds remaining reservations")
                    rendered = decision["body"] if decision["action"] == "complete" else SILENT
                except (ValueError, RecursionError) as exc:
                    decision = {"action": "failed", "body": "Invalid native collaboration decision."}
                    rendered = INVALID
                    LOG.warning("Rejected invalid native mission decision (%s)", type(exc).__name__)
                key = (trigger, session_id, turn_id)
                with self.candidate_lock:
                    staged = self.candidates.setdefault(key, PendingDecision(response_text, rendered, decision))
                return staged.rendered
            if row["kind"] not in {"plan", "peer"} or json.loads(row["packet"])["sender_type"] not in {"bot", "app"}:
                return None
            # The SDK projection already owns the visible handoff. An additional normal reply
            # tells the native bot-loop guard that the peer is answering a delivered answer.
            db.execute("INSERT OR IGNORE INTO projection_answers(trigger,answer) VALUES(?,?)",
                       (trigger, response_text))
        return SILENT

    def finish(self, session_id=None, turn_id=None, assistant_response=None, **kwargs):
        trigger = self.trigger(session_id)
        if not trigger or not turn_id:
            return
        with self.candidate_lock:
            candidate = self.candidates.get((trigger, session_id, turn_id))
            if candidate:
                if candidate.rendered == assistant_response:
                    candidate.post_seen = True
                return
        self.record_result(trigger, session_id, turn_id, assistant_response)

    def settle(self, session_id=None, turn_id=None, completed=None, failed=None, interrupted=None, **kwargs):
        trigger = self.trigger(session_id)
        if not trigger or not turn_id:
            return
        key = (trigger, session_id, turn_id)
        with self.candidate_lock:
            candidate = self.candidates.get(key)
            if not candidate:
                return
            if completed is not True or failed is not False or interrupted is not False or not candidate.post_seen:
                self.candidates.pop(key)
                return
        self.record_result(trigger, session_id, turn_id, candidate.rendered, candidate=candidate)
        with self.candidate_lock:
            self.candidates.pop(key, None)

    def record_result(self, trigger, session, turn, answer, *, candidate=None):
        if not isinstance(answer, str) or not answer.strip():
            return
        with self.db() as db:
            row = db.execute("SELECT * FROM turns WHERE trigger=? AND native_session=? AND native_turn=?",
                             (trigger, session, turn)).fetchone()
            if not row:
                return
            directed = db.execute("SELECT 1 FROM directed_turns WHERE trigger=?", (trigger,)).fetchone()
            if directed:
                if row["result"] is not None or candidate is None:
                    return
                decision = candidate.value
                raw = candidate.raw.encode("utf-8", "backslashreplace").decode("utf-8")
                db.execute("UPDATE directed_turns SET native_output=? WHERE trigger=?", (raw, trigger))
            else:
                if answer == SILENT:
                    original = db.execute("SELECT answer FROM projection_answers WHERE trigger=?", (trigger,)).fetchone()
                    if not original:
                        return
                    answer = original["answer"]
                decision = {"action": {"plan": "request", "peer": "reply", "continue": "complete"}[row["kind"]],
                            "body": answer}
            result = {"chat_id": self.settings["chat_id"], "trigger_message_id": trigger,
                      "native_session_id": session, "native_turn_id": turn, "kind": decision["action"],
                      "attempt_id": row["attempt"], "body": decision["body"]}
            if decision["action"] == "reply":
                result["request_id"] = row["request_id"]
                if directed:
                    result["response_status"] = decision["response_status"]
            db.execute("UPDATE turns SET result=? WHERE trigger=? AND result IS NULL", (json.dumps(result), trigger))
        self.start_delivery()

    def start_recovery(self):
        self.recovery_requested.set()
        self.start_delivery()

    def start_delivery(self):
        from agent.memory_provider import spawn_context_thread

        if self.lock.acquire(blocking=False):
            spawn_context_thread(self._deliver, name="feishu-mission-outbox").start()

    def _deliver(self):
        success = False
        try:
            for delay in (0, 1, 3, 8, 20):
                if delay:
                    time.sleep(delay)
                try:
                    if self.recovery_requested.is_set():
                        self.recover()
                        self.recovery_requested.clear()
                    else:
                        self.flush()
                except Exception as exc:
                    LOG.warning("Mission delivery pending (%s)", type(exc).__name__)
                    continue
                success = True
                break
        finally:
            self.lock.release()
            # A second final can commit while the successful worker is about to exit.
            # A failed worker leaves its durable records for the next gateway event or recovery.
            if success and (self.recovery_requested.is_set() or self.pending()):
                self.start_delivery()

    def pending(self):
        with self.db() as db:
            return db.execute("""SELECT EXISTS(SELECT 1 FROM turns WHERE result IS NOT NULL AND registered=0)
                OR EXISTS(SELECT 1 FROM accepted_work WHERE state='pending')
                OR EXISTS(SELECT 1 FROM outbox WHERE recorded=0)""").fetchone()[0]

    def retry_pending_delivery(self):
        try:
            if self.pending():
                self.start_delivery()
        except Exception as exc:
            LOG.warning("Mission pending delivery could not start (%s)", type(exc).__name__)
            return False
        return True

    def recover(self):
        require_feishu_credentials(self.settings)
        with self.db() as db:
            rows = db.execute("""SELECT o.trigger,o.packet FROM observed o
                LEFT JOIN turns t ON t.trigger=o.trigger LEFT JOIN accepted_work w ON w.trigger=o.trigger
                WHERE t.trigger IS NULL AND coalesce(w.state,'')!='done'
                  AND json_extract(o.packet,'$.sender_type') IN ('app','bot')
                  AND json_extract(o.packet,'$.text') LIKE '[MissionBridge %'""").fetchall()
        unavailable = False
        for row in rows:
            packet = json.loads(row["packet"])
            # A historical ignored callback may be an acceptance. Require a new SDK
            # lookup under this app before presenting the saved receipt to the controller.
            try:
                verified = verified_app_author(self.settings, packet) == packet["sender_id"]
            except Exception as exc:
                LOG.warning("Saved Feishu receipt requires verification (%s)", type(exc).__name__)
                verified = False
                unavailable = True
            with self.db() as db:
                db.execute("""INSERT INTO accepted_work VALUES(?, ?) ON CONFLICT(trigger)
                    DO UPDATE SET state=excluded.state WHERE state!='done'""",
                    (row["trigger"], "pending" if verified else "unverified"))
        self.flush()
        if unavailable:
            raise RuntimeError("some saved native receipts still require verification")

    def flush(self):
        with self.db() as db:
            accepted = db.execute("""SELECT w.trigger,o.packet FROM accepted_work w JOIN observed o
                ON o.trigger=w.trigger WHERE w.state='pending'""").fetchall()
        for row in accepted:
            packet = json.loads(row["packet"])
            response = self.api("fulfill", packet)
            with self.db() as db:
                if response["projection"]:
                    self.queue_projection(db, response["projection"], packet=packet)
                state = response.get("reason", "done")
                db.execute("UPDATE accepted_work SET state=? WHERE trigger=?", (state, row["trigger"]))
        with self.db() as db:
            rows = db.execute("""SELECT t.*,o.packet FROM turns t LEFT JOIN observed o ON o.trigger=t.trigger
                                 WHERE t.result IS NOT NULL AND t.registered=0""").fetchall()
        for row in rows:
            response = self.api("result", json.loads(row["result"]))
            projection = response["projection"]
            with self.db() as db:
                if projection:
                    packet = json.loads(row["packet"]) if row["packet"] else None
                    self.queue_projection(db, projection, packet=packet)
                db.execute("UPDATE turns SET registered=1 WHERE trigger=?", (row["trigger"],))
        with self.db() as db:
            rows = db.execute("SELECT id FROM outbox WHERE recorded=0").fetchall()
        for row in rows:
            self._deliver_projection(row["id"])

    @contextmanager
    def _delivery_lock(self):
        # The CLI and daemon share this lock, while journal writes commit before each HTTP call.
        path = self.path.with_name("gateway-delivery-lock.sqlite")
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        with closing(sqlite3.connect(path, timeout=6)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            yield

    def _require_prepared(self, projection):
        outbox = self.api("outbox", {})["projections"]
        matching = [{key: value for key, value in row.items() if key != "created_at"}
                    for row in outbox if row.get("projection_id") == projection["projection_id"]]
        if matching != [projection]:
            raise ValueError("projection differs from the authenticated controller outbox")

    def project_prepared(self, projection):
        fields = {"projection_id", "uuid", "chat_id", "mention_id", "text"}
        if not isinstance(projection, dict) or projection.keys() != fields or not all(
                isinstance(value, str) for value in projection.values()):
            raise ValueError("invalid prepared projection")
        _projection_text(self.settings, projection)
        return self._deliver_projection(projection["projection_id"], prepared=projection)

    def _deliver_projection(self, projection_id, *, prepared=None):
        with self._delivery_lock():
            with self.db() as db:
                row = db.execute("SELECT * FROM outbox WHERE id=?", (projection_id,)).fetchone()
            if prepared is not None:
                if row is None or not row["native_message"]:
                    self._require_prepared(prepared)
                if row is None:
                    with self.db() as db:
                        self.queue_projection(db, prepared)
                        row = db.execute("SELECT * FROM outbox WHERE id=?", (projection_id,)).fetchone()
                if json.loads(row["projection"]) != prepared:
                    raise ValueError("prepared projection conflicts with the durable outbox")
            if row is None:
                return None
            if row["recorded"]:
                return {"projection_id": projection_id, "native_message": row["native_message"], "recorded": 1}

            obj = json.loads(row["projection"])
            native = row["native_message"]
            if not native:
                with self.db() as db:
                    db.execute("UPDATE outbox SET first_send=COALESCE(first_send,?) WHERE id=?",
                               (time.time(), projection_id))
                    first = db.execute("SELECT first_send FROM outbox WHERE id=?", (projection_id,)).fetchone()[0]
                if time.time() - first > 50 * 60:
                    raise RuntimeError("unknown native send is outside the UUID retry window")
                native = self.send(self.settings, obj)
                with self.db() as db:
                    db.execute("UPDATE outbox SET native_message=? WHERE id=?", (native, projection_id))
            ack = self.api("project", {"projection_id": projection_id, "chat_id": obj["chat_id"], "message_id": native})
            if ack != {"action": "recorded"}:
                raise ValueError("controller did not record the projection ACK")
            with self.db() as db:
                db.execute("UPDATE outbox SET recorded=1 WHERE id=?", (projection_id,))
            return {"projection_id": projection_id, "native_message": native, "recorded": 1}

    @staticmethod
    def queue_projection(db, projection, *, packet=None):
        if "thread_id" in projection or "reply_to_message_id" in projection:
            raise ValueError("projection topic must come from the local native observation")
        if packet and packet.get("thread_id"):
            if packet["chat_id"] != projection["chat_id"]:
                raise ValueError("projection topic belongs to another room")
            # The authenticated controller decides the projected work. The local native
            # observation supplies its reply target and survives a lost SDK ACK unchanged.
            projection = {**projection, "thread_id": packet["thread_id"], "reply_to_message_id": packet["message_id"]}
        db.execute("INSERT OR IGNORE INTO outbox(id,projection) VALUES(?,?)",
                   (projection["projection_id"], json.dumps(projection)))
        stored = db.execute("SELECT projection FROM outbox WHERE id=?", (projection["projection_id"],)).fetchone()
        if json.loads(stored[0]) != projection:
            raise ValueError("projection conflicts with the durable outbox")


def read_settings(directory):
    path = Path(directory) / "gateway.json"
    with path.open(encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        effective_uid = getattr(os, "geteuid", None)
        if info.st_mode & 0o077 or (effective_uid and info.st_uid != effective_uid()):
            raise ValueError("gateway.json must only be accessible to its owner")
        settings = json.load(stream)
    if not isinstance(settings, dict):
        raise ValueError("gateway.json must contain a settings object")
    return settings


def configured(directory):
    return GatewayBridge(directory, read_settings(directory))


def sibling_legacy_matches(directory, settings):
    try:
        legacy = read_settings(directory.parent / LEGACY_PLUGIN)
    except (OSError, ValueError):
        return False
    return all(legacy.get(key) == settings[key] for key in ("app_id", "chat_id"))


def register(ctx):
    from gateway.session_identity import identity_of
    from hermes_constants import hermes_home_key

    directory = Path(__file__).resolve().parent
    settings = read_settings(directory)
    namespace = wire_namespace(settings)
    if namespace and (ctx.plugin_id == LEGACY_PLUGIN or ctx.manifest.name == LEGACY_PLUGIN):
        raise ValueError("wire_namespace requires a distinct plugin manifest name")
    bridge = GatewayBridge(directory, settings)
    legacy_matches = bool(namespace) and sibling_legacy_matches(directory, settings)
    owner = hermes_home_key()

    async def incoming(event, gateway=None, **kwargs):
        multiplexed = getattr(getattr(gateway, "config", None), "multiplex_profiles", False)
        if not multiplexed and not bridge.namespace:
            # Standalone owns one Feishu adapter, so any Feishu traffic can retry a pending ACK.
            is_feishu = getattr(getattr(event.source, "platform", None), "value", None) == "feishu"
            ready = not is_feishu or bridge.retry_pending_delivery()
            return await bridge.ingress(event, gateway=gateway, delivery_ready=ready)

        if not in_configured_room(event, bridge.settings):
            return None
        legacy_active = legacy_matches and ctx.has_plugin(LEGACY_PLUGIN)
        # A bot route can put a native callback in a different profile's runtime.
        # A Mission bridge can only journal and speak under the receiving bot's own profile.
        if multiplexed:
            identity = identity_of(event.source)
            if (identity is None or identity.transport_inferred or hermes_home_key() != owner
                    or hermes_home_key(identity.runtime_home) != owner
                    or hermes_home_key(identity.authorization_home) != owner):
                return SKIP if guarded_frame(event, bridge.namespace, legacy_active) else None
        delivery_ready = True
        if native_envelope(event, bridge.settings) is not None:
            try:
                require_feishu_credentials(bridge.settings)
            except ValueError:
                return SKIP if guarded_frame(event, bridge.namespace, legacy_active) else None
            delivery_ready = bridge.retry_pending_delivery()
        return await bridge.ingress(event, gateway=gateway, legacy_active=legacy_active, delivery_ready=delivery_ready)

    def connected(native, adapter):
        if (native is not None and hermes_home_key() == owner
                and getattr(adapter, "_app_id", None) == bridge.settings["app_id"]):
            require_feishu_credentials(bridge.settings)
            bridge.start_recovery()

    ctx.register_platform_handler("feishu", connected)
    ctx.register_hook("pre_gateway_dispatch", incoming)
    ctx.register_hook("pre_llm_call", bridge.begin)
    ctx.register_hook("transform_llm_output", bridge.project_only)
    ctx.register_hook("post_llm_call", bridge.finish)
    ctx.register_hook("on_session_end", bridge.settle)


def _sender_cli(lease):
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["recover", "project-prepared"])
    parser.add_argument("projection_file", nargs="?", type=Path)
    args = parser.parse_args()
    if args.command == "project-prepared" and not args.projection_file:
        parser.error("project-prepared requires a controller-generated projection file")
    if lease is None:
        parser.error("standalone sender requires a verified maintenance lease")
    directory = Path(__file__).resolve().parent
    with lease(directory):
        instance = configured(directory)
        if args.command == "recover":
            instance.recover()
        else:
            obj = json.loads(args.projection_file.read_text(), object_pairs_hook=unique_fields)
            print(json.dumps(instance.project_prepared(obj), separators=(",", ":")))


if __name__ == "__main__":
    _sender_cli(globals().get("_e3_ubuntu_sender_lease"))
