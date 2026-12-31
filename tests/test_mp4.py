import io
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


def header(type, *extra, created=0, timescale=1000, duration=0, version=0):
    format = ">QQLQ" if version else ">LLLL"
    return full(type, pack(format, created, 0, timescale, duration), *extra, version=version)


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


def track(handler, entry, *boxes, number=1, flags=1, language=b"\x55\xc4", media=(), tables=(), stsd=0, size=(0, 0)):
    return box(
        "trak",
        full("tkhd", pack(">LLL", 0, 0, number), bytes(60), pack(">LL", *(n << 16 for n in size)), flags=flags),
        box(
            "mdia",
            header("mdhd", language, bytes(2)),
            full("hdlr", bytes(4), handler.encode(), bytes(12)),
            *media,
            box("minf", box("stbl", full("stsd", pack(">L", 1), entry, version=stsd), *tables)),
        ),
        *boxes,
    )


def load(*boxes, mvhd=None, after=()):
    return MP4(io.BytesIO(b"".join((box("ftyp"), box("moov", mvhd or header("mvhd"), *boxes), *after))))


def load_audio(entry, **kwargs):
    return load(track("soun", entry, **kwargs)).audio_tracks[0]


def reference(type, *numbers):
    return box("tref", box(type, pack(f">{len(numbers)}L", *numbers)))


def read_sample(name):
    with (SAMPLES / name).open("rb") as f:
        return enzyme.parse(f)


CHAPTERS = [("Début", 0, 1), ("Fin 日本", 1, 2.5), ("Three", 2.5, 4)]


def test_tracks():
    mp4 = read_sample("tracks.mp4")
    assert isinstance(mp4, MP4)
    assert mp4.info.title == "Un Été"
    assert mp4.info.duration == timedelta(seconds=4)
    assert mp4.info.date_utc == datetime(2020, 2, 29, 12, 34, 56)
    assert mp4.info.writing_app.startswith("Lavf")
    video = mp4.video_tracks[0]
    assert (video.number, video.codec_id, video.width, video.height) == (1, "avc1", 64, 48)
    assert (video.display_width, video.display_height, video.interlaced) == (64, 48, False)
    assert video.codec_name.endswith("libx264")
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
    assert (mov.video_tracks[0].display_width, mov.video_tracks[0].display_height) == (85, 48)
    audio = mov.audio_tracks[0]
    assert (audio.codec_id, audio.bit_depth, audio.language) == ("in24", 24, "fra")
    assert mov.subtitle_tracks == []


def test_fragmented():
    assert read_sample("fragmented.mp4").info.duration == timedelta(seconds=4)


def test_to_dict_is_a_copy():
    mp4 = read_sample("tracks.mp4")
    mp4.to_dict()["video_tracks"][0]["width"] = 1
    assert mp4.video_tracks[0].width == 64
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
    assert load(mvhd=header("mvhd", created=created, version=1)).info.date_utc == expected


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
    assert video.crop == {"left": 0, "right": 480, "top": 0, "bottom": 8}
    assert (video.display_width, video.display_height) == (2560, 1088)
    assert (video.interlaced, video.codec_name) == (True, "AVC Coding")


def test_display_size():
    video = load(track("vide", video_entry(size=(720, 576)), size=(1024, 576))).video_tracks[0]
    assert (video.width, video.display_width, video.display_height) == (720, 1024, 576)
    assert load(track("vide", video_entry("avc1", box("pasp", bytes(8))))).video_tracks[0].display_width is None


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (audio_entry("encv", box("sinf", box("frma", b"hvc1"))), "hvc1"),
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
        pytest.param("mp4a", esds(b"\x11"), (48000, 2, None, None), id="AAC, damaged"),
        pytest.param("mp4a", esds(b"", 0x6B), (48000, 2, None, None), id="MP3"),
        pytest.param("ac-3", box("dac3", bytes.fromhex("103dc0")), (48000, 6, None, None), id="AC-3 5.1"),
        pytest.param("ac-3", box("dac3", bytes.fromhex("501140")), (44100, 2, None, None), id="AC-3"),
        pytest.param("ec-3", box("dec3", bytes.fromhex("0c00200f00")), (48000, 6, None, None), id="E-AC-3 5.1"),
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
    ],
)
def test_audio(type, extension, expected):
    audio = load_audio(audio_entry(type, extension))
    assert (audio.sampling_frequency, audio.channels, audio.bit_depth, audio.output_sampling_frequency) == expected


def test_audio_entry_versions():
    wave = box("wave", box("frma", b"mp4a"), esds(bytes.fromhex("11b0")), bytes(8))
    assert load_audio(audio_entry("mp4a", wave, version=1, extra=bytes(16))).channels == 6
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
        pytest.param([box("udta", b"\0\0\0\1damaged!")], None, id="damaged"),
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
    assert load(box("udta", full("chpl", b"\2", chapters[:-1]))).chapters == []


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
        (chapter_tables(positions=(8, 2**32 - 1)), []),
        ([], []),
    ],
)
def test_chapter_track(tables, expected):
    text = b"\0\3One".ljust(32) + b"\0\3Two\0\5Three"
    moov = box(
        "moov",
        header("mvhd"),
        track("vide", video_entry(), reference("chap", 2, 3)),
        track("text", box("text"), number=2, tables=tables),
        track("vide", video_entry("jpeg"), number=3),
    )
    mp4 = MP4(io.BytesIO(box("mdat", text) + moov))
    assert (len(mp4.video_tracks), mp4.subtitle_tracks) == (1, [])
    if expected is not None:
        assert [(c.string, c.start.total_seconds(), c.end.total_seconds()) for c in mp4.chapters] == expected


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
        pytest.param(box("moov", track("vide", video_entry()))[:-1], id="truncated"),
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


def test_detection():
    assert isinstance(enzyme.parse(io.BytesIO(bytes.fromhex("1a45dfa380") + build(("Tracks", VIDEO)))), MKV)
    stream = io.BytesIO(b"skipped" + box("wide") + box("mdat") + box("moov", header("mvhd")))
    stream.seek(7)
    assert isinstance(enzyme.parse(stream), MP4)
    for data in (b"", b"RIFF\0\0\0\0AVI LIST"):
        with pytest.raises(UnknownFormatError):
            enzyme.parse(io.BytesIO(data))
