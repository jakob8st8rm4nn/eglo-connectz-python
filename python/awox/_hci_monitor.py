"""Linux-only passive monitor for one AwoX peer.

No capture files, raw packet logging, HCI commands or exclusive adapter access.
Open before connect; only deliver notifications on the selected adapter, fresh
connection handle and observed 1911 value handle. Fixed ATT bearer only.
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import socket
import struct


from .transport import _await_operation_with_timeout


def _u16(data, offset=0):
    return struct.unpack_from('<H', data, offset)[0]


def _monitor_socket():
    sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
    try:
        address = ctypes.create_string_buffer(struct.pack('=HHH', socket.AF_BLUETOOTH, 0xffff, 2))
        libc = ctypes.CDLL(None, use_errno=True)
        libc.bind.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint]
        libc.bind.restype = ctypes.c_int
        if libc.bind(sock.fileno(), address, 6):
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
        sock.setblocking(False)
        return sock
    except BaseException:
        sock.close()
        raise


class HciMonitor:
    def __init__(self, address):
        self.peer = bytes.fromhex(address.replace(':', ''))[::-1]
        if len(self.peer) != 6:
            raise ValueError('invalid Bluetooth MAC')
        self.sock = None
        self.loop = None
        self.links = {}
        self.index = None
        self.handle = None
        self.changed = asyncio.Event()
        self.activation_seen = asyncio.Event()
        self.fragments = {}
        self.candidates = set()
        self.activation_pending = False
        self.value_handle = None
        self.callback = None
        self.on_failure = None
        self.error = None

    def start(self):
        self.loop = asyncio.get_running_loop()
        self.sock = _monitor_socket()
        try:
            self.loop.add_reader(self.sock.fileno(), self._drain)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.unsubscribe()
        sock, self.sock = self.sock, None
        try:
            if sock is not None:
                try:
                    self.loop.remove_reader(sock.fileno())
                finally:
                    sock.close()
        finally:
            self.links.clear()
            self.handle = None
            self.fragments.clear()
            self.changed.set()

    def _fail(self, error):
        if self.error is not None:
            return
        self.error = error
        callback = self.on_failure
        try:
            self.close()
        finally:
            if callback is not None:
                callback()

    def _drain(self):
        try:
            for _ in range(128):
                try:
                    packet = self.sock.recv(65535)
                except BlockingIOError:
                    return
                if not packet:
                    raise ConnectionError('HCI monitor closed')
                self.feed(packet)
                if self.sock is None:
                    return
        except Exception as exc:
            self._fail(exc)

    async def select_adapter(self, adapter_index):
        self.index = adapter_index

        async def wait_for_link():
            while adapter_index not in self.links:
                if self.error is not None or self.sock is None:
                    raise ConnectionError("HCI monitor unavailable") from self.error
                self.changed.clear()
                await self.changed.wait()

        await _await_operation_with_timeout(wait_for_link(), timeout=2)
        handle = self.links.get(adapter_index)
        if handle is None:
            raise ConnectionError("HCI peer link lost during adapter selection") from self.error
        self.handle = handle
        self.fragments.clear()

    def subscribe(self, characteristic_handle, callback, on_failure):
        if self.handle is None or self.error is not None:
            raise ConnectionError('HCI peer link not available') from self.error
        self.fragments.clear()
        self.candidates = {characteristic_handle, characteristic_handle + 1}
        self.callback = callback
        self.on_failure = on_failure
        self.value_handle = None
        self.activation_seen.clear()
        self.activation_pending = False

    def unsubscribe(self):
        self.fragments.clear()
        self.callback = None
        self.on_failure = None
        self.candidates.clear()
        self.value_handle = None
        self.activation_pending = False
        self.activation_seen.set()

    def feed(self, packet):
        if len(packet) < 6:
            return
        opcode, index, length = struct.unpack_from('<HHH', packet)
        if len(packet) != 6 + length:
            return
        if self.index is not None and index != self.index:
            return
        p = packet[6:]
        if opcode == 1:  # Delete Index
            self.links.pop(index, None)
            if index == self.index:
                self._fail(ConnectionError('HCI adapter removed'))
            return
        if opcode == 3:  # HCI event
            if len(p) >= 14 and p[0] == 0x3e and p[2] in (0x01, 0x0a, 0x29) and p[3] == 0:
                handle = _u16(p, 4) & 0x0fff
                # A reused handle must never remain associated with an old peer.
                if self.links.get(index) == handle and p[8:14] != self.peer:
                    self.links.pop(index, None)
                    if index == self.index:
                        self._fail(ConnectionError('HCI handle reused'))
                if p[8:14] == self.peer and p[6] == 0:  # central role
                    if self.index == index and self.handle is not None:
                        self._fail(ConnectionError('HCI peer connection replaced'))
                        return
                    self.links[index] = handle
                    self.changed.set()
            elif len(p) >= 6 and p[0] == 0x05 and p[2] == 0:
                if self.links.get(index) == (_u16(p, 3) & 0x0fff):
                    self.links.pop(index, None)
                    if index == self.index:
                        self._fail(ConnectionError('HCI peer disconnected'))
            return
        if opcode not in (4, 5) or self.handle is None or index != self.index or len(p) < 4:
            return
        flags, acl_len = struct.unpack_from('<HH', p)
        if flags & 0x0fff != self.handle or len(p) != 4 + acl_len:
            return
        pb = (flags >> 12) & 3
        data = p[4:]
        if pb == 1:
            previous = self.fragments.pop(opcode, None)
            if previous is None:
                return
            data = previous + data
        else:
            self.fragments.pop(opcode, None)
        if len(data) < 4:
            self.fragments[opcode] = data
            return
        l2len, cid = struct.unpack_from('<HH', data)
        if cid != 4 or l2len > 517:  # fixed ATT bearer; bounded buffer
            return
        if len(data) < 4 + l2len:
            self.fragments[opcode] = data
            return
        if len(data) != 4 + l2len:
            return
        att = data[4:]
        if len(att) < 3:
            return
        attribute = _u16(att, 1)
        if opcode == 4 and self.activation_pending and att[0] in (0x12, 0x52):
            if attribute in self.candidates and att[3:] == b'\x01':
                self.value_handle = attribute
                self.activation_seen.set()
        elif opcode == 5 and self.callback is not None:
            if att[0] == 0x1b and attribute == self.value_handle:
                self.callback(att[3:])
            elif att[0] == 0x23:  # multiple handle value notification
                offset = 1
                values = []
                while offset + 4 <= len(att):
                    handle, size = struct.unpack_from('<HH', att, offset)
                    offset += 4
                    if offset + size > len(att):
                        return
                    if handle == self.value_handle:
                        values.append(att[offset:offset+size])
                    offset += size
                if offset == len(att):
                    subscription = self.candidates  # Replaced by each subscribe().
                    for value in values:
                        if self.callback is None or self.candidates is not subscription:
                            break
                        self.callback(value)
