"""DeskPilot v4 — Windows Bluetooth (BLE) pairing peripheral.

Laptop khud ko Muse gadget ki tarah advertise karta hai: Muse app
(phone par) Settings > Devices > Add Device me isse dekhta hai, jodta
hai, aur pairing ceremony ke bytes GATT characteristics par aate-jaate
hain. Asal protocol state machine pairing.py me hai (PairingResponder);
ye module sirf Bluetooth ka raasta hai.

GATT UUIDs Muse Gadget SDK ke setup service wale hain (MuseDive ke
khule code se liye gaye, Apache-2.0; dekho NOTICE):
  service  7fdd3d1c-38ea-46cf-8b46-314ecf5f240c
  RX (app -> laptop, write)        4d593029-28a2-4a6e-a1f0-3c2d5e8f9b01
  TX (laptop -> app, read/notify)  d75dc4ca-7b2b-4e9c-8f0a-1d2e3f4a5b6c

Advertisement me service UUID jata hai aur local name "MG-deskpilot"
(Muse app ka scanner "MuseGadget..."/"MG-..." naam dhoondh sakta hai).
Windows par local name set karna har version me pakka nahi hai, isliye
wo try/except me hai — naam na lage to bhi service UUID se dikhega.

Chalana:  python blepair.py
.env me MUSE_SDK_TOKEN hona chahiye (kabhi print nahi hota). App se
record milne par pehle muselink.fetch_vms se tokens verify hote hain,
record muse-pairing.json me save hota hai, phir app ko auth_ok (ya
nakami par error_auth_failed / error_storage) bheja jata hai.
10 minute me pairing na ho to khud ruk jata hai.

Imaandari: ye asal Windows laptop par abhi aazmaya nahi gaya hai.
winrt ke API naam documentation ke hisaab se likhe hain; pehli asal
koshish laptop par hi hogi.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import uuid as uuid_mod

SERVICE_UUID = "7fdd3d1c-38ea-46cf-8b46-314ecf5f240c"
RX_UUID = "4d593029-28a2-4a6e-a1f0-3c2d5e8f9b01"   # app likhta hai
TX_UUID = "d75dc4ca-7b2b-4e9c-8f0a-1d2e3f4a5b6c"   # laptop notify karta hai
LOCAL_NAME = "MG-deskpilot"
APP_VERSION = "0.4.0"        # pairing.py ke firmware_version me jata hai
PAIRING_FILE = "muse-pairing.json"
TIMEOUT_S = 10 * 60          # SDK pairing window bhi 10 minute ki hoti hai
DEFAULT_MTU = 23
MAX_MTU = 185                # Mac script ki cap; isse bade packet ka fayda nahi


def load_env_token(path: str = ".env") -> str | None:
    """MUSE_SDK_TOKEN environment ya .env file se. Value kabhi print nahi."""
    token = os.environ.get("MUSE_SDK_TOKEN", "").strip()
    if token:
        return token
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("MUSE_SDK_TOKEN="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'") or None
    except OSError:
        pass
    return None


def chunk_packets(messages, mtu: int = DEFAULT_MTU) -> list[bytes]:
    """Raw bytes ko notification-size packets me kaato.

    Dhyan: pairing.py ke Outgoing.packets(mtu) pehle se hi sahi BLE
    framing ([0xFE, index, total, fragment]) bana kar dete hain; unhe
    yahan dobara kaatna protocol tod dega, isliye asal raasta
    BlePairing._notify_outgoing hai. Ye helper sirf raw bytes ke liye hai.
    """
    size = max(1, min(mtu, MAX_MTU) - 3)
    packets: list[bytes] = []
    for msg in messages or []:
        data = bytes(msg)
        if not data:
            continue
        for i in range(0, len(data), size):
            packets.append(data[i:i + size])
    return packets


def save_record(record, path: str = PAIRING_FILE) -> str:
    """Pairing record muse-pairing.json me save karo (muselink wala format).

    Asal PairingRecord ke liye pairing.save_pairing_file (atomic,
    owner-only) use hota hai; dict ke liye seedha JSON.
    """
    if hasattr(record, "to_json"):
        from pairing import save_pairing_file
        return str(save_pairing_file(record, path))
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=2)
    return path


def verify_record(record) -> bool:
    """Record ke tokens muselink.fetch_vms (/fetch_vms) se verify karo.

    401 par muselink khud refresh karke dobara koshish karta hai; agar
    tokens rotate hue to naye tokens wapas record me daal diye jate
    hain taaki save hone wala record taza rahe. Koi bhi nakami False.
    """
    import muselink
    try:
        link_record = muselink.PairingRecord.from_json(record.to_json())
        muselink.fetch_vms(link_record)
    except Exception:  # noqa: BLE001 - network/auth, sab nakami ek jaisi
        return False
    record.access_token = link_record.access_token
    record.refresh_token = link_record.refresh_token
    return True


class BlePairing:
    """WinRT GATT server + advertisement, pairing.py ke responder ke saath."""

    def __init__(self, responder, on_paired=None, log=print,
                 verify=None, save_path: str = PAIRING_FILE, send=None):
        """responder: pairing.PairingResponder (new_responder se bana).
        verify: record -> bool (default verify_record, /fetch_vms).
        send: async callable(packet: bytes) — tests me nakli transport;
        asal me None rehta hai aur WinRT TX notify use hota hai."""
        self.responder = responder
        self.on_paired = on_paired
        self.log = log
        self._verify = verify or verify_record
        self._save_path = save_path
        self._send = send
        self.record = None
        self._tx = None
        self._provider = None
        self._publisher = None
        self._done = asyncio.Event()
        self._mtu = DEFAULT_MTU

    # -- WinRT helpers ---------------------------------------------------
    @staticmethod
    def _to_buffer(data: bytes):
        from winrt.windows.storage.streams import DataWriter
        writer = DataWriter()
        writer.write_bytes(data)
        return writer.detach_buffer()

    @staticmethod
    def _from_buffer(buffer) -> bytes:
        from winrt.windows.storage.streams import DataReader
        reader = DataReader.from_buffer(buffer)
        return bytes(reader.read_bytes(buffer.length))

    async def _notify_packets(self, packets) -> None:
        for packet in packets:
            try:
                if self._send is not None:
                    await self._send(packet)
                elif self._tx is not None:
                    await self._tx.notify_value_async(
                        self._to_buffer(packet))
                else:
                    return
            except Exception as exc:  # noqa: BLE001 - app disconnect ho sakta hai
                self.log(f"Notification nahi gayi ({type(exc).__name__}); "
                         "app dobara jodne par phir koshish hogi.")
                return

    async def _notify_outgoing(self, outgoing) -> None:
        """pairing.Outgoing list ko TX notify par bhejo.

        Har Outgoing apne packets(mtu) se sahi BLE framing banata hai;
        yahan dobara chunking nahi hoti.
        """
        packets: list[bytes] = []
        for item in outgoing or []:
            packets.extend(item.packets(self._mtu))
        await self._notify_packets(packets)

    def _on_write(self, sender, args) -> None:
        # WinRT event handler sync hota hai; asal kaam loop par bhejo.
        asyncio.get_event_loop().create_task(self._handle_write(args))

    async def _handle_write(self, args) -> None:
        try:
            request = await args.get_request_async()
            data = self._from_buffer(request.value)
            if getattr(request, "option", None) is not None:
                try:
                    request.respond()
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            self.log(f"Bluetooth write padhne me dikkat ({type(exc).__name__}).")
            return
        if data:
            await self.handle_data(data)

    async def handle_data(self, data: bytes) -> None:
        """Ek RX write ko responder tak le jao (WinRT se alag, testable).

        Step.outgoing TX par jata hai. Step.provisioned (record) milne
        par: /fetch_vms verify -> muse-pairing.json save -> app ko
        verified(True) ka auth_ok. Verify nakam ho to
        verified(False) (error_auth_failed), save nakam ho to
        storage_failed() (error_storage); dono me pairing adhuri rehti
        hai aur program intezaar karta rehta hai.
        """
        try:
            step = self.responder.receive(data)
        except Exception as exc:  # noqa: BLE001
            self.log(f"Pairing protocol me dikkat ({type(exc).__name__}).")
            return
        await self._notify_outgoing(step.outgoing)
        record = step.provisioned
        if record is None:
            return
        self.log("Record mil gaya, Muse server se verify kar raha hoon...")
        try:
            ok = await asyncio.to_thread(self._verify, record)
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            self.log("Verify nakam raha. App me dobara koshish karo, "
                     "ya naya SDK token bana kar phir chalao.")
            await self._notify_outgoing(self.responder.verified(False))
            return
        try:
            save_record(record, self._save_path)
        except OSError as exc:
            self.log(f"Record save nahi hua ({type(exc).__name__}). "
                     "Folder ki permission check karo.")
            await self._notify_outgoing(self.responder.storage_failed())
            return
        self.record = record
        await self._notify_outgoing(self.responder.verified(True))
        self._done.set()
        if self.on_paired:
            self.on_paired(record)

    def _on_subscribed_changed(self, sender, args) -> None:
        try:
            clients = list(sender.subscribed_clients)
            if not clients and not self._done.is_set():
                self.responder.disconnected()
            if clients:
                self._mtu = max(DEFAULT_MTU,
                                min(MAX_MTU, clients[0].max_notification_size + 3))
                self.log("Phone jud gaya hai, pairing chal rahi hai...")
        except Exception:  # noqa: BLE001
            pass

    async def run(self) -> object:
        """Advertise karo, pairing ka intezaar karo, record lautao ya None."""
        from winrt.windows.devices.bluetooth.genericattributeprofile import (
            GattCharacteristicProperties,
            GattProtectionLevel,
            GattServiceProvider,
            GattLocalCharacteristicParameters,
        )
        from winrt.windows.devices.bluetooth.advertisement import (
            BluetoothLEAdvertisementPublisher,
        )

        result = await GattServiceProvider.create_async(
            uuid_mod.UUID(SERVICE_UUID))
        provider = result.service_provider
        if provider is None:
            raise RuntimeError(
                "Bluetooth GATT service nahi ban payi. Bluetooth on hai "
                "kya, aur laptop BLE peripheral support karta hai kya?")
        self._provider = provider

        rx_params = GattLocalCharacteristicParameters()
        rx_params.characteristic_properties = (
            GattCharacteristicProperties.WRITE
            | GattCharacteristicProperties.WRITE_WITHOUT_RESPONSE)
        rx_params.write_protection_level = GattProtectionLevel.PLAIN
        rx_result = await provider.service.create_characteristic_async(
            uuid_mod.UUID(RX_UUID), rx_params)
        rx = rx_result.characteristic
        rx.add_write_requested(self._on_write)

        tx_params = GattLocalCharacteristicParameters()
        tx_params.characteristic_properties = (
            GattCharacteristicProperties.READ
            | GattCharacteristicProperties.NOTIFY)
        tx_params.read_protection_level = GattProtectionLevel.PLAIN
        tx_result = await provider.service.create_characteristic_async(
            uuid_mod.UUID(TX_UUID), tx_params)
        self._tx = tx_result.characteristic
        self._tx.add_subscribed_clients_changed(self._on_subscribed_changed)

        publisher = BluetoothLEAdvertisementPublisher()
        publisher.advertisement.service_uuids.append(
            uuid_mod.UUID(SERVICE_UUID))
        try:
            publisher.advertisement.local_name = LOCAL_NAME
        except Exception:  # noqa: BLE001 - har Windows version me nahi hota
            pass
        self._publisher = publisher
        publisher.start()
        provider.start_advertising()

        self.log("Pairing shuru hai. Phone par Muse app kholo: "
                 "Settings > Devices > Developer mode on karo, phir "
                 "Add Device (+) dabao aur 'MG-deskpilot' chuno.")
        self.log("10 minute ke andar pairing karni hai.")
        try:
            await asyncio.wait_for(self._done.wait(), timeout=TIMEOUT_S)
            return self.record
        except asyncio.TimeoutError:
            self.log("10 minute ho gaye, pairing nahi hui. "
                     "Bluetooth on karke dobara chalao.")
            return None
        finally:
            self.stop()

    def stop(self) -> None:
        for obj, method in ((self._publisher, "stop"),
                            (self._provider, "stop_advertising")):
            try:
                if obj is not None:
                    getattr(obj, method)()
            except Exception:  # noqa: BLE001
                pass


def main() -> int:
    if sys.platform != "win32":
        print("Ye hissa sirf Windows laptop par chalta hai "
              "(Bluetooth pairing wahi hogi).")
        return 1
    try:
        import winrt.windows.devices.bluetooth  # noqa: F401
    except ImportError:
        print("winrt package nahi mila. Pehle chalao: "
              "pip install -r requirements.txt")
        return 1
    token = load_env_token()
    if not token:
        print(".env me MUSE_SDK_TOKEN nahi mila. "
              "gadgets.muse.ai/settings/sdk-tokens se token lekar "
              ".env file me dalo (chat me kabhi mat bhejo).")
        return 1
    try:
        from pairing import new_responder
    except ImportError:
        print("pairing.py nahi mila — DeskPilot folder se chalao.")
        return 1

    responder = new_responder(token, APP_VERSION)
    pairing = BlePairing(responder)
    try:
        record = asyncio.run(pairing.run())
    except Exception as exc:  # noqa: BLE001
        print(f"Pairing ruk gayi: {exc}")
        print("Check karo: Bluetooth on hai, koi aur app Bluetooth "
              "nahi pakde hai, phir dobara chalao.")
        return 1
    if not record:
        return 1
    # Record handle_data me verify ke baad pehle hi save ho chuka hai.
    print(f"Pairing ho gayi! Record {PAIRING_FILE} me save hai.")
    print("Ab chalao: python muselink.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
