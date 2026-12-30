"""DeskPilot <-> Muse gadget link (v3, part B).

Makes this Windows laptop register with the owner's own Muse as a
"gadget" (like MuseDive does for a phone), so Muse itself can call
desk.* tools here: read the screen, click, type, press keys, scroll.

Protocol, learned from MuseDive for Android (Apache-2.0, see NOTICE),
which itself ports Meta's Apache-2.0 Muse Gadget SDK
(linux/src/musegadget/, commit 6a1630e):

  1. Pairing yields a record {node_id, access_token, refresh_token,
     sdk_token?, ...}. Pairing itself is a BLE ceremony between the
     Muse app and a gadget advertising a setup service; DeskPilot
     cannot do that part yet (see README roadmap). It imports a
     pairing file (muse-pairing.json, same format MuseDive imports)
     or the same values from .env.
  2. GET https://api.muse.ai/fetch_vms (Bearer access_token;
     on 401, POST /device_token/refresh rotates the tokens) gives
     the owner's Muse VM and a vm_auth_token.
  3. wss://hatch.metaaivm.com/v1/noise?vm_id=<id> (Bearer
     vm_auth_token), then a Noise_XX_25519_AESGCM_SHA256 handshake
     (fresh static key per session, empty prologue/payloads).
  4. Inside Noise: protobuf ServiceRequest/ServiceResponse frames,
     chunked (NoiseFrame), carrying HTTP-like streams. DeskPilot
     opens POST /api/gadget/control on service GADGET(6) and speaks
     u32-LE length-prefixed JSON: link.register (with commands_v2),
     then link.invoke -> link.result.

Honesty note: everything below the socket is unit-tested offline
(handshake against a local responder, frame round-trips, dispatcher
with fakes). The live path against Meta's servers is UNTESTED - it
needs the owner's pairing record, which only he can create. Nothing
here claims otherwise.

Safety: every desk.* action passes the same gates as the local
agent - payment_stop()/is_blocked() on the foreground window title,
validate_action() on the action, needs_approval() for destructive
actions (approval = a local terminal prompt; Muse cannot approve
its own dangerous action).
"""

from __future__ import annotations

import base64
import hashlib
import hmac as hmac_mod
import json
import os
import secrets
import struct
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None

# ---------------------------------------------------------------- constants

ALLOWED_API_URLS = {"https://api.muse.ai", "https://hatch-api.meta.ai"}
ALLOWED_NOISE_HOSTS = {"hatch.metaaivm.com"}
DEFAULT_API_BASE = "https://api.muse.ai"
DEFAULT_NOISE_HOST = "hatch.metaaivm.com"
USER_AGENT = "deskpilot/3.0"
DISPLAY_NAME = "DeskPilot"
MODEL_ID = "deskpilot-windows"
MAX_CONTROL_MESSAGE_BYTES = 256 * 1024
MAX_INBOUND_MESSAGE_BYTES = 4 * 1024 * 1024
MAX_CHUNK_PAYLOAD = 65489
MAX_TOTAL_CHUNKS = 256
SERVICE_GADGET = 6
SERVICE_DAEMON = 0


class MuseLinkError(Exception):
    """Protocol or link failure; the session must be torn down."""


# ---------------------------------------------------------------- protobuf
# Minimal varint/delimited protobuf, same wire format as MuseProto.kt.

def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _field_varint(num: int, value: int) -> bytes:
    return _varint((num << 3) | 0) + _varint(value)


def _field_bytes(num: int, data: bytes) -> bytes:
    return _varint((num << 3) | 2) + _varint(len(data)) + data


def _field_str(num: int, text: str) -> bytes:
    return _field_bytes(num, text.encode("utf-8"))


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    @property
    def has_more(self) -> bool:
        return self.pos < len(self.data)

    def read_varint(self) -> int:
        result = shift = 0
        while True:
            if self.pos >= len(self.data):
                raise MuseLinkError("proto: truncated varint")
            b = self.data[self.pos]
            self.pos += 1
            result |= (b & 0x7F) << shift
            if not b & 0x80:
                return result
            shift += 7
            if shift > 70:
                raise MuseLinkError("proto: varint too long")

    def read_key(self) -> tuple[int, int]:
        key = self.read_varint()
        return key >> 3, key & 7

    def read_delimited(self) -> bytes:
        n = self.read_varint()
        end = self.pos + n
        if end > len(self.data):
            raise MuseLinkError("proto: truncated field")
        out = self.data[self.pos:end]
        self.pos = end
        return out

    def skip(self, wire: int) -> None:
        if wire == 0:
            self.read_varint()
        elif wire == 2:
            self.read_delimited()
        elif wire == 5:
            self.pos += 4
        elif wire == 1:
            self.pos += 8
        else:
            raise MuseLinkError(f"proto: bad wire type {wire}")
        if self.pos > len(self.data):
            raise MuseLinkError("proto: overrun")


# ---------------------------------------------------------------- Noise XX
# Noise_XX_25519_AESGCM_SHA256, initiator side (gadget), plus a
# responder used only by tests. Primitives from `cryptography`;
# no noiseprotocol dependency needed for this one pattern.

_PROTOCOL_NAME = b"Noise_XX_25519_AESGCM_SHA256"
_LOW_ORDER = {
    bytes(32),
    b"\x01" + bytes(31),
    bytes.fromhex("e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b800"),
    bytes.fromhex("5f9c95bca3508c24b1d0b1559c83ef5b04445cc4581c8e86d8224eddd09f1157"),
    bytes.fromhex("ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f"),
    bytes.fromhex("edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f"),
    bytes.fromhex("eeffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f"),
}


def _sha256(*parts: bytes) -> bytes:
    h = hashlib.sha256()
    for p in parts:
        h.update(p)
    return h.digest()


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac_mod.new(key, data, hashlib.sha256).digest()


def _hkdf2(chaining: bytes, ikm: bytes) -> tuple[bytes, bytes]:
    temp = _hmac(chaining, ikm)
    out1 = _hmac(temp, b"\x01")
    out2 = _hmac(temp, out1 + b"\x02")
    return out1, out2


class _KeyPair:
    """X25519 keypair as raw 32-byte strings."""

    def __init__(self, private: bytes | None = None):
        from cryptography.hazmat.primitives.asymmetric.x25519 import (
            X25519PrivateKey,
        )
        from cryptography.hazmat.primitives import serialization

        if private is None:
            self._priv = X25519PrivateKey.generate()
        else:
            self._priv = X25519PrivateKey.from_private_bytes(private)
        self.public = self._priv.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )

    def agree(self, peer_public: bytes) -> bytes:
        from cryptography.hazmat.primitives.asymmetric.x25519 import (
            X25519PublicKey,
        )

        if len(peer_public) != 32 or peer_public in _LOW_ORDER:
            raise MuseLinkError("x25519: rejected peer public key")
        shared = self._priv.exchange(X25519PublicKey.from_public_bytes(peer_public))
        if shared == bytes(32):
            raise MuseLinkError("x25519: all-zero shared secret")
        return shared


class _CipherState:
    def __init__(self):
        self.key: bytes | None = None
        self.nonce = 0

    def initialize_key(self, key: bytes) -> None:
        assert len(key) == 32
        self.key = key
        self.nonce = 0

    def _iv(self) -> bytes:
        iv = b"\x00\x00\x00\x00" + struct.pack(">Q", self.nonce)
        self.nonce += 1
        return iv

    def encrypt(self, ad: bytes, plaintext: bytes) -> bytes:
        if self.key is None:
            return plaintext
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        return AESGCM(self.key).encrypt(self._iv(), plaintext, ad)

    def decrypt(self, ad: bytes, ciphertext: bytes) -> bytes:
        if self.key is None:
            return ciphertext
        if len(ciphertext) < 16:
            raise MuseLinkError("noise: ciphertext shorter than tag")
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        try:
            return AESGCM(self.key).decrypt(self._iv(), ciphertext, ad)
        except Exception as exc:
            raise MuseLinkError("noise: decrypt failed") from exc


class _SymmetricState:
    def __init__(self):
        self.h = _PROTOCOL_NAME.ljust(32, b"\x00")
        self.ck = self.h
        self.cipher = _CipherState()
        self.mix_hash(b"")  # empty prologue, as the Muse server sends none

    def mix_hash(self, data: bytes) -> None:
        self.h = _sha256(self.h, data)

    def mix_key(self, ikm: bytes) -> None:
        self.ck, temp_k = _hkdf2(self.ck, ikm)
        self.cipher = _CipherState()
        self.cipher.initialize_key(temp_k)

    def encrypt_and_hash(self, plaintext: bytes) -> bytes:
        ct = self.cipher.encrypt(self.h, plaintext)
        self.mix_hash(ct)
        return ct

    def decrypt_and_hash(self, ciphertext: bytes) -> bytes:
        pt = self.cipher.decrypt(self.h, ciphertext)
        self.mix_hash(ciphertext)
        return pt

    def split(self) -> tuple[_CipherState, _CipherState]:
        k1, k2 = _hkdf2(self.ck, b"")
        send, recv = _CipherState(), _CipherState()
        send.initialize_key(k1)
        recv.initialize_key(k2)
        return send, recv


class NoiseXXInitiator:
    """Gadget side: -> e ; <- e, ee, s, es ; -> s, se. Fresh static
    key per session, exactly as the SDK's gadgets do."""

    def __init__(self, key_source=None):
        self._keys = key_source or (lambda: _KeyPair())
        self._ss = _SymmetricState()
        self._e: _KeyPair | None = None
        self._re: bytes | None = None

    def write_message1(self) -> bytes:
        self._e = self._keys()
        self._ss.mix_hash(self._e.public)
        return self._e.public + self._ss.encrypt_and_hash(b"")

    def read_message2(self, msg: bytes) -> None:
        if len(msg) < 32 + 48 + 16:
            raise MuseLinkError("noise: message 2 too short")
        self._re = msg[:32]
        self._ss.mix_hash(self._re)
        self._ss.mix_key(self._e.agree(self._re))
        rs = self._ss.decrypt_and_hash(msg[32:80])
        self._ss.mix_key(self._e.agree(rs))
        self._ss.decrypt_and_hash(msg[80:])

    def write_message3(self) -> bytes:
        s = self._keys()
        enc_s = self._ss.encrypt_and_hash(s.public)
        self._ss.mix_key(s.agree(self._re))
        return enc_s + self._ss.encrypt_and_hash(b"")

    def split(self) -> tuple[_CipherState, _CipherState]:
        return self._ss.split()


class NoiseXXResponder:
    """Server side, for offline tests only (never used live)."""

    def __init__(self, key_source=None):
        self._keys = key_source or (lambda: _KeyPair())
        self._ss = _SymmetricState()
        self._e: _KeyPair | None = None
        self._re: bytes | None = None
        self._s = self._keys()

    def read_message1(self, msg: bytes) -> None:
        self._re = msg[:32]
        self._ss.mix_hash(self._re)
        self._ss.decrypt_and_hash(msg[32:])

    def write_message2(self) -> bytes:
        self._e = self._keys()
        self._ss.mix_hash(self._e.public)
        self._ss.mix_key(self._e.agree(self._re))
        enc_s = self._ss.encrypt_and_hash(self._s.public)
        self._ss.mix_key(self._s.agree(self._re))
        return self._e.public + enc_s + self._ss.encrypt_and_hash(b"")

    def read_message3(self, msg: bytes) -> None:
        rs = self._ss.decrypt_and_hash(msg[:48])
        self._ss.mix_key(self._e.agree(rs))
        self._ss.decrypt_and_hash(msg[48:])

    def split(self) -> tuple[_CipherState, _CipherState]:
        recv, send = self._ss.split()  # responder mirrors initiator
        return send, recv


# ---------------------------------------------------------------- frames
# NoiseFrame chunking + ServiceRequest/Response + ServiceFrame,
# field numbers identical to MuseEnvelopes.kt / MuseNoiseFrame.kt.

def _split_chunks(data: bytes, chunk_id: int | None = None) -> list[bytes]:
    if chunk_id is None:
        chunk_id = secrets.randbits(63)
    if not data:
        parts = [b""]
    else:
        parts = [data[i:i + MAX_CHUNK_PAYLOAD]
                 for i in range(0, len(data), MAX_CHUNK_PAYLOAD)]
    if len(parts) > MAX_TOTAL_CHUNKS:
        raise MuseLinkError("frame: message too large")
    out = []
    for i, part in enumerate(parts):
        frame = b""
        if chunk_id:
            frame += _field_varint(1, chunk_id)
        if i:
            frame += _field_varint(2, i)
        if len(parts) != 1:
            frame += _field_varint(3, len(parts))
        if part:
            frame += _field_bytes(4, part)
        out.append(frame)
    return out


class _ChunkAssembler:
    def __init__(self):
        self._pending: dict[int, dict] = {}

    def feed(self, frame_bytes: bytes) -> bytes | None:
        chunk_id, index, total, payload = 0, 0, 1, b""
        r = _Reader(frame_bytes)
        while r.has_more:
            num, wire = r.read_key()
            if num == 1:
                chunk_id = r.read_varint()
            elif num == 2:
                index = r.read_varint()
            elif num == 3:
                total = r.read_varint()
            elif num == 4:
                payload = r.read_delimited()
            else:
                r.skip(wire)
        if total < 1 or total > MAX_TOTAL_CHUNKS or index >= total:
            raise MuseLinkError("frame: bad chunk header")
        if total == 1:
            return payload
        slot = self._pending.setdefault(chunk_id, {"total": total, "parts": {}})
        slot["parts"][index] = payload
        if len(slot["parts"]) < total:
            return None
        whole = b"".join(slot["parts"][i] for i in range(total))
        del self._pending[chunk_id]
        return whole


def _encode_service_frame(stream_id: int, payload_field: int, payload: bytes) -> bytes:
    out = b""
    if stream_id:
        out += _field_varint(1, stream_id)
    out += _field_bytes(payload_field, payload)
    return out


def _encode_request(verb: str, path: str, body: bytes, end_body: bool) -> bytes:
    out = _field_str(1, verb) + _field_str(2, path)
    if body:
        out += _field_bytes(4, body)
    if end_body:
        out += _field_varint(5, 1)
    return out


def _encode_body_chunk(data: bytes, end_body: bool = False) -> bytes:
    out = _field_bytes(1, data) if data else b""
    if end_body:
        out += _field_varint(2, 1)
    return out


@dataclass
class InboundFrame:
    stream_id: int
    kind: str  # "response" | "body" | "reset"
    status: int = 0
    data: bytes = b""
    end_body: bool = False


def _decode_service_frame(data: bytes) -> InboundFrame:
    stream_id, kind, status, body, end_body = 0, "", 0, b"", False
    r = _Reader(data)
    while r.has_more:
        num, wire = r.read_key()
        if num == 1:
            stream_id = r.read_varint()
        elif num in (2, 3, 4, 5):
            inner = r.read_delimited()
            if num == 2:
                raise MuseLinkError("frame: unexpected request from server")
            ir = _Reader(inner)
            while ir.has_more:
                f, w = ir.read_key()
                if num == 3 and f == 1:
                    status = ir.read_varint()
                elif num == 3 and f == 3:
                    body = ir.read_delimited()
                elif num == 3 and f == 4:
                    end_body = bool(ir.read_varint())
                elif num == 4 and f == 1:
                    body = ir.read_delimited()
                elif num == 4 and f == 2:
                    end_body = bool(ir.read_varint())
                else:
                    ir.skip(w)
            kind = {3: "response", 4: "body", 5: "reset"}[num]
        else:
            r.skip(wire)
    return InboundFrame(stream_id, kind, status, body, end_body)


class NoiseTransport:
    """Encrypted streams over one Noise session. Not thread-safe:
    frame order is nonce order, so callers serialise sends."""

    def __init__(self, send: _CipherState, recv: _CipherState):
        self._send, self._recv = send, recv
        self._assembler = _ChunkAssembler()
        self._next_stream = 1

    def _encrypt(self, service: int, frame: bytes) -> list[bytes]:
        req = b""
        if service:
            req += _field_varint(1, service)
        req += _field_bytes(2, frame)
        return [self._send.encrypt(b"", chunk) for chunk in _split_chunks(req)]

    def start_stream(self, verb: str, path: str,
                     service: int = SERVICE_GADGET) -> tuple[int, list[bytes]]:
        sid = self._next_stream
        self._next_stream += 1
        frame = _encode_service_frame(sid, 2, _encode_request(verb, path, b"", False))
        return sid, self._encrypt(service, frame)

    def body_chunk(self, stream_id: int, data: bytes,
                   service: int = SERVICE_GADGET) -> list[bytes]:
        frame = _encode_service_frame(stream_id, 4, _encode_body_chunk(data))
        return self._encrypt(service, frame)

    def decrypt(self, ciphertext: bytes) -> InboundFrame | None:
        plain = self._recv.decrypt(b"", ciphertext)
        whole = self._assembler.feed(plain)
        if whole is None:
            return None
        r = _Reader(whole)  # ServiceResponse: field 1 = payload
        payload = b""
        while r.has_more:
            num, wire = r.read_key()
            if num == 1:
                payload = r.read_delimited()
            else:
                r.skip(wire)
        if not payload:
            raise MuseLinkError("frame: empty ServiceResponse")
        return _decode_service_frame(payload)


# ---------------------------------------------------------------- control
# u32-LE length-prefixed JSON on /api/gadget/control.

def encode_control(message: dict) -> bytes:
    raw = json.dumps(message, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > MAX_CONTROL_MESSAGE_BYTES:
        raise MuseLinkError("control: message over 256 KiB budget")
    return struct.pack("<I", len(raw)) + raw


class ControlDecoder:
    def __init__(self):
        self._buf = b""

    def feed(self, data: bytes) -> list[dict]:
        self._buf += data
        out = []
        while len(self._buf) >= 4:
            (length,) = struct.unpack("<I", self._buf[:4])
            if length > MAX_INBOUND_MESSAGE_BYTES:
                raise MuseLinkError("control: inbound message too large")
            if len(self._buf) < 4 + length:
                break
            raw, self._buf = self._buf[4:4 + length], self._buf[4 + length:]
            if raw:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    out.append(msg)
        return out


def fitted_result(invoke_id: str, result: dict) -> dict:
    """link.result inside the 256 KiB budget; drop inline image first."""
    whole = {**result, "method": "link.result", "id": invoke_id}
    try:
        encode_control(whole)
        return whole
    except MuseLinkError:
        pass
    payload = result.get("payload")
    if isinstance(payload, dict) and "data_base64" in payload:
        slim = {k: v for k, v in payload.items() if k != "data_base64"}
        slim["image_omitted"] = "exceeded_256kb_budget"
        trimmed = {**result, "payload": slim,
                   "method": "link.result", "id": invoke_id}
        try:
            encode_control(trimmed)
            return trimmed
        except MuseLinkError:
            pass
    return {"ok": False, "error": "result exceeded the 256 KiB control budget",
            "method": "link.result", "id": invoke_id}


# ---------------------------------------------------------------- pairing

@dataclass
class PairingRecord:
    node_id: str
    access_token: str
    refresh_token: str
    sdk_token: str | None = None
    api_url_v2: str = DEFAULT_API_BASE
    noise_host: str = DEFAULT_NOISE_HOST
    preferred_vm_id: str = ""

    def __repr__(self):  # never show tokens
        return f"PairingRecord(node_id={self.node_id!r}, tokens=<redacted>)"

    @classmethod
    def from_json(cls, obj: dict) -> "PairingRecord":
        for key in ("node_id", "access_token", "refresh_token"):
            if not isinstance(obj.get(key), str) or not obj[key]:
                raise MuseLinkError(f"pairing record: missing {key}")
        api = obj.get("api_url_v2") or DEFAULT_API_BASE
        noise = obj.get("noise_host") or DEFAULT_NOISE_HOST
        if api not in ALLOWED_API_URLS or noise not in ALLOWED_NOISE_HOSTS:
            raise MuseLinkError("pairing record: server not on protocol allow-list")
        return cls(
            node_id=obj["node_id"], access_token=obj["access_token"],
            refresh_token=obj["refresh_token"], sdk_token=obj.get("sdk_token"),
            api_url_v2=api, noise_host=noise,
            preferred_vm_id=obj.get("preferred_vm_id") or "",
        )

    def to_json(self) -> dict:
        out = {"node_id": self.node_id, "access_token": self.access_token,
               "refresh_token": self.refresh_token, "api_url_v2": self.api_url_v2,
               "noise_host": self.noise_host, "preferred_vm_id": self.preferred_vm_id}
        if self.sdk_token:
            out["sdk_token"] = self.sdk_token
        return out


def load_pairing(env: dict | None = None) -> PairingRecord:
    """Pairing from MUSE_PAIRING_FILE (muse-pairing.json) or .env values.

    The SDK token alone (MUSE_SDK_TOKEN, mgst_...) cannot register a
    gadget: it only authorises the BLE pairing ceremony that mints
    access/refresh tokens. Until DeskPilot can do that ceremony on
    Windows (roadmap), the record must come from a pairing file made
    by an existing tool, or pasted values in .env.
    """
    env = os.environ if env is None else env
    path = env.get("MUSE_PAIRING_FILE", "").strip()
    if path:
        data = Path(path).expanduser().read_bytes()
        if len(data) > 16 * 1024:
            raise MuseLinkError("pairing file too large")
        return PairingRecord.from_json(json.loads(data))
    if env.get("MUSE_NODE_ID") and env.get("MUSE_ACCESS_TOKEN") \
            and env.get("MUSE_REFRESH_TOKEN"):
        return PairingRecord.from_json({
            "node_id": env["MUSE_NODE_ID"],
            "access_token": env["MUSE_ACCESS_TOKEN"],
            "refresh_token": env["MUSE_REFRESH_TOKEN"],
            "sdk_token": env.get("MUSE_SDK_TOKEN") or None,
            "preferred_vm_id": env.get("MUSE_PREFERRED_VM_ID", ""),
        })
    raise MuseLinkError(
        "no Muse pairing yet: set MUSE_PAIRING_FILE to a muse-pairing.json, "
        "or MUSE_NODE_ID/MUSE_ACCESS_TOKEN/MUSE_REFRESH_TOKEN in .env "
        "(MUSE_SDK_TOKEN alone is not enough - see README)")


def save_pairing(record: PairingRecord, env: dict | None = None) -> None:
    """Persist rotated tokens back to the pairing file, if there is one."""
    env = os.environ if env is None else env
    path = env.get("MUSE_PAIRING_FILE", "").strip()
    if path:
        Path(path).expanduser().write_text(json.dumps(record.to_json(), indent=2))


# ---------------------------------------------------------------- REST

@dataclass
class MuseVm:
    vm_id: str
    vm_name: str
    vm_url: str
    vm_auth_token: str = field(repr=False)
    is_default: bool = False

    @property
    def session_id(self) -> str:
        if self.vm_id:
            return self.vm_id
        host = self.vm_url.split("://", 1)[-1]
        label = host.split(".", 1)[0]
        ok = label and all(c.isalnum() or c == "-" for c in label)
        return label if ok else ""


def _http(method: str, url: str, headers: dict, body: bytes | None = None):
    if httpx is None:
        raise MuseLinkError("httpx missing - pip install -r requirements.txt")
    return httpx.request(method, url, headers=headers, content=body, timeout=30)


def fetch_vms(record: PairingRecord, http=_http) -> list[MuseVm]:
    """GET /fetch_vms; on 401 refresh once and retry. UNTESTED live."""
    for attempt in (1, 2):
        resp = http("GET", f"{record.api_url_v2}/fetch_vms", {
            "Authorization": f"Bearer {record.access_token}",
            "X-API-Version": "1.0.0", "User-Agent": USER_AGENT})
        if resp.status_code == 401 and attempt == 1:
            refresh_tokens(record, http=http)
            continue
        if resp.status_code != 200:
            raise MuseLinkError(f"fetch_vms: HTTP {resp.status_code}")
        vms = []
        for entry in resp.json().get("vm_list", []):
            url = entry.get("vm_ws_url") or entry.get("vm_url") or ""
            token = entry.get("vm_auth_token") or ""
            if url and token:
                vms.append(MuseVm(entry.get("vm_id", ""), entry.get("vm_name", ""),
                                  url, token, bool(entry.get("default"))))
        return vms
    raise MuseLinkError("fetch_vms: unauthorized after refresh")


def refresh_tokens(record: PairingRecord, http=_http) -> None:
    """POST /device_token/refresh; rotates access+refresh in place."""
    raw = record.refresh_token.split(":")[-1]
    body = {"device_id": record.node_id}
    if record.sdk_token:
        body["sdk_token"] = record.sdk_token
    resp = http("POST", f"{record.api_url_v2}/device_token/refresh", {
        "Authorization": f"Bearer hatch_refresh:{raw}",
        "Content-Type": "application/json", "User-Agent": USER_AGENT},
        json.dumps(body, sort_keys=True).encode())
    if resp.status_code != 200:
        raise MuseLinkError(f"token refresh: HTTP {resp.status_code} - pair again")
    fields = resp.json().get("payload") or resp.json()
    if not fields.get("access_token") or not fields.get("refresh_token"):
        raise MuseLinkError("token refresh: malformed reply")
    record.access_token = fields["access_token"]
    record.refresh_token = fields["refresh_token"]
    save_pairing(record)


def select_vm(vms: list[MuseVm], preferred: str) -> MuseVm:
    usable = [v for v in vms if v.session_id]
    if not usable:
        raise MuseLinkError("no usable Muse VM on this account")
    for vm in usable:
        if preferred and vm.session_id == preferred:
            return vm
    return next((v for v in usable if v.is_default), usable[0])


# ---------------------------------------------------------------- tools

def _tool(desc: str, timeout_ms: int, required=None, optional=None) -> dict:
    return {"description": desc, "required": required or {},
            "optional": optional or {}, "timeout_ms": timeout_ms}


def _param(type_: str, desc: str) -> dict:
    return {"type": type_, "description": desc}


COMMANDS_V2 = {
    "desk.screen": _tool(
        "Screenshot of the Windows desktop plus the list of visible controls "
        "(name, type, centre x/y in 0-1000 coordinates). Password fields are "
        "never read. Use include_image=false for controls only.", 30000,
        optional={"include_image": _param("boolean", "Include jpeg-base64 (default true).")}),
    "desk.click": _tool("Click at x,y (0-1000 across the screen).", 30000,
        required={"x": _param("number", "0-1000"), "y": _param("number", "0-1000")},
        optional={"double": _param("boolean", "Double-click (default false)."),
                  "button": _param("string", "left (default), right or middle.")}),
    "desk.type": _tool("Type text into the focused field. Click the field first.", 30000,
        required={"text": _param("string", "Exact text to type.")},
        optional={"enter": _param("boolean", "Press Enter after typing.")}),
    "desk.key": _tool("Press a key or shortcut, e.g. enter, esc, ctrl+s, alt+tab.", 15000,
        required={"key": _param("string", "Key name or combo joined by +.")} ),
    "desk.scroll": _tool("Scroll at x,y (default centre).", 15000,
        optional={"direction": _param("string", "down (default) or up."),
                  "amount": _param("integer", "1-10, default 3."),
                  "x": _param("number", "0-1000"), "y": _param("number", "0-1000")}),
    "device.health": _tool("DeskPilot status: platform, screen size, link state.", 15000),
    "device.guide": _tool("Markdown guide for operating this Windows laptop.", 15000),
}

GUIDE = """# DeskPilot (Windows laptop)
Observe -> Act -> Verify. Coordinates are 0-1000 across the whole screen.
desk.screen returns visible controls with centre x/y - prefer clicking those.
Click a field before desk.type. Banking, payment and password-manager
windows are refused locally; destructive actions need the owner's approval
on the laptop itself, so do not retry them if refused."""


def register_params(record: PairingRecord) -> dict:
    return {
        "node_id": record.node_id,
        "display_name": DISPLAY_NAME,
        "platform": "linux",  # value the gadget SDK/MuseDive use; Muse accepts it
        "version": "3.0.0",
        "device_family": "gadget",
        "model_id": MODEL_ID,
        "metadata": {"model_name": DISPLAY_NAME},
        "is_wakeup_supported": False,
        "commands_v2": COMMANDS_V2,
    }


# ---------------------------------------------------------------- dispatch

class DeskDispatcher:
    """link.invoke command -> DeskPilot action, behind the local safety
    gates. Dependencies are injectable so tests run without a screen."""

    def __init__(self, execute=None, screenshot=None, controls=None,
                 foreground_title=None, approve=None, screen_size=None):
        self._execute = execute
        self._screenshot = screenshot
        self._controls = controls
        self._title = foreground_title
        self._approve = approve
        self._screen_size = screen_size

    def _deps(self):
        if self._execute is None:
            import agent
            self._execute = agent.execute
            self._screenshot = self._screenshot or agent.screenshot_png
        if self._title is None:
            try:
                import screentree
                self._title = screentree.foreground_title
                self._controls = self._controls or screentree.read_controls
            except ImportError:
                self._title = lambda: ""
        if self._screen_size is None:
            def size():
                import pyautogui
                return pyautogui.size()
            self._screen_size = size

    def dispatch(self, command: str, params: dict) -> dict:
        try:
            return {"ok": True, "payload": self._run(command, params or {})}
        except MuseLinkError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:  # never leave Muse waiting
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def _run(self, command: str, params: dict) -> dict:
        if command == "device.guide":
            return {"format": "markdown", "guide": GUIDE}
        self._deps()
        if command == "device.health":
            w, h = self._screen_size()
            return {"ready": True, "platform": "windows",
                    "screen_width": w, "screen_height": h, "muse_connected": True}
        if command == "desk.screen":
            self._check_window()
            payload = self._screen(params)
            self._check_window()
            return payload
        action = self._to_action(command, params)
        self._gate(action)
        self._check_window()
        self._execute(action)
        if params.get("enter") and command == "desk.type":
            enter = {"action": "key", "keys": ["enter"]}
            self._gate(enter)
            self._check_window()
            self._execute(enter)
        time.sleep(0.6)  # let the UI settle before Muse looks again
        return {"done": True, "foreground": self._title()}

    def _screen(self, params: dict) -> dict:
        w, h = self._screen_size()
        payload: dict = {"width": w, "height": h}
        if self._controls:
            try:
                payload["controls"] = self._controls()
            except Exception:
                payload["controls"] = []
        if params.get("include_image", True):
            png = self._screenshot()
            payload["format"] = "png-base64"
            payload["data_base64"] = base64.b64encode(png).decode()
        return payload

    @staticmethod
    def _to_action(command: str, params: dict) -> dict:
        if command == "desk.click":
            return {"action": "click", "x": params.get("x"), "y": params.get("y"),
                    "button": params.get("button", "left"),
                    "double": bool(params.get("double", False))}
        if command == "desk.type":
            return {"action": "type", "text": params.get("text", "")}
        if command == "desk.key":
            return {"action": "key", "keys": params.get("key", "")}
        if command == "desk.scroll":
            return {"action": "scroll", "direction": params.get("direction", "down"),
                    "amount": params.get("amount", 3),
                    "x": params.get("x", 500), "y": params.get("y", 500)}
        raise MuseLinkError(f"unknown command: {command}")

    def _check_window(self):
        from safety import is_blocked, payment_stop

        title = self._title()
        stopped = payment_stop(title)
        if stopped or is_blocked(title):
            raise MuseLinkError(
                f"refused: sensitive window in front ({title!r}); "
                "DeskPilot does not act on banking/payment/password apps")

    def _gate(self, action: dict) -> None:
        from safety import needs_approval, validate_action
        self._check_window()
        clean = validate_action(action)  # raises ValueError if malformed
        action.clear()
        action.update(clean)
        if needs_approval(action, ""):
            approve = self._approve
            if approve is None:
                import agent
                approve = agent._terminal_approve
            if not approve(action, f"Muse asked: {action}"):
                raise MuseLinkError("refused: owner did not approve on the laptop")


# ---------------------------------------------------------------- session

class GadgetLink:
    """One Noise session: handshake -> control stream -> register ->
    invoke loop. `socket` is any object with send(bytes)/recv()->bytes.
    UNTESTED against Meta's servers; tested against a local responder."""

    def __init__(self, socket, record: PairingRecord, dispatcher: DeskDispatcher,
                 log=print):
        self._socket = socket
        self._record = record
        self._dispatcher = dispatcher
        self._log = log
        self.registered = False

    def run(self) -> str:
        initiator = NoiseXXInitiator()
        self._socket.send(initiator.write_message1())
        initiator.read_message2(self._socket.recv())
        self._socket.send(initiator.write_message3())
        send, recv = initiator.split()
        transport = NoiseTransport(send, recv)

        stream_id, frames = transport.start_stream("POST", "/api/gadget/control")
        for frame in frames:
            self._socket.send(frame)
        register_id = str(uuid.uuid4())
        self._send_control(transport, stream_id, {
            "type": "req", "id": register_id, "method": "link.register",
            "params": register_params(self._record)})

        decoder = ControlDecoder()
        while True:
            inbound = transport.decrypt(self._socket.recv())
            if inbound is None or inbound.stream_id != stream_id:
                continue
            if inbound.kind == "reset":
                return "control stream reset"
            if inbound.kind == "response" and not 200 <= inbound.status < 300:
                return f"control HTTP {inbound.status}"
            for msg in decoder.feed(inbound.data):
                outcome = self._handle(transport, stream_id, register_id, msg)
                if outcome:
                    return outcome
            if inbound.end_body:
                return "control ended"

    def _handle(self, transport, stream_id, register_id, msg) -> str | None:
        if msg.get("id") == register_id and "method" not in msg:
            if msg.get("error") or msg.get("ok") is False:
                return "registration refused by Muse"
            self.registered = True
            self._log("DeskPilot registered with Muse - Muse can now use desk.* tools.")
            return None
        if msg.get("event") in ("link.unpaired", "node.unpaired"):
            return "unpaired by Muse - pair again"
        if msg.get("method") == "link.invoke":
            invoke_id = msg.get("id") or ""
            command = msg.get("command")
            if not isinstance(command, str):
                result = {"ok": False, "error": "command must be a string"}
            else:
                self._log(f"Muse invoke: {command}")
                result = self._dispatcher.dispatch(command, msg.get("params") or {})
            self._send_control(transport, stream_id,
                               fitted_result(invoke_id, result))
        return None

    def _send_control(self, transport, stream_id, message: dict) -> None:
        for frame in transport.body_chunk(stream_id, encode_control(message)):
            self._socket.send(frame)


def connect_once(record: PairingRecord, dispatcher: DeskDispatcher,
                 log=print) -> str:
    """fetch_vms -> wss noise -> GadgetLink. UNTESTED live."""
    from websockets.sync.client import connect

    vm = select_vm(fetch_vms(record), record.preferred_vm_id)
    url = f"wss://{record.noise_host}/v1/noise?vm_id={vm.session_id}"
    log(f"Connecting to Muse VM {vm.vm_name or vm.session_id} ...")
    with connect(url, additional_headers={
            "Authorization": f"Bearer {vm.vm_auth_token}",
            "User-Agent": USER_AGENT}, max_size=4 * 1024 * 1024,
            ping_interval=20) as ws:
        class _Socket:
            def send(self, data: bytes):
                ws.send(data)

            def recv(self) -> bytes:
                data = ws.recv()
                if isinstance(data, str):
                    raise MuseLinkError("expected binary noise frame")
                return data

        return GadgetLink(_Socket(), record, dispatcher, log=log).run()


def main() -> int:
    import agent
    agent.load_env()
    try:
        record = load_pairing()
    except MuseLinkError as exc:
        print(f"DeskPilot Muse link: {exc}")
        return 2
    dispatcher = DeskDispatcher()
    backoff = 2
    while True:
        try:
            outcome = connect_once(record, dispatcher)
            print(f"Link ended: {outcome}")
            if "unpaired" in outcome or "refused" in outcome:
                return 1
            backoff = 2
        except KeyboardInterrupt:
            return 0
        except Exception as exc:
            print(f"Link error: {exc} - retry in {backoff}s (Ctrl+C to stop)")
        time.sleep(backoff)
        backoff = min(backoff * 2, 20)


if __name__ == "__main__":
    raise SystemExit(main())
