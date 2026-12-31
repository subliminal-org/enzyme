import io
import logging

import pytest
from test_damaged import UNKNOWN, VIDEO, build, seek
from test_elements import IDS, complete, encode
from test_layout import INFO, TRACKS, add_crc, load

from enzyme import MKV, MalformedMKVError
from enzyme.parsers import ebml

LARGE_VOID = encode("Void", bytes(10_000))


class Stream(io.BytesIO):
    def read(self, size=-1):
        assert 0 <= size < 10_000
        return super().read(size)


def overlap(name, count, shared):
    """Build elements that all end with the same data: each one starts with a Void that covers the next ones"""
    header = len(encode(name)) + len(encode("Void"))
    position = len(encode("SeekHead", seek("Tracks", 0), *[seek(name, 0)] * count))
    headers, seeks = b"", []
    for i in range(count):
        rest = (count - i - 1) * header
        void = encode("Void", bytes(rest))
        headers += encode(name, void, shared)[: len(encode(name)) + len(encode("Void"))]
        seeks.append(seek(name, position + i * header))
    tracks = seek("Tracks", position + len(headers) + len(shared))
    return encode("Segment", encode("SeekHead", tracks, *seeks), headers, shared, TRACKS)


def test_overlapping_elements(monkeypatch):
    data = overlap("Tags", 50, encode("Tag") * 100)
    assert len(MKV(io.BytesIO(data)).tags) == 5000
    monkeypatch.setattr("enzyme.mkv.MAX_ELEMENTS", 1000)
    mkv = MKV(io.BytesIO(data))
    assert 0 < len(mkv.tags) < 1000
    assert len(mkv.video_tracks) == 1


def test_too_many_elements(monkeypatch, caplog):
    monkeypatch.setattr("enzyme.mkv.MAX_ELEMENTS", 1000)
    mkv = load(TRACKS, encode("Tags", encode("Tag") * 1000))
    assert (len(mkv.video_tracks), mkv.tags) == (1, [])
    assert "Too many elements" in caplog.text
    with pytest.raises(MalformedMKVError, match="Too many elements"):
        load(encode("Tracks", VIDEO, encode("TrackEntry") * 1000))


@pytest.mark.parametrize("filler", [UNKNOWN + b"\x80", encode("Void"), encode("Tags")])
def test_too_many_elements_outside_of_the_segment(monkeypatch, filler):
    monkeypatch.setattr("enzyme.mkv.MAX_ELEMENTS", 1000)
    with pytest.raises(MalformedMKVError, match="Too many elements"):
        MKV(io.BytesIO(filler * 1000 + encode("Segment", TRACKS)))


def test_too_much_data(monkeypatch, caplog):
    monkeypatch.setattr("enzyme.mkv.MAX_DATA_SIZE", 1000)
    mkv = load(complete("Info", encode("Title", b"a" * 1001)), TRACKS)
    assert (len(mkv.video_tracks), mkv.info) == (1, None)
    assert "Too much data" in caplog.text


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(LARGE_VOID + encode("Segment", INFO, TRACKS), id="before the Segment"),
        pytest.param(encode("Segment", LARGE_VOID, INFO, TRACKS), id="in the Segment"),
        pytest.param(encode("Segment", INFO, encode("Tracks", LARGE_VOID, VIDEO)), id="in Tracks"),
        pytest.param(build(("Info", LARGE_VOID, encode("Title", b"title")), ("Tracks", VIDEO)), id="with a SeekHead"),
    ],
)
def test_ignored_data_is_not_read(data):
    mkv = MKV(Stream(data))
    assert mkv.info.title == "title"
    assert len(mkv.video_tracks) == 1


def test_large_codec_private():
    subtitle = complete("TrackEntry", encode("CodecPrivate", bytes(10_000)))
    mkv = MKV(Stream(encode("Segment", encode("Tracks", subtitle, VIDEO))))
    assert (len(mkv.video_tracks), len(mkv.subtitle_tracks)) == (1, 1)


def test_wrong_position_does_not_read_the_data():
    start = len(encode("SeekHead", seek("Info", 0), seek("Tracks", 0)))
    seek_head = encode("SeekHead", seek("Info", start), seek("Tracks", start + len(LARGE_VOID)))
    with pytest.raises(MalformedMKVError, match="No Info found"):
        MKV(Stream(encode("Segment", seek_head, LARGE_VOID, TRACKS)))


@pytest.mark.parametrize("ignored", [{"ignore_element_names": ["Void"]}, {"ignore_element_types": [ebml.BINARY]}])
def test_parse_does_not_read_ignored_data(ignored):
    elements = ebml.parse(Stream(LARGE_VOID + INFO), ebml.get_matroska_specs(), **ignored)
    assert [e.name for e in elements] == ["Info"]


def test_crc_limit_is_for_the_whole_file(monkeypatch, caplog):
    tags = add_crc("Tags", encode("Tag"), 1)
    monkeypatch.setattr("enzyme.mkv.MAX_CRC_SIZE", len(VIDEO) + 2 * (len(tags) - len(encode("Tags"))))
    assert len(load(TRACKS, *[tags] * 3).tags) == 3
    assert caplog.text.count("doesn't match its CRC-32") == 2


def test_crc_larger_than_its_element():
    crc = IDS["CRC-32"].to_bytes() + (1 << 56 | 10_000).to_bytes(8)
    info = encode("Info", crc)
    with pytest.raises(MalformedMKVError, match="past the end"):
        MKV(Stream(encode("Segment", info, TRACKS, bytes(10_000))))


def test_unknown_elements_are_not_in_the_logs(caplog):
    with caplog.at_level(logging.INFO):
        assert load(UNKNOWN + b"\x80", TRACKS).video_tracks
    assert "is not in the specs" not in caplog.text


def test_repr_escapes_the_text_of_the_file():
    text = b"\x1b[31m\nfake"
    language, codec = encode("Language", text), encode("CodecID", text)
    tracks = [
        complete("TrackEntry", encode("TrackType", type), language, codec, *children)
        for type, children in ((b"\1", [complete("Video")]), (b"\2", [encode("Audio")]), (b"\x11", []))
    ]
    tag = encode("SimpleTag", encode("TagName", text), encode("TagLanguage", text), encode("TagString", text))
    mkv = load(encode("Tags", encode("Tag", tag)), encode("Tracks", *tracks))
    assert (len(mkv.video_tracks), len(mkv.audio_tracks), len(mkv.subtitle_tracks)) == (1, 1, 1)
    assert (repr(mkv) + repr(mkv.tags)).isprintable()
