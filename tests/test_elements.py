import io
from datetime import timedelta

import pytest

from enzyme.mkv import MKV, AudioTrack, Chapter, SimpleTag, SubtitleTrack, Tag, VideoTrack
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
        ({"LanguageBCP47": b"en"}, "eng"),
        ({"LanguageBCP47": b"en-US"}, "eng"),
        ({"LanguageBCP47": b"PT-br"}, "por"),
        ({"LanguageBCP47": b"fr"}, "fre"),
        ({"LanguageBCP47": b"es-419"}, "spa"),
        ({"LanguageBCP47": b"zh-Hant-TW"}, "chi"),
        ({"LanguageBCP47": b"de-1996"}, "ger"),
        ({"LanguageBCP47": b"fil"}, "fil"),
        ({"LanguageBCP47": b"yue"}, "yue"),
        ({"LanguageBCP47": b"und"}, "und"),
        ({"LanguageBCP47": b"xx"}, None),
        ({"LanguageBCP47": b"qaa"}, None),
        ({"LanguageBCP47": b"x-klingon"}, None),
        ({"LanguageBCP47": b""}, None),
        ({"Language": b"und", "LanguageBCP47": b"khk-Cyrl"}, "khk"),
        ({"Language": b"und", "LanguageBCP47": b"qaa"}, "und"),
        ({"Language": b"chi", "LanguageBCP47": b"cmn-Hans"}, "chi"),
    ],
)
def test_language(languages, expected):
    language_ietf = languages["LanguageBCP47"].decode() if "LanguageBCP47" in languages else None
    track = SubtitleTrack.fromelement(parse("TrackEntry", *(encode(n, value) for n, value in languages.items())))
    assert (track.language, track.language_ietf) == (expected, language_ietf)
    display = encode("ChapterDisplay", *(encode(f"Chap{n}", value) for n, value in languages.items()))
    chapter = Chapter.fromelement(parse("ChapterAtom", encode("ChapterTimeStart", b"\0"), display))
    assert (chapter.language, chapter.language_ietf) == (expected, language_ietf)
    tag = SimpleTag.fromelement(parse("SimpleTag", *(encode(f"Tag{n}", value) for n, value in languages.items())))
    assert (tag.language, tag.language_ietf) == (expected, language_ietf)


def test_language_of_english_tracks():
    """mkvmerge leaves out the Language of an English track, as it is the default"""
    tracks = [
        encode("TrackEntry", encode("TrackType", b"\x11"), encode("LanguageBCP47", b"en-US")),
        encode("TrackEntry", encode("TrackType", b"\x11"), encode("Language", b"fre"), encode("LanguageBCP47", b"fr")),
    ]
    mkv = MKV(io.BytesIO(encode("Segment", encode("Tracks", *tracks))))
    assert [track.language for track in mkv.subtitle_tracks] == ["eng", "fre"]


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
