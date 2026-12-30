import errno
import io

import pytest
from test_elements import IDS, encode

from enzyme import MKV, MalformedMKVError

VIDEO = encode("TrackEntry", encode("TrackType", b"\1"), encode("Video", encode("PixelHeight", b"\x48")))


def seek(name, position):
    element_id = IDS[name].to_bytes(4)
    return encode("Seek", encode("SeekID", element_id), encode("SeekPosition", position.to_bytes(8)))


def build(**elements):
    """Build a file with the given children of the Segment, and a SeekHead that points to them"""
    parts = {name: encode(name, *children) for name, children in elements.items()}
    position = len(encode("SeekHead", *(seek(name, 0) for name in parts)))
    seeks = []
    for name, part in parts.items():
        seeks.append(seek(name, position))
        position += len(part)
    return encode("Segment", encode("SeekHead", *seeks), *parts.values())


def nest(name, depth):
    data = b""
    for _ in range(depth):
        data = encode(name, data)
    return data


def load(data, **kwargs):
    return MKV(io.BytesIO(data), **kwargs)


def test_undamaged():
    mkv = load(build(Info=[encode("Title", b"title")], Tracks=[VIDEO]))
    assert mkv.info.title == "title"
    assert mkv.video_tracks[0].height == 72


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(encode("Segment", seek("Info", 0)), id="no SeekHead"),
        pytest.param(encode("Segment", b"\x95\x80"), id="unknown element in place of the SeekHead"),
        pytest.param(
            encode("Segment", encode("SeekHead", encode("Seek", encode("SeekPosition", b"\0")))), id="no SeekID"
        ),
        pytest.param(
            encode("Segment", encode("SeekHead", encode("Seek", encode("SeekID", b"\xec")))), id="no SeekPosition"
        ),
        pytest.param(encode("Segment", encode("SeekHead", seek("Tracks", 2**64 - 1))), id="position too large"),
        pytest.param(encode("Segment", encode("SeekHead", seek("Tracks", 0))), id="no Tracks"),
        pytest.param(build(Tracks=[encode("TrackEntry")]), id="no TrackType"),
        pytest.param(build(Tracks=[encode("TrackEntry", encode("TrackType", b"\1"))]), id="no Video"),
        pytest.param(build(Tracks=[encode("TrackEntry", encode("TrackType", b"\2"))]), id="no Audio"),
        pytest.param(build(Tracks=[VIDEO])[:-1], id="truncated"),
        pytest.param(
            build(Tracks=[encode("TrackEntry", encode("TrackType", b"\1"), encode("Video", *[b"\xba\x81\1"] * 2))]),
            id="two PixelHeight",
        ),
        pytest.param(build(Info=[encode("Duration", b"\x7f\xc0\0\0")]), id="duration is not a number"),
        pytest.param(build(Info=[encode("Duration", b"\x7f\x80\0\0")]), id="infinite duration"),
        pytest.param(build(Chapters=[encode("EditionEntry", encode("ChapterAtom"))]), id="no ChapterTimeStart"),
        pytest.param(build(Tags=[nest("Tag", 2000)]), id="too many levels"),
    ],
)
def test_malformed(data):
    with pytest.raises(MalformedMKVError):
        load(data)


@pytest.mark.parametrize("name", ["Info", "Chapters", "Tags"])
def test_wrong_position(name):
    tracks = encode("Tracks", VIDEO)
    size = len(encode("SeekHead", seek(name, 0), seek("Tracks", 0)))
    mkv = load(encode("Segment", encode("SeekHead", seek(name, size), seek("Tracks", size)), tracks))
    assert mkv.info is None
    assert mkv.to_dict()["info"] is None
    assert mkv.video_tracks[0].height == 72


def test_unknown_element_in_seekhead():
    unknown = encode("Seek", encode("SeekID", b"\x95"), encode("SeekPosition", b"\0"))
    assert load(encode("Segment", encode("SeekHead", unknown))).video_tracks == []


def test_seekhead_that_points_to_itself():
    assert load(encode("Segment", encode("SeekHead", seek("SeekHead", 0))), recurse_seek_head=True).tags == []


def test_chapters_without_edition():
    assert load(build(Chapters=[])).chapters == []


def test_invalid_text():
    assert load(build(Info=[encode("Title", b"caf\xe9 1")])).info.title == "caf\ufffd 1"


class Stream(io.BytesIO):
    def __init__(self, data, error):
        super().__init__(data)
        self.error = error

    def seek(self, offset, whence=io.SEEK_SET):
        if offset > 2**40:
            raise self.error
        return super().seek(offset, whence)

    def read(self, size=-1):
        if size > 2**40:
            raise MemoryError
        return super().read(size)


@pytest.mark.parametrize(("code", "expected"), [(errno.EINVAL, MalformedMKVError), (errno.EIO, OSError)])
def test_seek_error(code, expected):
    data = encode("Segment", encode("SeekHead", seek("Tracks", 2**50)))
    with pytest.raises(expected):
        MKV(Stream(data, OSError(code, "error")))


def test_element_larger_than_memory():
    with pytest.raises(MalformedMKVError, match="Cannot read"):
        MKV(Stream(build(Info=[b"\xec\x01\xf0\0\0\0\0\0\0"]), OSError()))
