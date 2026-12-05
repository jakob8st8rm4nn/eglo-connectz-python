"""Focused regressions for reviewed Bluetooth boundary optimizations."""
import asyncio
from contextlib import ExitStack
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from _bleak_test_support import seed_client
from awox import BleakGattTransport, Credentials, ESPHomeNoCCCDTransport
from awox.connection import MeshConnection
from awox._bleak_client import _BleakClientTransport
from awox.frames import COMMAND_UUID, NOTIFY_UUID, PAIR_UUID, SERVICE_UUID
from awox.transport import (
    CCCD_UUID, ConnectionLost, GattChannel, GattOperation, MissingCharacteristic, OperationKind,
)
from test_esphome_no_cccd_transport import FakeBackend, FakeClient, factory


class FollowupTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipUnless(hasattr(asyncio, 'eager_task_factory'), 'Python 3.12+ eager task factory')
    async def test_loss_during_eager_worker_creation(self):
        class Backend:
            finished = False
            async def connect(self, callback):
                self.callback = callback
            async def disconnect(self):
                pass
            async def read(self, characteristic):
                self.callback(8)
                try:
                    await asyncio.sleep(100)
                finally:
                    self.finished = True

        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for task_factory in (None, asyncio.eager_task_factory):
            with self.subTest(factory=task_factory):
                backend = Backend()
                channel = GattChannel(backend, operation_timeout=.1)
                loop.set_task_factory(task_factory)
                try:
                    await channel.connect(Mock())
                    with self.assertRaises(ConnectionLost):
                        await channel.execute(GattOperation(OperationKind.READ, 'test'))
                    await channel._wait_for_worker_cleanup(loop.time() + .2)
                    self.assertTrue(backend.finished)
                    self.assertFalse(channel.active)
                finally:
                    task = channel._operation
                    if task is not None and not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    await channel.close()
                    loop.set_task_factory(original_factory)

    async def test_stale_esphome_notifications_do_not_enqueue(self):
        device = SimpleNamespace(address='11:22:33:44:55:66')
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                if automatic:
                    transport = BleakGattTransport(device, client_factory=factory,
                                                   esphome_backend_type=FakeBackend)
                    transport._bluez._bluez_backend_type = None
                else:
                    transport = ESPHomeNoCCCDTransport(device, client_factory=factory,
                                                         backend_type=FakeBackend)
                await transport.connect(Mock())
                try:
                    await transport.discover_services()
                    received = Mock()
                    await transport.start_notify(NOTIFY_UUID, received)
                    callback = transport._client._backend.callback
                    data = bytearray(b'good')
                    callback(0x12, data)
                    data[:] = b'evil'
                    await asyncio.sleep(0)
                    received.assert_called_once_with(b'good')
                    callback(0x12, b'queued before stop')
                    await transport.stop_notify(NOTIFY_UUID)
                    loop = asyncio.get_running_loop()
                    with patch.object(loop, 'call_soon_threadsafe',
                                      wraps=loop.call_soon_threadsafe) as enqueue:
                        for _ in range(1000):
                            callback(0x12, bytearray(b'stale'))
                        enqueue.assert_not_called()
                    await asyncio.sleep(0)
                    received.assert_called_once_with(b'good')
                    replacement = Mock()
                    await transport.start_notify(NOTIFY_UUID, replacement)
                    callback(0x12, b'old')
                    await asyncio.to_thread(transport._client._backend.callback, 0x12, b'new')
                    await asyncio.sleep(0)
                    replacement.assert_called_once_with(b'new')
                finally:
                    await transport.disconnect()

    async def test_mesh_validates_all_native_targets_before_first_write(self):
        required = (PAIR_UUID, COMMAND_UUID, NOTIFY_UUID)
        cases = [
            ("unique", [(SERVICE_UUID, required)], True),
            ("split", [(SERVICE_UUID, required[:2]), (SERVICE_UUID, required[2:])], False),
            ("duplicate service", [(SERVICE_UUID, required)] * 2, False),
        ]
        for uuid in required:
            cases.extend((
                (f"duplicate {uuid[-4:]} in service", [(SERVICE_UUID, (*required, uuid))], False),
                (f"duplicate {uuid[-4:]} across services",
                 [(SERVICE_UUID, required), ("other", (uuid.upper(),))], False),
            ))

        for label, services, valid in cases:
            orders = (services, services[::-1]) if len(services) > 1 else (services,)
            for index, ordered in enumerate(orders):
                with self.subTest(case=label, order=index):
                    mesh, client = self._mesh_peer("esphome")
                    client.services = [
                        SimpleNamespace(uuid=service, characteristics=[
                            client.notify_char if uuid == NOTIFY_UUID else SimpleNamespace(uuid=uuid)
                            for uuid in uuids
                        ])
                        for service, uuids in ordered
                    ]
                    try:
                        with patch("awox.connection.derive_session_key", return_value=b"0" * 16):
                            if valid:
                                await mesh.connect()
                                self.assertTrue(mesh.connected)
                                self.assertEqual(
                                    [call.args[0].uuid for call in client.write_gatt_char.await_args_list],
                                    [PAIR_UUID, NOTIFY_UUID],
                                )
                            else:
                                with self.assertRaises(MissingCharacteristic):
                                    await mesh.connect()
                                self._assert_no_pairing(mesh, client)
                    finally:
                        await mesh.disconnect()

    def _mesh_peer(self, backend):
        device = SimpleNamespace(address="11:22:33:44:55:66")
        client = FakeClient(device, disconnected_callback=None)
        client.services[0].characteristics.extend(
            SimpleNamespace(uuid=uuid) for uuid in (PAIR_UUID, COMMAND_UUID)
        )
        client.write_gatt_char = AsyncMock()
        client.read_gatt_char = AsyncMock(return_value=b"pair reply")
        create = Mock(return_value=client)
        if backend == "esphome":
            transport = ESPHomeNoCCCDTransport(
                device, client_factory=create, backend_type=FakeBackend,
            )
        elif backend == "automatic":
            transport = BleakGattTransport(
                device, client_factory=create, esphome_backend_type=FakeBackend,
            )
        else:
            transport = BleakGattTransport(device, client_factory=create)
            transport._bluez._bluez_backend_type = FakeBackend
        return MeshConnection(transport, Credentials("test", "test")), client

    async def test_invalid_notify_target_is_rejected_before_pairing(self):
        cases = (
            ("esphome", "missing notify", ValueError, "1911"),
            ("bluez", "missing notify", MissingCharacteristic, "1911"),
            ("esphome", "cccd", ValueError, "1911 has a CCCD"),
            ("automatic", "cccd", ValueError, "1911 has a CCCD"),
        )
        for backend, problem, error, message in cases:
            with self.subTest(backend=backend, problem=problem):
                mesh, client = self._mesh_peer(backend)
                if problem == "missing notify":
                    client.notify_char.properties = ["read", "write"]
                else:
                    client.notify_char.descriptors.append(SimpleNamespace(uuid=CCCD_UUID.upper()))

                with ExitStack() as context:
                    if backend == "bluez":
                        support = mesh.channel.transport._bluez
                        context.enter_context(patch.object(support, "check_before_connect", new=AsyncMock()))
                        context.enter_context(patch.object(support, "prepare_connect"))
                    with self.assertRaisesRegex(error, message):
                        await mesh.connect()
                    self._assert_no_pairing(mesh, client)
                    self.assertEqual(client._backend.events, [])

    def _assert_no_pairing(self, mesh, client):
        client.write_gatt_char.assert_not_awaited()
        client.read_gatt_char.assert_not_awaited()
        self.assertFalse(mesh.connected)
        self.assertFalse(client.is_connected)

    async def test_esphome_checks_subscription_before_and_after_pairing(self):
        for backend in ("esphome", "automatic"):
            for problem, message in (
                ("occupied handle", "1911 already registered in backend"),
                ("missing API", "ESPHome backend private subscription interface changed"),
                ("invalid registry", "ESPHome backend private subscription interface changed"),
                ("invalid address", "ESPHome backend private subscription interface changed"),
            ):
                for during_pairing in (False, True):
                    with self.subTest(backend=backend, problem=problem, during_pairing=during_pairing):
                        mesh, client = self._mesh_peer(backend)
                        native = client._backend
                        registry = native._notify_cancels
                        foreign = object()

                        def break_subscription():
                            if problem == "occupied handle":
                                registry[client.notify_char.handle] = foreign
                            elif problem == "missing API":
                                native.bluetooth_gatt_start_notify = None
                            elif problem == "invalid registry":
                                native._notify_cancels = []
                            else:
                                native._address_as_int = "invalid"

                        async def pair_reply(_characteristic):
                            break_subscription()
                            return b"pair reply"

                        if during_pairing:
                            client.read_gatt_char.side_effect = pair_reply
                        else:
                            break_subscription()
                        with patch("awox.connection.derive_session_key", return_value=b"0" * 16):
                            with self.assertRaisesRegex(RuntimeError, message):
                                await mesh.connect()
                        if during_pairing:
                            client.read_gatt_char.assert_awaited_once()
                            self.assertEqual(
                                [call.args[0].uuid for call in client.write_gatt_char.await_args_list],
                                [PAIR_UUID],
                            )
                        else:
                            self._assert_no_pairing(mesh, client)
                        self.assertFalse(mesh.connected)
                        self.assertFalse(client.is_connected)
                        self.assertEqual(native.events, [])
                        if problem == "occupied handle":
                            self.assertEqual(registry, {client.notify_char.handle: foreign})
                        else:
                            self.assertEqual(registry, {})

    async def test_service_discovery_visits_each_characteristic_once(self):
        class Counted(list):
            passes = 0
            def __iter__(self):
                self.passes += 1
                return super().__iter__()
        class UUID(str):
            calls = 0
            def lower(self):
                type(self).calls += 1
                return super().lower()
        complete = Counted([SimpleNamespace(uuid=UUID(x.upper()))
                            for x in (PAIR_UUID, COMMAND_UUID, NOTIFY_UUID)])
        duplicate = Counted([SimpleNamespace(uuid=UUID(PAIR_UUID.upper()))])
        services = [SimpleNamespace(uuid=SERVICE_UUID.upper(), characteristics=complete),
                    SimpleNamespace(uuid='other', characteristics=duplicate)]
        transport = _BleakClientTransport(SimpleNamespace(address='11:22:33:44:55:66'))
        seed_client(transport, SimpleNamespace(is_connected=True, services=services))
        found = await transport.discover_services()
        self.assertEqual(found[SERVICE_UUID], frozenset({PAIR_UUID, COMMAND_UUID, NOTIFY_UUID}))
        self.assertEqual(found['other'], frozenset({PAIR_UUID}))
        self.assertIsNone(transport._characteristics[PAIR_UUID])
        self.assertIs(transport._resolve(NOTIFY_UUID), complete[2])
        self.assertEqual((complete.passes, duplicate.passes, UUID.calls), (1, 1, 4))
