"""Full vs compact identity comparison, independent of routing policy."""
import pytest

from awox import matches_device_mac, status_mac_tail, StatusStore, parse_status_variant
from awox.frames import ExtendedNotification


MAC = "12:34:AB:CD:EF:09"
SAME_TAIL = "A4:C1:AB:CD:EF:09"
OTHER = "12:34:AB:CD:EF:08"
ID = 39284
MODEL = "EGLO-ZM-RGB-TW"


@pytest.mark.parametrize("observed,full,expected", [
    (MAC, True, True),
    (MAC.lower(), True, True),
    (SAME_TAIL, True, False),
    (SAME_TAIL, False, True),
    (OTHER, False, False),
    (OTHER, True, False),
])
def test_match_uses_only_transmitted_octets(observed, full, expected):
    assert matches_device_mac(observed, MAC, full=full) is expected
    assert matches_device_mac(observed, MAC.lower(), full=full) is expected


def test_full_is_default():
    assert not matches_device_mac(SAME_TAIL, MAC)


@pytest.mark.parametrize("invalid", [
    None, True, 123, b"12:34:AB:CD:EF:09", "AB:CD:EF:09",
    "1234ABCDEF09", "12-34-AB-CD-EF-09", "12:34:AB:CD:EF:GG",
    "12:34:AB:CD:EF:09\n", "",
])
def test_invalid_addresses_do_not_match(invalid):
    for full in (True, False):
        assert not matches_device_mac(invalid, MAC, full=full)
        assert not matches_device_mac(MAC, invalid, full=full)
        assert not matches_device_mac(invalid, invalid, full=full)
    with pytest.raises(ValueError):
        status_mac_tail(invalid)


@pytest.mark.parametrize("flag", [0, 1, None, "false"])
def test_full_requires_boolean(flag):
    with pytest.raises(TypeError):
        matches_device_mac(SAME_TAIL, MAC, full=flag)


def test_tail_is_in_status_wire_order():
    assert status_mac_tail(MAC) == bytes.fromhex("09 EF CD AB")
    assert status_mac_tail(MAC.lower()) == status_mac_tail(SAME_TAIL)


def notification(*, full, address=MAC, compact=False, mesh_id=ID):
    mac = bytes.fromhex(address.replace(":", ""))
    payload = (
        mesh_id.to_bytes(2, "little") + b"\x01"
        + (b"\x34\x12" + mac[::-1] if full
           else b"\x00\x00\x96\x20" + mac[2:][::-1])
        + bytes((1, 1, 120))
        + (bytes((50, 83, 254, 96)) if compact else b"\x4d\x01" + bytes((83, 254, 96)))
    )
    return ExtendedNotification(0x82, "mesh_status_raw", payload, payload)


@pytest.mark.parametrize("full,compact,address,accepted", [
    (True, False, MAC, True),
    (True, False, SAME_TAIL, False),
    (True, False, OTHER, False),
    (False, False, MAC, True),
    (False, False, OTHER, False),
    (False, True, MAC, True),
    (False, True, OTHER, False),
])
def test_decoded_frames_and_store_agree(full, compact, address, accepted):
    n = notification(full=full, address=address, compact=compact)
    frame = parse_status_variant(n)
    assert frame is not None
    assert frame.mac_embedded_full is full
    assert frame.mac_tail_reversed == status_mac_tail(address)
    assert matches_device_mac(frame.mac_address, MAC, full=frame.mac_embedded_full) is accepted
    store = StatusStore({ID: MAC.lower()}, device_models={ID: MODEL})
    state, _ = store.observe(n)
    assert (state is not None) is accepted
    assert (store.get(ID) is not None) is accepted


def test_unknown_id_with_matching_mac_is_rejected():
    store = StatusStore({ID: MAC}, device_models={ID: MODEL})
    assert store.observe(notification(full=True, mesh_id=ID+1)) == (None, False)
    assert not store.states


def test_ambiguous_suffixes_rejected_even_when_full_addresses_differ():
    with pytest.raises(ValueError, match="MAC tails are not unique"):
        StatusStore({ID: MAC, ID+1: SAME_TAIL})
