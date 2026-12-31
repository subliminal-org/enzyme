import io
import time
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from struct import pack

import pytest
from test_damaged import VIDEO, build

import enzyme
from enzyme import MKV, MP4, MalformedMP4Error, UnknownFormatError
from enzyme.parsers import isobmff

SAMPLES = Path(__file__).parent / "mp4"


def box(type, *content):
    data = b"".join(content)
    return pack(">L", len(data) + 8) + type.encode("latin-1") + data


def full(type, *content, version=0, flags=0):
    return box(type, pack(">L", version << 24 | flags), *content)


def header(type, *extra, created=0, modified=0, timescale=1000, duration=0, version=0):
    format = ">QQLQ" if version else ">LLLL"
    return full(type, pack(format, created, modified, timescale, duration), *extra, version=version)


def video_entry(type="avc1", *boxes, size=(64, 48), compressor=b""):
    name = bytes([len(compressor)]) + compressor.ljust(31, b"\0")
    return box(type, bytes(24), pack(">HH", *size), bytes(14), name, bytes(4), *boxes)


def audio_entry(type="mp4a", *boxes, version=0, channels=2, sample_size=16, frequency=48000, extra=b""):
    values = pack(">H6xHH4xL", version, channels, sample_size, frequency << 16)
    return box(type, bytes(8), values, extra, *boxes)


def esds(config, object_type=0x40, flags=0):
    optional = bytes(2 if flags & 0x80 else 0) + (b"\2ab" if flags & 0x40 else b"") + bytes(2 if flags & 0x20 else 0)
    decoder = bytes([object_type]) + bytes(12) + b"\5\x80\x80" + bytes([len(config)]) + config
    stream = bytes([0, 1, flags]) + optional + b"\4" + bytes([len(decoder)]) + decoder
    return full("esds", b"\3" + bytes([len(stream)]) + stream)


def tkhd(number=1, flags=1, size=(0, 0), group=0, version=0, matrix=(65536, 0, 0, 0, 65536, 0, 0, 0, 2**30)):
    format = ">QQL4x8x8x2xh4x9lLL" if version else ">LLL4x4x8x2xh4x9lLL"
    values = pack(format, 0, 0, number, group, *matrix, *(n << 16 for n in size))
    return full("tkhd", values, flags=flags, version=version)


def track(
    handler, entry, *boxes, number=1, language=b"\x55\xc4", media=(), tables=(), stsd=0, version=0, name=b"\0", **kwargs
):
    return box(
        "trak",
        tkhd(number, version=version, **kwargs),
        box(
            "mdia",
            header("mdhd", language, bytes(2), version=version),
            full("hdlr", bytes(4), handler.encode(), bytes(12), name),
            *media,
            box("minf", box("stbl", full("stsd", pack(">L", 1), entry, version=stsd), *tables)),
        ),
        *boxes,
    )


def load(*boxes, mvhd=None, after=()):
    return MP4(
        io.BytesIO(
            b"".join((box("ftyp", b"mp42\0\0\0\0isommp42"), box("moov", mvhd or header("mvhd"), *boxes), *after))
        )
    )


def load_audio(entry, **kwargs):
    return load(track("soun", entry, **kwargs)).audio_tracks[0]


def reference(type, *numbers):
    return box("tref", box(type, pack(f">{len(numbers)}L", *numbers)))


def read_sample(name):
    with (SAMPLES / name).open("rb") as f:
        return enzyme.parse(f)


CHAPTERS_TEXT = b"\0\3One".ljust(32) + b"\0\3Two\0\5Three"
CHAPTERS = [("Début", 0, 1), ("Fin 日本", 1, 2.5), ("Three", 2.5, 4)]


def test_tracks():
    mp4 = read_sample("tracks.mp4")
    assert isinstance(mp4, MP4)
    assert mp4.info.title == "Un Été"
    assert mp4.info.duration == timedelta(seconds=4)
    assert mp4.info.creation_time == datetime(2020, 2, 29, 12, 34, 56)
    assert mp4.info.software.startswith("Lavf")
    video = mp4.video_tracks[0]
    assert (video.number, video.codec_id, video.width, video.height) == (1, "avc1", 64, 48)
    assert (video.track_width, video.track_height, video.interlaced) == (64, 48, None)
    assert video.compressor_name.endswith("libx264")
    assert (mp4.major_brand, mp4.compatible_brands) == ("isom", ["isom", "iso2", "avc1", "mp41"])
    assert [
        (t.codec_id, t.channels, t.sampling_frequency, t.bit_depth, t.language, t.name, t.default)
        for t in mp4.audio_tracks
    ] == [
        ("mp4a.40.2", 6, 48000, None, "fra", None, True),
        ("alac", 1, 8000, 16, "eng", "Commentary", False),
    ]
    assert [(t.codec_id, t.language, t.forced) for t in mp4.subtitle_tracks] == [
        ("tx3g", "fra", False),
        ("tx3g", "deu", True),
    ]


@pytest.mark.parametrize("name", ["tracks.mp4", "quicktime.mov"])
def test_chapters(name):
    chapters = [(c.string, c.start.total_seconds(), c.end.total_seconds()) for c in read_sample(name).chapters]
    assert chapters == CHAPTERS


def test_quicktime():
    mov = read_sample("quicktime.mov")
    assert (mov.info.title, mov.info.duration) == ("Un Été", timedelta(seconds=4))
    video = mov.video_tracks[0]
    assert (video.track_width, video.track_height, video.handler_name) == (64, 48, "VideoHandler")
    assert (video.pixel_aspect_ratio.h_spacing, video.pixel_aspect_ratio.v_spacing) == (4, 3)
    assert (mov.major_brand, mov.compatible_brands) == ("qt  ", ["qt  "])
    audio = mov.audio_tracks[0]
    assert (audio.codec_id, audio.bit_depth, audio.language) == ("in24", 24, "fra")
    assert mov.subtitle_tracks == []


def test_fragmented():
    assert read_sample("fragmented.mp4").info.duration == timedelta(seconds=4)


def test_to_dict_is_a_copy():
    mp4 = read_sample("tracks.mp4")
    mp4.to_dict()["video_tracks"][0]["pixel_aspect_ratio"]["h_spacing"] = 2
    assert mp4.video_tracks[0].pixel_aspect_ratio.h_spacing == 1
    assert mp4.to_dict()["info"]["title"] == "Un Été"
    assert "VideoTrack [1, 64x48" in repr(mp4)


@pytest.mark.parametrize(
    ("created", "expected"),
    [
        (0, None),
        (2082844800, datetime(1970, 1, 1)),
        (1577836800, datetime(2020, 1, 1)),
        (2**64 - 1, None),
    ],
)
def test_date(created, expected):
    assert load(mvhd=header("mvhd", created=created, version=1)).info.creation_time == expected


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"duration": 1500}, 1.5),
        ({"duration": 2**32 - 1}, None),
        ({"duration": 2**64 - 1, "version": 1}, None),
        ({"duration": 2**64 - 2, "version": 1, "timescale": 1}, None),
        ({"duration": 1500, "timescale": 0}, None),
    ],
)
def test_duration(kwargs, expected):
    duration = load(mvhd=header("mvhd", **kwargs)).info.duration
    assert (duration and duration.total_seconds()) == expected


def fragment(*boxes, flags=0, extra=b"", number=1):
    return box("moof", box("traf", full("tfhd", pack(">L", number), extra, flags=flags), *boxes))


def run(count, *durations):
    if durations:
        samples = b"".join(pack(">LL", duration, 0) for duration in durations)
        return full("trun", pack(">LLL", len(durations), 0, 0), samples, flags=0x305)
    return full("trun", pack(">L", count))


@pytest.mark.parametrize(
    ("mehd", "fragments", "expected"),
    [
        pytest.param([full("mehd", pack(">L", 9000))], [], 9, id="declared"),
        pytest.param([full("mehd", pack(">Q", 9000), version=1)], [], 9, id="declared, version 1"),
        pytest.param([full("mehd", bytes(4))], [fragment(run(4))], 2, id="default of the track"),
        pytest.param([], [fragment(run(4)), box("mdat"), fragment(run(2))], 3, id="several fragments"),
        pytest.param([], [fragment(run(4), flags=0x0A, extra=pack(">LL", 1, 100))], 0.4, id="default of the fragment"),
        pytest.param([], [fragment(run(0, 100, 250))], 0.35, id="durations of the samples"),
        pytest.param([], [fragment(full("tfdt", pack(">L", 60000)), run(2))], 1, id="starts later"),
        pytest.param([], [fragment(run(4)), box("moof", box("traf"))], 2, id="damaged fragment"),
        pytest.param([], [fragment(run(4), number=7)], None, id="unknown track"),
    ],
)
def test_fragments_duration(mehd, fragments, expected):
    trex = full("trex", pack(">LLLLL", 1, 1, 500, 0, 0))
    mp4 = load(track("vide", video_entry()), box("mvex", *mehd, trex), after=fragments)
    assert (mp4.info.duration and mp4.info.duration.total_seconds()) == expected


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        *((0, "eng"), (1, "fra"), (94, "epo"), (95, "und"), (128, "cym"), (138, "jav"), (0x7FFF, "und")),
        *((0x15C7, "eng"), (0x2A0E, "jpn"), (0x55C4, "und"), (0x400, "und")),
    ],
)
def test_language(code, expected):
    assert isobmff.read_language(code) == expected


def test_extended_language():
    media = [full("elng", b"pt-BR\0")]
    subtitle = load(track("sbtl", box("tx3g", bytes(12)), media=media, language=pack(">H", 0x41F2))).subtitle_tracks[0]
    assert (subtitle.language, subtitle.language_ietf) == ("por", "pt-BR")


def test_forced():
    forced = pack(">8xL", 0xC0000000)
    kind = box("udta", full("kind", b"urn:mpeg:dash:role:2011\0forced-subtitle\0"))
    mp4 = load(
        track("sbtl", box("tx3g", bytes(12)), reference("forc", 2), number=1),
        track("sbtl", box("tx3g", bytes(12)), number=2),
        track("sbtl", box("tx3g", forced), number=3),
        track("subt", box("stpp", bytes(8)), kind, number=4),
    )
    assert [t.forced for t in mp4.subtitle_tracks] == [False, True, True, True]


def test_ignored_tracks():
    mp4 = load(track("tmcd", box("tmcd")), track("hint", box("rtp ")), track("subp", box("mp4s", bytes(8))))
    assert [t.codec_id for t in mp4.subtitle_tracks] == ["mp4s"]
    assert mp4.video_tracks == mp4.audio_tracks == []


def test_video():
    clap = box("clap", pack(">LLLLlLlL", 1440, 1, 1080, 1, -240, 1, -4, 1))
    fiel = box("fiel", b"\2\1")
    entry = video_entry("avc1", clap, fiel, box("pasp", pack(">LL", 4, 3)), size=(1920, 1088), compressor=b"AVC Coding")
    video = load(track("vide", entry)).video_tracks[0]
    assert vars(video.clean_aperture) == {"width": 1440, "height": 1080, "horiz_off": -240, "vert_off": -4}
    assert vars(video.pixel_aspect_ratio) == {"h_spacing": 4, "v_spacing": 3}
    assert (video.interlaced, video.compressor_name) == (True, "AVC Coding")


@pytest.mark.parametrize("version", [0, 1])
def test_track_header(version):
    matrix = (0, 65536, 0, -65536, 0, 0, 1080 << 16, 0, 2**30)
    kwargs = {"size": (1024, 576), "matrix": matrix, "group": 2, "flags": 2, "language": b"\x15\xc7"}
    video = load(track("vide", video_entry(size=(720, 576)), number=7, version=version, **kwargs)).video_tracks[0]
    assert (video.number, video.alternate_group, video.language) == (7, 2, "eng")
    assert (video.enabled, video.default, video.in_movie) == (False, False, True)
    assert (video.width, video.track_width, video.track_height) == (720, 1024, 576)
    assert video.matrix == (0, 1, 0, -1, 0, 0, 1080, 0, 1)


@pytest.mark.parametrize(("fiel", "expected"), [(b"\1\0", False), (b"\2\1", True), (b"\0\0", None)])
def test_interlaced(fiel, expected):
    assert load(track("vide", video_entry("avc1", box("fiel", fiel)))).video_tracks[0].interlaced is expected


def test_color_table():
    entry = bytearray(video_entry("raw ", pack(">LHH", 0, 0x8000, 1), bytes(16), box("fiel", b"\2\1")))
    entry[82:86] = pack(">HH", 8, 0)
    assert load(track("vide", bytes(entry))).video_tracks[0].interlaced is True


@pytest.mark.parametrize(
    ("name", "expected"), [(b"Main video\0", "Main video"), (b"\0", None), (b"", None), ("Vidéo".encode(), "Vidéo")]
)
def test_handler_name(name, expected):
    assert load(track("vide", video_entry(), name=name)).video_tracks[0].handler_name == expected


def test_track_name():
    trak = track("vide", video_entry(), box("udta", full("tnam", b"\x15\xc7Main\0")))
    assert load(trak).video_tracks[0].name == "Main"


def test_brands():
    mp4 = load()
    assert (mp4.major_brand, mp4.compatible_brands) == ("mp42", ["isom", "mp42"])
    mov = MP4(io.BytesIO(box("ftyp", b"qt  \0\0\0\0qt  ", bytes(12)) + box("moov")))
    assert (mov.major_brand, mov.compatible_brands) == ("qt  ", ["qt  "])
    assert MP4(io.BytesIO(box("moov"))).major_brand is None


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (audio_entry("enca", box("sinf", box("frma", b"ac-3"))), "ac-3"),
        (audio_entry("resa", box("rinf", box("frma", b"ac-3"))), "ac-3"),
        (audio_entry("mp4a", esds(b"\x11\x90", 0x67)), "mp4a.67"),
        (audio_entry("mp4a", esds(b"\x11\x90")), "mp4a.40.2"),
        (audio_entry("mp4a", esds(b"\x11\x90", flags=0xE0)), "mp4a.40.2"),
        (audio_entry("mp4a", esds(b"\xf9\x46", 0x40)), "mp4a.40.42"),
        (audio_entry("mp4a", esds(b"", 0x6B)), "mp4a.6b"),
        (audio_entry("mp4a", full("esds")), "mp4a"),
        (audio_entry("enca", esds(b"\x11\x90"), box("sinf", box("frma", b"mp4a"))), "mp4a.40.2"),
        (audio_entry("ac-3"), "ac-3"),
    ],
)
def test_codec_id(entry, expected):
    assert load_audio(entry).codec_id == expected


def test_encryption():
    sinf = box("sinf", box("frma", b"avc1"), full("schm", b"cenc", bytes(4)))
    video = load(track("vide", video_entry("encv", sinf))).video_tracks[0]
    assert (video.codec_id, video.sample_entry_type, video.scheme_type) == ("avc1", "encv", "cenc")
    video = load(track("vide", video_entry())).video_tracks[0]
    assert (video.codec_id, video.sample_entry_type, video.scheme_type) == ("avc1", "avc1", None)


@pytest.mark.parametrize(
    ("type", "extension", "expected"),
    [
        pytest.param("mp4a", esds(bytes.fromhex("1190")), (48000, 2, None, None), id="AAC"),
        pytest.param("mp4a", esds(bytes.fromhex("11b0")), (48000, 6, None, None), id="AAC 5.1"),
        pytest.param("mp4a", esds(bytes.fromhex("11b8")), (48000, 8, None, None), id="AAC 7.1"),
        pytest.param("mp4a", esds(bytes.fromhex("17805dc008")), (48000, 1, None, None), id="AAC, explicit frequency"),
        pytest.param("mp4a", esds(bytes.fromhex("2b118800")), (24000, 2, None, 48000), id="HE-AAC"),
        pytest.param("mp4a", esds(bytes.fromhex("131056e598")), (24000, 2, None, 48000), id="HE-AAC, compatible"),
        pytest.param("mp4a", esds(bytes.fromhex("eb098800")), (24000, 2, None, 48000), id="HE-AACv2"),
        pytest.param("mp4a", esds(bytes.fromhex("130856e59d4880")), (24000, 2, None, 48000), id="HE-AACv2, compatible"),
        pytest.param(
            "mp4a",
            esds(bytes.fromhex("1200050805000108800d4c61766336332e32342e31303056e500")),
            (44100, 6, None, None),
            id="AAC 5.1, listed",
        ),
        pytest.param("mp4a", esds(bytes.fromhex("11e8")), (48000, 24, None, None), id="AAC 22.2"),
        pytest.param("mp4a", esds(bytes.fromhex("1208"), 0x67), (44100, 1, None, None), id="MPEG-2 AAC"),
        pytest.param("mp4a", esds(b"\x11"), (48000, 2, None, None), id="AAC, damaged"),
        pytest.param("mp4a", esds(b"", 0x6B), (48000, 2, None, None), id="MP3"),
        pytest.param("ac-3", box("dac3", bytes.fromhex("103dc0")), (48000, 6, None, None), id="AC-3 5.1"),
        pytest.param("ac-3", box("dac3", bytes.fromhex("501140")), (44100, 2, None, None), id="AC-3"),
        pytest.param("ec-3", box("dec3", bytes.fromhex("0c00200f00")), (48000, 6, None, None), id="E-AC-3 5.1"),
        pytest.param("ec-3", box("dec3", bytes.fromhex("0c00200f0202")), (48000, 8, None, None), id="E-AC-3 7.1"),
        pytest.param("ec-3", box("dec3", bytes.fromhex("0c00200f0300")), (48000, 7, None, None), id="E-AC-3 6.1"),
        pytest.param("dtsh", box("ddts", pack(">L", 96000), bytes(16)), (96000, 2, None, None), id="DTS-HD"),
        pytest.param(
            "alac",
            full("alac", pack(">LBBBBBBHLLL", 4096, 0, 24, 40, 10, 14, 6, 255, 0, 0, 96000)),
            (96000, 6, 24, None),
        ),
        pytest.param("Opus", box("dOps", b"\0\6", bytes(9)), (48000, 6, None, None), id="Opus"),
        pytest.param(
            "fLaC", full("dfLa", bytes(14), (96000 << 12 | 5 << 9 | 23 << 4).to_bytes(4), b"\0"), (96000, 6, 24, None)
        ),
        pytest.param("samr", b"", (48000, 1, None, None), id="AMR"),
        pytest.param("sowt", b"", (48000, 2, 16, None), id="PCM"),
        pytest.param("ipcm", full("pcmC", b"\1\x18"), (48000, 2, 24, None), id="ISO PCM"),
        pytest.param("in32", b"", (48000, 2, 32, None), id="PCM, 32 bits"),
        pytest.param("fl32", b"", (48000, 2, 32, None), id="PCM, float"),
        pytest.param("fl64", b"", (48000, 2, 64, None), id="PCM, double"),
    ],
)
def test_audio(type, extension, expected):
    audio = load_audio(audio_entry(type, extension))
    assert (audio.sampling_frequency, audio.channels, audio.bit_depth, audio.extension_sampling_frequency) == expected


@pytest.mark.parametrize(
    ("configuration", "channels"),
    [(1, 1), (2, 2), (3, 3), (4, 4), (5, 5), (6, 6), (7, 8), (11, 7), (12, 8), (13, 24), (14, 8)],
)
def test_aac_channels(configuration, channels):
    config = (2 << 11 | 3 << 7 | configuration << 3).to_bytes(2)
    assert load_audio(audio_entry("mp4a", esds(config), channels=0)).channels == channels


@pytest.mark.parametrize(
    ("index", "frequency"),
    list(enumerate((96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350))),
)
def test_aac_frequencies(index, frequency):
    config = (2 << 11 | index << 7 | 2 << 3).to_bytes(2)
    assert load_audio(audio_entry("mp4a", esds(config), frequency=1)).sampling_frequency == frequency


@pytest.mark.parametrize(("acmod", "channels"), list(enumerate((2, 1, 2, 3, 3, 4, 4, 5))))
def test_ac3_channels(acmod, channels):
    dac3 = box("dac3", (8 << 17 | acmod << 11).to_bytes(3))
    assert load_audio(audio_entry("ac-3", dac3, channels=0)).channels == channels


@pytest.mark.parametrize(
    ("format_info", "channels"),
    [
        pytest.param(1 << 15, 2, id="stereo"),
        pytest.param(0b01111 << 15, 6, id="5.1"),
        pytest.param(0b01111 << 15 | 0b0000001001111, 8, id="7.1"),
    ],
)
def test_truehd(format_info, channels):
    entry = bytearray(audio_entry("mlpa", box("dmlp", pack(">L", format_info), bytes(6))))
    entry[32:36] = pack(">L", 192000)
    audio = load_audio(bytes(entry))
    assert (audio.sampling_frequency, audio.channels) == (192000, channels)


def test_no_sampling_frequency():
    assert load_audio(audio_entry("ipcm", frequency=0)).sampling_frequency is None


def test_audio_entry_versions():
    wave = box("wave", box("frma", b"mp4a"), esds(bytes.fromhex("11b0")), bytes(8))
    assert load_audio(audio_entry("mp4a", wave, version=1, extra=bytes(16))).channels == 6
    wave = box("wave", b"\0\0\0\1raw data")
    assert load_audio(audio_entry("alac", wave, box("chan"), version=1, extra=bytes(16))).channels == 2
    extra = pack(">LdL4xL", 72, 96000, 8, 24) + bytes(12)
    audio = load_audio(audio_entry("lpcm", version=2, channels=3, frequency=1, extra=extra))
    assert (audio.sampling_frequency, audio.channels, audio.bit_depth) == (96000, 8, 24)
    # The version 1 of ISO files has no more fields than the version 0
    entry = audio_entry("ipcm", full("srat", pack(">L", 192000)), version=1)
    assert load_audio(entry, stsd=1).sampling_frequency == 192000


def item(type, value, kind=1):
    return pack(">L", len(value) + 24) + type + box("data", pack(">LL", kind, 0), value)


HANDLER = full("hdlr", bytes(20))


@pytest.mark.parametrize(
    ("boxes", "expected"),
    [
        pytest.param([box("udta", box("\xa9nam", pack(">HH", 2, 0), "Été".encode("mac-roman")))], "Ét", id="two texts"),
        pytest.param(
            [box("udta", box("\xa9nam", pack(">HH", 3, 0), "Été".encode("mac-roman")))], "Été", id="Macintosh"
        ),
        pytest.param([box("udta", box("\xa9nam", pack(">HH", 5, 0x15C7), "Été".encode()))], "Été", id="UTF-8"),
        pytest.param([box("udta", box("\xa9nam", pack(">HH", 8, 0x15C7), "\ufeffÉté".encode("utf-16-be")))], "Été"),
        pytest.param(
            [box("udta", full("meta", HANDLER, box("ilst", item(b"\xa9nam", "Été".encode()))))], "Été", id="iTunes"
        ),
        pytest.param(
            [box("udta", box("meta", HANDLER, box("ilst", item(b"\xa9nam", b"Q"))))], "Q", id="meta of QuickTime"
        ),
        pytest.param(
            [box("udta", full("meta", HANDLER, box("ilst", item(b"\xa9nam", "Été".encode("utf-16-be"), 2))))], "Été"
        ),
        pytest.param(
            [box("udta", full("meta", HANDLER, box("ilst", item(b"\xa9nam", b"jpeg", 13))))], None, id="picture"
        ),
        pytest.param([box("udta", full("meta", HANDLER))], None, id="no ilst"),
        pytest.param([box("udta", full("titl", b"\x15\xc7Movie\0"))], "Movie", id="3GPP"),
        pytest.param([box("udta", box("\xa9nam", pack(">HH", 0, 0)))], None, id="empty"),
        pytest.param([box("udta", b"\0\0\0\1damaged!")], None, id="damaged"),
        pytest.param(
            [box("udta", box("\xa9nam", pack(">HH", 1, 0), b"Q"), b"\0\0\0\1damaged!")], "Q", id="damaged after"
        ),
        pytest.param([box("udta", box("meta", box("free"), HANDLER, box("ilst", item(b"\xa9nam", b"Q"))))], "Q"),
        pytest.param([box("udta", bytes(8))], None, id="end of the list"),
        pytest.param(
            [
                box(
                    "meta",
                    HANDLER,
                    full("keys", pack(">L", 1), box("mdta", b"com.apple.quicktime.title")),
                    box("ilst", item(pack(">L", 9), b"?"), item(pack(">L", 1), b"Movie")),
                )
            ],
            "Movie",
            id="keys",
        ),
    ],
)
def test_title(boxes, expected):
    assert load(*boxes).info.title == expected


def test_chapter_list():
    chapters = b"".join(pack(">QB", start, len(name)) + name for start, name in ((0, b"One"), (15000000, b"Two")))
    for content in (full("chpl", b"\2", chapters), full("chpl", bytes(4), b"\2", chapters, version=1)):
        mp4 = load(box("udta", content))
        assert [(c.string, c.start.total_seconds(), c.end) for c in mp4.chapters] == [
            ("One", 0, None),
            ("Two", 1.5, None),
        ]
    assert [c.string for c in load(box("udta", full("chpl", b"\2", chapters[:-1]))).chapters] == ["One"]


def load_chapters(text, tables, *boxes, language=b"\x15\xc7", timescale=1000, before=b""):
    moov = box(
        "moov",
        header("mvhd", timescale=timescale),
        track("vide", video_entry(), reference("chap", 2, 3)),
        track("text", box("text"), *boxes, number=2, tables=tables, language=language),
        track("vide", video_entry("jpeg"), number=3),
    )
    stream = io.BytesIO(before + box("mdat", text) + moov)
    stream.seek(len(before))
    return MP4(stream)


def chapter_tables(stsz=None, stts=None, stco="stco", positions=(8, 40)):
    return [
        full("stts", stts or pack(">LLLLL", 2, 1, 1000, 2, 500)),
        full("stsc", pack(">LLLLLLL", 2, 1, 1, 1, 2, 2, 1)),
        full("stsz", stsz or pack(">LLLLL", 0, 3, 5, 5, 7)),
        full(stco, pack(">L" + ("Q" if stco == "co64" else "L") * 2, 2, *positions)),
    ]


@pytest.mark.parametrize(
    ("tables", "expected"),
    [
        (chapter_tables(), [("One", 0, 1), ("Two", 1, 1.5), ("Three", 1.5, 2)]),
        (chapter_tables(stco="co64"), [("One", 0, 1), ("Two", 1, 1.5), ("Three", 1.5, 2)]),
        (chapter_tables(stsz=pack(">LL", 5, 2)), [("One", 0, 1), ("Two", 1, 1.5)]),
        (chapter_tables(stsz=pack(">LL", 5, 2**32 - 1)), []),
        (chapter_tables(stts=pack(">LLL", 1, 2**32 - 1, 2**32 - 1)), None),
        (chapter_tables(positions=(8, 2**32 - 1)), [("One", 0, 1)]),
        (chapter_tables(stsz=pack(">LLLLL", 0, 3, 0, 5, 7)), [("", 0, 1), ("Two", 1, 1.5), ("Three", 1.5, 2)]),
        (chapter_tables(stts=pack(">LLLLL", 2, 1, 1000, 2, 0)), [("One", 0, 1), ("Two", 1, 1), ("Three", 1, 1)]),
        ([], []),
    ],
)
def test_chapter_track(tables, expected):
    mp4 = load_chapters(CHAPTERS_TEXT, tables)
    assert (len(mp4.video_tracks), mp4.subtitle_tracks) == (1, [])
    if expected is not None:
        assert [(c.string, c.start.total_seconds(), c.end.total_seconds()) for c in mp4.chapters] == expected
        assert {c.language for c in mp4.chapters} <= {"eng"}


@pytest.mark.parametrize(
    ("edits", "expected"),
    [
        pytest.param([(500, -1), (2000, 0)], [("One", 5, 6), ("Two", 6, 6.5), ("Three", 6.5, 7)], id="later"),
        pytest.param([(2000, 1250)], [("Two", 0, 0.25), ("Three", 0.25, 0.75)], id="cut"),
        pytest.param([(500, -1)], [("One", 5, 6), ("Two", 6, 6.5), ("Three", 6.5, 7)], id="empty edit only"),
        pytest.param([], [("One", 0, 1), ("Two", 1, 1.5), ("Three", 1.5, 2)], id="no edit"),
    ],
)
@pytest.mark.parametrize("version", [0, 1])
def test_chapter_edits(version, edits, expected):
    values = b"".join(pack(">Qql" if version else ">Lll", *edit, 65536) for edit in edits)
    edts = box("edts", full("elst", pack(">L", len(edits)), values, version=version))
    chapters = load_chapters(CHAPTERS_TEXT, chapter_tables(), edts, timescale=100).chapters
    assert [(c.string, c.start.total_seconds(), c.end.total_seconds()) for c in chapters] == expected


def test_chapters_past_the_start_of_the_stream():
    assert len(load_chapters(CHAPTERS_TEXT, chapter_tables(), before=b"skipped").chapters) == 3


def test_macintosh_chapters():
    text = b"\0\3" + "Été".encode("mac-roman")
    assert load_chapters(text, chapter_tables(), language=b"\0\1").chapters[0].string == "Été"
    assert load_chapters(text, chapter_tables(), language=b"\0\1").chapters[0].language == "fra"


def test_chapters_too_large(caplog):
    count = 1000
    tables = [
        full("stts", pack(">LLL", 1, count, 1000)),
        full("stsc", pack(">LLLL", 1, 1, 1, 1)),
        full("stsz", pack(">LL", 65537, count)),
        full("stco", pack(">L", count) + pack(">L", 8) * count),
    ]
    assert len(load_chapters(b"\xff\xff" + b"a" * 65535, tables).chapters) == 16
    assert "Chapters too large" in caplog.text


def test_chapter_list_when_the_track_is_damaged():
    chpl = box("udta", full("chpl", b"\1", pack(">QB", 0, 3), b"One"))
    mp4 = load(track("vide", video_entry(), reference("chap", 2)), track("text", box("text"), number=2), chpl)
    assert [c.string for c in mp4.chapters] == ["One"]


def compressed(moov, algorithm=b"zlib"):
    return box("moov", box("cmov", box("dcom", algorithm), box("cmvd", pack(">L", len(moov)), zlib.compress(moov))))


def test_compressed_moov():
    moov = box("moov", header("mvhd", duration=1000), track("vide", video_entry()))
    mov = MP4(io.BytesIO(compressed(moov)))
    assert (len(mov.video_tracks), mov.info.duration) == (1, timedelta(seconds=1))


def test_descriptors_are_read_once():
    data = b"\6\0" * 500_000
    entry = audio_entry("mp4a", full("esds", data), channels=1)
    start = time.perf_counter()
    assert load_audio(entry).channels == 1
    assert time.perf_counter() - start < 5


def test_box_sizes():
    moov = header("mvhd", duration=1000) + track("vide", video_entry())
    large = pack(">L4sQ", 1, b"moov", len(moov) + 16) + moov
    assert len(MP4(io.BytesIO(large)).video_tracks) == 1
    last = pack(">L4s", 0, b"moov") + moov
    assert len(MP4(io.BytesIO(box("ftyp") + last)).video_tracks) == 1


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(box("ftyp") + box("mdat"), id="no moov"),
        pytest.param(pack(">L4s", 7, b"ftyp"), id="size too small"),
        pytest.param(pack(">L4sQ", 1, b"mdat", 2**64 - 1), id="size too large"),
        pytest.param(box("moov", header("mvhd"), box("trak")), id="empty track"),
        pytest.param(box("moov", track("vide", video_entry()))[:-60], id="truncated"),
        pytest.param(compressed(b"no box"), id="no compressed moov"),
        pytest.param(compressed(box("moov"), b"lzma"), id="unknown compression"),
        pytest.param(box("moov", box("cmov", box("dcom", b"zlib"), box("cmvd", b"damaged!"))), id="damaged cmvd"),
        pytest.param(box("moov", track("vide", box("avc1"))), id="sample entry too short"),
        pytest.param(box("moov", track("vide", b"")), id="no sample entry"),
    ],
)
def test_malformed(tmp_path, data):
    with pytest.raises(MalformedMP4Error):
        MP4(io.BytesIO(data))
    path = tmp_path / "test.mp4"
    path.write_bytes(data)
    with path.open("rb") as f, pytest.raises(MalformedMP4Error):
        MP4(f)


def test_damaged_parts_are_skipped(caplog):
    name = box("udta", b"\0\0\0\1damaged!")
    trak = track("soun", audio_entry("mp4a", b"\0\0\0\1damaged!"), name, box("tref", b"\0\0\0\1damaged!"))
    mp4 = MP4(io.BytesIO(box("moov", trak)))
    assert mp4.info is None
    assert (mp4.audio_tracks[0].channels, mp4.audio_tracks[0].name) == (2, None)
    assert "Skipping damaged mvhd" in caplog.text


@pytest.mark.parametrize("type", ["pasp", "clap", "fiel", "sinf"])
def test_damaged_video_boxes_are_skipped(caplog, type):
    content = b"\0\0\0\1damaged!" if type == "sinf" else b""
    assert load(track("vide", video_entry("avc1", box(type, content)))).video_tracks[0].width == 64
    assert "Skipping damaged data" in caplog.text


@pytest.mark.parametrize("type", ["srat", "pcmC"])
def test_damaged_audio_boxes_are_skipped(caplog, type):
    assert load_audio(audio_entry("ipcm", box(type))).channels == 2
    assert "Skipping damaged data" in caplog.text


def test_damaged_language_is_skipped():
    assert load(track("vide", video_entry(), media=[box("elng")])).video_tracks[0].language_ietf is None


def test_clean_aperture_with_a_zero_denominator():
    clap = box("clap", pack(">LLLLlLlL", 1440, 0, 1080, 1, 0, 1, 0, 1))
    assert load(track("vide", video_entry("avc1", clap))).video_tracks[0].clean_aperture is None


def test_damaged_fragments_keep_the_info():
    title = box("udta", box("\xa9nam", pack(">HH", 1, 0), b"Q"))
    mvhd = header("mvhd", duration=1500)
    info = load(track("vide", video_entry()), title, box("mvex", full("mehd")), mvhd=mvhd).info
    assert (info.title, info.duration) == ("Q", timedelta(seconds=1.5))


def test_truncated_last_box():
    data = box("ftyp") + box(
        "moov", track("vide", video_entry()), box("udta", box("\xa9nam", pack(">HH", 9, 0), b"Q" * 9))
    )
    assert len(MP4(io.BytesIO(data[:-4])).video_tracks) == 1


def test_detection():
    assert isinstance(enzyme.parse(io.BytesIO(bytes.fromhex("1a45dfa380") + build(("Tracks", VIDEO)))), MKV)
    stream = io.BytesIO(b"skipped" + box("wide") + box("mdat") + box("moov", header("mvhd")))
    stream.seek(7)
    assert isinstance(enzyme.parse(stream), MP4)
    for data in (b"", b"RIFF\0\0\0\0AVI LIST"):
        with pytest.raises(UnknownFormatError):
            enzyme.parse(io.BytesIO(data))


def test_box_that_ends_inside_of_its_header():
    class Stream(io.BytesIO):
        def read(self, size=-1):
            assert size >= 0
            return super().read(size)

    chap = pack(">L4sQ", 1, b"chap", 100)
    parent = isobmff.Box(Stream(chap + bytes(1000)), "tref", 0, 12)
    child = parent.get("chap")
    assert (child.size, child.read()) == (0, b"")
    assert len(load(track("vide", video_entry(), box("tref", chap[:12]))).video_tracks) == 1
