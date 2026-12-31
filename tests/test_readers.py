from datetime import datetime
from io import BytesIO
from struct import pack

import pytest

from enzyme.exceptions import ReadError, SizeError
from enzyme.parsers.ebml import readers


@pytest.mark.parametrize("data", ["80", "4001", "200001", "10000001"])
def test_read_element_id(data):
    assert readers.read_element_id(BytesIO(bytes.fromhex(data))) == int(data, 16)


def test_read_element_id_invalid():
    assert readers.read_element_id(BytesIO(b"\x08")) is None


@pytest.mark.parametrize("length", range(1, 9))
def test_read_element_size(length):
    size = int.from_bytes(range(1, length + 1), "big") % (1 << 7 * length)
    data = (size | 1 << 7 * length).to_bytes(length, "big")
    assert readers.read_element_size(BytesIO(data)) == size


def test_read_element_size_invalid():
    assert readers.read_element_size(BytesIO(b"\x00")) is None


@pytest.mark.parametrize("size", range(9))
def test_read_element_integer(size):
    for data in (bytes(range(1, size + 1)), bytes(range(0xF0, 0xF0 + size))):
        assert readers.read_element_integer(BytesIO(data), size) == int.from_bytes(data, "big", signed=True)


@pytest.mark.parametrize("size", range(9))
def test_read_element_uinteger(size):
    data = bytes(range(0xF0, 0xF0 + size))
    assert readers.read_element_uinteger(BytesIO(data), size) == int.from_bytes(data, "big")


@pytest.mark.parametrize(("size", "code"), [(4, ">f"), (8, ">d")])
def test_read_element_float(size, code):
    assert readers.read_element_float(BytesIO(pack(code, -1.5)), size) == -1.5


@pytest.mark.parametrize("data", [b"abc", b"abc\0\0", b"abc\0old", b"abc\0\xe9"])
@pytest.mark.parametrize("reader", [readers.read_element_string, readers.read_element_unicode])
def test_read_text_up_to_a_null_byte(reader, data):
    stream = BytesIO(data + b"next")
    assert reader(stream, len(data)) == "abc"
    assert stream.read() == b"next"


def test_read_empty_element():
    assert readers.read_element_float(BytesIO(), 0) == 0
    assert readers.read_element_date(BytesIO(), 0) == datetime(2001, 1, 1)


def test_read_element_date():
    assert readers.read_element_date(BytesIO(pack(">q", 86400 * 10**9)), 8) == datetime(2001, 1, 2)


@pytest.mark.parametrize(
    "reader",
    [
        readers.read_element_integer,
        readers.read_element_uinteger,
        readers.read_element_float,
        readers.read_element_date,
    ],
)
def test_size_error(reader):
    with pytest.raises(SizeError):
        reader(BytesIO(bytes(9)), 9)


def test_read_error():
    with pytest.raises(ReadError, match=r"Less than 4 bytes read \(2\)"):
        readers.read_element_uinteger(BytesIO(bytes(2)), 4)
