import io

import pytest

from enzyme.mkv import AudioTrack, Chapter, SimpleTag, SubtitleTrack, VideoTrack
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


def test_crop():
    video = encode("Video", encode("PixelCropTop", b"\x08"), encode("PixelCropRight", b"\x02"))
    track = VideoTrack.fromelement(parse("TrackEntry", video))
    assert track.crop == {"top": 8, "bottom": 0, "left": 0, "right": 2}


def test_simpletag():
    tag = SimpleTag.fromelement(parse("SimpleTag"))
    assert tag.language == "und"
    assert tag.default is True


def test_chapter():
    chapter = Chapter.fromelement(parse("ChapterAtom", encode("ChapterTimeStart", b"\0"), encode("ChapterDisplay")))
    assert chapter.hidden is False
    assert chapter.enabled is True
    assert chapter.language == "eng"


@pytest.mark.parametrize(
    ("languages", "expected"),
    [
        ({}, "eng"),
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
    assert (tag.language, tag.language_ietf) == (languages.get("Language", b"und").decode(), language_ietf)


def test_chapter_with_several_languages():
    names = {"ChapLanguage": (b"por", b"fre"), "ChapLanguageBCP47": (b"pt-BR", b"fr")}
    display = encode("ChapterDisplay", *(encode(name, value) for name, values in names.items() for value in values))
    chapter = Chapter.fromelement(parse("ChapterAtom", encode("ChapterTimeStart", b"\0"), display))
    assert (chapter.language, chapter.language_ietf) == ("por", "pt-BR")
