import io
import json
from dataclasses import fields
from datetime import timedelta
from importlib import resources
from struct import pack
from xml.etree import ElementTree

import pytest

from enzyme.mkv import (
    MKV,
    AudioTrack,
    Chapter,
    Colour,
    MasteringMetadata,
    SimpleTag,
    SubtitleTrack,
    Tag,
    TransferCharacteristics,
    VideoTrack,
)
from enzyme.parsers import ebml

SPECS = ebml.get_matroska_specs()
IDS = {spec.name: element_id for element_id, spec in SPECS.items()}


def encode(name, *children):
    data = b"".join(children)
    element_id = IDS[name]
    return element_id.to_bytes((element_id.bit_length() + 7) // 8) + (1 << 56 | len(data)).to_bytes(8) + data


def parse(*args):
    return ebml.parse_element(io.BytesIO(encode(*args)), SPECS, load_children=True)


def test_missing_mandatory_element():
    element = parse("Video")
    assert "StereoMode" not in element
    assert element.get("StereoMode") == 0
    assert element.get("StereoMode", 5) == 5


@pytest.mark.parametrize("name", ["PixelWidth", "AspectRatioType"])
def test_missing_element_without_applicable_default(name):
    assert parse("Video").get(name) is None


@pytest.mark.parametrize(
    ("parent", "name", "expected"),
    [("TrackEntry", "Language", "eng"), ("Video", "AspectRatioType", 0), ("Audio", "SamplingFrequency", 8000.0)],
)
def test_empty_element(parent, name, expected):
    assert parse(parent, encode(name)).get(name) == expected


def test_tracks():
    video = VideoTrack.fromelement(parse("TrackEntry", encode("Video")))
    assert (video.enabled, video.default, video.forced, video.lacing) == (True, True, False, True)
    assert (video.interlaced, video.stereo_mode, video.display_unit) == (False, 0, 0)
    audio = AudioTrack.fromelement(parse("TrackEntry", encode("Audio")))
    assert (audio.sampling_frequency, audio.channels) == (8000.0, 1)


@pytest.mark.parametrize(("value", "expected"), [(0, False), (1, True), (2, False)])
def test_interlaced(value, expected):
    video = encode("Video", encode("FlagInterlaced", bytes([value])))
    assert VideoTrack.fromelement(parse("TrackEntry", video)).interlaced is expected


FLAGS = {
    "FlagHearingImpaired": "hearing_impaired",
    "FlagVisualImpaired": "visual_impaired",
    "FlagTextDescriptions": "text_descriptions",
    "FlagOriginal": "original",
    "FlagCommentary": "commentary",
}


@pytest.mark.parametrize("name", FLAGS)
@pytest.mark.parametrize(("data", "expected"), [(b"\0", False), (b"\1", True), (b"", False)])
def test_optional_flags(name, data, expected):
    track = SubtitleTrack.fromelement(parse("TrackEntry", encode(name, data)))
    assert {flag: getattr(track, flag) for flag in FLAGS.values()} == dict.fromkeys(FLAGS.values()) | {
        FLAGS[name]: expected
    }


def test_uid_and_default_duration():
    children = encode("TrackUID", b"\xff" * 8), encode("DefaultDuration", (41708333).to_bytes(4))
    track = VideoTrack.fromelement(parse("TrackEntry", encode("Video"), *children))
    assert (track.uid, track.default_duration) == (2**64 - 1, 41708333)
    track = SubtitleTrack.fromelement(parse("TrackEntry", encode("DefaultDuration", b"\0")))
    assert (track.uid, track.default_duration) == (None, None)


def test_crop():
    video = encode("Video", encode("PixelCropTop", b"\x08"), encode("PixelCropRight", b"\x02"))
    track = VideoTrack.fromelement(parse("TrackEntry", video))
    assert track.crop == {"top": 8, "bottom": 0, "left": 0, "right": 2}


def read_colour(*children):
    return VideoTrack.fromelement(parse("TrackEntry", encode("Video", *children))).colour


def test_colour():
    mastering = encode(
        "MasteringMetadata", encode("PrimaryRChromaticityX", pack(">f", 0.5)), encode("LuminanceMax", pack(">d", 1000))
    )
    colour = read_colour(
        encode(
            "Colour",
            encode("TransferCharacteristics", b"\x10"),
            encode("Primaries", b"\x09"),
            encode("BitsPerChannel", b"\x0a"),
            encode("ChromaSubsamplingHorz", b"\1"),
            encode("MaxCLL", b"\x03\xe8"),
            encode("MaxFALL", b"\x64"),
            mastering,
        )
    )
    assert colour == Colour(
        matrix_coefficients=2,
        bits_per_channel=10,
        chroma_subsampling_horz=1,
        chroma_siting_horz=0,
        chroma_siting_vert=0,
        range=0,
        transfer_characteristics=TransferCharacteristics.PQ,
        primaries=9,
        max_cll=1000,
        max_fall=100,
        mastering_metadata=MasteringMetadata(primary_r_chromaticity_x=0.5, luminance_max=1000),
    )


def test_colour_names():
    """Each attribute has the value of its own element"""
    for cls, name in ((Colour, "Colour"), (MasteringMetadata, "MasteringMetadata")):
        for field in fields(cls):
            element = next(n for n in IDS if n.lower() == field.name.replace("_", ""))
            if SPECS[IDS[element]].type == ebml.MASTER:
                continue
            value = pack(">f", 7) if SPECS[IDS[element]].type == ebml.FLOAT else b"\7"
            assert getattr(cls.fromelement(parse(name, encode(element, value))), field.name) == 7


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"\1", TransferCharacteristics.BT709),
        (b"\x10", TransferCharacteristics.PQ),
        (b"\x12", TransferCharacteristics.HLG),
        (b"\3", 3),
        (b"\xff", 255),
    ],
)
def test_transfer_characteristics(data, expected):
    value = read_colour(encode("Colour", encode("TransferCharacteristics", data))).transfer_characteristics
    assert (value, type(value)) == (expected, type(expected))


def test_transfer_characteristics_names():
    """The specification has the same numbers, without the reserved ones"""
    path = resources.files("enzyme.parsers.ebml.specs") / "matroska.xml"
    element = next(e for e in ElementTree.fromstring(path.read_bytes()) if e.get("name") == "TransferCharacteristics")
    labels = {int(e.get("value")): e.get("label") for e in element.iter() if e.tag.endswith("enum")}
    assert set(TransferCharacteristics) == {n for n, label in labels.items() if not label.startswith("reserved")}


def test_no_colour():
    assert read_colour() is None
    colour = read_colour(encode("Colour"))
    assert colour.mastering_metadata is None
    assert colour.transfer_characteristics is TransferCharacteristics.UNSPECIFIED


def test_colour_to_dict():
    colour = encode("Colour", encode("MasteringMetadata"))
    track = encode("TrackEntry", encode("TrackType", b"\1"), encode("Video", colour))
    mkv = MKV(io.BytesIO(encode("Segment", encode("Tracks", track))))
    colour = mkv.to_dict()["video_tracks"][0]["colour"]
    assert (colour["primaries"], colour["mastering_metadata"]["luminance_max"]) == (2, None)
    assert json.loads(json.dumps(colour))["transfer_characteristics"] == 2


def test_simpletag():
    tag = SimpleTag.fromelement(parse("SimpleTag"))
    assert tag.language == "und"
    assert tag.default is True
    assert tag.binary is None
    assert SimpleTag.fromelement(parse("SimpleTag", encode("TagBinary", b"\1\2"))).binary == b"\1\2"
    assert SimpleTag.fromelement(parse("SimpleTag", encode("TagBinary"))).binary == b""


def test_chapter():
    chapter = Chapter.fromelement(parse("ChapterAtom", encode("ChapterTimeStart", b"\0"), encode("ChapterDisplay")))
    assert chapter.hidden is False
    assert chapter.enabled is True
    assert chapter.language == "eng"


@pytest.mark.parametrize(
    ("languages", "expected"),
    [
        ({"Language": b"fre"}, "fre"),
        ({"Language": b"por", "LanguageBCP47": b"pt-BR"}, "por"),
        ({"LanguageBCP47": b"pt-BR"}, None),
    ],
)
def test_language(languages, expected):
    language_ietf = "pt-BR" if "LanguageBCP47" in languages else None
    track = SubtitleTrack.fromelement(parse("TrackEntry", *(encode(n, value) for n, value in languages.items())))
    assert (track.language, track.language_ietf) == (expected, language_ietf)
    display = encode("ChapterDisplay", *(encode(f"Chap{n}", value) for n, value in languages.items()))
    chapter = Chapter.fromelement(parse("ChapterAtom", encode("ChapterTimeStart", b"\0"), display))
    assert (chapter.language, chapter.language_ietf) == (expected, language_ietf)
    tag = SimpleTag.fromelement(parse("SimpleTag", *(encode(f"Tag{n}", value) for n, value in languages.items())))
    assert (tag.language, tag.language_ietf) == (expected, language_ietf)


def test_missing_language():
    assert SubtitleTrack.fromelement(parse("TrackEntry")).language == "eng"
    display = encode("ChapterDisplay")
    assert Chapter.fromelement(parse("ChapterAtom", encode("ChapterTimeStart", b"\0"), display)).language == "eng"
    assert SimpleTag.fromelement(parse("SimpleTag")).language == "und"


def test_chapter_with_several_languages():
    names = {"ChapLanguage": (b"por", b"fre"), "ChapLanguageBCP47": (b"pt-BR", b"fr")}
    display = encode("ChapterDisplay", *(encode(name, value) for name, values in names.items() for value in values))
    chapter = Chapter.fromelement(parse("ChapterAtom", encode("ChapterTimeStart", b"\0"), display))
    assert (chapter.language, chapter.language_ietf) == ("por", "pt-BR")


def test_chapter_times():
    times = encode("ChapterTimeStart", (10**9).to_bytes(8)), encode("ChapterTimeEnd", (2500 * 10**6).to_bytes(8))
    chapter = Chapter.fromelement(parse("ChapterAtom", *times))
    assert (chapter.start, chapter.end) == (timedelta(seconds=1), timedelta(seconds=2.5))
    assert Chapter.fromelement(parse("ChapterAtom", times[0])).end is None


def test_targets():
    uids = (encode("TagTrackUID", b"\1"), encode("TagTrackUID", b"\2"), encode("TagChapterUID", b"\3"))
    targets = encode("Targets", encode("TargetTypeValue", b"\x1e"), encode("TargetType", b"CHAPTER"), *uids)
    assert vars(Tag.fromelement(parse("Tag", targets)).targets) == {
        "type_value": 30,
        "type": "CHAPTER",
        "track_uids": [1, 2],
        "edition_uids": [],
        "chapter_uids": [3],
        "attachment_uids": [],
    }


@pytest.mark.parametrize("children", [(), (encode("Targets"),)])
def test_targets_defaults(children):
    targets = Tag.fromelement(parse("Tag", *children)).targets
    assert (targets.type_value, targets.type, targets.track_uids) == (50, None, [])
