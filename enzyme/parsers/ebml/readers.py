from datetime import datetime, timedelta
from io import BytesIO
from struct import unpack
from typing import BinaryIO

from ...exceptions import SizeError
from ..stream import read, read_available

__all__ = [
    "read_element_binary",
    "read_element_date",
    "read_element_float",
    "read_element_id",
    "read_element_integer",
    "read_element_size",
    "read_element_string",
    "read_element_uinteger",
    "read_element_unicode",
]


def read_element_id(stream: BinaryIO) -> int | None:
    char = read(stream, 1)
    byte = ord(char)
    if byte & 0x80:
        return byte
    if byte & 0x40:
        return unpack(">H", char + read(stream, 1))[0]
    if byte & 0x20:
        b, h = unpack(">BH", char + read(stream, 2))
        return b * 2**16 + h
    if byte & 0x10:
        return unpack(">L", char + read(stream, 3))[0]
    return None


def read_element_size(stream: BinaryIO) -> int | None:
    char = read(stream, 1)
    byte = ord(char)
    if byte & 0x80:
        return unpack(">B", bytes((byte ^ 0x80,)))[0]
    if byte & 0x40:
        return unpack(">H", bytes((byte ^ 0x40,)) + read(stream, 1))[0]
    if byte & 0x20:
        b, h = unpack(">BH", bytes((byte ^ 0x20,)) + read(stream, 2))
        return b * 2**16 + h
    if byte & 0x10:
        return unpack(">L", bytes((byte ^ 0x10,)) + read(stream, 3))[0]
    if byte & 0x08:
        b, low = unpack(">BL", bytes((byte ^ 0x08,)) + read(stream, 4))
        return b * 2**32 + low
    if byte & 0x04:
        h, low = unpack(">HL", bytes((byte ^ 0x04,)) + read(stream, 5))
        return h * 2**32 + low
    if byte & 0x02:
        b, h, low = unpack(">BHL", bytes((byte ^ 0x02,)) + read(stream, 6))
        return b * 2**48 + h * 2**32 + low
    if byte & 0x01:
        return unpack(">Q", bytes((byte ^ 0x01,)) + read(stream, 7))[0]
    return None


def read_element_integer(stream: BinaryIO, size: int) -> int:
    if size == 0:
        return 0
    if size == 1:
        return unpack(">b", read(stream, 1))[0]
    if size == 2:
        return unpack(">h", read(stream, 2))[0]
    if size == 3:
        b, h = unpack(">bH", read(stream, 3))
        return b * 2**16 + h
    if size == 4:
        return unpack(">l", read(stream, 4))[0]
    if size == 5:
        b, low = unpack(">bL", read(stream, 5))
        return b * 2**32 + low
    if size == 6:
        h, low = unpack(">hL", read(stream, 6))
        return h * 2**32 + low
    if size == 7:
        b, h, low = unpack(">bHL", read(stream, 7))
        return b * 2**48 + h * 2**32 + low
    if size == 8:
        return unpack(">q", read(stream, 8))[0]
    raise SizeError(size)


def read_element_uinteger(stream: BinaryIO, size: int) -> int:
    if size == 0:
        return 0
    if size == 1:
        return unpack(">B", read(stream, 1))[0]
    if size == 2:
        return unpack(">H", read(stream, 2))[0]
    if size == 3:
        b, h = unpack(">BH", read(stream, 3))
        return b * 2**16 + h
    if size == 4:
        return unpack(">L", read(stream, 4))[0]
    if size == 5:
        b, low = unpack(">BL", read(stream, 5))
        return b * 2**32 + low
    if size == 6:
        h, low = unpack(">HL", read(stream, 6))
        return h * 2**32 + low
    if size == 7:
        b, h, low = unpack(">BHL", read(stream, 7))
        return b * 2**48 + h * 2**32 + low
    if size == 8:
        return unpack(">Q", read(stream, 8))[0]
    raise SizeError(size)


def read_element_float(stream: BinaryIO, size: int) -> float:
    if size == 0:
        return 0.0
    if size == 4:
        return unpack(">f", read(stream, 4))[0]
    if size == 8:
        return unpack(">d", read(stream, 8))[0]
    raise SizeError(size)


def read_element_string(stream: BinaryIO, size: int) -> str:
    return read(stream, size).decode("ascii", "replace")


def read_element_unicode(stream: BinaryIO, size: int) -> str:
    return read(stream, size).decode("utf-8", "replace")


def read_element_date(stream: BinaryIO, size: int) -> datetime:
    if size not in (0, 8):
        raise SizeError(size)
    nanoseconds = read_element_integer(stream, size)
    return datetime(2001, 1, 1, 0, 0, 0, 0, None) + timedelta(microseconds=nanoseconds // 1000)  # noqa: DTZ001


def read_element_binary(stream: BinaryIO, size: int) -> BytesIO:
    return BytesIO(read_available(stream, size))
