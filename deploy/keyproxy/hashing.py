"""Small, dependency-free hashes the proxy needs on the hot path.

The Claude Code billing block carries ``cch``, a five-hex-digit attestation over the request body. The
CLI computes it with xxHash64 over a normalized copy of the body (see :func:`claude.cch_digits`); the
key proxy has to reproduce it byte for byte, so it carries its own xxHash64 instead of taking a wheel
the agent image may not have.
"""

from __future__ import annotations

_MASK = (1 << 64) - 1
_P1 = 0x9E3779B185EBCA87
_P2 = 0xC2B2AE3D27D4EB4F
_P3 = 0x165667B19E3779F9
_P4 = 0x85EBCA77C2B2AE63
_P5 = 0x27D4EB2F165667C5


def _rotl(value: int, count: int) -> int:
    return ((value << count) | (value >> (64 - count))) & _MASK


def _round(acc: int, lane: int) -> int:
    acc = (acc + lane * _P2) & _MASK
    acc = _rotl(acc, 31)
    return (acc * _P1) & _MASK


def _merge_round(acc: int, lane: int) -> int:
    acc ^= _round(0, lane)
    return (acc * _P1 + _P4) & _MASK


def xxh64(data: bytes, seed: int = 0) -> int:
    """xxHash64 of ``data`` with a 64-bit ``seed``, as the reference implementation computes it."""
    length = len(data)
    index = 0
    if length >= 32:
        v1 = (seed + _P1 + _P2) & _MASK
        v2 = (seed + _P2) & _MASK
        v3 = seed & _MASK
        v4 = (seed - _P1) & _MASK
        limit = length - 32
        while index <= limit:
            v1 = _round(v1, int.from_bytes(data[index:index + 8], "little"))
            v2 = _round(v2, int.from_bytes(data[index + 8:index + 16], "little"))
            v3 = _round(v3, int.from_bytes(data[index + 16:index + 24], "little"))
            v4 = _round(v4, int.from_bytes(data[index + 24:index + 32], "little"))
            index += 32
        result = (_rotl(v1, 1) + _rotl(v2, 7) + _rotl(v3, 12) + _rotl(v4, 18)) & _MASK
        result = _merge_round(result, v1)
        result = _merge_round(result, v2)
        result = _merge_round(result, v3)
        result = _merge_round(result, v4)
    else:
        result = (seed + _P5) & _MASK
    result = (result + length) & _MASK
    while index + 8 <= length:
        lane = _round(0, int.from_bytes(data[index:index + 8], "little"))
        result ^= lane
        result = (_rotl(result, 27) * _P1 + _P4) & _MASK
        index += 8
    if index + 4 <= length:
        result ^= (int.from_bytes(data[index:index + 4], "little") * _P1) & _MASK
        result = (_rotl(result, 23) * _P2 + _P3) & _MASK
        index += 4
    while index < length:
        result ^= (data[index] * _P5) & _MASK
        result = (_rotl(result, 11) * _P1) & _MASK
        index += 1
    result ^= result >> 33
    result = (result * _P2) & _MASK
    result ^= result >> 29
    result = (result * _P3) & _MASK
    result ^= result >> 32
    return result & _MASK


__all__ = ["xxh64"]
