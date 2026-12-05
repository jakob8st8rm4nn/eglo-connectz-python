"""Async transport boundary and serialized GATT operations, with no import-time I/O.

Queue semantics follow n7.d: one outstanding request, 30-second watchdog,
stale connection rejection, close on timeout. See documentation/ARCHITECTURE.md.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import IntEnum
from typing import Callable, Protocol

from .frames import SERVICE_UUID, PAIR_UUID, COMMAND_UUID, NOTIFY_UUID
from ._validation import _valid_timeout

from .advertisements import AdvertisementRecord

CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"
_REQUIRED_MESH_CHARACTERISTICS = frozenset((PAIR_UUID, COMMAND_UUID, NOTIFY_UUID))


class CommunicationError(Exception):
    """Base error for unsuccessful local or remote communication."""
    status = -1


class ConnectionLost(CommunicationError):
    """Session/transport connection was lost or cannot be used."""
    pass


class GattOperationTimeout(CommunicationError):
    """A GATT operation exceeded its deadline after acquiring the queue lock."""
    status = 257


class MissingCharacteristic(CommunicationError):
    """A required GATT characteristic is unavailable."""
    pass


class OperationKind(IntEnum):
    """Kinds of operations that the serialized GATT channel can execute."""
    WRITE = 0
    READ = 1
    ENABLE_NOTIFY = 2
    DISABLE_NOTIFY = 3
    MTU = 4


@dataclass(frozen=True)
class GattOperation:
    """A single queued GATT operation with its explicit parameters."""
    kind: OperationKind
    characteristic: str | None = None
    data: bytes = b""
    response: bool = True
    mtu: int = 23


NotificationCallback = Callable[[bytes], None]
DisconnectCallback = Callable[[int], None]


def _observe_task_result(task: asyncio.Task) -> None:
    """Retrieve a backend failure even if its caller has already timed out."""
    if not task.cancelled():
        task.exception()


async def _wait_for_tasks(tasks, timeout, message) -> None:
    """Bound a wait without cancelling the tasks or consuming their results."""
    deadline = asyncio.get_running_loop().time() + timeout
    await _wait_for_tasks_until(tasks, deadline, message)


async def _wait_for_tasks_until(tasks, deadline, message) -> None:
    """Wait for completion within an existing monotonic time budget."""
    loop = asyncio.get_running_loop()
    while True:
        _, pending = await asyncio.wait(tasks, timeout=max(0.0, deadline - loop.time()))
        if not pending:
            return
        if loop.time() >= deadline:
            raise asyncio.TimeoutError(message)
        tasks = pending


async def _result_before_deadline(task, deadline, message):
    """Wait for a result without cancelling the task on timeout or caller cancellation."""
    await _wait_for_tasks_until({task}, deadline, message)
    result = task.result()
    if asyncio.get_running_loop().time() >= deadline:
        raise asyncio.TimeoutError(message)
    return result


async def _await_operation_with_timeout(operation, *, timeout):
    """Bound an owned operation without losing caller cancellation on Python 3.10."""
    task = asyncio.create_task(operation)
    try:
        await _wait_for_tasks({task}, timeout, "Bluetooth operation timed out")
    except (asyncio.CancelledError, asyncio.TimeoutError):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise
    return task.result()


def _task_failed(task: asyncio.Task) -> bool:
    """Whether a completed task was cancelled or failed; never call on pending work."""
    return task.cancelled() or task.exception() is not None


def _require_cleanup_success(task, resource, failure="failed") -> None:
    """Reject unresolved cleanup before admitting a new connection."""
    if task is not None:
        if not task.done():
            raise ConnectionLost(f"previous {resource} is still pending")
        if _task_failed(task):
            raise ConnectionLost(f"previous {resource} {failure}")


def _gatt_bytes(value, *, message="GATT read result must be bytes-like") -> bytes:
    if not isinstance(value, (bytes, bytearray, memoryview)):
        raise TypeError(message)
    return bytes(value)


def _notification_bytes(value) -> bytes | None:
    """Drop malformed event data; never fabricate bytes from a numeric value."""
    if not isinstance(value, (bytes, bytearray, memoryview)):
        return None
    try:
        return bytes(value)
    except (TypeError, ValueError):
        return None  # For example, a released memoryview has no readable data.


class GattTransport(Protocol):
    """Implementations resolve a single device; connect() includes no OS bonding."""

    async def connect(self, disconnected: DisconnectCallback) -> None:
        """Connect to the selected device and register a disconnect callback."""
        ...

    async def discover_services(self) -> dict[str, frozenset[str]]:
        """Return discovered service UUIDs and their characteristic UUIDs."""
        ...

    async def disconnect(self) -> None:
        """Disconnect the selected device, including any overlapping connect.

        On successful return the backend must have closed or invalidated the
        overlapping attempt so it cannot leave a physical link open.
        """
        ...

    async def read(self, characteristic: str) -> bytes:
        """Read bytes from the specified GATT characteristic."""
        ...

    async def write(self, characteristic: str, data: bytes, response: bool) -> None:
        """Write bytes using the selected GATT write response mode."""
        ...

    async def start_notify(
        self, characteristic: str, callback: NotificationCallback
    ) -> None:
        """Subscribe to notifications and forward received bytes to the callback."""
        ...

    async def stop_notify(self, characteristic: str) -> None:
        """Stop receiving notifications for the specified characteristic."""
        ...

    async def request_mtu(self, mtu: int) -> int:
        """Request an MTU and return the result if the backend supports it."""
        ...


class GattQueue:
    """Optional lock shared by channels when explicitly passed to each one.

    By default, each GattChannel creates its own queue. This class does not
    impose global serialization across independent sessions.
    """

    def __init__(self) -> None:
        self.lock = asyncio.Lock()


def _validate_operation(operation, notification, before_write) -> bytes | None:
    """Validate local arguments and snapshot write data before queue acquisition."""
    if before_write is not None and not callable(before_write):
        raise TypeError("before_write callback must be callable")
    if not isinstance(operation, GattOperation):
        raise TypeError("operation must be GattOperation")
    # Local argument mistakes have not touched the radio and must not
    # later be mistaken for I/O failures that require disconnection.
    if type(operation.kind) is not OperationKind:
        raise ValueError("operation kind must be an OperationKind value")
    if operation.kind == OperationKind.MTU:
        if type(operation.mtu) is not int or not 23 <= operation.mtu <= 517:
            raise ValueError("MTU must be an integer in 23..517")
    elif operation.characteristic is None:
        raise ValueError("characteristic is required")
    elif not isinstance(operation.characteristic, str) or not operation.characteristic:
        raise ValueError("characteristic must be a nonempty UUID string")
    if operation.kind == OperationKind.WRITE:
        if not isinstance(operation.data, (bytes, bytearray, memoryview)):
            raise TypeError("GATT write data must be bytes-like")
        if type(operation.response) is not bool:
            raise TypeError("GATT write response must be bool")
        return bytes(operation.data)
    if operation.kind == OperationKind.ENABLE_NOTIFY:
        if notification is None:
            raise ValueError("notification callback is required")
        if not callable(notification):
            raise TypeError("notification callback must be callable")
    return None


class GattChannel:
    """One stateful GATT channel with a per-channel or explicitly shared queue.

    Generation checks reject work from a replaced connection.
    """
    def __init__(
        self,
        transport: GattTransport,
        *,
        queue: GattQueue | None = None,
        operation_timeout: float = 30.0
    ) -> None:
        if not _valid_timeout(operation_timeout):
            raise ValueError("operation timeout must be positive")
        self.transport = transport
        self.queue = queue if queue is not None else GattQueue()
        self.operation_timeout = operation_timeout
        self.generation = 0
        self.active = False
        self._connecting_generation: int | None = None
        self._operation: asyncio.Task | None = None
        self._operation_invalidated: asyncio.Future[None] | None = None
        self._closing_task: asyncio.Task | None = None
        self._closing_deadline: float | None = None
        # Each notify registration has its own lifetime on this channel.
        # A still-queued callback must not survive stop/re-subscribe.
        self._notify_tokens: dict[str, object] = {}

    def invalidate(self) -> None:
        """Invalidate the current channel generation and cancel its active operation."""
        was_active = self.active
        self.generation += 1
        self.active = False
        self._notify_tokens.clear()
        invalidated = self._operation_invalidated
        if invalidated is not None and not invalidated.done():
            invalidated.set_result(None)
        if was_active and self._operation is not None:
            self._operation.cancel()

    async def connect(self, disconnected: DisconnectCallback) -> None:
        """Connect an inactive channel; reject duplicate attempts locally."""
        if not callable(disconnected):
            raise TypeError("disconnect callback must be callable")
        if self.active:
            raise ConnectionLost(
                "GATT channel is already connected; close it before reconnecting"
            )
        if self._connecting_generation is not None:
            raise ConnectionLost("GATT channel connection setup is already pending")
        if self._operation is not None and not self._operation.done():
            raise ConnectionLost(
                "previous GATT operation is still pending on this channel"
            )
        _require_cleanup_success(
            self._closing_task, "transport disconnect", "did not complete successfully"
        )
        # Replacing a physical connection also cancels any WRITE/READ still
        # running on the previous one. Changing only the generation would
        # reject its result but could allow its backend I/O on the new link.
        self.invalidate()
        self._closing_task = None  # A new physical attempt needs its own cleanup.
        generation = self.generation
        self._connecting_generation = generation

        def on_disconnect(status=0):
            if generation == self.generation:
                self.invalidate()
                disconnected(status)

        try:
            await self.transport.connect(on_disconnect)
            if generation != self.generation:
                raise ConnectionLost("connection closed while connecting")
            self.active = True
        except BaseException:
            # Close/disconnect may already have invalidated this attempt.
            if generation == self.generation:
                self.invalidate()
            # A completed earlier disconnect cannot cover a late link.
            # An ongoing disconnect is shared until it confirms closure.
            if (self._closing_task is not None and self._closing_task.done()
                    and not _task_failed(self._closing_task)):
                self._closing_task = None
            try:
                await self.close()
            except Exception:
                pass  # Preserve the connect error; retain failed cleanup.
            raise
        finally:
            self._connecting_generation = None

    async def _wait_for_worker_cleanup(self, deadline: float) -> None:
        """Wait for the channel's own residual backend I/O, not another layer's tasks."""
        operation = self._operation
        if operation is not None and not operation.done():
            await _wait_for_tasks_until(
                {operation}, deadline,
                "mesh connection cleanup is still pending",
            )

    async def close(self) -> None:
        """Invalidate immediately; bound cleanup without overlapping reconnect.

        A backend may ignore cancellation. Keep its task until it really ends,
        observe late failures, and refuse connect() until cleanup succeeds.
        The cleanup window is separate from an operation's watchdog window.
        A successful close is reused until another physical connect attempt;
        a late connect result requires cleanup after any earlier completed close.
        """
        await self._wait_for_close(self._start_close())

    def _start_close(self, on_loss=None) -> asyncio.Task:
        self.invalidate()
        task = self._closing_task
        if task is None or (task.done() and _task_failed(task)):
            async def disconnect():
                self._closing_task = asyncio.current_task()
                if on_loss is not None:
                    on_loss()
                await self.transport.disconnect()

            self._closing_deadline = asyncio.get_running_loop().time() + self.operation_timeout
            task = asyncio.create_task(disconnect())
            task.add_done_callback(_observe_task_result)
            self._closing_task = task
        return task

    async def _wait_for_close(self, task: asyncio.Task) -> None:
        # One deadline belongs to the actual cleanup, independent of how long
        # individual callers choose to wait. After requesting cancellation,
        # keep observing that same task; another timeout must not cancel it again.
        loop = asyncio.get_running_loop()
        deadline = self._closing_deadline if self._closing_task is task else None
        wait_until = loop.time() + self.operation_timeout
        if deadline is not None:
            wait_until = min(wait_until, deadline)
        while True:
            done, _ = await asyncio.wait({task}, timeout=max(0.0, wait_until - loop.time()))
            if done:
                break
            # The event loop may wake a timer before its absolute deadline.
            if loop.time() < wait_until:
                continue
            if (self._closing_task is task and self._closing_deadline is not None
                    and loop.time() >= self._closing_deadline):
                self._closing_deadline = None
                task.cancel()
            raise asyncio.TimeoutError("transport disconnect exceeded cleanup timeout")
        if task.cancelled():
            raise ConnectionLost("transport disconnect was cancelled; outcome unknown")
        task.result()

    async def _wait_for_operation(self, task, invalidated, deadline):
        """Wait for a worker or its loss signal without cancelling either."""
        loop = asyncio.get_running_loop()
        # wait() does not propagate child cancellation as cancellation
        # of this caller. This distinguishes an invalidated connection
        # from explicit caller cancellation, including simultaneous ones,
        # without relying on Task.cancelling() (Python >=3.11).
        while True:
            done, _ = await asyncio.wait(
                {task, invalidated}, timeout=max(0.0, deadline - loop.time()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if done:
                break
            if loop.time() >= deadline:
                raise asyncio.TimeoutError()
        if not task.done() or task.cancelled():
            raise ConnectionLost("connection invalidated during GATT operation")
        return task.result()

    def _is_active_generation(self, generation: int) -> bool:
        return self.active and generation == self.generation

    async def _invoke_operation(self, operation, notification, write_data,
                                generation, prepare_write):
        """Publish the worker before calling the backend."""
        self._operation = asyncio.current_task()
        if not self._is_active_generation(generation):
            raise ConnectionLost("connection changed before GATT operation")
        characteristic = operation.characteristic
        if operation.kind == OperationKind.MTU:
            return await self.transport.request_mtu(operation.mtu)
        if operation.kind == OperationKind.READ:
            return _gatt_bytes(await self.transport.read(characteristic))
        if operation.kind == OperationKind.WRITE:
            # Run preparation only after queue acquisition, immediately before WRITE.
            if prepare_write is not None and not prepare_write():
                return
            if not self._is_active_generation(generation):
                raise ConnectionLost("connection changed before GATT write")
            return await self.transport.write(
                characteristic, write_data, operation.response
            )
        if operation.kind == OperationKind.ENABLE_NOTIFY:
            key = characteristic.lower()
            token = object()
            self._notify_tokens[key] = token

            def guarded(data):
                if (
                    self._is_active_generation(generation)
                    and self._notify_tokens.get(key) is token
                ):
                    packet = _notification_bytes(data)
                    if packet is not None:
                        notification(packet)

            return await self.transport.start_notify(characteristic, guarded)
        if operation.kind == OperationKind.DISABLE_NOTIFY:
            self._notify_tokens.pop(characteristic.lower(), None)
            return await self.transport.stop_notify(characteristic)
        raise ValueError("unknown GATT operation")

    def _operation_finished(self, task: asyncio.Task) -> None:
        _observe_task_result(task)
        if self._operation is task:
            self._operation = None

    async def execute(
        self,
        operation: GattOperation,
        notification: NotificationCallback | None = None,
        *,
        before_write: Callable[[], None] | None = None,
        _on_loss: DisconnectCallback | None = None,
    ):
        """Validate and execute one GATT operation under the shared queue."""
        # Local validation errors must not close an otherwise healthy link.
        write_data = _validate_operation(operation, notification, before_write)
        generation = self.generation
        cleanup = None
        try:
            async with self.queue.lock:
                if not self._is_active_generation(generation):
                    raise ConnectionLost("GATT operation belongs to a closed connection")
                hook_error = None

                prepare_write: Callable[[], bool] | None = None
                if operation.kind == OperationKind.WRITE and before_write is not None:
                    def invoke_write_hook():
                        nonlocal hook_error
                        try:
                            before_write()
                        except (Exception, asyncio.CancelledError) as error:
                            hook_error = error
                            # Return local cancellation to the caller, not the Task.
                            if isinstance(error, asyncio.CancelledError):
                                return False
                            raise
                        return True

                    prepare_write = invoke_write_hook

                loop = asyncio.get_running_loop()
                deadline = loop.time() + self.operation_timeout
                invalidated = loop.create_future()
                # Publish the loss signal before an eager worker can run.
                self._operation_invalidated = invalidated
                task = asyncio.create_task(self._invoke_operation(
                    operation, notification, write_data, generation,
                    prepare_write,
                ))
                self._operation = task
                try:
                    result = await self._wait_for_operation(task, invalidated, deadline)
                    if hook_error is None and loop.time() >= deadline:
                        raise asyncio.TimeoutError()
                    if not self._is_active_generation(generation):
                        raise ConnectionLost(
                            "connection changed before operation completed"
                        )
                    if hook_error is None:
                        return result
                except asyncio.CancelledError:
                    # Cancelled callers also invalidate in-flight work: a later BLE
                    # completion must not be accepted as a subsequent request's reply.
                    if self._is_active_generation(generation):
                        cleanup = self._start_close(_on_loss)
                    raise
                except Exception as error:
                    # Local hook failures have not touched BLE. Otherwise close
                    # only this generation, except for unsupported portable MTU.
                    if hook_error is not None:
                        raise
                    timed_out = isinstance(error, asyncio.TimeoutError)
                    if generation == self.generation and (
                        timed_out or not (
                            operation.kind == OperationKind.MTU
                            and isinstance(error, NotImplementedError)
                        )
                    ):
                        cleanup = self._start_close(_on_loss)
                    if timed_out:
                        raise GattOperationTimeout(
                            "GATT watchdog invalidated stalled channel"
                        ) from error
                    raise
                finally:
                    # Cancellation can finish later and itself raise a backend
                    # error. Observe that result without extending the deadline.
                    if task.done():
                        self._operation_finished(task)
                    else:
                        task.add_done_callback(self._operation_finished)
                    invalidated.cancel()
                    if self._operation_invalidated is invalidated:
                        self._operation_invalidated = None
                # Outside the caller-cancellation handler: only local cancellation
                # reaches here, since other hook errors are raised by the worker.
                raise hook_error
        finally:
            # The invalid channel retains its worker and close task. Other
            # channels may use the queue while this link is being torn down.
            if cleanup is not None:
                try:
                    await self._wait_for_close(cleanup)
                except Exception:
                    pass  # The operation's original failure takes precedence.


@dataclass(frozen=True)
class DiscoveredDevice:
    """A scanned device address with optional advertisement metadata."""
    device: object
    address: str
    rssi: int
    advertisement: AdvertisementRecord
