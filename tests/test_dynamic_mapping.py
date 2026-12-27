"""Identity observations and live mapping updates, using the real session."""
import asyncio
import unittest

from awox import AwoXMeshSession, DeviceMappingChanged, groups, lighting, pir, schedule, status_query
from awox.frames import COMMAND_UUID, ExtendedCommand, control, open_frame, query_frame
from test_session_operations import CREDS, FakeTransport, ID, MAC
from test_session_reset_and_write_hook import _VALID_STATUS, _WRONG_MAC_STATUS

OTHER_MAC = "A4:C1:38:11:22:34"
OTHER_ID = ID + 1
OTHER_STATUS = (
    OTHER_ID.to_bytes(2, "little") + _VALID_STATUS[2:7] +
    bytes.fromhex("34221138") + _VALID_STATUS[11:]
)


class MappingValidation(unittest.TestCase):
    def test_mapping_replacement_is_atomic_and_invalidates_changed_targets(self):
        session = AwoXMeshSession(lambda: None, CREDS, {ID: MAC, OTHER_ID: OTHER_MAC})
        old = session.lamp(ID)
        unchanged = session.lamp(OTHER_ID)
        session.update_device_mapping({3: MAC, OTHER_ID: OTHER_MAC})
        with self.assertRaises(ValueError):
            _ = old.destination
        self.assertEqual(unchanged.destination, OTHER_ID)
        self.assertEqual(session.lamp(3).destination, 3)
        with self.assertRaises(ValueError):
            session.update_device_mapping({3: MAC, 4: MAC})
        self.assertEqual(session.lamp(3).destination, 3)
        # Reusing a formerly mapped address must not revive an old handle.
        session.update_device_mapping({ID: MAC, OTHER_ID: OTHER_MAC})
        with self.assertRaises(ValueError):
            _ = old.destination

    def test_known_wire_destinations_and_opaque_queries(self):
        from awox import clock, provisioning, power_cut, presence
        part = schedule.ScheduleWritePart.clock(3, 10, 0, bytes(4), enabled=True)
        frames = (
            status_query(ID), control(ID, b"\x00\x06", b"\x01"),
            control(0x8000, b"\x00\x06", b"\x01"),
            lighting.quiet_mode(ID, action=1, enabled=True),
            groups.get_mesh_groups(ID), groups.set_mesh_groups(ID, []),
            power_cut.power_cut_get_mode(ID),
            schedule.schedule_get(ID, 3), schedule.schedule_set(ID, part),
            presence.presence_get(ID), pir.pir_settings_get(ID),
            pir.pir_luminosity_get(ID), provisioning.remove_from_mesh(ID),
        )
        for frame in frames:
            with self.subTest(frame=frame):
                destination = 0x8000 if frame is frames[2] else ID
                self.assertEqual(frame._mesh_destination, destination)
                self.assertEqual(ExtendedCommand(frame.plaintext)._mesh_destination, destination)
        # Arbitrary payload bytes in non-addressed commands are not destinations.
        for frame in (clock.build_time(1700000000000, ID),
                      provisioning.build_network_key(ID.to_bytes(2, "little") * 8),
                      ExtendedCommand(query_frame(b"\xfe" + ID.to_bytes(2, "little")))):
            self.assertIsNone(frame._mesh_destination)

    def test_model_keys_are_strict_in_regular_and_factory_sessions(self):
        for mesh_id, kwargs in ((1, {}), (0, {"direct_factory": True})):
            for bad in (bool(mesh_id), float(mesh_id)):
                with self.subTest(key=bad, factory=kwargs):
                    with self.assertRaises(ValueError):
                        AwoXMeshSession(lambda: None, CREDS, {mesh_id: MAC},
                                        device_models={bad: "EGLO-ZM-RGB-TW"}, **kwargs)


class LiveMapping(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.transport = FakeTransport()
        self.identities, self.typed, self.raw = [], [], []
        self.mesh = AwoXMeshSession(
            lambda: self.transport, CREDS, {ID: MAC, OTHER_ID: OTHER_MAC},
            on_device_identity=self.identities.append, on_status=self.typed.append,
            on_mesh_status=self.raw.append,
        )
        await self.mesh.connect()
        self.transport.writes.clear()

    async def asyncTearDown(self):
        await self.mesh.disconnect()

    async def test_unmatched_and_unknown_identity_observations_do_not_enter_cache(self):
        self.transport.emit(0x80, _WRONG_MAC_STATUS)
        self.transport.emit(0x82, b"\x03\x00" + _VALID_STATUS[2:])
        self.assertEqual([frame.mesh_id for frame in self.identities], [ID, 3])
        self.assertFalse(self.identities[0].mac_embedded_full)
        self.assertEqual(self.identities[0].mac_tail_reversed, b"\x01\x02\x03\x04")
        self.assertEqual(self.mesh.states, {})
        self.assertEqual(self.mesh.mesh_states, {})
        self.assertEqual(self.raw, [])
        self.assertEqual(self.typed, [])
        self.transport.emit(0x80, _VALID_STATUS)
        self.assertEqual(len(self.identities), 3)
        self.assertIs(self.raw[0], self.identities[-1])
        self.assertIs(self.mesh.get_status(ID), self.typed[-1])

    async def test_cache_preserved_only_for_unchanged_entries_without_reconnect(self):
        self.transport.emit(0x80, _VALID_STATUS)
        self.transport.emit(0x82, OTHER_STATUS)
        kept = self.mesh.get_status(OTHER_ID)
        self.assertIsNotNone(kept)
        other_raw = self.mesh.mesh_states[OTHER_ID, 1]
        old = self.mesh.lamp(ID)
        other = self.mesh.lamp(OTHER_ID)
        self.mesh.update_device_mapping({3: MAC, OTHER_ID: OTHER_MAC.lower()})
        self.assertTrue(self.mesh.connected)
        self.assertEqual(self.transport.disconnects, 0)
        self.assertEqual(self.transport.writes, [])
        self.assertIs(self.mesh.get_status(OTHER_ID), kept)
        self.assertIs(self.mesh.mesh_states[OTHER_ID, 1], other_raw)
        self.assertIsNone(self.mesh.get_status(ID))
        self.assertNotIn((ID, 1), self.mesh.mesh_states)
        self.transport.emit(0x80, _VALID_STATUS)
        self.assertIsNone(self.mesh.get_status(ID))
        self.assertEqual(other.destination, OTHER_ID)
        with self.assertRaises(ValueError):
            await old.set_power(True)

    async def test_model_only_change_clears_affected_cache(self):
        self.transport.emit(0x80, _VALID_STATUS)
        old = self.mesh.lamp(ID)
        self.mesh.update_device_mapping(
            {ID: MAC, OTHER_ID: OTHER_MAC}, device_models={ID: "EGLO-ZM-RGB-TW"}
        )
        self.assertIsNone(self.mesh.get_status(ID))
        with self.assertRaises(ValueError):
            _ = old.destination
        self.transport.emit(0x80, _VALID_STATUS)
        self.assertIsNotNone(self.mesh.get_status(ID))
        # None is a full replacement of metadata, not a merge.
        self.mesh.update_device_mapping({ID: MAC, OTHER_ID: OTHER_MAC})
        self.assertIsNone(self.mesh.get_status(ID))

    def commands(self):
        return [open_frame(self.transport.key, data).data
                for char, data, _ in self.transport.writes if char == COMMAND_UUID]

    async def test_mapping_change_rejects_only_affected_queued_writes(self):
        old, other = self.mesh.lamp(ID), self.mesh.lamp(OTHER_ID)
        async with self.mesh._current()._lock:
            tasks = [asyncio.create_task(old.set_power(True)),
                     asyncio.create_task(other.set_power(True)),
                     asyncio.create_task(self.mesh.broadcast().set_power(True))]
            await asyncio.sleep(0)
            self.mesh.update_device_mapping({ID: MAC, OTHER_ID: OTHER_MAC})
            self.assertEqual(old.destination, ID)
            self.mesh.update_device_mapping({3: MAC, OTHER_ID: OTHER_MAC})
            self.assertEqual(self.mesh.lamp(3).destination, 3)
            self.assertEqual(self.commands(), [])
        result = await asyncio.gather(*tasks, return_exceptions=True)
        self.assertIsInstance(result[0], DeviceMappingChanged)
        self.assertEqual(result[1:], [None, None])
        self.assertEqual([int.from_bytes(cmd[:2], 'big') for cmd in self.commands()],
                         [OTHER_ID, 0xFFFF])
        self.assertTrue(self.mesh.connected)
        self.assertEqual(self.transport.disconnects, 0)
        with self.assertRaises(DeviceMappingChanged):
            await old.set_power(False)
        await self.mesh.lamp(3).set_power(False)
        self.assertEqual(int.from_bytes(self.commands()[-1][:2], 'big'), 3)

    async def test_raw_known_frame_and_quiet_mode_rejected_at_shared_gatt_queue(self):
        queue = self.mesh._current().channel.queue.lock
        raw = ExtendedCommand(groups.set_mesh_groups(ID, []).plaintext)
        async with queue:
            tasks = [asyncio.create_task(self.mesh.send(raw)),
                     asyncio.create_task(self.mesh.set_quiet_mode(ID, action=1, enabled=True)),
                     asyncio.create_task(self.mesh.send_and_track_reply(
                         groups.get_mesh_groups(ID), 0x08, target=ID))]
            await asyncio.sleep(0)
            self.mesh.update_device_mapping({3: MAC, OTHER_ID: OTHER_MAC})
        result = await asyncio.gather(*tasks, return_exceptions=True)
        self.assertTrue(all(isinstance(e, DeviceMappingChanged) for e in result), result)
        self.assertEqual(self.commands(), [])
        self.assertFalse(self.mesh._receipts)
        self.assertTrue(self.mesh.connected)

    async def test_reply_lock_queue_checks_original_generation_even_if_address_returns(self):
        async with self.mesh._reply_lock(0x08, ID):
            task = asyncio.create_task(self.mesh.lamp(ID).read_mesh_groups())
            await asyncio.sleep(0)
            self.mesh.update_device_mapping({3: MAC, OTHER_ID: OTHER_MAC})
            self.mesh.update_device_mapping({ID: MAC, OTHER_ID: OTHER_MAC})
        with self.assertRaises(DeviceMappingChanged):
            await task
        self.assertEqual(self.commands(), [])
        self.assertTrue(self.mesh.connected)

    async def test_status_query_waiting_on_reply_lock_is_invalidated(self):
        async with self.mesh._reply_lock(0x80, ID):
            task = asyncio.create_task(self.mesh.read_status(ID))
            await asyncio.sleep(0)
            self.mesh.update_device_mapping({3: MAC, OTHER_ID: OTHER_MAC})
        with self.assertRaises(DeviceMappingChanged):
            await task
        self.assertEqual(self.commands(), [])

    async def test_cancelled_queued_operation_does_not_block_mapping(self):
        async with self.mesh._reply_lock(0x08, ID):
            task = asyncio.create_task(self.mesh.lamp(ID).read_mesh_groups())
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.mesh.update_device_mapping({ID: OTHER_MAC})
        self.assertEqual(self.mesh.lamp(ID).destination, ID)
        self.assertEqual(self.commands(), [])

    async def test_open_reply_window_reserves_original_selector_after_mapping_change(self):
        frame = groups.set_mesh_groups(ID, [])
        for target in (ID, None):
            with self.subTest(target=target):
                self.mesh.update_device_mapping({ID: MAC, OTHER_ID: OTHER_MAC})
                old = await self.mesh.send_and_track_reply(frame, 0x0C, target=target, timeout=1)
                deadline = old._deadline
                waiter = asyncio.create_task(old.wait())
                await asyncio.sleep(0)
                self.mesh.update_device_mapping({ID: OTHER_MAC})
                with self.assertRaises(DeviceMappingChanged):
                    await waiter
                self.assertIn(old, self.mesh._receipts)
                self.assertEqual(old._deadline, deadline)
                before = len(self.commands())
                # A late reply cannot reach a new overlapping tracker.
                self.transport.emit(0x0C, ID.to_bytes(2, "little") + b"\0")
                with self.assertRaisesRegex(RuntimeError, "overlapping"):
                    await self.mesh.send_and_track_reply(frame, 0x0C, target=ID)
                self.assertEqual(len(self.commands()), before)
                # Simulate the original deadline, without introducing real delays.
                old._deadline = asyncio.get_running_loop().time() - 1
                current = await self.mesh.send_and_track_reply(frame, 0x0C, target=ID)
                self.assertNotIn(old, self.mesh._receipts)
                self.assertFalse(current._future.done())
                self.transport.emit(0x0C, ID.to_bytes(2, "little") + b"\0")
                self.assertIsNotNone(await current.wait())
        self.assertTrue(self.mesh.connected)

    async def test_captured_unconsumed_reply_invalidated_but_other_device_unaffected(self):
        old = await self.mesh.send_and_track_reply(groups.get_mesh_groups(ID), 0x08, target=ID)
        other = await self.mesh.send_and_track_reply(groups.get_mesh_groups(OTHER_ID), 0x08, target=OTHER_ID)
        self.transport.emit(0x08, ID.to_bytes(2, "little") + b"\0\0")
        self.assertTrue(old._future.done())
        self.mesh.update_device_mapping({3: MAC, OTHER_ID: OTHER_MAC})
        self.transport.emit(0x08, OTHER_ID.to_bytes(2, "little") + b"\0\0")
        with self.assertRaises(DeviceMappingChanged):
            await old.wait()
        self.assertIsNotNone(await other.wait())
        self.assertIn(old, self.mesh._receipts)
        self.assertTrue(self.mesh.connected)

    async def test_mapping_change_during_inflight_write_retains_receipt_until_deadline(self):
        started = asyncio.Event()
        release = asyncio.Event()
        write = self.transport.write

        async def hold_write(char, data, response):
            await write(char, data, response)
            if char == COMMAND_UUID and not started.is_set():
                started.set()
                await release.wait()

        self.transport.write = hold_write
        task = asyncio.create_task(self.mesh.send_and_track_reply(
            groups.get_mesh_groups(ID), 0x08, target=ID, timeout=1))
        try:
            await asyncio.wait_for(started.wait(), 1)
            old = next(iter(self.mesh._receipts))
            self.assertIsNone(old._deadline)
            self.mesh.update_device_mapping({3: MAC, OTHER_ID: OTHER_MAC})
            self.assertIn(old, self.mesh._receipts)
        finally:
            release.set()
        receipt = await task
        self.assertIs(receipt, old)
        self.assertIsNotNone(receipt._deadline)
        with self.assertRaises(DeviceMappingChanged):
            await receipt.wait()
        self.assertIn(receipt, self.mesh._receipts)
        self.assertEqual(len(self.commands()), 1)
        self.assertTrue(self.mesh.connected)

    async def test_invalidated_receipt_timer_releases_selector_without_waiter(self):
        old = await self.mesh.send_and_track_reply(groups.get_mesh_groups(ID), 0x08,
                                                  target=ID, timeout=.02)
        self.mesh.update_device_mapping({ID: OTHER_MAC})
        with self.assertRaises(DeviceMappingChanged):
            await old.wait()
        self.assertIn(old, self.mesh._receipts)
        await asyncio.sleep(.04)
        self.assertNotIn(old, self.mesh._receipts)
        new = await self.mesh.send_and_track_reply(groups.get_mesh_groups(ID), 0x08,
                                                  target=ID, timeout=.1)
        self.assertFalse(new._future.done())

    async def test_unaddressed_clock_receipt_is_not_invalidated_by_mapping(self):
        from awox import clock
        receipt = await self.mesh.send_and_track_reply(
            clock.build_time_with_timezone(1700000000000, "UTC0"), 0x29)
        self.mesh.update_device_mapping({3: MAC, OTHER_ID: OTHER_MAC})
        self.transport.emit(0x29, b"\0")
        self.assertIsNotNone(await receipt.wait())
        self.assertTrue(self.mesh.connected)

    async def test_pir_unaddressed_response_uses_outbound_destination(self):
        old = await self.mesh.send_and_track_reply(pir.pir_luminosity_get(ID), 0x13)
        self.mesh.update_device_mapping({3: MAC, OTHER_ID: OTHER_MAC})
        with self.assertRaises(DeviceMappingChanged):
            await old.wait()
        with self.assertRaisesRegex(RuntimeError, "overlapping"):
            await self.mesh.send_and_track_reply(pir.pir_luminosity_get(OTHER_ID), 0x13)
        self.assertTrue(self.mesh.connected)

    async def test_schedule_queue_and_followup_do_not_move_to_new_identity(self):
        start = schedule.ScheduleWritePart.clock(5, 14, 0, bytes(4), enabled=True)
        end = schedule.ScheduleWritePart.clock(6, 15, 0, bytes(4), enabled=True)
        async with self.mesh._schedule_lock(ID):
            queued = asyncio.create_task(self.mesh.set_nightlight(ID, start, end))
            await asyncio.sleep(0)
            self.mesh.update_device_mapping({3: MAC, OTHER_ID: OTHER_MAC})
        with self.assertRaises(DeviceMappingChanged):
            await queued
        self.assertEqual(self.commands(), [])
        self.mesh.update_device_mapping({ID: MAC, OTHER_ID: OTHER_MAC})
        # First ACK would normally cause the second part to be sent.
        self.transport.reply = (0x33, ID.to_bytes(2, "little") + bytes((0x99, 0x33, 5)))
        self.mesh._on_notification = lambda _: self.mesh.update_device_mapping({3: MAC, OTHER_ID: OTHER_MAC})
        with self.assertRaises(DeviceMappingChanged):
            await self.mesh.set_nightlight(ID, start, end)
        self.assertEqual(len(self.commands()), 1)
        self.assertTrue(self.mesh.connected)

    async def test_identity_callback_updates_all_sessions_during_status_read(self):
        second_transport = FakeTransport()
        async with AwoXMeshSession(lambda: second_transport, CREDS,
                                   {ID: MAC, OTHER_ID: OTHER_MAC}) as second:
            other_receipt = await second.send_and_track_reply(
                groups.get_mesh_groups(OTHER_ID), 0x08, target=OTHER_ID)
            old_receipt = await second.send_and_track_reply(
                groups.get_mesh_groups(ID), 0x08, target=ID)

            def identity(frame):
                for peer in (self.mesh, second):
                    peer.update_device_mapping({frame.mesh_id: MAC, OTHER_ID: OTHER_MAC})

            self.mesh._on_device_identity = identity
            self.transport.reply = (0x82, b"\x03\x00" + _VALID_STATUS[2:])
            with self.assertRaises(DeviceMappingChanged):
                await self.mesh.read_status(ID)
            self.assertEqual(self.mesh.callback_errors, 0)
            self.assertIsNotNone(self.mesh.get_status(3))
            self.assertEqual(second.lamp(3).destination, 3)
            with self.assertRaises(DeviceMappingChanged):
                await old_receipt.wait()
            second_transport.emit(0x08, OTHER_ID.to_bytes(2, "little") + b"\0\0")
            self.assertIsNotNone(await other_receipt.wait())
            self.assertTrue(self.mesh.connected and second.connected)

    async def test_expired_reply_window_allows_mapping_change(self):
        receipt = await self.mesh.send_and_track_reply(
            groups.get_mesh_groups(ID), 0x08, target=ID, timeout=.01
        )
        self.assertIsNone(await receipt.wait())
        self.mesh.update_device_mapping({ID: OTHER_MAC})

    async def test_idle_identity_callback_can_apply_mapping_before_status_filter(self):
        self.mesh._on_device_identity = lambda frame: self.mesh.update_device_mapping(
            {frame.mesh_id: MAC, OTHER_ID: OTHER_MAC}
        )
        self.transport.emit(0x82, b"\x03\x00" + _VALID_STATUS[2:])
        self.assertIsNotNone(self.mesh.get_status(3))
        self.assertEqual(self.mesh.callback_errors, 0)

    async def test_mapping_change_from_matched_callback_suppresses_stale_typed_callback(self):
        self.mesh._on_mesh_status = lambda _: self.mesh.update_device_mapping({ID: OTHER_MAC})
        self.transport.emit(0x80, _VALID_STATUS)
        self.assertEqual(self.typed, [])
        self.assertEqual(self.mesh.states, {})
        self.assertEqual(self.mesh.mesh_states, {})

    async def test_reentrant_identity_callback_preserves_newer_observation(self):
        newer = bytearray(_VALID_STATUS)
        newer[13] += 1
        notifications = []
        self.mesh._on_notification = notifications.append

        def observe(frame):
            self.identities.append(frame)
            if frame.raw_response[1:] == _VALID_STATUS:
                self.transport.emit(0x80, bytes(newer))

        self.mesh._on_device_identity = observe
        self.transport.emit(0x80, _VALID_STATUS)
        self.assertEqual(len(self.identities), 2)
        self.assertEqual(len(self.typed), 1)
        self.assertIs(self.mesh.get_status(ID), self.typed[0])
        self.assertEqual(self.mesh.mesh_states[ID, 1].raw_response[1:], bytes(newer))
        self.assertEqual([event.payload for event in notifications], [bytes(newer), _VALID_STATUS])

    async def test_identity_callback_link_loss_suppresses_old_observation(self):
        self.mesh._on_device_identity = lambda _: self.transport.loss(0)
        self.transport.emit(0x80, _VALID_STATUS)
        self.assertFalse(self.mesh.connected)
        self.assertEqual(self.mesh.mesh_states, {})
        self.assertEqual(self.raw, [])
        self.assertEqual(self.typed, [])
