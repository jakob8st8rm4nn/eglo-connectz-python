"""Explicit group/broadcast write destinations, without fake lamp registration.

No receive state is attached to a destination; statuses remain individual.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .session import AwoXMeshSession

from .status import LampStatus
from .groups import MeshGroupMembership, MeshGroupSetResponse
from .power_cut import PowerCutConfiguration, PowerCutSetResponse
from .schedule import SchedulePart, ScheduleRead, ScheduleWritePart, ScheduleWriteResult
from .presence import PresenceRead, PresenceWritePart, PresenceSetResponse
from .pir import PirSettings
from .result import Result
from ._validation import (
    DEFAULT_REPLY_TIMEOUT, _valid_mesh_destination, validate_lamp_groups,
    DeviceMappingChanged,
)
from .lighting import color_payload_native, hs_to_native, rgb_to_native
from .lighting import DEFAULT_TRANSITION_MS
from .lighting import _candle_payload, _color_cycle_payload, _scene_payload
from .lighting import (
    brightness_payload_native,
    brightness_native_from_percent,
    mired_from_kelvin,
    mired_from_percent,
    temperature_payload_mired,
)


class MeshTarget:
    """Explicit recipient of one-shot light writes, group or broadcast.

    A completed GATT write does not prove that any member acted. No retries,
    polling, automatic unicast fan-out or group-specific callbacks are added.
    """

    def __init__(self, mesh: AwoXMeshSession, destination: int, *, _allow_zero: bool = False) -> None:
        if not _valid_mesh_destination(destination, allow_zero=_allow_zero and mesh._direct_factory):
            raise ValueError("destination must be a nonzero 16-bit address (or direct factory zero)")
        self._mesh = mesh
        self._destination = destination

    @property
    def destination(self) -> int:
        """Bound recipient; create another target to use another address."""
        return self._destination

    async def _send(self, command_le: bytes, payload: bytes) -> None:
        """Send one addressed control through the owning mesh session."""
        await self._mesh._write_control_destination(
            self.destination, command_le, payload
        )

    async def set_power(self, enabled: bool) -> None:
        """Send exactly one on/off control; never wait for a device ACK."""
        if type(enabled) is not bool:
            raise TypeError("enabled must be bool")
        await self._send(b"\x00\x06", bytes((enabled,)))

    async def set_brightness_raw(
        self, level: int, *, transition_ms: int = DEFAULT_TRANSITION_MS
    ) -> None:
        """Send native brightness 1..255; transition_ms in milliseconds (default 200)."""
        await self._send(
            b"\x00\x08", brightness_payload_native(level, transition_ms=transition_ms)
        )

    async def set_brightness_percent(
        self, percent: int, *, transition_ms: int = DEFAULT_TRANSITION_MS
    ) -> None:
        """Set 0..100%; transition_ms is in milliseconds (default 200).

        Integer percentages use the APK MathUtils numeric rounding rule;
        this does not establish end-to-end Android slider behavior.
        """
        await self.set_brightness_raw(
            brightness_native_from_percent(percent), transition_ms=transition_ms
        )

    async def set_color_temperature_mired(
        self, mired: int, *, transition_ms: int = DEFAULT_TRANSITION_MS
    ) -> None:
        """Send 153..454 mired; transition_ms in milliseconds (default 200).

        No model-specific clamp is applied.
        """
        await self._send(
            b"\x03\x00", temperature_payload_mired(mired, transition_ms=transition_ms)
        )

    async def set_color_temperature_kelvin(
        self, kelvin: int, *, transition_ms: int = DEFAULT_TRANSITION_MS
    ) -> None:
        """Set Kelvin; transition_ms in milliseconds (default 200).

        Kelvin conversion is approximate, not a model-specific limit.
        """
        await self.set_color_temperature_mired(
            mired_from_kelvin(kelvin), transition_ms=transition_ms
        )

    async def set_color_temperature_percent(
        self, percent: int, *, temperature_range_kelvin: tuple[int, int] | None = None,
        transition_ms: int = DEFAULT_TRANSITION_MS,
    ) -> None:
        """Set warmth 0..100, using the APK range or explicit Kelvin bounds."""
        await self.set_color_temperature_mired(
            mired_from_percent(percent, temperature_range_kelvin=temperature_range_kelvin),
            transition_ms=transition_ms,
        )

    async def set_hs_raw(
        self, hue_raw: int, saturation_raw: int, *, transition_ms: int = DEFAULT_TRANSITION_MS
    ) -> None:
        """Set raw hue 0..254 and saturation 0..255, with a transition_ms in ms."""
        await self._send(
            b"\x03\x00", color_payload_native(hue_raw, saturation_raw, transition_ms=transition_ms)
        )

    async def set_hs(
        self, hue_degrees: float, saturation_percent: float, *, transition_ms: int = DEFAULT_TRANSITION_MS
    ) -> None:
        """Send hue in degrees (0..360) and saturation in percent (0..100)."""
        hue, saturation = hs_to_native(hue_degrees, saturation_percent)
        await self.set_hs_raw(hue, saturation, transition_ms=transition_ms)

    async def set_rgb(
        self, red: int, green: int, blue: int, *, transition_ms: int = DEFAULT_TRANSITION_MS
    ) -> None:
        """Set RGB; transition_ms is in milliseconds (default 200).

        Android/Skia-style RGB to hue/saturation; brightness is not sent.
        Black (0,0,0) does NOT turn the lamp off: as in the original APK
        encoder, hue=0/saturation=0 and brightness remains unchanged.
        """
        hue, saturation = rgb_to_native(red, green, blue)
        await self.set_hs_raw(hue, saturation, transition_ms=transition_ms)

    async def set_candle_mode(self, enabled: bool) -> None:
        """APK set_candle_mode: one effect write, no automatic power-on.

        True starts candle; False sends the candle-off command. A completed
        GATT write is not a device acknowledgement or verified effect state.
        """
        if type(enabled) is not bool:
            raise TypeError("enabled must be bool")
        # control_frame() reverses the two-byte command argument.
        # APK candle opcode on the wire is 08 00, so supply 00 08 here.
        await self._send(b"\x00\x08", _candle_payload(enabled))

    async def set_color_cycle(self, enabled: bool) -> None:
        """APK color_sequence_colors: one start/stop write, no implicit extras.

        True sends 0x41; False sends 0x47. The device effect is not confirmed
        by the normal status-ACK contract. No retries or automatic restore.
        """
        if type(enabled) is not bool:
            raise TypeError("enabled must be bool")
        await self._send(b"\x03\x00", _color_cycle_payload(enabled))

    async def save_scene(self, index: int) -> None:
        """Save current state to native scene index 0..255 (APK selector 04).

        GATT success is not a device ACK or persistence proof.
        """
        if type(index) is not int or not 0 <= index <= 255:
            raise ValueError("index must be a byte")
        await self._send(b"\x00\x05", _scene_payload(index, True))

    async def recall_scene(self, index: int) -> None:
        """Recall native scene index 0..255 (APK selector 05), one write."""
        if type(index) is not int or not 0 <= index <= 255:
            raise ValueError("index must be a byte")
        await self._send(b"\x00\x05", _scene_payload(index, False))


class Lamp(MeshTarget):
    """Registered individual target; no independent connection or state copy."""

    def __init__(self, mesh, destination):
        super().__init__(mesh, destination, _allow_zero=True)
        self._mapping_version = mesh._mapping_generation.get(destination, 0)

    @property
    def destination(self) -> int:
        if (self._destination not in self._mesh._devices or
                self._mapping_version != self._mesh._mapping_generation.get(self._destination, 0)):
            raise DeviceMappingChanged("individual target mapping changed; obtain a new target")
        return self._destination

    @property
    def mesh_id(self) -> int:
        """Registered mesh ID of this individual lamp."""
        return self.destination

    @property
    def status(self) -> LampStatus | None:
        """Last accepted cached status; does not send a Bluetooth query."""
        return self._mesh.get_status(self.destination)

    def get_status(self, zone: int | None = None) -> LampStatus | None:
        """Read the cached main status or a selected Dual Zone status."""
        return self._mesh.get_status(self.destination, zone)

    async def request_status(self) -> None:
        """Send one status query and observe any response separately."""
        await self._mesh.request_status(self.destination)

    async def read_status(self, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[LampStatus]:
        """Query this lamp once and wait for a fresh status notification."""
        return await self._mesh.read_status(self.destination, timeout=timeout)

    async def read_mesh_groups(self, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[MeshGroupMembership]:
        """Read the entire stored group list with a single addressed 0x08 query.

        Result.response=None means no decoded reply, NOT an empty membership list.
        Only status zero succeeds; negative replies preserve status_code,
        group_addresses and raw_response. Address matching is not cryptographic device attribution.
        """
        return await self._mesh.read_mesh_groups(self.destination, timeout=timeout)

    async def write_mesh_groups(self, groups: list[int] | tuple[int, ...]) -> None:
        """Replace the validated lamp group list without waiting for a device reply."""
        await self._mesh.write_mesh_groups(self.destination, validate_lamp_groups(groups))

    async def set_mesh_groups(self, groups: list[int] | tuple[int, ...], *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[MeshGroupSetResponse]:
        """REPLACE ALL lamp memberships with one 0x0C command (0..7 distinct groups).

        A result with success=True is a device ACK, NOT verified persistence;
        use read_mesh_groups() separately to check stored data. Result.response=None means no answer. No retry or automatic rollback.
        """
        return await self._mesh.set_mesh_groups(self.destination, validate_lamp_groups(groups), timeout=timeout)

    async def read_power_cut_mode(self, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[PowerCutConfiguration]:
        """Read the stored power-cut mode, without changing the setting.

        Result.response is None when no 0x43 response arrives. The response address is
        checked, but is not an authenticated identity or causal ACK.
        """
        return await self._mesh.read_power_cut_mode(self.destination, timeout=timeout)

    async def write_power_cut_mode(self, mode: str, scene: bytes | None = None) -> None:
        """Send one power-cut-mode write without waiting for the 0x42 reply."""
        await self._mesh.write_power_cut_mode(self.destination, mode, scene)

    async def set_power_cut_mode(self, mode: str, scene: bytes | None = None, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[PowerCutSetResponse]:
        """Save a power-cut setting with one 0x42 command and await its ACK.

        mode: 'on', 'previous' or 'scene'; for a scene supply four bytes from
        power_cut_white_scene()/power_cut_color_scene(). No automatic readback.
        Result.response=None means no 0x42 response before the local timeout. A received
        device TIMEOUT code (0x94) is exposed as response.status='timeout'.
        The APK's ordinary 'on' write uses scene bytes 00000000; this is not
        a byte-preserving restore of an existing inactive scene (e.g. FFFFFFFF).
        """
        return await self._mesh.set_power_cut_mode(
            self.destination, mode, scene, timeout=timeout
        )

    async def read_schedule_part(self, routine_id: int, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[SchedulePart]:
        """Read one selected schedule routine without reading its companion routine."""
        return await self._mesh.read_schedule_part(
            self.destination, routine_id, timeout=timeout
        )

    async def set_schedule_part(self, part: ScheduleWritePart) -> None:
        """Write a single schedule part, without waiting or continuing a pair."""
        await self._mesh.set_schedule_part(self.destination, part)

    async def read_timer(self, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[ScheduleRead]:
        """Read-only APK countdown timer (0x35, routine 2), once.

        Result.response contains the single-part ScheduleRead, or None on timeout. No schedule writes, retries or clock sync.
        """
        return await self._mesh.read_timer(self.destination, timeout=timeout)

    async def read_program(self, *, slot: int = 1, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[ScheduleRead]:
        """Read one program slot (0x35, routine 3 or 4).

        Result.response contains one ScheduleRead, or None on timeout. A valid
        reply does not prove that every stored program slot was read.
        This does not create, activate, edit or synchronise a program.
        """
        return await self._mesh.read_program(self.destination, slot=slot, timeout=timeout)

    async def read_nightlight(self, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[ScheduleRead]:
        """Read-only APK 0x35 routines 5 and (if valid first reply) 6."""
        return await self._mesh.read_nightlight(self.destination, timeout=timeout)

    async def read_dawn_simulator(self, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[ScheduleRead]:
        """Read-only APK 0x35 routines 7 and (if valid first reply) 8."""
        return await self._mesh.read_dawn_simulator(self.destination, timeout=timeout)

    async def write_timer(self, settings: ScheduleWritePart) -> None:
        """Write timer routine 2 without waiting for a device ACK."""
        await self._mesh.write_timer(self.destination, settings)

    async def set_timer(self, settings: ScheduleWritePart, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[ScheduleWriteResult]:
        """Write exactly one APK 0x33 timer routine 2; possible persistent change.

        settings is a ScheduleWritePart (typically from a valid read).
        No automatic timer activation, backup, readback, retry or rollback.
        A positive 0x00 ACK does not prove persistence; check read_timer().
        """
        return await self._mesh.set_timer(self.destination, settings, timeout=timeout)

    async def write_program(self, settings: ScheduleWritePart, *, slot: int = 1) -> None:
        """Write one program slot without waiting for a device ACK."""
        await self._mesh.write_program(self.destination, settings, slot=slot)

    async def set_program(self, settings: ScheduleWritePart, *, slot: int = 1, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[ScheduleWriteResult]:
        """Write one program slot (0x33, routine 3 or 4) and await its ACK.

        settings must be a ScheduleWritePart (for example from a
        valid read_program result). A positive 0x00 ACK is not proof of
        persistence or execution. No retry, backup, readback, time sync,
        or automatic rollback is performed by the library.
        """
        return await self._mesh.set_program(self.destination, settings, slot=slot, timeout=timeout)

    async def set_nightlight(self, start: ScheduleWritePart, end: ScheduleWritePart, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[ScheduleWriteResult]:
        """Write APK routines 5/6; ONLY continue on the device's 0x99 reply.

        This is a persistent device change. No automatic backup/readback,
        time sync, retry, rollback, or claim of final execution.
        """
        return await self._mesh.set_nightlight(
            self.destination, start, end, timeout=timeout
        )

    async def set_dawn_simulator(self, start: ScheduleWritePart, end: ScheduleWritePart, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[ScheduleWriteResult]:
        """Write APK routines 7/8; MAY change persistent lamp automation."""
        return await self._mesh.set_dawn_simulator(
            self.destination, start, end, timeout=timeout
        )

    async def read_presence_simulator(self, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[PresenceRead]:
        """Read-only APK 0x3C presence simulator, routine 1, once.

        Result.response contains PresenceRead, or None on timeout.
        No activation, scheduling, retries or clock synchronization.
        """
        return await self._mesh.read_presence_simulator(self.destination, timeout=timeout)

    async def write_presence_simulator(self, settings: PresenceWritePart) -> None:
        """Send one 0x3B presence setting without waiting for an ACK."""
        await self._mesh.write_presence_simulator(self.destination, settings)

    async def set_presence_simulator(self, settings: PresenceWritePart, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[PresenceSetResponse]:
        """One original 0x3B configuration write; no automatic recovery.

        settings is PresenceWritePart, usually derived from an explicit
        read. A positive 0x00 ACK is not proof of stored values/execution.
        This call does not toggle, retry, read back or restore automatically.
        """
        return await self._mesh.set_presence_simulator(
            self.destination, settings, timeout=timeout
        )

    async def read_pir_settings(self, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[PirSettings]:
        """Read PIR settings for this lamp; the protocol reply has no device address."""
        return await self._mesh.read_pir_settings(self.destination, timeout=timeout)

    async def read_pir_luminosity_raw(self, *, timeout: float = DEFAULT_REPLY_TIMEOUT) -> Result[int]:
        """Read the raw PIR luminosity value (0..255), not lux."""
        return await self._mesh.read_pir_luminosity_raw(self.destination, timeout=timeout)

    async def set_dual_zone_power(self, zone: int, enabled: bool) -> None:
        """Set on/off for one zone on this lamp. Raw state 2 remains low-level."""
        await self._mesh.set_dual_zone_power(self.destination, zone, enabled)

    async def set_dual_zone_brightness_percent(self, zone: int, percent: int) -> None:
        """Set brightness percentage for a selected lamp zone."""
        await self._mesh.set_dual_zone_brightness_percent(self.destination, zone, percent)

    async def set_dual_zone_brightness_raw(self, zone: int, level: int) -> None:
        """Set a native brightness value for a selected lamp zone."""
        await self._mesh.set_dual_zone_brightness_raw(self.destination, zone, level)

    async def set_dual_zone_rgb(self, zone: int, red: int, green: int, blue: int) -> None:
        """Set RGB color for a selected lamp zone."""
        await self._mesh.set_dual_zone_rgb(self.destination, zone, red, green, blue)

    async def set_dual_zone_hs_raw(self, zone: int, hue_raw: int, saturation_raw: int) -> None:
        """Set raw hue 0..254 and saturation 0..255 for a lamp zone."""
        await self._mesh.set_dual_zone_hs_raw(self.destination, zone, hue_raw, saturation_raw)

    async def set_dual_zone_hs(self, zone: int, hue_degrees: float, saturation_percent: float) -> None:
        """Send hue in degrees (0..360) and saturation in percent (0..100) for a zone."""
        await self._mesh.set_dual_zone_hs(self.destination, zone, hue_degrees, saturation_percent)

    async def set_dual_zone_color_temperature_kelvin(self, zone: int, kelvin: int) -> None:
        """Set Kelvin color temperature for a selected lamp zone."""
        await self._mesh.set_dual_zone_color_temperature_kelvin(self.destination, zone, kelvin)

    async def set_dual_zone_color_temperature_percent(
        self, zone: int, percent: int, *, temperature_range_kelvin: tuple[int, int] | None = None,
    ) -> None:
        """Set zone warmth 0..100, with optional Kelvin bounds."""
        await self._mesh.set_dual_zone_color_temperature_percent(
            self.destination, zone, percent, temperature_range_kelvin=temperature_range_kelvin
        )

    async def set_dual_zone_color_temperature_mired(self, zone: int, mired: int) -> None:
        """Set mired color temperature for a selected lamp zone."""
        await self._mesh.set_dual_zone_color_temperature_mired(self.destination, zone, mired)
