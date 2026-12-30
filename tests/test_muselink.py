"""Offline tests for muselink.py - no network, no screen, no tokens.

The live path against Meta's servers is untested by design; these
tests cover the Noise handshake (against a local responder), frame
round-trips, control framing, pairing/REST parsing with fakes, the
dispatcher safety gates, and a full GadgetLink session against a
fake in-process Muse server.
"""

import base64
import json
import queue
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import muselink
from muselink import (
    ControlDecoder, DeskDispatcher, GadgetLink, MuseLinkError,
    NoiseTransport, NoiseXXInitiator, NoiseXXResponder, PairingRecord,
    encode_control, fetch_vms, fitted_result, load_pairing, select_vm,
)


def handshake_pair():
    initiator, responder = NoiseXXInitiator(), NoiseXXResponder()
    responder.read_message1(initiator.write_message1())
    initiator.read_message2(responder.write_message2())
    responder.read_message3(initiator.write_message3())
    i_send, i_recv = initiator.split()
    r_send, r_recv = responder.split()
    return (i_send, i_recv), (r_send, r_recv)


class NoiseTest(unittest.TestCase):
    def test_handshake_and_transport_round_trip(self):
        (i_send, i_recv), (r_send, r_recv) = handshake_pair()
        client = NoiseTransport(i_send, i_recv)
        sid, frames = client.start_stream("POST", "/api/gadget/control")
        self.assertEqual(sid, 1)
        # Server side: decrypt chunks, reassemble, unwrap ServiceRequest.
        assembler = muselink._ChunkAssembler()
        whole = None
        for frame in frames:
            whole = assembler.feed(r_recv.decrypt(b"", frame)) or whole
        self.assertIn(b"/api/gadget/control", whole)
        self.assertIn(b"POST", whole)

    def test_wrong_key_fails(self):
        initiator, responder = NoiseXXInitiator(), NoiseXXResponder()
        responder.read_message1(initiator.write_message1())
        msg2 = bytearray(responder.write_message2())
        msg2[-1] ^= 1
        with self.assertRaises(MuseLinkError):
            initiator.read_message2(bytes(msg2))

    def test_large_message_chunks(self):
        (i_send, i_recv), (r_send, r_recv) = handshake_pair()
        client = NoiseTransport(i_send, i_recv)
        big = b"x" * 200_000
        frames = client.body_chunk(1, big)
        self.assertGreater(len(frames), 1)
        assembler = muselink._ChunkAssembler()
        whole = None
        for frame in frames:
            whole = assembler.feed(r_recv.decrypt(b"", frame)) or whole
        self.assertIn(big[:1000], whole)


class ControlTest(unittest.TestCase):
    def test_framing_round_trip_split_feed(self):
        decoder = ControlDecoder()
        wire = encode_control({"method": "link.invoke", "id": "1"}) \
            + encode_control({"method": "link.invoke", "id": "2"})
        out = decoder.feed(wire[:5]) + decoder.feed(wire[5:])
        self.assertEqual([m["id"] for m in out], ["1", "2"])

    def test_fitted_result_drops_image(self):
        result = {"ok": True, "payload": {
            "data_base64": base64.b64encode(b"x" * 300_000).decode(),
            "width": 1920}}
        fitted = fitted_result("abc", result)
        self.assertEqual(fitted["method"], "link.result")
        self.assertNotIn("data_base64", fitted["payload"])
        self.assertEqual(fitted["payload"]["image_omitted"],
                         "exceeded_256kb_budget")


class PairingTest(unittest.TestCase):
    def test_sdk_token_alone_is_not_enough(self):
        with self.assertRaises(MuseLinkError):
            load_pairing({"MUSE_SDK_TOKEN": "mgst_test"})

    def test_env_record_and_host_allowlist(self):
        record = load_pairing({
            "MUSE_NODE_ID": "gadget-abc123",
            "MUSE_ACCESS_TOKEN": "a", "MUSE_REFRESH_TOKEN": "r",
            "MUSE_SDK_TOKEN": "mgst_test"})
        self.assertEqual(record.node_id, "gadget-abc123")
        self.assertNotIn("mgst_test", repr(record))
        with self.assertRaises(MuseLinkError):
            PairingRecord.from_json({
                "node_id": "n", "access_token": "a", "refresh_token": "r",
                "noise_host": "evil.example.com"})


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


class RestTest(unittest.TestCase):
    def test_fetch_vms_refresh_on_401(self):
        record = PairingRecord("gadget-1", "old-access", "hatch_refresh:old-r",
                               sdk_token="mgst_test")
        calls = []

        def http(method, url, headers, body=None):
            calls.append((method, url, headers.get("Authorization"), body))
            if url.endswith("/fetch_vms") and len(calls) == 1:
                return FakeResponse(401, {})
            if url.endswith("/device_token/refresh"):
                self.assertEqual(headers["Authorization"],
                                 "Bearer hatch_refresh:old-r")
                self.assertEqual(json.loads(body)["sdk_token"], "mgst_test")
                return FakeResponse(200, {"access_token": "new-a",
                                          "refresh_token": "new-r"})
            return FakeResponse(200, {"vm_list": [
                {"vm_id": "vm1", "vm_name": "home",
                 "vm_url": "wss://vm1.example/", "vm_auth_token": "t",
                 "default": True},
                {"vm_id": "", "vm_url": "", "vm_auth_token": ""}]})

        vms = fetch_vms(record, http=http)
        self.assertEqual(record.access_token, "new-a")
        self.assertEqual(select_vm(vms, "").session_id, "vm1")


class DispatcherTest(unittest.TestCase):
    def make(self, title="Notepad", approve=lambda a, d: True):
        executed = []
        dispatcher = DeskDispatcher(
            execute=executed.append,
            screenshot=lambda: b"\x89PNG",
            controls=lambda: [{"name": "OK", "x": 500, "y": 500}],
            foreground_title=lambda: title,
            approve=approve,
            screen_size=lambda: (1920, 1080))
        return dispatcher, executed

    def test_click_and_screen(self):
        dispatcher, executed = self.make()
        result = dispatcher.dispatch("desk.click", {"x": 250, "y": 750})
        self.assertTrue(result["ok"])
        self.assertEqual(executed[0]["action"], "click")
        self.assertEqual(executed[0]["x"], 250)
        screen = dispatcher.dispatch("desk.screen", {})
        self.assertTrue(screen["ok"])
        self.assertEqual(screen["payload"]["controls"][0]["name"], "OK")
        self.assertIn("data_base64", screen["payload"])

    def test_payment_window_refused(self):
        dispatcher, executed = self.make(title="PhonePe - Pay")
        result = dispatcher.dispatch("desk.click", {"x": 1, "y": 1})
        self.assertFalse(result["ok"])
        self.assertEqual(executed, [])

    def test_destructive_needs_local_approval(self):
        dispatcher, executed = self.make(approve=lambda a, d: False)
        result = dispatcher.dispatch("desk.key", {"key": "delete"})
        self.assertFalse(result["ok"])
        self.assertEqual(executed, [])

    def test_unknown_command(self):
        dispatcher, _ = self.make()
        self.assertFalse(dispatcher.dispatch("desk.fly", {})["ok"])


class _QueueSocket:
    def __init__(self, inbox, outbox):
        self.inbox, self.outbox = inbox, outbox

    def send(self, data):
        self.outbox.put(data)

    def recv(self):
        return self.inbox.get(timeout=5)


class SessionTest(unittest.TestCase):
    """Full GadgetLink against a fake Muse server in a thread."""

    def test_register_and_invoke(self):
        to_server, to_client = queue.Queue(), queue.Queue()
        executed = []
        dispatcher = DeskDispatcher(
            execute=executed.append, screenshot=lambda: b"png",
            controls=lambda: [], foreground_title=lambda: "Notepad",
            approve=lambda a, d: True, screen_size=lambda: (800, 600))
        record = PairingRecord("gadget-test", "a", "r")
        link = GadgetLink(_QueueSocket(to_client, to_server), record,
                          dispatcher, log=lambda *a: None)
        errors = []

        def server():
            try:
                responder = NoiseXXResponder()
                responder.read_message1(to_server.get(timeout=5))
                to_client.put(responder.write_message2())
                responder.read_message3(to_server.get(timeout=5))
                send, recv = responder.split()
                assembler = muselink._ChunkAssembler()
                decoder = ControlDecoder()
                register_id = None
                while True:
                    whole = assembler.feed(recv.decrypt(b"", to_server.get(timeout=5)))
                    if whole is None:
                        continue
                    # unwrap ServiceRequest -> ServiceFrame -> body/request
                    r = muselink._Reader(whole)
                    payload = b""
                    while r.has_more:
                        num, wire = r.read_key()
                        if num == 2:
                            payload = r.read_delimited()
                        else:
                            r.skip(wire)
                    frame = muselink._Reader(payload)
                    body = b""
                    while frame.has_more:
                        num, wire = frame.read_key()
                        if num in (2, 4):
                            inner = frame.read_delimited()
                            ir = muselink._Reader(inner)
                            while ir.has_more:
                                f, w = ir.read_key()
                                if num == 4 and f == 1:
                                    body = ir.read_delimited()
                                else:
                                    ir.skip(w)
                        else:
                            frame.skip(wire)
                    for msg in decoder.feed(body):
                        if msg.get("method") == "link.register":
                            register_id = msg["id"]
                            self.assertIn("desk.click",
                                          msg["params"]["commands_v2"])
                            reply = muselink._encode_service_frame(
                                1, 3, muselink._field_varint(1, 200)
                                + muselink._field_bytes(
                                    3, encode_control(
                                        {"id": register_id, "ok": True})))
                            for chunk in muselink._split_chunks(
                                    muselink._field_bytes(1, reply)):
                                to_client.put(send.encrypt(b"", chunk))
                            invoke = muselink._encode_service_frame(
                                1, 4, muselink._encode_body_chunk(encode_control({
                                    "method": "link.invoke", "id": "inv1",
                                    "command": "desk.click",
                                    "params": {"x": 100, "y": 200}})))
                            for chunk in muselink._split_chunks(
                                    muselink._field_bytes(1, invoke)):
                                to_client.put(send.encrypt(b"", chunk))
                        elif msg.get("method") == "link.result":
                            self.assertEqual(msg["id"], "inv1")
                            self.assertTrue(msg["ok"])
                            reset = muselink._encode_service_frame(
                                1, 5, muselink._field_varint(1, 1))
                            for chunk in muselink._split_chunks(
                                    muselink._field_bytes(1, reset)):
                                to_client.put(send.encrypt(b"", chunk))
                            return
            except Exception as exc:  # surfaced in main thread
                errors.append(exc)

        thread = threading.Thread(target=server, daemon=True)
        thread.start()
        outcome = link.run()
        thread.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertTrue(link.registered)
        self.assertEqual(outcome, "control stream reset")
        self.assertEqual(executed[0]["action"], "click")


if __name__ == "__main__":
    unittest.main()
