import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import blepair


class ChunkTests(unittest.TestCase):
    def test_small_message_one_packet(self):
        self.assertEqual(blepair.chunk_packets([b"hello"]), [b"hello"])

    def test_large_message_split_by_mtu(self):
        packets = blepair.chunk_packets([b"x" * 50], mtu=23)
        self.assertTrue(all(len(p) <= 20 for p in packets))
        self.assertEqual(b"".join(packets), b"x" * 50)

    def test_empty_ignored(self):
        self.assertEqual(blepair.chunk_packets([b"", None] if False else [b""]), [])


class TokenTests(unittest.TestCase):
    def test_token_from_env_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as fh:
            fh.write("MUSE_SDK_TOKEN=mgst_test123\n")
            path = fh.name
        try:
            old = os.environ.pop("MUSE_SDK_TOKEN", None)
            self.assertEqual(blepair.load_env_token(path), "mgst_test123")
            if old is not None:
                os.environ["MUSE_SDK_TOKEN"] = old
        finally:
            os.unlink(path)

    def test_missing_token_none(self):
        old = os.environ.pop("MUSE_SDK_TOKEN", None)
        try:
            self.assertIsNone(blepair.load_env_token("/nonexistent/.env"))
        finally:
            if old is not None:
                os.environ["MUSE_SDK_TOKEN"] = old


class SaveRecordTests(unittest.TestCase):
    def test_save_dict(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "muse-pairing.json")
            blepair.save_record({"node_id": "n1"}, path)
            with open(path) as fh:
                self.assertEqual(json.load(fh), {"node_id": "n1"})


if __name__ == "__main__":
    unittest.main()


# ------------------------------------------------- poora jod (integration)
# Nakli transport + asal PairingResponder + nakli Muse app (test_pairing
# ke vectors). Bluetooth/WinRT yahan nahi hai; handle_data wahi raasta hai
# jo asal RX write leta hai.

import asyncio
import importlib.util

import pairing


def _load_test_pairing():
    path = os.path.join(os.path.dirname(__file__), "test_pairing.py")
    spec = importlib.util.spec_from_file_location("test_pairing_helpers", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tp = _load_test_pairing()


class FakeTransport:
    """TX packets jama karta hai; app ki tarah reassemble karke deta hai."""

    def __init__(self):
        self.packets = []
        self._assembler = pairing.ChunkAssembler()

    async def send(self, packet):
        self.packets.append(bytes(packet))

    def messages(self):
        out = []
        for packet in self.packets:
            raw = self._assembler.feed(packet)
            if raw is not None:
                out.append(raw)
        self.packets = []
        return out

    def statuses(self):
        """Encrypted status messages ke status naam, kram se."""
        result = []
        for raw in self.messages():
            env = json.loads(raw)
            if env.get("type") == "pairing_encrypted":
                body = tp.opened(pairing.Outgoing(message=env))
                if "status" in body:
                    result.append(body["status"])
        return result


async def app_write(ble, message, mtu=23):
    """Muse app ki tarah chunked writes bhejo (chhota MTU = zyada tukde)."""
    chunks = pairing.encode_chunks(
        pairing._sorted_json(message).encode(), mtu)
    for chunk in chunks:
        await ble.handle_data(chunk)


async def run_ceremony(ble):
    await app_write(ble, tp.HELLO)
    await app_write(ble, tp.sealed(0, {"action": "pairing_client_finished"}))
    await app_write(ble, tp.sealed(1, tp.PROVISION))


class IntegrationTests(unittest.TestCase):
    def make_ble(self, verify, save_path):
        transport = FakeTransport()
        ble = blepair.BlePairing(
            tp.make_responder(), log=lambda *a: None,
            verify=verify, save_path=save_path, send=transport.send)
        return ble, transport

    def test_full_pairing_verify_save_auth_ok(self):
        seen = {}

        def verify(record):
            seen["node_id"] = record.node_id
            return True

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "muse-pairing.json")
            ble, transport = self.make_ble(verify, path)
            asyncio.run(run_ceremony(ble))

            self.assertEqual("homelink-000001", seen["node_id"])
            self.assertTrue(ble._done.is_set())
            self.assertIsNotNone(ble.record)
            # wifi steps ke baad auth_ok, sab encrypted status me
            self.assertEqual(
                ["pairing_confirmed", "wifi_connecting",
                 "wifi_connected", "auth_ok"],
                transport.statuses())
            # save hua record muselink padh sakta hai
            import muselink
            loaded = muselink.load_pairing({"MUSE_PAIRING_FILE": path})
            self.assertEqual("homelink-000001", loaded.node_id)
            self.assertEqual("fake-access", loaded.access_token)

    def test_verify_fail_sends_error_and_saves_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "muse-pairing.json")
            ble, transport = self.make_ble(lambda record: False, path)
            asyncio.run(run_ceremony(ble))

            self.assertFalse(ble._done.is_set())
            self.assertIsNone(ble.record)
            self.assertFalse(os.path.exists(path))
            self.assertEqual("error_auth_failed",
                             transport.statuses()[-1])

    def test_save_fail_sends_error_storage(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "nahi-hai", "muse-pairing.json")
            ble, transport = self.make_ble(lambda record: True, path)
            asyncio.run(run_ceremony(ble))

            self.assertFalse(ble._done.is_set())
            self.assertEqual("error_storage", transport.statuses()[-1])

    def test_verify_record_uses_fetch_vms_and_rotates_tokens(self):
        import muselink
        record = pairing.PairingRecord(
            node_id="gadget-abc123", access_token="old-a",
            refresh_token="old-r", sdk_token="mgst_fake")
        calls = {}

        def fake_fetch(link_record):
            calls["node_id"] = link_record.node_id
            link_record.access_token = "new-a"
            link_record.refresh_token = "new-r"
            return []

        old = muselink.fetch_vms
        muselink.fetch_vms = fake_fetch
        try:
            self.assertTrue(blepair.verify_record(record))
        finally:
            muselink.fetch_vms = old
        self.assertEqual("gadget-abc123", calls["node_id"])
        self.assertEqual("new-a", record.access_token)
        self.assertEqual("new-r", record.refresh_token)

        def failing_fetch(link_record):
            raise muselink.MuseLinkError("fetch_vms: HTTP 401")

        muselink.fetch_vms = failing_fetch
        try:
            self.assertFalse(blepair.verify_record(record))
        finally:
            muselink.fetch_vms = old
