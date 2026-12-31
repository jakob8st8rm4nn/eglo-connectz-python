"""App-derived AwoX model-name register, without Bluetooth side effects.

Both APK versions 1.14.10 and 1.14.11 have the same effective name-to-
modern-model register (48 entries). The names are EXACT keys from MainApplication's
model registration, not inferred from marketing patterns or GATT UUIDs.

This module looks up exact app-registered names. The separate raw descriptor
codes and scanner-masked model-code lookup are implemented in model_codes.py.
The app also has fallback descriptors; unknown means UNKNOWN here.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal


@dataclass(frozen=True)
class AwoXModel:
    """Model name and transport family confirmed by the Android registry.

    The transport family alone does not indicate device capabilities.
    """

    name: str
    protocol: Literal["modern"]

    @property
    def friendly_name(self) -> str | None:
        """Return the AwoX Home Control 1.14.11 friendlyName for a registered model."""
        return _FRIENDLY_NAMES.get(self.name)

    @property
    def properties(self) -> tuple[str, ...] | None:
        """Return the app descriptor properties in their original order."""
        from .model_properties import lookup_model_properties

        return lookup_model_properties(self.name)

    @property
    def is_dual_zone(self) -> bool:
        """Whether the app descriptor defines Dual Zone controls."""
        return self.zone_properties(0) is not None

    @property
    def fixed_white_picker_percent(self) -> int | None:
        """Return the app's fixed white-picker percentage when defined."""
        from .model_properties import lookup_fixed_white_picker_percent

        return lookup_fixed_white_picker_percent(self.name)

    def zone_properties(self, zone: int) -> tuple[str, ...] | None:
        """Return app controls for zone 0 or 1, or None if unavailable."""
        from .model_properties import lookup_dual_zone_properties

        return lookup_dual_zone_properties(self.name, zone)

    @property
    def color_temperature_range_kelvin(self) -> tuple[int, int] | None:
        """Return (min, max) for adjustable white, or None if unavailable."""
        if "white_temperature" in (self.properties or ()) or self.is_dual_zone:
            return _COLOR_TEMPERATURE_RANGES_KELVIN.get(
                self.name, _DEFAULT_COLOR_TEMPERATURE_RANGE_KELVIN
            )
        return None


_DEFAULT_COLOR_TEMPERATURE_RANGE_KELVIN = (2200, 6500)
_COLOR_TEMPERATURE_RANGES_KELVIN = MappingProxyType({
    "EBF-RGB-Zm": (2700, 6500),
    "EBF-RGB-Zm-CLP": (2700, 6500),
    "EGLO-ZM-RGB-TW": (2700, 6500),
    "EGLO-ZM-TW": (2700, 6500),
    "ESMLFzm-w6-TW": (2200, 6500),
    "ESMLzm-TW-GU10": (2700, 6500),
    "EZMB-RGB-TW-CLB": (2700, 6500),
    "EZMB-RGB-TW-I2C": (2700, 6500),
})


_FRIENDLY_NAMES = MappingProxyType({
    "E2G-ZMB-RGB-TW": "EGLO Zigbee RGB+TW",
    "EBF-RGB-ZMB": "EGLO Backlight/Frontlight luminaire",
    "EBF-RGB-ZMB-CLB": "EGLO Backlight/Frontlight luminaire",
    "EBF-RGB-Zm": "EGLO Backlight/Frontlight luminaire",
    "EBF-RGB-Zm-CLP": "EGLO Backlight/Frontlight luminaire",
    "EDUAL-RGB2TW-2BT": "EGLO Dual Light 2 Buttons",
    "EDUAL-RGBTW-TW": "EGLO Dual Light",
    "EDUAL2G-RGBTW-TW": "EGLO Dual Light",
    "EGLO-MAT-Dimmable": "EGLO Matter Dimmable",
    "EGLO-MAT-RGB-TW": "EGLO Matter RGB+TW",
    "EGLO-MAT-TW": "EGLO Matter TW",
    "EGLO-ZM-Dimmable": "EGLO Zigbee Dimmable",
    "EGLO-ZM-RGB-TW": "EGLO Zigbee RGB+TW",
    "EGLO-ZM-RGB-W": "EGLO Zigbee RGB+W",
    "EGLO-ZM-RGBTW-CLP": "EGLO Zigbee RGB+TW",
    "EGLO-ZM-TW": "EGLO Zigbee TW",
    "EGLO-ZM-TW-CLP": "EGLO Zigbee TW",
    "EGLO-ZMB-Dimmable": "EGLO Zigbee Dimmable",
    "EGLO-ZMB-Dimmable-I2C": "EGLO Zigbee Dimmable",
    "EGLO-ZMB-RGB-TW": "EGLO Zigbee RGB+TW",
    "EGLO-ZMB-RGB-W": "EGLO Zigbee RGB+W",
    "EGLO-ZMB-TW": "EGLO Zigbee TW",
    "EGLO-ZMB-TW-2BT": "EGLO Zigbee TW 2 Buttons",
    "EGLO-ZMB-TW-CLB": "EGLO Zigbee TW",
    "EGLO-ZMB-TW-CLP": "EGLO Zigbee TW",
    "EGLO-ZMB-TW-I2C": "EGLO Zigbee TW",
    "EMAT-RGB-TW-CLB": "EGLO Matter RGB+TW",
    "EMAT-RGB-TW-CLP": "EGLO Matter RGB+TW",
    "EMAT-RGB-TW-I2C": "EGLO Matter RGB+TW I2C",
    "EMAT-RGB-W-I2C": "EGLO Matter RGB+W I2C",
    "EMAT-TW-CLP": "EGLO Matter TW",
    "EPIR-Zm": "EGLO Zigbee PIR Sensor",
    "ERCU-3groups-Zm": "EGLO Zigbee RCU 3 buttons",
    "ERCU-WS-Zm": "EGLO Smart switch",
    "ERCU-Zm": "EGLO Zigbee RCU",
    "ESMLFzm-w6-Dimm": "EGLO Zigbee Dimmable",
    "ESMLFzm-w6-TW": "EGLO Filament Zigbee TW",
    "ESMLzm-TW-GU10": "EGLO Zigbee TW",
    "ESMLzm-c13g": "EGLO Zigbee RGB+TW",
    "ESMLzm-c5-E14": "EGLO Zigbee RGB+TW",
    "ESMLzm-c5-GU10": "EGLO Zigbee RGB+TW",
    "ESMLzm-c9": "EGLO Zigbee RGB+TW",
    "EZMB-RGB-TW-2BT": "EGLO Zigbee 2 Buttons",
    "EZMB-RGB-TW-CLB": "EGLO Zigbee RGB+TW",
    "EZMB-RGB-TW-CLP": "EGLO Zigbee RGB+TW",
    "EZMB-RGB-TW-I2C": "EGLO Zigbee RGB+TW",
    "EZMB-RGB-W-I2C": "EGLO Zigbee RGB+W",
    "GENLzm": "GenericLIGHTzm",
})

# Immutable internal mapping, constructed once without I/O.
_MODELS = MappingProxyType({name: AwoXModel(name, "modern") for name in _FRIENDLY_NAMES})


def lookup_model(name: str) -> AwoXModel | None:
    """Return an EXACT app-registered model or None if unknown.

    Never infer protocol from the shared 1910 GATT service, advertisement
    device name, or suffixes like RGB/TW. The APK has separate fallback rules.
    """
    return _MODELS.get(name) if isinstance(name, str) else None


def scanned_model_name(model_name: str, firmware: str) -> str:
    """Apply the two documented 2.5.0 scanner-name aliases, otherwise unchanged.

    This is only the name rewrite in n7.f.b.run, not a compatibility check.
    The caller must have identified the device's *model* name and firmware
    using the correct scan/App path. A BLE display name is not necessarily a
    model name. No firmware version ordering or broad suffix rewrite is used.
    """
    if firmware == "2.5.0" and model_name in ("EBF-RGB-Zm-CLP", "EGLO-ZM-TW-CLP"):
        return model_name[:-4]
    return model_name
