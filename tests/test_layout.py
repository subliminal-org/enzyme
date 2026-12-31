import io
import zlib

import pytest
from test_damaged import UNKNOWN, VIDEO, build, seek
from test_elements import encode

from enzyme import MKV, MalformedMKVError

INFO = encode("Info", encode("Title", b"title"))
TRACKS = encode("Tracks", VIDEO)
CLUSTER = encode("Cluster")
CRC = encode("CRC-32", bytes(4))
VOID = encode("Void", bytes(100))


def load(*children):
    return MKV(io.BytesIO(encode("Segment", *children)))


@pytest.mark.parametrize(
    "children",
    [
        pytest.param((INFO, TRACKS, CLUSTER), id="Cluster"),
        pytest.param((INFO, TRACKS), id="no Cluster"),
        pytest.param((CRC, VOID, INFO, UNKNOWN + b"\x81\0", TRACKS, CLUSTER), id="other elements"),
        pytest.param((b"\n" * 134, INFO, TRACKS, CLUSTER), id="junk"),
        pytest.param((encode("SeekHead", encode("Seek")), INFO, TRACKS), id="damaged SeekHead"),
    ],
)
def test_no_seekhead(children):
    mkv = load(*children)
    assert mkv.info.title == "title"
    assert len(mkv.video_tracks) == 1


@pytest.mark.parametrize(
    "before", [pytest.param(CRC, id="CRC-32"), pytest.param(VOID, id="Void"), pytest.param(INFO, id="Info")]
)
def test_elements_before_the_seekhead(before):
    start = len(before) + len(encode("SeekHead", seek("Info", 0), seek("Tracks", 0)))
    info = 0 if before == INFO else start
    seek_head = encode("SeekHead", seek("Info", info), seek("Tracks", start + len(INFO)))
    mkv = load(before, seek_head, INFO, TRACKS)
    assert mkv.info.title == "title"
    assert len(mkv.video_tracks) == 1


def test_second_seekhead():
    start = len(encode("SeekHead", seek("SeekHead", 0)))
    second = start + len(CLUSTER) + len(TRACKS)
    mkv = load(
        encode("SeekHead", seek("SeekHead", second)),
        CLUSTER,
        TRACKS,
        encode("SeekHead", seek("Tracks", start + len(CLUSTER))),
    )
    assert len(mkv.video_tracks) == 1


@pytest.mark.parametrize(
    "end",
    [
        pytest.param(CLUSTER, id="Cluster"),
        pytest.param(encode("Segment"), id="Segment"),
        pytest.param(bytes(5000), id="too much junk"),
    ],
)
def test_elements_past_the_end(end):
    with pytest.raises(MalformedMKVError, match="No SeekHead or Tracks found"):
        load(INFO, end, TRACKS)


def test_to_dict():
    targets = encode("Targets", encode("TagTrackUID", b"\1"))
    tag = encode("Tag", targets, encode("SimpleTag", encode("TagName", b"COVER"), encode("TagBinary", b"\2")))
    chapter = encode("ChapterAtom", encode("ChapterTimeStart", b"\0"))
    mkv = MKV(io.BytesIO(build(("Tracks", VIDEO), ("Tags", tag), ("Chapters", encode("EditionEntry", chapter)))))
    data = mkv.to_dict()
    assert data["info"] is None
    assert data["video_tracks"][0]["crop"] == {"top": 0, "bottom": 0, "left": 0, "right": 0}
    assert data["chapters"][0]["end"] is None
    assert data["tags"][0]["targets"]["track_uids"] == [1]
    assert data["tags"][0]["simpletags"][0]["binary"] == b"\2"
    data["video_tracks"][0]["crop"]["top"] = 8
    data["tags"][0]["targets"]["track_uids"].clear()
    assert mkv.video_tracks[0].crop["top"] == 0
    assert mkv.tags[0].targets.track_uids == [1]


CHAPTERS = encode("Chapters", encode("EditionEntry", encode("ChapterAtom", encode("ChapterTimeStart", b"\0"))))
OTHER_INFO = encode("Info", encode("Title", b"other"))
TAGS = encode("Tags", encode("Tag"))
AUDIO = encode("TrackEntry", encode("TrackType", b"\2"))


def test_repeated_elements():
    mkv = load(INFO, TRACKS, CHAPTERS, TAGS, OTHER_INFO, TRACKS, CHAPTERS, TAGS, CLUSTER)
    assert mkv.info.title == "title"
    assert (len(mkv.video_tracks), len(mkv.chapters), len(mkv.tags)) == (1, 1, 2)


def test_repeated_elements_in_the_seekhead():
    parts = (
        ("Info", encode("Title", b"title")),
        ("Tracks", VIDEO),
        ("Info", encode("Title", b"other")),
        ("Tracks", VIDEO),
    )
    mkv = MKV(io.BytesIO(build(*parts)))
    assert mkv.info.title == "title"
    assert len(mkv.video_tracks) == 1


def test_first_copy_damaged():
    mkv = load(encode("Info", encode("Title"), encode("Title")), encode("Tracks", VIDEO, AUDIO), INFO, TRACKS, CLUSTER)
    assert mkv.info.title == "title"
    assert (len(mkv.video_tracks), len(mkv.audio_tracks)) == (1, 0)


def test_every_copy_damaged():
    with pytest.raises(MalformedMKVError, match="Damaged Tracks element"):
        load(INFO, encode("Tracks", VIDEO, AUDIO), encode("Tracks", AUDIO), CLUSTER)


def add_crc(name, data, crc=0):
    return encode(name, encode("CRC-32", (zlib.crc32(data) ^ crc).to_bytes(4, "little")), data)


def test_crc(caplog):
    title = encode("Title", b"title")
    assert load(add_crc("Info", title), add_crc("Tracks", VIDEO)).info.title == "title"
    assert caplog.text == ""
    mkv = load(add_crc("Info", title, 1), add_crc("Tracks", VIDEO, 1))
    assert mkv.info.title == "title"
    assert len(mkv.video_tracks) == 1
    assert "The Info element at position 12 doesn't match its CRC-32" in caplog.text
    assert "The Tracks element" in caplog.text


def test_crc_of_an_element_too_large(monkeypatch, caplog):
    monkeypatch.setattr("enzyme.mkv.MAX_CRC_SIZE", 20)
    assert load(add_crc("Tracks", VIDEO, 1)).video_tracks
    assert caplog.text == ""


def test_crc_past_the_end_of_the_element():
    class Stream(io.BytesIO):
        def read(self, size=-1):
            assert size >= 0
            return super().read(size)

    info = encode("Info")[:-1] + b"\2" + CRC
    assert MKV(Stream(encode("Segment", info, TRACKS))).video_tracks


@pytest.mark.parametrize("number", range(1, 9))
def test_crc_of_the_samples(samples, caplog, number):
    with (samples / f"test{number}.mkv").open("rb") as stream:
        MKV(stream)
    assert "CRC-32" not in caplog.text
