"""DeskPilot v4 - Muse BLE pairing ceremony, gadget side, no Bluetooth.

This is the state machine a Windows BLE peripheral (hissa B) will drive:
feed it the bytes the Muse app writes to the RX characteristic, send back
the packets it returns on the TX characteristic. Keeping the transport
outside means the whole ceremony can be tested offline with a fake Muse
app, which tests/test_pairing.py does.

Protocol shape (Muse Gadget pairing v5, community mode "confirm_app"),
learned from MuseDive for Android's PairingResponder / MusePairingSession
(Apache-2.0, see NOTICE; rewritten here, not copied):

  1. Muse app reads device_info (get_device_info, plaintext JSON).
  2. App sends pairing_client_hello with its P-256 public key + nonce.
     We answer pairing_ready with our public key + nonce + transcript
     hash. Both sides ECDH, then HKDF-SHA256 over the transcript derives
     one AES-256-GCM key per direction and a session id.
  3. Everything after that travels in pairing_encrypted envelopes
     (counter-ordered, AAD binds session/direction/counter). The app
     confirms with pairing_client_finished; we reply status
     pairing_confirmed and hand over our SDK token (mgst_...) inside
     that encrypted status - that is the token's only job: it tells
     Muse this gadget belongs to the owner's developer account.
  4. App sends provision_v2 (encrypted) with device access/refresh
     tokens. We check the server hosts against the protocol allow-list,
     answer wifi_connecting / wifi_connected (the laptop is already
     online, there is no Wi-Fi step), and yield a pairing record.
  5. Caller verifies the tokens against /fetch_vms (muselink.fetch_vms),
     saves muse-pairing.json, then calls verified(True/False) so the app
     sees auth_ok / error_auth_failed.

Wire framing: JSON messages are split into BLE chunks
[0xFE, index, total, fragment...]; a packet without the magic byte is a
whole message. Bare status strings (before any session key exists) go
out raw, unchunked.

Tokens are never logged or shown in reprs.
"""

from __future__ import annotations

import base64
import hashlib
import hmac as hmac_mod
import json
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

# ------------------------------------------------------------ GATT layout
# The setup service the Muse app scans for (protocol constants).
SERVICE_UUID = "7fdd3d1c-38ea-46cf-8b46-314ecf5f240c"
RX_UUID = "4d593029-28a2-4a6e-a1f0-3c2d5e8f9b01"   # app writes to us
TX_UUID = "d75dc4ca-7b2b-4e9c-8f0a-1d2e3f4a5b6c"   # we notify the app
CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"  # notify subscription

DEFAULT_API_BASE = "https://api.muse.ai"
DEFAULT_NOISE_HOST = "hatch.metaaivm.com"
ALLOWED_API_URLS = {"https://api.muse.ai", "https://hatch-api.meta.ai"}
ALLOWED_NOISE_HOSTS = {"hatch.metaaivm.com"}

PROTOCOL_VERSION = 5
MODEL = "hatch_link"
CIPHER_SUITE = "p256-hkdf-sha256-aes-gcm-v1"
POLICY_APP = "confirm_app"
AUTH_COMMUNITY = "none"
RECORD_LABEL = "hatch-link ble setup v1"
_SESSION_ID_LABEL = b"hatch-link session id v1"

SENSITIVE_ACTIONS = {"provision", "provision_v2", "wifi_scan", "ota",
                     "device.ota", "unpair", "set_wifi", "set_auth"}

CHUNK_MAGIC = 0xFE
MAX_PACKET_BYTES = 160
MAX_CHUNKS = 255
MAX_MESSAGE_BYTES = 8192


class PairingError(Exception):
    """A pairing failure carrying the status string sent back to the app."""

    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


# ---------------------------------------------------------------- helpers

def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text, max_chars: int = 4096) -> bytes:
    """Strict unpadded base64url, as the protocol's hello validation wants."""
    ok = (isinstance(text, str) and 0 < len(text) <= max_chars
          and len(text) % 4 != 1
          and all(c.isascii() and (c.isalnum() or c in "-_") for c in text))
    if not ok:
        raise PairingError("error_pairing_invalid_hello")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except Exception:
        raise PairingError("error_pairing_invalid_hello")


def _sha256(*parts: bytes) -> bytes:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part)
    return digest.digest()


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac_mod.new(key or b"\x00", data, hashlib.sha256).digest()


def _hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    out, previous, counter = b"", b"", 1
    while len(out) < length:
        previous = _hmac(prk, previous + info + bytes([counter]))
        out += previous
        counter += 1
    return out[:length]


def _hkdf(ikm: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    return _hkdf_expand(_hmac(salt or bytes(32), ikm), info, length)


def _aes_gcm_seal(key: bytes, nonce: bytes, plaintext: bytes, aad: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return AESGCM(key).encrypt(nonce, plaintext, aad)  # ct + 16-byte tag


def _aes_gcm_open(key: bytes, nonce: bytes, sealed: bytes, aad: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return AESGCM(key).decrypt(nonce, sealed, aad)


def _sorted_json(obj) -> str:
    """Compact JSON with sorted keys at every level (stable on the wire)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def _parse_object(raw: bytes):
    try:
        obj = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None


def _string(obj: dict, key: str):
    value = obj.get(key)
    return value if isinstance(value, str) else None


def looks_like_sdk_token(text: str) -> bool:
    text = text.strip()
    return text.startswith("mgst_") and len(text) >= 12


# ---------------------------------------------------------------- framing

def encode_chunks(data: bytes, mtu: int = 23) -> list[bytes]:
    """Split one message into BLE packets: [0xFE, index, total, fragment]."""
    notify_max = min(mtu - 3 if mtu > 3 else 20, MAX_PACKET_BYTES)
    usable = max(1, notify_max - 3)
    if not data:
        return [bytes([CHUNK_MAGIC, 0, 1])]
    total = (len(data) + usable - 1) // usable
    if total > MAX_CHUNKS:
        raise PairingError("error_payload_too_large")
    return [bytes([CHUNK_MAGIC, i, total]) + data[i * usable:(i + 1) * usable]
            for i in range(total)]


class ChunkAssembler:
    """Reassembles chunked writes. A packet without the magic byte is a
    whole message; out-of-order or oversized input drops the buffer."""

    def __init__(self, max_bytes: int = MAX_MESSAGE_BYTES):
        self.max_bytes = max_bytes
        self.reset()

    def reset(self):
        self._buf = bytearray()
        self._total = 0
        self._next = 0

    def feed(self, packet: bytes):
        if len(packet) < 3 or packet[0] != CHUNK_MAGIC:
            return bytes(packet)
        index, total, fragment = packet[1], packet[2], packet[3:]
        if total == 0:
            self.reset()
            return None
        if index == 0 or total != self._total:
            self.reset()
            self._total = total
        if index != self._next or index >= self._total:
            self.reset()
            return None
        if len(self._buf) + len(fragment) > self.max_bytes:
            self.reset()
            return None
        self._buf += fragment
        self._next = index + 1
        if self._next < self._total:
            return None
        message = bytes(self._buf)
        self.reset()
        return message


# ------------------------------------------------------------------- keys

class P256KeyPair:
    """Ephemeral P-256 key for one ceremony; public key is the 65-byte
    uncompressed point. from_scalar exists for published test vectors."""

    def __init__(self, private_key):
        from cryptography.hazmat.primitives import serialization
        self._private = private_key
        self.public_key = private_key.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint)

    @classmethod
    def generate(cls) -> "P256KeyPair":
        from cryptography.hazmat.primitives.asymmetric import ec
        return cls(ec.generate_private_key(ec.SECP256R1()))

    @classmethod
    def from_scalar(cls, raw: bytes) -> "P256KeyPair":
        from cryptography.hazmat.primitives.asymmetric import ec
        if len(raw) != 32:
            raise ValueError("scalar must be 32 bytes")
        return cls(ec.derive_private_key(int.from_bytes(raw, "big"),
                                          ec.SECP256R1()))

    def agree(self, peer_public: bytes) -> bytes:
        """ECDH shared secret (x-coordinate). Raises for a point that is
        not on the curve - cryptography validates on decode."""
        from cryptography.hazmat.primitives.asymmetric import ec
        peer = ec.EllipticCurvePublicKey.from_encoded_point(
            ec.SECP256R1(), peer_public)
        return self._private.exchange(ec.ECDH(), peer)


# ---------------------------------------------------------- pairing record

@dataclass
class PairingRecord:
    """What a finished ceremony yields. to_json() is the muse-pairing.json
    shape muselink.load_pairing reads (extra keys are ignored there)."""
    node_id: str
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    username: str = ""
    api_url: str = ""
    api_url_v2: str = DEFAULT_API_BASE
    noise_host: str = DEFAULT_NOISE_HOST
    preferred_vm_id: str = ""
    sdk_token: str | None = field(default=None, repr=False)

    def __repr__(self):
        return (f"PairingRecord(node_id={self.node_id!r}, "
                f"api_url_v2={self.api_url_v2!r}, tokens=<redacted>)")

    def to_json(self) -> dict:
        out = {"node_id": self.node_id, "access_token": self.access_token,
               "refresh_token": self.refresh_token, "username": self.username,
               "api_url": self.api_url, "api_url_v2": self.api_url_v2,
               "noise_host": self.noise_host,
               "preferred_vm_id": self.preferred_vm_id}
        if self.sdk_token:
            out["sdk_token"] = self.sdk_token
        return out


def save_pairing_file(record: PairingRecord, path) -> Path:
    """Write muse-pairing.json atomically, owner-only where the OS allows.
    The file holds device tokens: treat it like a password file."""
    path = Path(path).expanduser()
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(record.to_json(), indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass  # Windows ACLs differ; the file still lands in the user folder
    os.replace(tmp, path)
    return path


def _sanitize_preferred_vm(value) -> str:
    if not isinstance(value, str) or not value or len(value) > 64:
        return ""
    return value if all(0x21 <= ord(c) <= 0x7E for c in value) else ""


# ------------------------------------------------------------ crypto core

def _record_nonce(direction: int, counter: int) -> bytes:
    """Direction byte, three zeros, then the counter big-endian (12 bytes)."""
    return bytes([direction, 0, 0, 0]) + counter.to_bytes(8, "big")


def _record_aad(session_id_b64: str, direction: int, counter: int) -> bytes:
    arrow = "m2d" if direction == 0 else "d2m"
    return f"{RECORD_LABEL}|{session_id_b64}|{arrow}|{counter}".encode()


def _transcript(device_id, node_id, mac, firmware_version,
                mobile_pub, device_pub, mobile_nonce, device_nonce) -> str:
    lines = [
        f"hatch-link-pairing-v{PROTOCOL_VERSION}",
        f"version={PROTOCOL_VERSION}",
        "initiator_role=mobile",
        "responder_role=link",
        f"device_id={device_id}",
        f"node_id={node_id}",
        f"mac={mac}",
        f"model={MODEL}",
        f"firmware_version={firmware_version}",
        f"selected_cipher_suite={CIPHER_SUITE}",
        f"pairing_auth={AUTH_COMMUNITY}",
        "pairing_auth_epoch=0",
        f"pairing_policy={POLICY_APP}",
        "confirm_timeout_seconds=0",
        f"mobile_pub={mobile_pub}",
        f"device_pub={device_pub}",
        f"mobile_nonce={mobile_nonce}",
        f"device_nonce={device_nonce}",
    ]
    return "\n".join(lines)


class PairingSession:
    """Keys and counters for one ceremony. Every failure resets it."""

    IDLE, WAIT_CLIENT_FINISHED, READY, PROVISIONING = range(4)

    def __init__(self, node_id, device_id, mac, firmware_version, sdk_token):
        self.node_id = node_id
        self.device_id = device_id
        self.mac = mac
        self.firmware_version = firmware_version or "unknown"
        self._sdk_token = sdk_token
        self.state = self.IDLE
        self._rx_key = self._tx_key = None
        self._session_id_b64 = ""
        self._rx_counter = self._tx_counter = 0

    @property
    def is_confirmed(self) -> bool:
        return self.state in (self.READY, self.PROVISIONING)

    def reset(self):
        self.state = self.IDLE
        self._rx_key = self._tx_key = None
        self._session_id_b64 = ""
        self._rx_counter = self._tx_counter = 0

    def device_info(self, network_ready: bool = True) -> dict:
        return {"type": "device_info", "node_id": self.node_id,
                "version": self.firmware_version, "device_id": self.device_id,
                "mac": self.mac, "model": MODEL,
                "pairing_protocol": PROTOCOL_VERSION,
                "pairing_auth": AUTH_COMMUNITY, "pairing_auth_epoch": 0,
                "pairing_policy": POLICY_APP, "build_sha": "",
                "network_ready": network_ready}

    def handle_hello(self, message: dict, device_key=None,
                     device_nonce: bytes | None = None) -> dict:
        version = message.get("version")
        if (version != PROTOCOL_VERSION or isinstance(version, bool)
                or _string(message, "pairing_auth") != AUTH_COMMUNITY
                or _string(message, "pairing_policy") != POLICY_APP):
            raise PairingError("error_pairing_invalid_hello")
        self.reset()
        try:
            mobile_pub = _b64url_decode(_string(message, "mobile_pub"))
            mobile_nonce = _b64url_decode(_string(message, "mobile_nonce"))
            if len(mobile_pub) != 65 or mobile_pub[0] != 0x04 \
                    or len(mobile_nonce) != 16:
                raise PairingError("error_pairing_invalid_hello")
            device_key = device_key or P256KeyPair.generate()
            shared = device_key.agree(mobile_pub)
        except PairingError:
            self.reset()
            raise
        except Exception:
            self.reset()
            raise PairingError("error_pairing_invalid_hello")
        device_pub = device_key.public_key
        dev_nonce = device_nonce if device_nonce is not None \
            else secrets.token_bytes(16)
        transcript = _transcript(
            self.device_id, self.node_id, self.mac, self.firmware_version,
            _b64url_encode(mobile_pub), _b64url_encode(device_pub),
            _b64url_encode(mobile_nonce), _b64url_encode(dev_nonce))
        transcript_hash = _sha256(transcript.encode())
        salt = _sha256(mobile_nonce, dev_nonce, transcript_hash)
        session_secret = _hkdf(shared, salt, RECORD_LABEL.encode(), 32)
        self._rx_key = _hkdf_expand(session_secret, b"mobile->device", 32)
        self._tx_key = _hkdf_expand(session_secret, b"device->mobile", 32)
        session_id = _sha256(_SESSION_ID_LABEL, transcript_hash, shared)[:16]
        self._session_id_b64 = _b64url_encode(session_id)
        self.state = self.WAIT_CLIENT_FINISHED
        return {"type": "pairing_ready", "version": PROTOCOL_VERSION,
                "device_id": self.device_id, "node_id": self.node_id,
                "mac": self.mac, "model": MODEL,
                "firmware_version": self.firmware_version,
                "pairing_auth": AUTH_COMMUNITY, "pairing_auth_epoch": 0,
                "pairing_policy": POLICY_APP,
                "device_pub": _b64url_encode(device_pub),
                "device_nonce": _b64url_encode(dev_nonce),
                "transcript_hash": _b64url_encode(transcript_hash),
                "session_id": self._session_id_b64}

    def decrypt(self, envelope: dict) -> str:
        """Open one pairing_encrypted record; counters in order from 0."""
        if self.state == self.IDLE or self._rx_key is None:
            self.reset()
            raise PairingError("error_pairing_decrypt")
        try:
            counter_text = _string(envelope, "counter")
            counter = int(counter_text) if counter_text and \
                counter_text.isascii() and counter_text.isdigit() else None
            if _string(envelope, "session_id") != self._session_id_b64 \
                    or counter != self._rx_counter:
                raise PairingError("error_pairing_decrypt")
            ciphertext = _b64url_decode(_string(envelope, "ciphertext"),
                                         max_chars=16384)
            tag = _b64url_decode(_string(envelope, "tag"))
            if len(tag) != 16:
                raise PairingError("error_pairing_decrypt")
            text = _aes_gcm_open(
                self._rx_key, _record_nonce(0, self._rx_counter),
                ciphertext + tag,
                _record_aad(self._session_id_b64, 0, self._rx_counter))
            self._rx_counter += 1
            return text.decode("utf-8")
        except Exception:
            self.reset()
            raise PairingError("error_pairing_decrypt")

    def handle_client_finished(self, command: dict) -> bool:
        if len(command) != 1 \
                or _string(command, "action") != "pairing_client_finished" \
                or self.state != self.WAIT_CLIENT_FINISHED \
                or self._rx_counter != 1:
            self.reset()
            return False
        self.state = self.READY
        return True

    def mark_provisioning(self) -> bool:
        if self.state == self.READY:
            self.state = self.PROVISIONING
        return self.state == self.PROVISIONING

    def encrypt_json(self, plaintext: str):
        if self.state == self.IDLE or self._tx_key is None:
            return None
        counter = self._tx_counter
        sealed = _aes_gcm_seal(
            self._tx_key, _record_nonce(1, counter), plaintext.encode(),
            _record_aad(self._session_id_b64, 1, counter))
        self._tx_counter += 1
        return {"type": "pairing_encrypted",
                "session_id": self._session_id_b64,
                "counter": str(counter),
                "ciphertext": _b64url_encode(sealed[:-16]),
                "tag": _b64url_encode(sealed[-16:])}

    def encrypt_status(self, status: str):
        message = {"type": "status", "status": status}
        if self._sdk_token and status == "pairing_confirmed":
            message["sdk_token"] = self._sdk_token
        return self.encrypt_json(_sorted_json(message))


# --------------------------------------------------------- state machine

@dataclass
class Outgoing:
    """One TX message: JSON goes out chunked; a bare status (before any
    session key) goes out raw."""
    message: dict | None = None
    raw_status: str | None = None

    def packets(self, mtu: int = 23) -> list[bytes]:
        if self.raw_status is not None:
            return [self.raw_status.encode()]
        return encode_chunks(_sorted_json(self.message).encode(), mtu)


@dataclass
class Step:
    outgoing: list = field(default_factory=list)
    provisioned: PairingRecord | None = None


_WIFI_SCAN_RESULT = {"type": "wifi_scan_result", "networks": [
    {"ssid": "Use current connection", "rssi": -40, "secure": False}]}


class PairingResponder:
    """Feed RX writes to receive(); send Step.outgoing packets on TX.
    When Step.provisioned arrives, verify + save it, then verified()."""

    def __init__(self, session: PairingSession, sdk_token: str,
                 device_key=None, device_nonce=None):
        # device_key/device_nonce callables exist for test vectors only.
        self.session = session
        self._sdk_token = sdk_token
        self._device_key = device_key
        self._device_nonce = device_nonce
        self._assembler = ChunkAssembler()
        self._plaintext_blocked = False
        self.completed = False

    def receive(self, write: bytes) -> Step:
        message = self._assembler.feed(write)
        if message is None:
            return Step()
        out: list[Outgoing] = []
        record = self._handle(message, decrypted=False, out=out)
        return Step(out, record)

    def verified(self, ok: bool) -> list[Outgoing]:
        if ok:
            self.completed = True
        return [self._status("auth_ok" if ok else "error_auth_failed")]

    def storage_failed(self) -> list[Outgoing]:
        return [self._status("error_storage")]

    def disconnected(self):
        """The app went away: start over, unless setup already finished."""
        if self.completed:
            return
        self._assembler.reset()
        self._plaintext_blocked = False
        self.session.reset()

    # -- internals -----------------------------------------------------

    def _status(self, status: str) -> Outgoing:
        sealed = self.session.encrypt_status(status)
        return Outgoing(message=sealed) if sealed \
            else Outgoing(raw_status=status)

    def _handle(self, raw: bytes, decrypted: bool, out: list):
        obj = _parse_object(raw)
        if obj is None:
            out.append(self._status("error_invalid_command"))
            return None
        action = _string(obj, "action") or ""
        if not decrypted and action == "pairing_client_hello":
            try:
                key = self._device_key() if self._device_key else None
                nonce = self._device_nonce() if self._device_nonce else None
                out.append(Outgoing(message=self.session.handle_hello(
                    obj, device_key=key, device_nonce=nonce)))
                self._plaintext_blocked = True
            except PairingError as exc:
                out.append(self._status(exc.status))
        elif not decrypted and action == "pairing_encrypted":
            try:
                inner = self.session.decrypt(obj)
            except PairingError as exc:
                out.append(self._status(exc.status))
                return None
            return self._handle(inner.encode(), decrypted=True, out=out)
        elif action == "get_device_info":
            out.append(Outgoing(message=self.session.device_info()))
        elif not decrypted and self._plaintext_blocked:
            pass  # plaintext is ignored once pairing has started
        elif not decrypted and action in SENSITIVE_ACTIONS:
            out.append(self._status("error_encryption_required"))
        elif decrypted and action == "pairing_client_finished":
            ok = self.session.handle_client_finished(obj)
            out.append(self._status(
                "pairing_confirmed" if ok else "error_pairing_decrypt"))
        elif decrypted and action in SENSITIVE_ACTIONS \
                and not self.session.is_confirmed:
            out.append(self._status("error_pairing_confirm_required"))
        elif decrypted and action == "wifi_scan":
            sealed = self.session.encrypt_json(_sorted_json(_WIFI_SCAN_RESULT))
            if sealed:
                out.append(Outgoing(message=sealed))
        elif decrypted and action == "provision_v2":
            return self._provision(obj, out)
        else:
            out.append(self._status("error_unknown_action"))
        return None

    def _provision(self, cmd: dict, out: list):
        def text(key):
            return _string(cmd, key) or ""

        if _string(cmd, "ssid") is None or _string(cmd, "password") is None \
                or not text("access_token") or not text("refresh_token") \
                or text("token_type") != "device":
            out.append(self._status("error_missing_credentials"))
            return None
        api_url, api_url_v2, noise_host = (text("api_url"),
                                           text("api_url_v2"),
                                           text("noise_host"))
        if (api_url and api_url not in ALLOWED_API_URLS) \
                or (api_url_v2 and api_url_v2 not in ALLOWED_API_URLS) \
                or (noise_host and noise_host not in ALLOWED_NOISE_HOSTS):
            out.append(self._status("error_invalid_host"))
            return None
        if not self.session.mark_provisioning():
            out.append(self._status("error_pairing_confirm_required"))
            return None
        # Already online: report the Wi-Fi steps the app waits for.
        out.append(self._status("wifi_connecting"))
        out.append(self._status("wifi_connected"))
        return PairingRecord(
            node_id=self.session.node_id,
            access_token=text("access_token"),
            refresh_token=text("refresh_token"),
            username=text("username"),
            api_url=api_url,
            api_url_v2=api_url_v2 or DEFAULT_API_BASE,
            noise_host=noise_host or DEFAULT_NOISE_HOST,
            preferred_vm_id=_sanitize_preferred_vm(
                _string(cmd, "preferred_vm_id")),
            sdk_token=self._sdk_token)


def new_responder(sdk_token: str, app_version: str,
                  rng: secrets.SystemRandom | None = None) -> PairingResponder:
    """Fresh identity for one pairing: gadget-xxxxxx node id and a locally
    administered MAC 02:ad:70:xx:xx:xx sharing the same hex suffix."""
    rand = rng or secrets.SystemRandom()
    hex6 = f"{rand.randrange(0x1000000):06x}"
    mac = f"02:ad:70:{hex6[0:2]}:{hex6[2:4]}:{hex6[4:6]}"
    session = PairingSession(f"gadget-{hex6}", f"hatch-link:{mac}", mac,
                             app_version, sdk_token)
    return PairingResponder(session, sdk_token)
