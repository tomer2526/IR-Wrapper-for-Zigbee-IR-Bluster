"""Decode Tuya / Zosung IR codes into raw timings."""

from __future__ import annotations

import base64
import binascii
import struct


class InvalidIRCode(ValueError):
    """Raised when a learned IR code cannot be decoded."""


def decode_tuya_ir(code: str) -> list[int]:
    """Decode a Tuya base64 IR code into signed timings in microseconds.

    The result follows Home Assistant's infrared convention: marks (IR on) are
    positive and spaces (IR off) are negative, starting with a mark.
    """

    try:
        compressed = base64.b64decode(code, validate=True)
    except (binascii.Error, ValueError) as err:
        raise InvalidIRCode("IR code is not valid base64") from err

    raw = _fastlz_decompress(compressed)
    if not raw or len(raw) % 2:
        raise InvalidIRCode("IR code has an invalid length after decompression")

    durations = [value for (value,) in struct.iter_unpack("<H", raw)]
    return [
        duration if index % 2 == 0 else -duration
        for index, duration in enumerate(durations)
    ]


def _fastlz_decompress(data: bytes) -> bytes:
    """Decompress the FastLZ level 1 stream used by Tuya IR codes."""

    out = bytearray()
    pos = 0
    size = len(data)
    while pos < size:
        header = data[pos]
        pos += 1
        length = header >> 5
        offset = header & 0x1F

        if length == 0:
            # Literal run of offset + 1 bytes.
            count = offset + 1
            if pos + count > size:
                raise InvalidIRCode("IR code literal block is truncated")
            out += data[pos : pos + count]
            pos += count
            continue

        # Back reference.
        if length == 7:
            if pos >= size:
                raise InvalidIRCode("IR code back reference is truncated")
            length += data[pos]
            pos += 1
        length += 2
        if pos >= size:
            raise InvalidIRCode("IR code back reference is truncated")
        distance = ((offset << 8) | data[pos]) + 1
        pos += 1
        if distance > len(out):
            raise InvalidIRCode("IR code back reference points before the start")

        start = len(out) - distance
        for index in range(length):
            out.append(out[start + index])

    return bytes(out)
