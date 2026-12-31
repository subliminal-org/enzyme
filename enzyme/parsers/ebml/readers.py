import errno
from datetime import datetime, timedelta
from io import BytesIO
from struct import unpack
from typing import BinaryIO

from ...exceptions import ParserError, ReadError, SizeError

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


def _read_available(stream: BinaryIO, size: int) -> bytes:
    try:
        return stream.read(size)
    except (MemoryError, OverflowError, OSError) as e:
        if isinstance(e, OSError) and e.errno != errno.EINVAL:
            raise
        raise ReadError(f"Cannot read {size} bytes") from e


def _read(stream: BinaryIO, size: int) -> bytes:
    data = _read_available(stream, size)
    if len(data) < size:
        raise ReadError(f"Less than {size} bytes read ({len(data)})")
    return data


def _read_text(stream: BinaryIO, size: int, encoding: str) -> str:
    # A writer can shorten a text without moving what follows: the rest is null bytes, or the end of the old text
    data = _read(stream, size).partition(b"\0")[0]
    try:
        return data.decode(encoding)
    except UnicodeDecodeError as e:
        raise ParserError(f"Invalid text: {e}") from e


def read_element_id(stream: BinaryIO) -> int | None:
    char = _read(stream, 1)
    byte = ord(char)
    if byte & 0x80:
        return byte
    if byte & 0x40:
        return unpack(">H", char + _read(stream, 1))[0]
    if byte & 0x20:
        b, h = unpack(">BH", char + _read(stream, 2))
        return b * 2**16 + h
    if byte & 0x10:
        return unpack(">L", char + _read(stream, 3))[0]
    return None


def read_element_size(stream: BinaryIO) -> int | None:
    char = _read(stream, 1)
    byte = ord(char)
    if byte & 0x80:
        return unpack(">B", bytes((byte ^ 0x80,)))[0]
    if byte & 0x40:
        return unpack(">H", bytes((byte ^ 0x40,)) + _read(stream, 1))[0]
    if byte & 0x20:
        b, h = unpack(">BH", bytes((byte ^ 0x20,)) + _read(stream, 2))
        return b * 2**16 + h
    if byte & 0x10:
        return unpack(">L", bytes((byte ^ 0x10,)) + _read(stream, 3))[0]
    if byte & 0x08:
        b, low = unpack(">BL", bytes((byte ^ 0x08,)) + _read(stream, 4))
        return b * 2**32 + low
    if byte & 0x04:
        h, low = unpack(">HL", bytes((byte ^ 0x04,)) + _read(stream, 5))
        return h * 2**32 + low
    if byte & 0x02:
        b, h, low = unpack(">BHL", bytes((byte ^ 0x02,)) + _read(stream, 6))
        return b * 2**48 + h * 2**32 + low
    if byte & 0x01:
        return unpack(">Q", bytes((byte ^ 0x01,)) + _read(stream, 7))[0]
    return None


def read_element_integer(stream: BinaryIO, size: int) -> int:
    if size == 0:
        return 0
    if size == 1:
        return unpack(">b", _read(stream, 1))[0]
    if size == 2:
        return unpack(">h", _read(stream, 2))[0]
    if size == 3:
        b, h = unpack(">bH", _read(stream, 3))
        return b * 2**16 + h
    if size == 4:
        return unpack(">l", _read(stream, 4))[0]
    if size == 5:
        b, low = unpack(">bL", _read(stream, 5))
        return b * 2**32 + low
    if size == 6:
        h, low = unpack(">hL", _read(stream, 6))
        return h * 2**32 + low
    if size == 7:
        b, h, low = unpack(">bHL", _read(stream, 7))
        return b * 2**48 + h * 2**32 + low
    if size == 8:
        return unpack(">q", _read(stream, 8))[0]
    raise SizeError(size)


def read_element_uinteger(stream: BinaryIO, size: int) -> int:
    if size == 0:
        return 0
    if size == 1:
        return unpack(">B", _read(stream, 1))[0]
    if size == 2:
        return unpack(">H", _read(stream, 2))[0]
    if size == 3:
        b, h = unpack(">BH", _read(stream, 3))
        return b * 2**16 + h
    if size == 4:
        return unpack(">L", _read(stream, 4))[0]
    if size == 5:
        b, low = unpack(">BL", _read(stream, 5))
        return b * 2**32 + low
    if size == 6:
        h, low = unpack(">HL", _read(stream, 6))
        return h * 2**32 + low
    if size == 7:
        b, h, low = unpack(">BHL", _read(stream, 7))
        return b * 2**48 + h * 2**32 + low
    if size == 8:
        return unpack(">Q", _read(stream, 8))[0]
    raise SizeError(size)


def read_element_float(stream: BinaryIO, size: int) -> float:
    if size == 0:
        return 0.0
    if size == 4:
        return unpack(">f", _read(stream, 4))[0]
    if size == 8:
        return unpack(">d", _read(stream, 8))[0]
    raise SizeError(size)


def read_element_string(stream: BinaryIO, size: int) -> str:
    return _read_text(stream, size, "ascii")


def read_element_unicode(stream: BinaryIO, size: int) -> str:
    return _read_text(stream, size, "utf-8")


def read_element_date(stream: BinaryIO, size: int) -> datetime:
    if size not in (0, 8):
        raise SizeError(size)
    nanoseconds = read_element_integer(stream, size)
    return datetime(2001, 1, 1, 0, 0, 0, 0, None) + timedelta(microseconds=nanoseconds // 1000)  # noqa: DTZ001


def read_element_binary(stream: BinaryIO, size: int) -> BytesIO:
    return BytesIO(_read(stream, size))
