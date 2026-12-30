"""Offline tests for pairing.py - a fake Muse app runs the ceremony.

The fixed vectors (session id, direction keys, hello) are the Muse
Gadget SDK's link_pairing_v5 test vectors, as MuseDive's
PairingResponderTest uses them (Apache-2.0). All tokens are fake.
Real Bluetooth behaviour is not covered here by design.
"""

import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pairing
from pairing import (ChunkAssembler, Outgoing, P256KeyPair, PairingResponder,
                     PairingSession, encode_chunks, looks_like_sdk_token,
                     new_responder, save_pairing_file)

SESSION_ID = "z0eNLGw5mczvD4a1F2ubSQ"
MOBILE_TX = bytes.fromhex(
    "ee25e7f1eb3c05cc8465634e5f634deed858862b1c4c35fa434dc926f7facaeb")
MOBILE_RX = bytes.fromhex(
    "9abb2954b05e2f5f7112e9bfd41fd970602e27ed07453c1cff51f575de5d0b4e")

HELLO = {
    "action": "pairing_client_hello", "version": 5,
    "pairing_auth": "none", "pairing_policy": "confirm_app",
    "mobile_pub": "BGsX0fLhLEJH-Lzm5WOkQPJ3A32BLeszoPShOUXYmMKWT-NC4v4af5"
                  "uO5-tKfA-eFivOM1drMV7Oy7ZAaDe_UfU",
    "mobile_nonce": "AAECAwQFBgcICQoLDA0ODw",
}

PROVISION = {
    "action": "provision_v2", "ssid": "", "password": "",
    "access_token": "fake-access", "refresh_token": "fake-refresh",
    "token_type": "device", "api_url_v2": "https://api.muse.ai",
    "noise_host": "hatch.metaaivm.com", "preferred_vm_id": "vm-1",
    "username": "u",
}


def make_responder():
    session = PairingSession("homelink-000001", "hatch-link:02:00:00:00:00:01",
                             "02:00:00:00:00:01", "1.0.0", "mgst_testtoken")
    return PairingResponder(
        session, sdk_token="mgst_testtoken",
        device_key=lambda: P256KeyPair.from_scalar(bytes(31) + b"\x02"),
        device_nonce=lambda: pairing._b64url_decode("EBESExQVFhcYGRobHB0eHw"))


def write(responder, message, mtu=185):
    """Write a message the way the Muse app does: chunked, one per write."""
    chunks = encode_chunks(pairing._sorted_json(message).encode(), mtu)
    for chunk in chunks[:-1]:
        assert responder.receive(chunk).outgoing == []
    return responder.receive(chunks[-1])


def sealed(counter, plaintext):
    """An app->gadget encrypted record, sealed with the vector key."""
    if isinstance(plaintext, dict):
        plaintext = pairing._sorted_json(plaintext)
    box = pairing._aes_gcm_seal(
        MOBILE_TX, pairing._record_nonce(0, counter), plaintext.encode(),
        pairing._record_aad(SESSION_ID, 0, counter))
    return {"action": "pairing_encrypted", "session_id": SESSION_ID,
            "counter": str(counter),
            "ciphertext": pairing._b64url_encode(box[:-16]),
            "tag": pairing._b64url_encode(box[-16:])}


def opened(outgoing):
    """Open a gadget->app encrypted status with the vector key."""
    env = outgoing.message
    assert env is not None and env["type"] == "pairing_encrypted"
    counter = int(env["counter"])
    box = (pairing._b64url_decode(env["ciphertext"])
           + pairing._b64url_decode(env["tag"]))
    text = pairing._aes_gcm_open(
        MOBILE_RX, pairing._record_nonce(1, counter), box,
        pairing._record_aad(SESSION_ID, 1, counter))
    return json.loads(text)


def confirmed(responder):
    ready = write(responder, HELLO).outgoing[0].message
    assert ready["type"] == "pairing_ready"
    assert ready["session_id"] == SESSION_ID
    confirm = write(responder, sealed(0, {"action": "pairing_client_finished"})
                    ).outgoing[0]
    body = opened(confirm)
    assert body["status"] == "pairing_confirmed"
    assert body["sdk_token"] == "mgst_testtoken"
    return responder


class CeremonyTest(unittest.TestCase):
    def test_whole_pairing_with_fake_app(self):
        r = confirmed(make_responder())
        scan = opened(write(r, sealed(1, {"action": "wifi_scan"})).outgoing[0])
        self.assertEqual("wifi_scan_result", scan["type"])

        step = write(r, sealed(2, PROVISION))
        self.assertEqual(["wifi_connecting", "wifi_connected"],
                         [opened(o)["status"] for o in step.outgoing])
        record = step.provisioned
        self.assertIsNotNone(record)
        self.assertEqual("homelink-000001", record.node_id)
        self.assertEqual("fake-access", record.access_token)
        self.assertEqual("vm-1", record.preferred_vm_id)
        self.assertEqual("mgst_testtoken", record.sdk_token)
        self.assertNotIn("fake-access", repr(record))

        self.assertEqual("auth_ok", opened(r.verified(True)[0])["status"])
        self.assertTrue(r.completed)
        r.disconnected()
        self.assertTrue(r.session.is_confirmed)

    def test_saved_file_loads_in_muselink(self):
        import muselink
        r = confirmed(make_responder())
        record = write(r, sealed(1, PROVISION)).provisioned
        with tempfile.TemporaryDirectory() as tmp:
            path = save_pairing_file(record, Path(tmp) / "muse-pairing.json")
            loaded = muselink.load_pairing({"MUSE_PAIRING_FILE": str(path)})
        self.assertEqual("homelink-000001", loaded.node_id)
        self.assertEqual("fake-access", loaded.access_token)
        self.assertEqual("vm-1", loaded.preferred_vm_id)

    def test_random_keys_ceremony(self):
        """No vectors: fresh identity + fresh keys both sides, app side
        derives the same session keys from the pairing_ready reply."""
        r = new_responder("mgst_faketoken", "0.4.0")
        app_key = P256KeyPair.generate()
        mobile_nonce = bytes(range(16))
        hello = dict(HELLO,
                     mobile_pub=pairing._b64url_encode(app_key.public_key),
                     mobile_nonce=pairing._b64url_encode(mobile_nonce))
        ready = write(r, hello).outgoing[0].message
        device_pub = pairing._b64url_decode(ready["device_pub"])
        device_nonce = pairing._b64url_decode(ready["device_nonce"])
        shared = app_key.agree(device_pub)
        transcript = pairing._transcript(
            ready["device_id"], ready["node_id"], ready["mac"],
            ready["firmware_version"], hello["mobile_pub"],
            ready["device_pub"], hello["mobile_nonce"],
            ready["device_nonce"])
        th = pairing._sha256(transcript.encode())
        self.assertEqual(pairing._b64url_encode(th), ready["transcript_hash"])
        salt = pairing._sha256(mobile_nonce, device_nonce, th)
        secret = pairing._hkdf(shared, salt, pairing.RECORD_LABEL.encode(), 32)
        app_tx = pairing._hkdf_expand(secret, b"mobile->device", 32)
        app_rx = pairing._hkdf_expand(secret, b"device->mobile", 32)
        sid = ready["session_id"]
        self.assertEqual(
            sid, pairing._b64url_encode(
                pairing._sha256(pairing._SESSION_ID_LABEL, th, shared)[:16]))

        def seal(counter, obj):
            box = pairing._aes_gcm_seal(
                app_tx, pairing._record_nonce(0, counter),
                pairing._sorted_json(obj).encode(),
                pairing._record_aad(sid, 0, counter))
            return {"action": "pairing_encrypted", "session_id": sid,
                    "counter": str(counter),
                    "ciphertext": pairing._b64url_encode(box[:-16]),
                    "tag": pairing._b64url_encode(box[-16:])}

        def open_(outgoing):
            env = outgoing.message
            box = (pairing._b64url_decode(env["ciphertext"])
                   + pairing._b64url_decode(env["tag"]))
            return json.loads(pairing._aes_gcm_open(
                app_rx, pairing._record_nonce(1, int(env["counter"])), box,
                pairing._record_aad(sid, 1, int(env["counter"]))))

        confirm = write(r, seal(0, {"action": "pairing_client_finished"}))
        self.assertEqual("pairing_confirmed",
                         open_(confirm.outgoing[0])["status"])
        step = write(r, seal(1, PROVISION))
        self.assertIsNotNone(step.provisioned)
        self.assertEqual(r.session.node_id, step.provisioned.node_id)


class RefusalTest(unittest.TestCase):
    def test_sensitive_needs_encryption_and_confirmation(self):
        r = make_responder()
        step = write(r, PROVISION)
        self.assertEqual("error_encryption_required",
                         step.outgoing[0].raw_status)
        info = write(r, {"action": "get_device_info"}).outgoing[0].message
        self.assertEqual("device_info", info["type"])
        self.assertEqual("confirm_app", info["pairing_policy"])
        self.assertEqual(pairing.SERVICE_UUID,
                         "7fdd3d1c-38ea-46cf-8b46-314ecf5f240c")

        write(r, HELLO)
        self.assertEqual([], write(r, PROVISION).outgoing,
                         "plaintext ignored once pairing started")
        step = write(r, sealed(0, PROVISION))
        self.assertEqual("error_pairing_confirm_required",
                         opened(step.outgoing[0])["status"])

    def test_bad_provisioning_refused(self):
        r = confirmed(make_responder())
        bad_host = dict(PROVISION, noise_host="evil.example")
        step = write(r, sealed(1, bad_host))
        self.assertEqual("error_invalid_host", opened(step.outgoing[0])["status"])
        bad_type = dict(PROVISION, token_type="user")
        step = write(r, sealed(2, bad_type))
        self.assertEqual("error_missing_credentials",
                         opened(step.outgoing[0])["status"])
        self.assertIsNotNone(write(r, sealed(3, PROVISION)).provisioned)
        self.assertEqual("error_auth_failed",
                         opened(r.verified(False)[0])["status"])
        self.assertFalse(r.completed)

    def test_garbage_and_bad_hello_raw_statuses(self):
        r = make_responder()
        step = r.receive(b"not json")
        self.assertEqual("error_invalid_command", step.outgoing[0].raw_status)
        step = write(r, dict(HELLO, version=4))
        self.assertEqual("error_pairing_invalid_hello",
                         step.outgoing[0].raw_status)
        step = write(r, {"action": "dance"})
        self.assertEqual("error_unknown_action", step.outgoing[0].raw_status)
        self.assertIsNone(step.provisioned)

    def test_tampered_record_resets_session(self):
        r = make_responder()
        write(r, HELLO)
        env = sealed(0, {"action": "pairing_client_finished"})
        env["ciphertext"] = pairing._b64url_encode(b"x" * 32)
        step = write(r, env)
        self.assertEqual("error_pairing_decrypt", step.outgoing[0].raw_status)
        self.assertFalse(r.session.is_confirmed)


class FramingTest(unittest.TestCase):
    def test_chunk_round_trip_and_packets(self):
        data = bytes(range(256)) * 4
        for mtu in (23, 80, 185, 512):
            assembler = ChunkAssembler()
            result = None
            for packet in encode_chunks(data, mtu):
                self.assertLessEqual(len(packet), pairing.MAX_PACKET_BYTES)
                result = assembler.feed(packet)
            self.assertEqual(data, result)
        self.assertEqual([b"x"], Outgoing(raw_status="x").packets(23))
        assembler = ChunkAssembler()
        self.assertEqual(b"whole", assembler.feed(b"whole"))
        self.assertIsNone(assembler.feed(bytes([0xFE, 1, 2]) + b"late"))

    def test_fresh_identity_shape(self):
        r = new_responder("mgst_fake", "0.4.0")
        self.assertTrue(re.fullmatch(r"gadget-[0-9a-f]{6}", r.session.node_id))
        self.assertTrue(re.fullmatch(r"02:ad:70:[0-9a-f]{2}:[0-9a-f]{2}:[0-9a-f]{2}",
                                     r.session.mac))
        self.assertEqual(f"hatch-link:{r.session.mac}", r.session.device_id)
        self.assertTrue(looks_like_sdk_token(" mgst_abcdefgh "))
        self.assertFalse(looks_like_sdk_token("mgst_short"))


if __name__ == "__main__":
    unittest.main()
