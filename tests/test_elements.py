import io
from datetime import timedelta

import pytest

from enzyme.mkv import AudioTrack, Chapter, SimpleTag, SubtitleTrack, Tag, VideoTrack
from enzyme.parsers import ebml

SPECS = ebml.get_matroska_specs()
IDS = {spec.name: element_id for element_id, spec in SPECS.items()}


def encode(name, *children):
    data = b"".join(children)
    element_id = IDS[name]
    return element_id.to_bytes((element_id.bit_length() + 7) // 8) + (1 << 56 | len(data)).to_bytes(8) + data


MANDATORY = {
    "Info": {"MuxingApp": b"muxer", "WritingApp": b"writer"},
    "TrackEntry": {"TrackNumber": b"\1", "TrackUID": b"\1", "TrackType": b"\x11", "CodecID": b"codec"},
    "Video": {"PixelWidth": b"\x80", "PixelHeight": b"\x48"},
    "ChapterDisplay": {"ChapString": b"chapter"},
    "SimpleTag": {"TagName": b"name"},
}


def complete(name, *children):
    """Encode an element with the mandatory ones that `children` doesn't have"""
    missing = [
        encode(child, data)
        for child, data in MANDATORY.get(name, {}).items()
        if not any(c.startswith(encode(child)[:-8]) for c in children)
    ]
    return encode(name, *missing, *children)


def parse(name, *children, encode=encode):
    return ebml.parse_element(io.BytesIO(encode(name, *children)), SPECS, load_children=True)


def parse_complete(name, *children):
    return parse(name, *children, encode=complete)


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
    video = VideoTrack.fromelement(parse_complete("TrackEntry", complete("Video")))
    assert (video.enabled, video.default, video.forced, video.lacing) == (True, True, False, True)
    assert (video.interlaced, video.stereo_mode, video.display_unit) == (False, 0, 0)
    audio = AudioTrack.fromelement(parse_complete("TrackEntry", encode("Audio")))
    assert (audio.sampling_frequency, audio.channels) == (8000.0, 1)


def test_video_track_without_video():
    track = VideoTrack.fromelement(parse_complete("TrackEntry"))
    assert (track.number, track.width, track.height, track.crop) == (1, None, None, None)
    assert repr(track) == "<VideoTrack [1, NonexNone, 'codec', name=None, language='eng']>"


def test_audio_track_without_audio():
    track = AudioTrack.fromelement(parse_complete("TrackEntry"))
    assert (track.number, track.sampling_frequency, track.channels) == (1, None, None)
    assert repr(track) == "<AudioTrack [1, None channel(s), None, 'codec', name=None, language='eng']>"


@pytest.mark.parametrize(("value", "expected"), [(0, False), (1, True), (2, False)])
def test_interlaced(value, expected):
    video = complete("Video", encode("FlagInterlaced", bytes([value])))
    assert VideoTrack.fromelement(parse_complete("TrackEntry", video)).interlaced is expected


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
    track = SubtitleTrack.fromelement(parse_complete("TrackEntry", encode(name, data)))
    assert {flag: getattr(track, flag) for flag in FLAGS.values()} == dict.fromkeys(FLAGS.values()) | {
        FLAGS[name]: expected
    }


def test_uid_and_default_duration():
    children = encode("TrackUID", b"\xff" * 8), encode("DefaultDuration", (41708333).to_bytes(4))
    track = VideoTrack.fromelement(parse_complete("TrackEntry", complete("Video"), *children))
    assert (track.uid, track.default_duration) == (2**64 - 1, 41708333)
    assert SubtitleTrack.fromelement(parse_complete("TrackEntry")).default_duration is None


def test_crop():
    video = complete("Video", encode("PixelCropTop", b"\x08"), encode("PixelCropRight", b"\x02"))
    track = VideoTrack.fromelement(parse_complete("TrackEntry", video))
    assert track.crop == {"top": 8, "bottom": 0, "left": 0, "right": 2}


def test_simpletag():
    tag = SimpleTag.fromelement(parse_complete("SimpleTag"))
    assert tag.language == "und"
    assert tag.default is True
    assert tag.binary is None
    assert SimpleTag.fromelement(parse_complete("SimpleTag", encode("TagBinary", b"\1\2"))).binary == b"\1\2"
    assert SimpleTag.fromelement(parse_complete("SimpleTag", encode("TagBinary"))).binary == b""


def test_chapter():
    chapter = Chapter.fromelement(
        parse_complete("ChapterAtom", encode("ChapterTimeStart", b"\0"), complete("ChapterDisplay"))
    )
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
    track = SubtitleTrack.fromelement(
        parse_complete("TrackEntry", *(encode(n, value) for n, value in languages.items()))
    )
    assert (track.language, track.language_ietf) == (expected, language_ietf)
    display = complete("ChapterDisplay", *(encode(f"Chap{n}", value) for n, value in languages.items()))
    chapter = Chapter.fromelement(parse_complete("ChapterAtom", encode("ChapterTimeStart", b"\0"), display))
    assert (chapter.language, chapter.language_ietf) == (expected, language_ietf)
    tag = SimpleTag.fromelement(
        parse_complete("SimpleTag", *(encode(f"Tag{n}", value) for n, value in languages.items()))
    )
    assert (tag.language, tag.language_ietf) == (expected, language_ietf)


def test_missing_language():
    assert SubtitleTrack.fromelement(parse_complete("TrackEntry")).language == "eng"
    display = complete("ChapterDisplay")
    assert (
        Chapter.fromelement(parse_complete("ChapterAtom", encode("ChapterTimeStart", b"\0"), display)).language == "eng"
    )
    assert SimpleTag.fromelement(parse_complete("SimpleTag")).language == "und"


def test_chapter_with_several_languages():
    names = {"ChapLanguage": (b"por", b"fre"), "ChapLanguageBCP47": (b"pt-BR", b"fr")}
    display = complete("ChapterDisplay", *(encode(name, value) for name, values in names.items() for value in values))
    chapter = Chapter.fromelement(parse_complete("ChapterAtom", encode("ChapterTimeStart", b"\0"), display))
    assert (chapter.language, chapter.language_ietf) == ("por", "pt-BR")


def test_chapter_times():
    times = encode("ChapterTimeStart", (10**9).to_bytes(8)), encode("ChapterTimeEnd", (2500 * 10**6).to_bytes(8))
    chapter = Chapter.fromelement(parse_complete("ChapterAtom", *times))
    assert (chapter.start, chapter.end) == (timedelta(seconds=1), timedelta(seconds=2.5))
    assert Chapter.fromelement(parse_complete("ChapterAtom", times[0])).end is None


def test_targets():
    uids = (encode("TagTrackUID", b"\1"), encode("TagTrackUID", b"\2"), encode("TagChapterUID", b"\3"))
    targets = encode("Targets", encode("TargetTypeValue", b"\x1e"), encode("TargetType", b"CHAPTER"), *uids)
    assert vars(Tag.fromelement(parse_complete("Tag", targets)).targets) == {
        "type_value": 30,
        "type": "CHAPTER",
        "track_uids": [1, 2],
        "edition_uids": [],
        "chapter_uids": [3],
        "attachment_uids": [],
    }


@pytest.mark.parametrize("children", [(), (encode("Targets"),)])
def test_targets_defaults(children):
    targets = Tag.fromelement(parse_complete("Tag", *children)).targets
    assert (targets.type_value, targets.type, targets.track_uids) == (50, None, [])
