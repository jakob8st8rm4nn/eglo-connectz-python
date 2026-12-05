"""Round eleven: a removed advertisement registration must not be delivered."""
import sys
import unittest
from unittest.mock import Mock, patch

from awox import ESPHomeProxy
from test_proxy_cleanup_disconnect_validation import FakeProxyDeps
from test_proxy_stale_callback_context import observation, ADDRESS


class ReductionRoundEleven(unittest.IsolatedAsyncioTestCase):
    async def test_unsubscribe_during_delivery_skips_only_removed_registration(self):
        for source in ('discovery', 'address'):
            for replace in (False, True):
                with self.subTest(source=source, replace=replace):
                    await self.check_delivery(source, remove=True, replace=replace)

    async def test_new_registration_waits_for_next_event(self):
        for source in ('discovery', 'address'):
            with self.subTest(source=source):
                await self.check_delivery(source, remove=False, replace=True)

    async def check_delivery(self, source, *, remove, replace):
        deps = FakeProxyDeps()
        proxy = ESPHomeProxy('offline.example')
        received = []

        def shared(entry):
            received.append(('shared', entry.rssi))

        def first(entry):
            received.append(('first', entry.rssi))
            if entry.rssi == -40:
                if remove:
                    unsubscribe()
                if replace:
                    proxy.on_advertisement(shared)

        proxy.on_advertisement(first)
        unsubscribe = proxy.on_advertisement(shared)
        proxy.on_advertisement(shared)
        with patch.dict(sys.modules, deps.modules):
            async with proxy:
                bluetooth = proxy._bluetooth
                register = Mock(return_value=Mock())
                bluetooth.async_register_advertisement_callback = register
                if source == 'address':
                    proxy._subscribe_address(ADDRESS)
                    receive = register.call_args.args[0]
                else:
                    receive = bluetooth._discover_service_info
                receive(observation(1.0, -40))
                # A replacement is a new registration, not part of this event.
                expected = [('first', -40)] + [('shared', -40)] * (1 if remove else 2)
                self.assertEqual(received, expected)
                if remove:
                    unsubscribe()  # stale unsubscribe must not affect replacement
                register.call_args.args[0](observation(2.0, -35))
                remaining = (1 if remove else 2) + int(replace)
                self.assertEqual(received, expected + [('first', -35)]
                                 + [('shared', -35)] * remaining)
                self.assertEqual(proxy.get_advertisement(ADDRESS).received_monotonic, 2.0)

    async def test_self_unsubscribe_and_falsey_callable_keep_delivery_order(self):
        proxy = ESPHomeProxy('offline.example')
        received = []

        class FalseyCallback:
            def __bool__(self):
                return False

            def __call__(self, entry):
                received.append(('second', entry.rssi))

        def first(entry):
            received.append(('first', entry.rssi))
            unsubscribe()
            raise RuntimeError('application callback error')

        unsubscribe = proxy.on_advertisement(first)
        proxy.on_advertisement(FalseyCallback())
        with self.assertLogs('awox.esphome_proxy', 'ERROR'):
            proxy._handle_advertisement_event(observation(1.0, -40))
        proxy._handle_advertisement_event(observation(2.0, -35))
        self.assertEqual(received, [('first', -40), ('second', -40), ('second', -35)])
