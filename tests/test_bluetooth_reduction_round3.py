"""Round three: reuse lifecycle identity and deadline guards (offline)."""
import asyncio
import sys
import unittest
from unittest.mock import Mock, patch

from awox import AwoXMeshSession, Credentials, ESPHomeProxy
from test_proxy_cleanup_disconnect_validation import FakeProxyDeps
from test_proxy_stale_callback_context import observation, ADDRESS


@unittest.skipUnless(hasattr(asyncio, 'eager_task_factory'), 'Python 3.12+')
class ReductionRoundThree(unittest.IsolatedAsyncioTestCase):
    async def test_close_from_advertisement_does_not_register_after_cleanup_begins(self):
        deps = FakeProxyDeps()
        proxy = ESPHomeProxy('offline.example')
        loop = asyncio.get_running_loop()
        old_factory = loop.get_task_factory()
        release = asyncio.Event()
        stop_started = asyncio.Event()
        tasks = []
        register = Mock(return_value=Mock())

        async def stop(_manager):
            stop_started.set()
            await release.wait()

        with patch.dict(sys.modules, deps.modules), patch.object(
            deps.modules['bleak_esphome'].APIConnectionManager, 'stop', stop
        ):
            await proxy.__aenter__()
            bluetooth = proxy._bluetooth
            bluetooth.async_register_advertisement_callback = register
            proxy.on_advertisement(lambda _: tasks.append(asyncio.create_task(proxy.__aexit__())))
            try:
                loop.set_task_factory(asyncio.eager_task_factory)
                bluetooth._discover_service_info(observation(1.0, -40))
                self.assertTrue(stop_started.is_set())
                self.assertIsNone(proxy._manager)
                register.assert_not_called()
                self.assertEqual(proxy._unregister_per_address, {})
            finally:
                loop.set_task_factory(old_factory)
                release.set()
                if tasks:
                    await tasks[0]
                await proxy.__aexit__()

    async def test_session_setup_deducts_eager_factory_time(self):
        loop = asyncio.get_running_loop()
        old_factory, real_clock = loop.get_task_factory(), loop.time
        real_wait = asyncio.wait
        offset = 0.0
        observed = []
        blocker = asyncio.Event()

        async def factory():
            nonlocal offset
            offset += 2.0
            await blocker.wait()

        async def wait(tasks, *, timeout=None, **kwargs):
            if any(getattr(t.get_coro(), '__name__', '') == 'initialize' for t in tasks):
                observed.append(timeout)
                # Probe the requested budget without waiting a real second.
                timeout = 0.0
            return await real_wait(tasks, timeout=timeout, **kwargs)

        session = AwoXMeshSession(factory, Credentials('example', 'password'))
        try:
            loop.set_task_factory(asyncio.eager_task_factory)
            with patch.object(loop, 'time', side_effect=lambda: real_clock() + offset), patch('asyncio.wait', side_effect=wait):
                with self.assertRaises(asyncio.TimeoutError):
                    await session.connect(timeout=1.0)
                self.assertEqual(observed, [0.0])
                self.assertFalse(session.connected)
        finally:
            loop.set_task_factory(old_factory)
            blocker.set()
            await session.disconnect(wait_for_cleanup=True)

    async def test_connect_cleanup_preserves_primary_error_and_explicit_retry(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from awox.transport import GattChannel, ConnectionLost
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        for task_factory in (None, asyncio.eager_task_factory):
            for error_type in (OSError, asyncio.CancelledError):
                for cleanup_fails in (False, True):
                    with self.subTest(factory=task_factory, error=error_type, cleanup_fails=cleanup_fails):
                        error = error_type('connect error')
                        native = SimpleNamespace(connect=AsyncMock(side_effect=error),
                            disconnect=AsyncMock(side_effect=OSError('close error') if cleanup_fails else None))
                        channel = GattChannel(native)
                        try:
                            loop.set_task_factory(task_factory)
                            with self.assertRaises(error_type) as caught:
                                await channel.connect(Mock())
                            self.assertIs(caught.exception, error)
                            self.assertFalse(channel.active)
                            native.disconnect.assert_awaited_once()
                            native.connect.side_effect = None
                            if cleanup_fails:
                                with self.assertRaises(ConnectionLost):
                                    await channel.connect(Mock())
                                native.disconnect.side_effect = None
                                await channel.close()
                            await channel.connect(Mock())
                            self.assertTrue(channel.active)
                        finally:
                            loop.set_task_factory(original_factory)
                            native.disconnect.side_effect = None
                            await channel.close()

    async def test_session_deadline_preserves_backend_error_precedence(self):
        loop = asyncio.get_running_loop()
        original_factory, clock = loop.get_task_factory(), loop.time
        for task_factory in (None, asyncio.eager_task_factory):
            with self.subTest(factory=task_factory):
                offset = 0.0
                error = OSError('native factory failed')

                async def factory():
                    nonlocal offset
                    offset += 2.0
                    raise error

                session = AwoXMeshSession(factory, Credentials('example', 'password'))
                try:
                    loop.set_task_factory(task_factory)
                    with patch.object(loop, 'time', side_effect=lambda: clock() + offset):
                        with self.assertRaises(OSError) as caught:
                            await session.connect(timeout=1.0)
                        self.assertIs(caught.exception, error)
                        self.assertFalse(session.connected)
                finally:
                    loop.set_task_factory(original_factory)
                    await session.disconnect(wait_for_cleanup=True)
