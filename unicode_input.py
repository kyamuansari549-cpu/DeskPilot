"""Windows Unicode keyboard input without touching clipboard contents."""
import ctypes as c
import time


class Keyboard(c.Structure):
    _fields_ = [('vk', c.c_ushort), ('scan', c.c_ushort), ('flags', c.c_uint32),
                ('time', c.c_uint32), ('extra', c.c_size_t)]


class Payload(c.Union):
    # INPUT reserves space for MOUSEINPUT even for keyboard events.
    _fields_ = [('key', Keyboard), ('padding', c.c_byte * (32 if c.sizeof(c.c_void_p) == 8 else 24))]


class Input(c.Structure):
    _fields_ = [('kind', c.c_uint32), ('data', Payload)]


def type_unicode(text, failsafe, send=None):
    if send is None:
        send = c.windll.user32.SendInput
    for index, char in enumerate(text):
        # Notepad can drop or duplicate combining characters in rapid bursts.
        if index:
            time.sleep(0.08)
        failsafe()
        raw = char.encode('utf-16-le')
        events = []
        for i in range(0, len(raw), 2):
            unit = int.from_bytes(raw[i:i+2], 'little')
            for flags in (4, 6):
                events.append(Input(1, Payload(key=Keyboard(0, unit, flags))))
        batch = (Input * len(events))(*events)
        if send(len(events), batch, c.sizeof(Input)) != len(events):
            raise RuntimeError('Incomplete Unicode input. Check the target before restarting.')
