"""AwoX Home Control Bluetooth protocol building blocks. Importing performs no I/O."""

from ._validation import (
    MAX_LAMP_GROUPS, is_valid_group_address, is_valid_unicast_mesh_id,
    validate_lamp_groups, DeviceMappingChanged,
)
from .lighting import hs_to_native, mired_from_percent, percent_from_mired
from .authentication import Credentials, CredentialsRejected
from .result import Result
from .frames import Frame, ExtendedCommand, ExtendedNotification
from .session import AwoXMeshSession, Receipt
from .targets import Lamp, MeshTarget
from .transport import GattQueue, ConnectionLost, DiscoveredDevice
from .esphome_proxy import ESPHomeProxy
from .advertisements import AdvertisementRecord, AdvertisementLightState
from .esphome_transport import ESPHomeNoCCCDTransport
from .bleak_transport import BleakGattTransport
from .status import (
    LampStatus,
    StatusStore,
    MeshStatusFrame,
    parse_status_variant,
    status_query,
    status_mac_tail,
    matches_device_mac,
)
from .provisioning import ProvisioningSettings, ProvisioningResult, factory_credentials
from .groups import MeshGroupMembership, MeshGroupSetResponse
from .power_cut import (
    PowerCutConfiguration,
    PowerCutSetResponse,
    power_cut_white_scene,
    power_cut_color_scene,
    power_cut_hs_scene,
    power_cut_scene_with_changes,
    is_valid_power_cut_scene,
)
from .light_settings import (
    LightSettings,
    decode_light_settings,
    routine_white_settings,
    routine_color_settings,
    routine_hs_settings,
)
from .schedule import (
    SchedulePart,
    ScheduleRead,
    ScheduleWritePart,
    ScheduleSetResponse,
    ScheduleWriteResult,
    schedule_end_weekdays_mask,
    schedule_routine_ids,
)
from .presence import PresenceRead, PresenceWritePart, PresenceSetResponse
from .pir import (
    PirSettings, SceneConfig, PirWritePart, PirSceneFields, pir_scene_with_changes,
    PIR_TIMEOUT_STEP_SECONDS, PIR_TIMEOUT_MAX_SECONDS, pir_timeout_seconds,
    pir_timeout_raw, epir_zm_temperature_mired, epir_zm_temperature_raw,
    epir_zm_brightness_percent, epir_zm_brightness_raw, epir_zm_illuminance_zcl,
)
from .clock import Time29Ack, parse_time29_ack
from .timezone_rule import (
    AndroidTransitionRule,
    is_valid_timezone_rule,
    apk_posix_offset,
    apk_transition_time,
    format_apk_transition,
    format_apk_fixed_timezone,
    format_apk_dst_timezone,
)
from .model_registry import AwoXModel, lookup_model, scanned_model_name
from .model_codes import lookup_models_by_code, registered_model_code
from .model_properties import lookup_model_properties
from .model_properties import lookup_dual_zone_properties, lookup_fixed_white_picker_percent

from .clock import build_time, build_time_with_timezone
from .crypto import aes_att_encryption, aes_att_decryption

from .presence import parse_presence_read, parse_presence_set
from .schedule import parse_schedule_read, parse_schedule_set
