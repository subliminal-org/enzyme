import logging
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import chain, islice, repeat
from struct import iter_unpack
from typing import Any, BinaryIO

from .exceptions import MalformedMP4Error, ParserError
from .parsers import isobmff
from .utils import to_dict

__all__ = ["MP4"]
logger = logging.getLogger(__name__)

VIDEO_HANDLERS = ("vide",)
AUDIO_HANDLERS = ("soun",)
# `subp` is not in the specification: the VobSub subtitles of Nero
SUBTITLE_HANDLERS = ("subt", "sbtl", "text", "clcp", "subp")
PCM_BIT_DEPTHS = {"in24": 24, "in32": 32, "fl32": 32, "fl64": 64}
MAX_CHAPTERS = 10000
# In bytes, for all the chapters
MAX_CHAPTERS_SIZE = 1024 * 1024
# In seconds since 1904
UNIX_EPOCH = 2082844800


@dataclass(repr=False)
class Info:
    title: str | None = None
    duration: timedelta | None = None
    creation_time: datetime | None = None
    modification_time: datetime | None = None
    software: str | None = None

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} [title={self.title!r}, duration={self.duration}, date={self.creation_time}]>"
        )


@dataclass(kw_only=True, repr=False)
class Track:
    """`default` is the same as `enabled`: MP4 files have nothing else to choose a track in an `alternate_group`."""

    number: int
    name: str | None = None
    language: str
    language_ietf: str | None = None
    enabled: bool
    default: bool
    forced: bool
    in_movie: bool
    alternate_group: int
    creation_time: datetime | None = None
    modification_time: datetime | None = None
    duration: timedelta | None = None
    handler_type: str
    handler_name: str | None = None
    codec_id: str
    # `encv` for an encrypted video, when `codec_id` is `avc1`
    sample_entry_type: str
    # Of the encryption
    scheme_type: str | None = None

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} "
            f"[{self.number}, {self.codec_id}, name={self.name!r}, language={self.language}]>"
        )


@dataclass
class PixelAspectRatio:
    h_spacing: int
    v_spacing: int


@dataclass
class CleanAperture:
    """The offsets are between the centers of the clean aperture and of the video."""

    width: float
    height: float
    horiz_off: float
    vert_off: float


@dataclass(kw_only=True, repr=False)
class VideoTrack(Track):
    """`width` and `height` are those of the video, `track_width` and `track_height` those of its presentation."""

    width: int
    height: int
    track_width: float
    track_height: float
    matrix: tuple[float, ...]
    pixel_aspect_ratio: PixelAspectRatio | None = None
    clean_aperture: CleanAperture | None = None
    interlaced: bool | None = None
    compressor_name: str | None = None

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} [{self.number}, {self.width}x{self.height}, {self.codec_id}, "
            f"name={self.name!r}, language={self.language}]>"
        )


@dataclass(kw_only=True, repr=False)
class AudioTrack(Track):
    channels: int | None = None
    sampling_frequency: float | None = None
    extension_sampling_frequency: float | None = None
    bit_depth: int | None = None

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} [{self.number}, {self.channels} channel(s), {self.sampling_frequency}Hz, "
            f"{self.codec_id}, name={self.name!r}, language={self.language}]>"
        )


@dataclass(kw_only=True, repr=False)
class SubtitleTrack(Track):
    pass


@dataclass(repr=False)
class Chapter:
    start: timedelta
    end: timedelta | None = None
    string: str | None = None
    language: str | None = None

    def __repr__(self):
        return f"<{self.__class__.__name__} [{self.start}, {self.string!r}]>"


def _read_date(seconds):
    if not seconds:
        return None
    # Some programs count from 1970, like Unix. It would be before 1970 from 1904
    epoch = 1904 if seconds >= UNIX_EPOCH else 1970
    try:
        return datetime(epoch, 1, 1) + timedelta(seconds=seconds)  # noqa: DTZ001
    except OverflowError:
        return None


def _read_duration(duration, timescale):
    if not timescale:
        return None
    try:
        return timedelta(microseconds=duration * 1000000 // timescale)
    except OverflowError:
        return None


def _read_optional(read, *args, default=None):
    try:
        return read(*args)
    except ParserError as e:
        logger.warning("Skipping damaged data: %r", e)
        return default


def _read_optional_box(read, box):
    return _read_optional(read, box) if box else None


def _read_movie_duration(moov, boxes, mvhd):
    """`boxes` has the fragments: the duration of `mvhd` doesn't count them."""
    mehd = moov.find("mvex", "mehd")
    if mehd and (duration := mehd.unpack(">Q" if mehd.read(0, 1)[0] == 1 else ">L", 4)[0]):
        return duration
    return max(mvhd.duration, round(isobmff.read_fragments_duration(moov, boxes) * mvhd.timescale))


def _read_info(moov, boxes):
    mvhd = isobmff.read_header(moov.get("mvhd"))
    duration = mvhd.duration
    if moov.find("mvex"):
        duration = _read_optional(_read_movie_duration, moov, boxes, mvhd, default=duration)
    metadata = {}
    try:
        for name, text in isobmff.read_metadata(moov):
            metadata[name] = text
    except ParserError as e:
        logger.warning("Skipping the end of damaged metadata: %r", e)

    def get(*names):
        return next((metadata[name] for name in names if metadata.get(name)), None)

    return Info(
        # The last ones are those of FFmpeg, with its option `use_metadata_tags`
        title=get("com.apple.quicktime.title", "\xa9nam", "titl", "title"),
        duration=_read_duration(duration, mvhd.timescale) if duration else None,
        creation_time=_read_date(mvhd.creation_time),
        modification_time=_read_date(mvhd.modification_time),
        software=get("com.apple.quicktime.software", "\xa9too", "\xa9swr", "encoder"),
    )


def _read_references(trak, reference_type):
    box = trak.find("tref", reference_type)
    return [track_id for (track_id,) in iter_unpack(">L", box.read(0, box.size // 4 * 4))] if box else []


def _is_forced(trak, entry):
    if entry.type == "tx3g" and entry.unpack(">L", 8)[0] & 0x80000000:
        return True
    udta = trak.find("udta")
    for box in udta.children() if udta else ():
        if box.type == "kind" and box.read(4).split(b"\0")[:2] == [b"urn:mpeg:dash:role:2011", b"forced-subtitle"]:
            return True
    return False


def _read_name(trak):
    udta = trak.find("udta")
    if udta is None:
        return None
    if name := udta.find("name"):
        return isobmff.read_text(name.read()) or None
    tnam = udta.find("tnam")
    return isobmff.read_name(tnam) or None if tnam else None


def _read_handler_name(hdlr):
    name = hdlr.read(24)
    # Not zero in QuickTime files, where the size comes before the text
    if hdlr.read(4, 4) != bytes(4):
        name = name[1 : name[0] + 1] if name else b""
    return isobmff.read_text(name) or None


def _read_extended_language(elng):
    return elng.read(4).split(b"\0")[0].decode("ascii", "replace") or None


def _read_pixel_aspect_ratio(pasp):
    return PixelAspectRatio(*pasp.unpack(">LL"))


def _read_clean_aperture(clap):
    values = clap.unpack(">LLLLlLlL")
    if not all(values[1::2]):
        raise ParserError("Division by zero in clap")
    return CleanAperture(*(n / d for n, d in zip(values[::2], values[1::2], strict=True)))


def _read_entry_boxes(entry, offset):
    boxes = {}
    try:
        for box in entry.children(offset):
            boxes[box.type] = box
            if box.type == "wave":
                # Some have the raw configuration of the codec instead of boxes
                boxes |= _read_optional(lambda wave: {child.type: child for child in wave.children()}, box, default={})
    except ParserError as e:
        logger.warning("Skipping the end of a damaged sample entry: %r", e)
    return boxes


def _get_video_boxes_offset(entry):
    depth, color_table_id = entry.unpack(">HH", 74)
    # Only the videos of QuickTime files with a palette have a color table
    if color_table_id == 0 and depth & 0x1F in (1, 2, 4, 8):
        return 78 + 8 + 8 * (entry.unpack(">H", 84)[0] + 1)
    return 78


def _get_audio_boxes_offset(entry, stsd_version):
    # QuickTime files extend the entry; ISO files have a version 1 too, in a `stsd` of version 1, that does not
    version = entry.unpack(">H", 8)[0] if stsd_version == 0 else 0
    return {1: 44, 2: 64}.get(version, 28)


def _read_codec(entry, boxes):
    """Return the codec and the scheme of the encryption."""
    codec_id, scheme_type = entry.type, None
    for name in ("sinf", "rinf"):
        if name not in boxes:
            continue
        if frma := boxes[name].find("frma"):
            codec_id = frma.read(0, 4).decode("latin-1")
        if name == "sinf" and (schm := boxes[name].find("schm")):
            scheme_type = schm.read(4, 4).decode("latin-1")
    if codec_id in ("mp4a", "mp4v", "mp4s") and "esds" in boxes:
        object_type = _read_optional(isobmff.read_object_type, boxes["esds"])
        codec_id = f"{codec_id}.{object_type}" if object_type else codec_id
    return codec_id, scheme_type


def _read_video(entry, boxes, tkhd) -> dict[str, Any]:
    width, height = entry.unpack(">HH", 24)
    compressor_name = entry.read(42, 32)
    fields = _read_optional_box(lambda fiel: fiel.read(0, 1)[0], boxes.get("fiel"))
    return {
        "width": width,
        "height": height,
        "track_width": tkhd.width,
        "track_height": tkhd.height,
        "matrix": tkhd.matrix,
        "pixel_aspect_ratio": _read_optional_box(_read_pixel_aspect_ratio, boxes.get("pasp")),
        "clean_aperture": _read_optional_box(_read_clean_aperture, boxes.get("clap")),
        "interlaced": {1: False, 2: True}.get(fields),
        "compressor_name": compressor_name[1 : compressor_name[0] + 1].decode("utf-8", "replace").strip("\0 ") or None,
    }


def _read_audio(entry, boxes, quicktime_v2) -> dict[str, Any]:
    channels, sample_size, sampling_frequency = entry.unpack(">HH4xL", 16)
    # AMR is always mono, but its entry has to say 2
    if entry.type in ("samr", "sawb"):
        channels = 1
    # The only one that is not a 16.16 number
    if entry.type != "mlpa":
        sampling_frequency /= 2**16
    bit_depth = PCM_BIT_DEPTHS.get(entry.type, sample_size if entry.type in ("raw ", "twos", "sowt") else None)
    if quicktime_v2:
        sampling_frequency, channels, bit_depth = entry.unpack(">dL4xL", 32)
    sampling_rate = _read_optional_box(lambda srat: srat.unpack(">L", 4)[0], boxes.get("srat"))
    sample_size = _read_optional_box(lambda pcmc: pcmc.read(5, 1)[0], boxes.get("pcmC"))
    config = _read_optional(isobmff.read_audio_config, boxes.values(), default=isobmff.AudioConfig())
    sampling_frequency = config.sampling_frequency or sampling_rate or sampling_frequency
    return {
        "channels": config.channels or channels or None,
        "sampling_frequency": float(sampling_frequency) or None,
        "extension_sampling_frequency": config.extension_sampling_frequency,
        "bit_depth": config.bit_depth or sample_size or bit_depth or None,
    }


def _read_track(trak, handler_type, forced_ids):
    tkhd = isobmff.read_track_header(trak.get("tkhd"))
    mdhd_box = trak.get("mdia", "mdhd")
    mdhd = isobmff.read_header(mdhd_box)
    stsd = trak.get("mdia", "minf", "stbl", "stsd")
    entry = next(stsd.children(8), None)
    if entry is None:
        raise MalformedMP4Error(f"No sample entry in track {tkhd.track_id}")
    # The structure of the others depends on their type
    offset = 8 if entry.type == "mp4s" else entry.size
    if handler_type in VIDEO_HANDLERS:
        offset = _get_video_boxes_offset(entry)
    elif handler_type in AUDIO_HANDLERS:
        offset = _get_audio_boxes_offset(entry, stsd.read(0, 1)[0])
    boxes = _read_entry_boxes(entry, offset)
    codec_id, scheme_type = _read_optional(_read_codec, entry, boxes, default=(entry.type, None))
    track: dict[str, Any] = {
        "number": tkhd.track_id,
        "name": _read_optional(_read_name, trak),
        "language": _read_language(mdhd_box),
        "language_ietf": _read_optional_box(_read_extended_language, trak.find("mdia", "elng")),
        "enabled": tkhd.enabled,
        "default": tkhd.enabled,
        "forced": tkhd.track_id in forced_ids or _read_optional(_is_forced, trak, entry, default=False),
        "in_movie": tkhd.in_movie,
        "alternate_group": tkhd.alternate_group,
        "creation_time": _read_date(tkhd.creation_time),
        "modification_time": _read_date(tkhd.modification_time),
        "duration": _read_duration(mdhd.duration, mdhd.timescale) if mdhd.duration else None,
        "handler_type": handler_type,
        "handler_name": _read_optional(_read_handler_name, trak.get("mdia", "hdlr")),
        "codec_id": codec_id,
        "sample_entry_type": entry.type,
        "scheme_type": scheme_type,
    }
    if handler_type in VIDEO_HANDLERS:
        return VideoTrack(**track, **_read_video(entry, boxes, tkhd))
    if handler_type in AUDIO_HANDLERS:
        return AudioTrack(**track, **_read_audio(entry, boxes, offset == 64))
    return SubtitleTrack(**track)


def _get_language_code(mdhd):
    return mdhd.unpack(">H", 32 if mdhd.read(0, 1)[0] == 1 else 20)[0]


def _read_language(mdhd):
    return isobmff.read_language(_get_language_code(mdhd))


def _read_samples(trak, stream, start):
    """Give the time in the media, the duration and the content of each sample.

    `start` is the position of the file in the stream.
    """
    stbl = trak.get("mdia", "minf", "stbl")
    stsz, stts, stsc = (stbl.get(name) for name in ("stsz", "stts", "stsc"))
    size, count = stsz.unpack(">LL", 4)
    if count > MAX_CHAPTERS:
        raise ParserError(f"Too many chapters: {count}")
    sizes = repeat(size, count) if size else (n for (n,) in iter_unpack(">L", stsz.read(12, count * 4)))
    deltas = chain.from_iterable(
        repeat(delta, n) for n, delta in iter_unpack(">LL", stts.read(8, stts.unpack(">L", 4)[0] * 8))
    )
    time = 0
    for (position, size), delta in zip(_locate_samples(stbl, stsc, sizes), deltas, strict=False):
        yield time, delta, isobmff.Box(stream, "text", start + position, size)
        time += delta


def _locate_samples(stbl, stsc, sizes):
    stco = stbl.find("stco")
    chunks = stco or stbl.get("co64")
    code, width = ("L", 4) if stco else ("Q", 8)
    runs = deque(iter_unpack(">LLL", stsc.read(8, stsc.unpack(">L", 4)[0] * 12)))
    samples_per_chunk = 0
    for chunk, (position,) in enumerate(iter_unpack(f">{code}", chunks.read(8, chunks.unpack(">L", 4)[0] * width)), 1):
        if runs and runs[0][0] <= chunk:
            samples_per_chunk = runs.popleft()[1]
        for size in islice(sizes, samples_per_chunk):
            yield position, size
            position += size


def _read_edit_offset(trak, movie_timescale, timescale):
    """Return what to add to the time in the media to have the time in the movie, in microseconds."""
    offset = 0
    elst = trak.find("edts", "elst")
    if elst is None:
        return offset
    version, count = elst.unpack(">B3xL")
    format, size = (">Qq4x", 20) if version == 1 else (">Ll4x", 12)
    for duration, media_time in iter_unpack(format, elst.read(8, count * size)):
        if media_time != -1:
            return offset - media_time * 1000000 // timescale
        offset += duration * 1000000 // (movie_timescale or 1)
    return offset


def _read_chapter_track(trak, stream, start, movie_timescale):
    mdhd = trak.get("mdia", "mdhd")
    timescale = isobmff.read_header(mdhd).timescale
    language = _read_language(mdhd)
    if not timescale:
        raise ParserError("No timescale in the track of the chapters")
    offset = _read_optional(_read_edit_offset, trak, movie_timescale, timescale, default=0)
    total = 0
    for time, delta, sample in _read_samples(trak, stream, start):
        begin, end = (t * 1000000 // timescale + offset for t in (time, time + delta))
        start_time, end_time = _read_duration(max(begin, 0), 1000000), _read_duration(end, 1000000)
        if start_time is None or end_time is None:
            raise ParserError(f"Invalid chapter time: {time}")
        text = sample.read(2, sample.unpack(">H")[0]) if sample.size else b""
        total += len(text)
        if total > MAX_CHAPTERS_SIZE:
            raise ParserError("Chapters too large")
        # The edit list can cut the first ones
        if begin >= 0 or end > 0:
            string = isobmff.read_text(text, _get_language_code(mdhd))
            yield Chapter(start_time, end_time, string, language)


def _read_chapter_list(chpl):
    # Not in the specification: the chapters of Nero
    position = 8 if chpl.read(0, 1)[0] else 4
    for _ in range(chpl.read(position, 1)[0]):
        start, size = chpl.unpack(">QB", position + 1)
        string = chpl.read(position + 10, size).decode("utf-8", "replace")
        yield Chapter(timedelta(microseconds=start // 10), string=string)
        position += 9 + size


class MP4:
    """MP4 and QuickTime files."""

    def __init__(self, stream: BinaryIO):
        self.major_brand = None
        self.compatible_brands = []
        self.info = None
        self.video_tracks = []
        self.audio_tracks = []
        self.subtitle_tracks = []
        self.chapters = []

        start = stream.tell()
        try:
            boxes = isobmff.parse(stream)
            moov = self._find_moov(boxes)
            chapter_trak = self._read_tracks(moov)
        except ParserError as e:
            raise MalformedMP4Error(f"Parsing error: {e}") from e
        try:
            self.info = _read_info(moov, boxes)
        except ParserError as e:
            logger.warning("Skipping damaged mvhd: %r", e)
        self._read_chapters(moov, chapter_trak, stream, start)

    def _find_moov(self, boxes):
        for box in boxes:
            if box.type == "ftyp" and self.major_brand is None:
                _read_optional(self._read_brands, box)
            elif box.type == "moov":
                return isobmff.decompress_moov(box)
        raise MalformedMP4Error("No moov found")

    def _read_brands(self, ftyp):
        self.major_brand = ftyp.read(0, 4).decode("latin-1")
        brands = (brand for (brand,) in iter_unpack("4s", ftyp.read(8, max(ftyp.size - 8, 0) // 4 * 4)))
        # QuickTime files fill the list with zeros
        self.compatible_brands = [brand.decode("latin-1") for brand in brands if brand != bytes(4)]

    def _read_tracks(self, moov):
        """Return the `trak` of the chapters, which is not in the tracks."""
        traks = [box for box in moov.children() if box.type == "trak"]
        chapter_ids = {i for trak in traks for i in _read_optional(_read_references, trak, "chap", default=())}
        forced_ids = {i for trak in traks for i in _read_optional(_read_references, trak, "forc", default=())}
        chapter_trak = None
        for trak in traks:
            handler_type = trak.get("mdia", "hdlr").read(8, 4).decode("latin-1")
            for handler_types, tracks in (
                (VIDEO_HANDLERS, self.video_tracks),
                (AUDIO_HANDLERS, self.audio_tracks),
                (SUBTITLE_HANDLERS, self.subtitle_tracks),
            ):
                if handler_type not in handler_types:
                    continue
                if isobmff.read_track_header(trak.get("tkhd")).track_id not in chapter_ids:
                    tracks.append(_read_track(trak, handler_type, forced_ids))
                elif tracks is self.subtitle_tracks:
                    chapter_trak = chapter_trak or trak
        return chapter_trak

    def _read_chapters(self, moov, chapter_trak, stream, start):
        try:
            if chapter_trak:
                timescale = isobmff.read_header(moov.get("mvhd")).timescale
                self.chapters.extend(_read_chapter_track(chapter_trak, stream, start, timescale))
        except ParserError as e:
            logger.warning("Skipping the end of damaged chapters: %r", e)
        if self.chapters:
            return
        try:
            if chpl := moov.find("udta", "chpl"):
                self.chapters.extend(_read_chapter_list(chpl))
        except ParserError as e:
            logger.warning("Skipping the end of damaged chapters: %r", e)

    def to_dict(self):
        return to_dict(self)

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} "
            f"[{self.info!r}, {self.video_tracks!r}, {self.audio_tracks!r}, {self.subtitle_tracks!r}]>"
        )
