# Advertisement and status decoding

Advertisements and connected mesh status notifications are separate sources
of observations. They have different layouts, metadata and identity checks.
Neither source authenticates a device or negotiates its capabilities.

## Advertisement API

Use `AdvertisementRecord.from_bytes(record, address=...)` for a raw
Bluetooth advertising record, `from_manufacturer_data(company_id, payload,
address=...)` for a structured manufacturer field, or `from_service_info()`
for scanner/backend observations. Supply the actual BLE sender address when
available. `ScanObservation.decode()` supplies its stored address.

### AD fields

Raw AD records consist of a length byte, AD type and field data. The
length counts the type and data but not itself. `parse_advertising_record()`
returns the selected data for each type. Zero length or length 128–255 ends
parsing. A truncated field advances the parser one byte; later valid fields
can still be found. Repeated fields select the last field, except
manufacturer data selects the longest (the later field wins on ties).

| AD type | Field |
| --- | --- |
| `0x09` | Complete local name |
| `0x07` | Complete 128-bit UUID list |
| `0xFF` | Manufacturer data |

`advertising_field()` supports these three selectors. For manufacturer data
it returns the normalized data. `parse_advertising_record()` retains raw
field data.

The manufacturer company prefix is included in all manufacturer offsets
below. AwoX uses `60 01` (company ID `0x0160`); Apple's prefix is `4C 00`.
With a structured company ID and payload, the API reconstructs this prefix
in little-endian order, not a synthetic raw advertising packet.

### Manufacturer layouts

An eight-byte AwoX field contains a model and four following raw bytes,
but no firmware or mesh address. They represent the reversed MAC suffix
in the validated `60 01 96 20` layout; other layouts are not assumed to
have the same verified identity semantics. Partial fields expose available metadata when
long enough. The model bytes occur at offsets 2–3 in wire order and
`model_code` reverses them into descriptor order. `model_lookup_code`
clears bit `0x10` of the first descriptor byte, preserving the original
model code separately.

| Field | Compact lamp | Full-MAC lamp | RCU/PIR |
| --- | --- | --- | --- |
| Company | 0–1 | 0–1 | 0–1 |
| Model, reversed descriptor order | 2–3 | 2–3 | 2–3 |
| Identity bytes / full MAC | 4–7 | 4–9 | 4–7 |
| Firmware metadata | 8–10 | 10–12 | 8–10 |
| Mesh address LE16 | 11–12 | 13–14 | 11–12 |
| Lamp state block | 13–17 or 13–18 | 15–20 | None |
| Hardware metadata | 18–19 or 19–20 | 21–22 | 13–14 |
| Provisioning byte | 20 or 21 | 23 | 15 |

The detailed state and hardware layout is selected for manufacturer data
of at least 29 bytes using the registered model. The full-MAC lamp layout
requires a known lamp model and a positively matching reversed six-byte
sender MAC with a prefix other than `A4:C1`. Otherwise the compact layout
is used. The compact layout selects the five- or six-byte state block
according to the advertised firmware metadata. RCU/PIR hardware metadata
uses signed byte values; lamp hardware metadata uses unsigned values.
Unrecognized models retain available raw data and identity fields without
decoding unsupported lamp or control-device fields.

The signed `mesh_address` corresponds to the original scanner's 16-bit
interpretation; `mesh_address_unsigned` provides the unsigned form.
`manufacturer_mesh_address(record)` is a separate raw-field helper reading
offsets 11–12 without vendor/layout selection and returning zero when too
short. Do not use it as a substitute for the layout-aware record property.

`normalize_manufacturer_data()` preserves fields shorter than 29 bytes.
For longer AwoX fields it returns the original prefix, bytes 4–7,
`C1 A4`, bytes 2–3, bytes 8–10 and bytes 13–28 in that order. Longer
non-AwoX fields return `None`. This transformation is not the authoritative
full-MAC decoder and is not sufficient to establish device identity.

### Light state blocks

| Offset within state block | Five bytes | Six bytes |
| ---: | --- | --- |
| 0 | Flags | Flags |
| 1 | Brightness | Brightness |
| 2 | Raw temperature percentage | Temperature LE16 (low) |
| 3 | Hue | Temperature LE16 (high) |
| 4 | Saturation | Hue |
| 5 | — | Saturation |

The flags expose power (bit 0), color mode (bit 1), color cycle (bit 2)
and candle mode (bit 4). `AdvertisementLightState` retains the raw flags
and brightness. The brightness percentage is a continuous conversion
clamped to the 2–254 native range, unlike the rounded integer lamp status
property. White fields are unavailable in color mode; hue and saturation
are unavailable in white mode. The `0xFFFF` mired sentinel and `0xFF`
hue sentinel have no numeric interpreted value. Raw hue 254 in an
advertisement corresponds to 360°, which the typed HS setter accepts.
Saturation percentage is capped at native value 254.

### Scanner observations and cache

`ESPHomeProxy.on_advertisement(callback)` returns an unsubscribe
function. Accepted repeated observations invoke callbacks; taking a cache
snapshot does not synthesize events. `received_monotonic` records the
observation time when available, not when a cache entry was read.

`from_service_info()` normally prefers structured manufacturer data. If a
raw AD record contains an eight-byte AwoX field, that observation takes
precedence over a potentially merged long manufacturer field. For
manufacturer data of at least eight bytes, the
`60 01 96 20` layout requires the transmitted reversed four-byte MAC
suffix at offsets 4–7 to match the sender. `from_service_info()` rejects
observations with a mismatch or missing usable
sender address for this layout. The direct decoders `from_bytes()` and
`from_manufacturer_data()` do not enforce this scanner-ingress validation.
Other layouts do not inherit this suffix check. It is consistency checking,
not authentication. A full-MAC lamp layout separately requires the positive
sender match described above before selecting its offsets.

`fields` retains the selected source. `raw_advertisement` and
`raw_fields` preserve raw backend packet data when supplied.
`manufacturer_data`, `service_data`, `service_uuids`, `local_name`,
`source` and `connectable` expose available backend metadata. Structured
fields may originate from multiple packets; they do not prove that the
fields appeared together in one advertisement.

`ScanTiming` represents scan settings as data, and `ScanBuffer` retains the
latest observation per address until drained, without doing Bluetooth I/O,
running a timer, or guaranteeing traversal order.

### Experimental EPIR-Zm advertisement field

`AdvertisementRecord.epir_zm_battery_candidate_raw` returns the raw
unsigned byte (0..255, not a validated percentage) at manufacturer offset 16,
including the company ID. It returns None for other layouts. The guard
requires exactly 29 manufacturer bytes, company/model prefix
`60 01 58 20`, firmware bytes `03 00 02` at 8..10 and hardware bytes
`04 40` at 13..14, matching the examined firmware template. It does not
accept scanner-normalized or model-masked layouts as substitutes.
For Bleak the corresponding company 0x0160 payload offset is 14; for the
original 31-byte AD template it is offset 18.

Static evidence: EPIR-Zm HW 4.64 / FW 3.0.2_1610, APK 1.14.12, template at
file offset 0x2CE4C, update path 0x87CC–87E0 from RAM 0x844ABC.
The raw byte is distinct from the provisioning byte at manufacturer offset 15.
The static producer at 0x7BB4–7C18 uses an ADC-like, voltage-dependent input,
a factor 4.36 and thresholds 3400/4384, with a value apparently scaled toward
1..100, stored at 0x844ABC before advertising. This is a strong battery-related
candidate, not a measured voltage or charge percentage. Exact units, scaling,
validity, update cadence and battery characteristics remain unverified.
The advertised version does not identify a firmware build or prove the origin,
validity or freshness of an observation. Neither a charge percentage nor
motion, battery availability, reporting behavior or a validity sentinel is
inferred. No BLE I/O or polling is performed.

## Connected mesh status

`parse_status_variant()` decodes raw `0x80` and `0x82` notifications.
The following offsets start after the opcode. Layout determination is
based on the exact payload length and two-byte format word:

| Layout | Selection | MAC representation |
| --- | --- | --- |
| `da.b` | 19-byte payload, nonzero bytes 3–4 | Full reversed MAC at 5–10 |
| `da.d` | 19-byte payload, zero bytes 3–4 | Reversed suffix at 7–10 |
| `da.c` | Other payload lengths of at least 18 bytes | Reversed suffix at 7–10 |

The compact formats display a reconstructed `A4:C1` prefix, which is not
transmitted. Use `mac_embedded_full` to distinguish the two identity
representations. Extra bytes remain in `raw_response`.

| Offset | Common fields |
| --- | --- |
| 0–1 | Mesh ID LE16 |
| 2 | `zone_raw` |
| 3–4 | Raw format word |
| 5–6 | Compact descriptor code, or part of the full MAC |
| 7–10 | Reversed MAC suffix |
| 11 | `field11_raw`, uninterpreted |
| 12 | Mode |
| 13 | Brightness |

| Field | `da.c` | `da.b` / `da.d` |
| --- | --- | --- |
| White temperature | Offset 14, raw percentage | Offsets 14–15, LE16 mired |
| Hue | 15 | 16 |
| Saturation | 16 | 17 |
| Provisioning state code | 17 | 18 |

`MeshStatusFrame` retains native fields, the full decrypted response,
opcode and receive timestamp. The mode's bit 0 can describe lamp power,
but the decoder does not assign that interpretation to a recognized
compact controller code. The structural decoder does not establish that
a frame belongs to a registered device.

The session checks the registered mesh address and full MAC or transmitted
MAC suffix, then applies the model-specific lamp filter. Non-lamp
observations are inspectable without publishing lamp state. For a known Dual-Zone model, the raw zone value 1 selects logical zone 0
and other raw zone values select logical zone 1. Only recognized main-light or secondary-zone
observations are accepted as appropriate; the original zone byte remains
available. The secondary zone has no interpreted color or effect state.

See [Status queries](PYTHON_API.md#status-queries) for model registration,
cache and callback ordering, and read correlation. See [Provisioning](PROVISIONING.md) for interpreting
provisioning state and device identity. A scan timestamp or notification
timestamp alone does not establish that a currently stored address or
configuration is correct.

## Lamp status values

`LampStatus` keeps `brightness_raw`, `hs_raw` and
`white_temperature_mired`. The `hs_raw` tuple contains the reported hue and saturation bytes. When
both bytes are in the setter's range, use `set_hs_raw(*status.hs_raw)`.
The computed `hs` tuple uses the units accepted by `set_hs(*status.hs)`.

The status provides these computed properties:

| Property | Value |
| --- | --- |
| `brightness_percent` | Integer 0–100 using the APK's clamped 2–254 conversion. |
| `color_temperature_mired` | The same reported or derived value as `white_temperature_mired`. |
| `color_temperature_kelvin` | The available white temperature, rounded to integer Kelvin. |
| `color_temperature_percent` | Derived integer warmth on the original 153–454 mired scale, or `None` if unavailable or outside that range. |
| `get_color_temperature_percent(temperature_range_kelvin=…)` | Same interpretation on an optional custom Kelvin scale. |
| `hs` | Hue in degrees (0 inclusive, 360 exclusive) and saturation in percent (0–100); raw hue 254 wraps to 0°. |
| `rgb` | Three RGB values (0–255), calculated at full HSV value. Use the separate brightness field for dimming. |

Unavailable color or white-temperature values return `None`. These properties
are computed from the status already received.
