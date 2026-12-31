import errno
import io
from struct import pack

import pytest
from test_elements import IDS, MANDATORY, complete, encode

from enzyme import MKV, MalformedMKVError
from enzyme.parsers import ebml

VIDEO = complete("TrackEntry", encode("TrackType", b"\1"), complete("Video"))
START = encode("ChapterTimeStart", b"\0")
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
        elements.append(complete(name, *children))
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


def track(*children):
    return build(("Tracks", complete("TrackEntry", *children)))


def without(name, child):
    """Encode an element without one of its mandatory children"""
    return encode(name, *(encode(n, data) for n, data in MANDATORY[name].items() if n != child))


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(encode("Segment", seek("Info", 0)), id="no SeekHead or Tracks"),
        pytest.param(encode("Segment", UNKNOWN + b"\x80"), id="unknown element only"),
        pytest.param(encode("Segment", encode("SeekHead", seek("Tracks", 2**64 - 1))), id="position too large"),
        pytest.param(encode("Segment", encode("SeekHead", seek("Tracks", 2**63 - 100))), id="unreadable position"),
        pytest.param(build(("Tracks", VIDEO))[:-1], id="truncated"),
        pytest.param(build(("Tracks", nest("TrackEntry", 2000))), id="too many levels"),
    ],
)
def test_unreadable_tracks(load, data):
    with pytest.raises(MalformedMKVError):
        load(data)


@pytest.mark.parametrize(
    "seek_head",
    [
        pytest.param(encode("Seek", encode("SeekPosition", b"\1")), id="no SeekID"),
        pytest.param(encode("Seek", encode("SeekID", b"\xec")), id="no SeekPosition"),
        pytest.param(encode("Seek", encode("SeekID"), encode("SeekPosition", b"\1")), id="empty SeekID"),
        pytest.param(encode("Seek", encode("SeekID", b"\0"), encode("SeekPosition", b"\1")), id="invalid SeekID"),
        pytest.param(seek("Tracks", 0), id="wrong element"),
        pytest.param(seek("Tags", 0), id="wrong element, not Tracks"),
    ],
)
def test_malformed_seekhead(load, seek_head):
    with pytest.raises(MalformedMKVError):
        load(encode("Segment", encode("SeekHead", seek_head), encode("Tracks", VIDEO)))


@pytest.mark.parametrize(
    ("part", "message"),
    [
        pytest.param(("Info", encode("Duration", b"\x7f\xc0\0\0")), "Invalid value for Duration", id="Duration NaN"),
        pytest.param(("Info", encode("Duration", pack(">d", 1e300))), "Invalid duration", id="large Duration"),
        pytest.param(("Info", encode("Title", b"a") * 2), "More than 1 child with key Title", id="two Title"),
        pytest.param(("Info", encode("Title", b"caf\xe9")), "Invalid text", id="invalid UTF-8"),
        pytest.param(("Info", encode("TimestampScale", b"\0")), "TimestampScale: 0", id="TimestampScale 0"),
        pytest.param(("Info", encode("Title", b"abc")[:-1]), "past the end", id="element past the end of its parent"),
        pytest.param(("Info", UNKNOWN + b"\x81"), "past the end", id="unknown element past the end of its parent"),
        pytest.param(("Chapters", encode("EditionEntry", encode("ChapterAtom"))), "ChapterTimeStart", id="no start"),
        pytest.param(
            ("Chapters", encode("EditionEntry", encode("ChapterAtom", START, encode("ChapterDisplay")))),
            "ChapString",
            id="no ChapString",
        ),
        pytest.param(("Tags", encode("Tag", encode("SimpleTag"))), "TagName", id="no TagName"),
        pytest.param(("Tags", encode("Tag", encode("Targets") * 2)), "Targets", id="two Targets"),
        pytest.param(
            ("Tags", encode("Tag"), encode("Tag", complete("SimpleTag", encode("TagLanguage", b"fre") * 2))),
            "TagLanguage",
            id="two TagLanguage",
        ),
    ],
)
def test_malformed(load, part, message):
    with pytest.raises(MalformedMKVError, match=message):
        load(build(part, ("Tracks", VIDEO)))


@pytest.mark.parametrize("name", MANDATORY["Info"])
def test_missing_in_info(load, name):
    with pytest.raises(MalformedMKVError, match=name):
        load(encode("Segment", without("Info", name), encode("Tracks", VIDEO)))


@pytest.mark.parametrize("name", MANDATORY["TrackEntry"])
def test_missing_in_track(load, name):
    with pytest.raises(MalformedMKVError, match=name):
        load(build(("Tracks", without("TrackEntry", name))))


@pytest.mark.parametrize("name", MANDATORY["Video"])
def test_missing_in_video(load, name):
    with pytest.raises(MalformedMKVError, match=name):
        load(track(encode("TrackType", b"\1"), without("Video", name)))


@pytest.mark.parametrize(
    "children",
    [
        pytest.param(encode("TrackNumber", b"\0"), id="TrackNumber 0"),
        pytest.param(encode("TrackNumber"), id="empty TrackNumber"),
        pytest.param(encode("DefaultDuration", b"\0"), id="DefaultDuration 0"),
        pytest.param(encode("FlagForced", b"\2"), id="flag that is not 0 or 1"),
        pytest.param(encode("Language", b"fre") * 2, id="two Language"),
        pytest.param(encode("CodecID", b"S\xe9"), id="invalid ASCII"),
        pytest.param(encode("TrackType", b"\1") + complete("Video") * 2, id="two Video"),
        pytest.param(encode("TrackType", b"\2") + encode("Audio", encode("SamplingFrequency", bytes(4))), id="0 Hz"),
    ],
)
def test_malformed_tracks(load, children):
    with pytest.raises(MalformedMKVError, match="Damaged Tracks element"):
        load(track(children))


def test_unreadable_part_is_skipped(load, caplog):
    mkv = load(build(("Tracks", VIDEO), ("Tags", nest("Tag", 2000))))
    assert (len(mkv.video_tracks), mkv.tags) == (1, [])
    assert "Skipping unreadable Tags" in caplog.text


@pytest.mark.parametrize("name", ["Title", "MuxingApp"])
def test_truncated_info(load, name):
    data = build(("Tracks", VIDEO), ("Info", encode(name, b"a text that is not complete")))
    mkv = load(data[:-5])
    assert (len(mkv.video_tracks), mkv.info) == (1, None)
    assert mkv.to_dict()["info"] is None


def test_truncated_binary(load):
    tag = encode("Tag", complete("SimpleTag", encode("TagBinary", bytes(100))))
    assert load(build(("Tracks", VIDEO), ("Tags", tag))[:-5]).tags == []


def test_interrupted_mkvmerge(load):
    assert load(build(("Info", encode("Duration", bytes(8))), ("Tracks", VIDEO))).info.duration is None


@pytest.mark.parametrize("name", ["Info", "Chapters", "Tags"])
@pytest.mark.parametrize("target", ["zeros", "past the end", "too large"])
def test_position_without_data(load, name, target):
    start = len(encode("SeekHead", seek(name, 0), seek("Tracks", 0)))
    tracks = encode("Tracks", VIDEO)
    position = {"zeros": start + len(tracks), "past the end": 10**6, "too large": 2**64 - 1}[target]
    seek_head = encode("SeekHead", seek(name, position), seek("Tracks", start))
    mkv = load(encode("Segment", seek_head, tracks, bytes(20)))
    assert (mkv.info, mkv.chapters, mkv.tags) == (None, [], [])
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


def test_unreadable_second_seekhead(load, caplog):
    start = len(encode("SeekHead", seek("Tracks", 0), seek("SeekHead", 0)))
    seek_head = encode("SeekHead", seek("Tracks", start), seek("SeekHead", 10**6))
    assert load(encode("Segment", seek_head, encode("Tracks", VIDEO))).video_tracks[0].height == 72
    assert "Skipping unreadable SeekHead" in caplog.text


def test_chapters_without_edition(load):
    assert load(build(("Chapters",))).chapters == []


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
    info = IDS["Info"].to_bytes(4) + UNKNOWN_SIZE + b"\xec\x01" + (2**55).to_bytes(7)
    mkv = MKV(Stream(encode("Segment", encode("Tracks", VIDEO), info)))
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
