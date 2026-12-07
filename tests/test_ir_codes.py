"""Tests for Tuya IR code decoding."""

import base64

import pytest

from custom_components.z2m_ir_bridge.ir_codes import InvalidIRCode, decode_tuya_ir
from custom_components.z2m_ir_bridge.mqtt_helpers import encode_tuya_ir


def test_round_trip_with_literal_blocks() -> None:
    """Codes this integration encodes decode back to the same timings."""

    timings = [9000, 4500] + [560, 560, 560, 1690] * 20 + [560]
    code = encode_tuya_ir(timings)

    decoded = decode_tuya_ir(code)

    assert [abs(value) for value in decoded] == timings
    assert all(value > 0 for value in decoded[0::2])
    assert all(value < 0 for value in decoded[1::2])


def test_back_reference() -> None:
    """FastLZ back references repeat earlier output."""

    # Literal of 4 bytes (two timings: 0x0230=560, 0x0230=560), then a back
    # reference copying 4 bytes from 4 bytes back (length 4 => (4-2)<<5).
    stream = bytes([0x03, 0x30, 0x02, 0x30, 0x02, (2 << 5) | 0x00, 0x03])
    code = base64.b64encode(stream).decode()

    assert decode_tuya_ir(code) == [560, -560, 560, -560]


def test_long_back_reference() -> None:
    """A length field of 7 reads an extra length byte."""

    stream = bytes([0x01, 0x10, 0x00, (7 << 5) | 0x00, 0x01, 0x01])
    # 7 + 1 + 2 = 10 bytes copied from distance 2: five more 16-bit values.
    code = base64.b64encode(stream).decode()

    assert decode_tuya_ir(code) == [16, -16, 16, -16, 16, -16]


@pytest.mark.parametrize(
    "code",
    [
        "not base64!",
        base64.b64encode(bytes([0x05, 0x01])).decode(),  # truncated literal
        base64.b64encode(bytes([0x00, 0x01, (1 << 5), 0x09])).decode(),  # bad distance
        base64.b64encode(bytes([0x00, 0x01])).decode(),  # odd length
    ],
)
def test_invalid_codes(code: str) -> None:
    """Broken codes raise InvalidIRCode."""

    with pytest.raises(InvalidIRCode):
        decode_tuya_ir(code)
