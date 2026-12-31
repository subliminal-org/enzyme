import errno
import io
from struct import pack

import pytest
from test_elements import IDS, encode

from enzyme import MKV, MalformedMKVError
from enzyme.parsers import ebml

VIDEO = encode("TrackEntry", encode("TrackType", b"\1"), encode("Video", encode("PixelHeight", b"\x48")))
UNKNOWN = b"\x95"
UNKNOWN_SIZE = b"\x01" + b"\xff" * 7


@pytest.fixture(params=["memory", "disk"])
def load(request, tmp_path):
    def load(data, **kwargs):
        if request.param == "memory":
            return MKV(io.BytesIO(data), **kwargs)
        path = tmp_path / "test.mkv"
        path.write_bytes(data)
        with path.open("rb") as f:
            return MKV(f, **kwargs)

    return load


def seek(name, position):
    return encode("Seek", encode("SeekID", IDS[name].to_bytes(4)), encode("SeekPosition", position.to_bytes(8)))


def build(*parts):
    """Build a file from the name and the children of each part, with a SeekHead that points to them"""
    position = len(encode("SeekHead", *(seek(name, 0) for name, *_ in parts)))
    seeks, elements = [], []
    for name, *children in parts:
        seeks.append(seek(name, position))
        elements.append(encode(name, *children))
        position += len(elements[-1])
    return encode("Segment", encode("SeekHead", *seeks), *elements)


def nest(name, depth):
    data = b""
    for _ in range(depth):
        data = encode(name, data)
    return data


def test_undamaged(load):
    mkv = load(build(("Info", encode("Title", b"title")), ("Tracks", VIDEO)))
    assert mkv.info.title == "title"
    assert mkv.video_tracks[0].height == 72


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(encode("Segment", seek("Info", 0)), id="no SeekHead or Tracks"),
        pytest.param(encode("Segment", UNKNOWN + b"\x80"), id="unknown element only"),
        pytest.param(encode("Segment", encode("SeekHead", encode("Seek", encode("SeekPosition")))), id="no SeekID"),
        pytest.param(
            encode("Segment", encode("SeekHead", encode("Seek", encode("SeekID", b"\xec")))), id="no SeekPosition"
        ),
        pytest.param(encode("Segment", encode("SeekHead", seek("Tracks", 2**64 - 1))), id="position too large"),
        pytest.param(encode("Segment", encode("SeekHead", seek("Tracks", 2**63 - 100))), id="unreadable position"),
        pytest.param(encode("Segment", encode("SeekHead", seek("Tracks", 0))), id="no Tracks"),
        pytest.param(build(("Tracks", encode("TrackEntry"))), id="no TrackType"),
        pytest.param(build(("Tracks", encode("TrackEntry", encode("TrackType", b"\1")))), id="no Video"),
        pytest.param(build(("Tracks", encode("TrackEntry", encode("TrackType", b"\2")))), id="no Audio"),
        pytest.param(build(("Tracks", VIDEO))[:-1], id="truncated"),
        pytest.param(
            build(("Tracks", encode("TrackEntry", encode("TrackType", b"\1"), encode("Video", *[b"\xba\x81\1"] * 2)))),
            id="two PixelHeight",
        ),
        pytest.param(build(("Tracks", nest("TrackEntry", 2000))), id="too many levels"),
    ],
)
def test_malformed(load, data):
    with pytest.raises(MalformedMKVError):
        load(data)


@pytest.mark.parametrize(
    "part",
    [
        pytest.param(("Info", encode("Duration", b"\x7f\xc0\0\0")), id="duration is not a number"),
        pytest.param(("Info", encode("Duration", pack(">d", 1e300))), id="duration too large"),
        pytest.param(("Info", encode("Title"), encode("Title")), id="two Title"),
        pytest.param(("Chapters", encode("EditionEntry", encode("ChapterAtom"))), id="no ChapterTimeStart"),
        pytest.param(("Tags", nest("Tag", 2000)), id="too many levels"),
    ],
)
def test_damaged_part_is_skipped(load, caplog, part):
    mkv = load(build(part, ("Tracks", VIDEO)))
    assert (mkv.info, mkv.chapters, mkv.tags) == (None, [], [])
    assert mkv.to_dict()["info"] is None
    assert mkv.video_tracks[0].height == 72
    assert f"Skipping damaged {part[0]}" in caplog.text


@pytest.mark.parametrize("name", ["Info", "Chapters", "Tags"])
@pytest.mark.parametrize("target", ["tracks", "zeros", "invalid size", "past the end", "too large"])
def test_wrong_position(load, name, target):
    start = len(encode("SeekHead", seek(name, 0), seek("Tracks", 0)))
    tracks = encode("Tracks", VIDEO)
    zeros = start + len(tracks)
    position = {
        "tracks": start,
        "zeros": zeros,
        "invalid size": zeros + 20,
        "past the end": 10**6,
        "too large": 2**64 - 1,
    }[target]
    seek_head = encode("SeekHead", seek(name, position), seek("Tracks", start))
    mkv = load(encode("Segment", seek_head, tracks, bytes(20), b"\xd7\x89", bytes(9)))
    assert mkv.info is None
    assert mkv.video_tracks[0].height == 72


def test_partial_download(samples):
    data = (samples / "test5.mkv").read_bytes()
    mkv = MKV(io.BytesIO(data[: len(data) // 2]))
    assert (len(mkv.video_tracks), len(mkv.audio_tracks), len(mkv.subtitle_tracks)) == (1, 2, 8)
    assert mkv.tags == []


def test_unknown_element_in_seekhead(load):
    unknown = encode("Seek", encode("SeekID", UNKNOWN), encode("SeekPosition"))
    assert load(encode("Segment", encode("SeekHead", unknown))).video_tracks == []


def test_unexpected_elements(load):
    void = encode("ChapterTimeStart", b"\1")
    mkv = load(
        void
        + UNKNOWN
        + b"\x80"
        + encode("Tags")
        + build(
            ("Tracks", void, VIDEO),
            ("Chapters", void, encode("EditionEntry", void, encode("ChapterAtom", void))),
            ("Tags", void, encode("Tag")),
        )
    )
    assert (len(mkv.video_tracks), len(mkv.chapters), len(mkv.tags)) == (1, 1, 1)
    assert load(encode("Segment", encode("SeekHead", void))).video_tracks == []


def test_seekhead_that_points_to_itself(load):
    assert load(encode("Segment", encode("SeekHead", seek("SeekHead", 0)))).tags == []


def test_damaged_tracks_in_second_seekhead(load):
    start = len(encode("SeekHead", seek("SeekHead", 0)))
    data = encode("Segment", encode("SeekHead", seek("SeekHead", start)), encode("SeekHead", seek("Tracks", 0)))
    with pytest.raises(MalformedMKVError, match="No Tracks found"):
        load(data)


def test_damaged_second_seekhead(load, caplog):
    mkv = load(build(("Tracks", VIDEO), ("SeekHead", encode("Seek", encode("SeekPosition")))))
    assert mkv.video_tracks[0].height == 72
    assert "Skipping damaged SeekHead" in caplog.text


def test_chapters_without_edition(load):
    assert load(build(("Chapters",))).chapters == []


def test_invalid_text(load):
    info = load(build(("Info", encode("Title", b"caf\xe9 1")))).info
    assert info.title == "caf\ufffd 1"
    track = encode("TrackEntry", encode("TrackType", b"\x11"), encode("CodecID", b"S\xe9"))
    assert load(build(("Tracks", track))).subtitle_tracks[0].codec_id == "S\ufffd"


class Stream(io.BytesIO):
    """A file on a file system that limits the size of the files, such as ext4"""

    def __init__(self, data, code=errno.EINVAL):
        super().__init__(data)
        self.code = code

    def seek(self, offset, whence=io.SEEK_SET):
        if offset > 2**40:
            raise OSError(self.code, "error")
        return super().seek(offset, whence)

    def read(self, size=-1):
        if size > 2**40:
            raise MemoryError
        return super().read(size)


def test_live_recording():
    data = build(("Tracks", VIDEO))
    size = data.index(IDS["SeekHead"].to_bytes(4))
    mkv = MKV(Stream(IDS["Segment"].to_bytes(4) + UNKNOWN_SIZE + data[size:]))
    assert mkv.video_tracks[0].height == 72


@pytest.mark.parametrize("element", [UNKNOWN, IDS["Tags"].to_bytes(4), b"\xec"])
def test_element_too_large(element):
    with pytest.raises(MalformedMKVError, match="No Segment found"):
        MKV(Stream(element + UNKNOWN_SIZE))


def test_element_larger_than_memory():
    mkv = MKV(Stream(build(("Info", b"\xec" + UNKNOWN_SIZE), ("Tracks", VIDEO))))
    assert mkv.info is None
    assert mkv.video_tracks[0].height == 72


@pytest.mark.parametrize("kwargs", [{"max_level": 0}, {"ignore_element_names": ["Tags"]}])
def test_parse_element_too_large(kwargs):
    stream = Stream(IDS["Tags"].to_bytes(4) + UNKNOWN_SIZE)
    assert ebml.parse(stream, ebml.get_matroska_specs(), **kwargs) == []


def test_input_error():
    data = encode("Segment", encode("SeekHead", seek("Tags", 2**50)))
    with pytest.raises(OSError, match="error"):
        MKV(Stream(data, errno.EIO))
