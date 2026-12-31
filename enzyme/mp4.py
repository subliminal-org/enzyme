import logging
from collections import deque
from datetime import datetime, timedelta
from itertools import chain, islice, repeat
from struct import iter_unpack
from typing import BinaryIO

from .exceptions import MalformedMP4Error, ParserError
from .mkv import AUDIO_TRACK, SUBTITLE_TRACK, VIDEO_TRACK, AudioTrack, Chapter, Info, SubtitleTrack, VideoTrack
from .parsers import isobmff

__all__ = ["MP4"]
logger = logging.getLogger(__name__)

TRACK_TYPES = {
    "vide": VIDEO_TRACK,
    "soun": AUDIO_TRACK,
    "subt": SUBTITLE_TRACK,
    "sbtl": SUBTITLE_TRACK,
    "text": SUBTITLE_TRACK,
    "clcp": SUBTITLE_TRACK,
    # Not in the specification: the VobSub subtitles of Nero
    "subp": SUBTITLE_TRACK,
}
PCM_BIT_DEPTHS = {"in24": 24, "in32": 32, "fl32": 32, "fl64": 64}
MAX_CHAPTERS = 10000
# In seconds since 1904
UNIX_EPOCH = 2082844800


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


def _read_info(moov, fragments):
    created, timescale, duration = isobmff.read_header(moov.get("mvhd"))
    info = Info(date_utc=_read_date(created))
    # The duration of a fragmented file only counts the samples outside of the fragments
    if moov.find("mvex"):
        mehd = moov.find("mvex", "mehd")
        total = mehd.unpack(">Q" if mehd.read(0, 1)[0] == 1 else ">L", 4)[0] if mehd else 0
        duration = total or max(duration, round(isobmff.read_fragments_duration(moov, fragments) * timescale))
    info.duration = _read_duration(duration, timescale) if duration else None
    try:
        metadata = isobmff.read_metadata(moov)
    except ParserError as e:
        logger.warning("Skipping damaged metadata: %r", e)
        return info
    info.title = metadata.get("com.apple.quicktime.title", metadata.get("\xa9nam"))
    info.writing_app = metadata.get("com.apple.quicktime.software", metadata.get("\xa9too", metadata.get("\xa9swr")))
    return info


def _read_optional(read, *args, default=None):
    try:
        return read(*args)
    except ParserError as e:
        logger.warning("Skipping damaged track data: %r", e)
        return default


def _read_references(trak, type):
    box = trak.find("tref", type)
    return [i for (i,) in iter_unpack(">L", box.read(0, box.size // 4 * 4))] if box else []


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
    name = udta.find("name") if udta else None
    return name.read().rstrip(b"\0").decode("utf-8", "replace") or None if name else None


def _read_video(entry, boxes, tkhd):
    width, height = entry.unpack(">HH", 24)
    display_width, display_height = (size >> 16 or None for size in tkhd.unpack(">LL", tkhd.size - 8))
    if "pasp" in boxes:
        horizontal, vertical = boxes["pasp"].unpack(">LL")
        if horizontal and vertical:
            display_width, display_height = round(width * horizontal / vertical), height
    compressor = entry.read(42, 32)
    return {
        "width": width,
        "height": height,
        "interlaced": "fiel" in boxes and boxes["fiel"].read(0, 1) == b"\2",
        "crop": _read_crop(boxes.get("clap"), width, height),
        "display_width": display_width,
        "display_height": display_height,
        "display_unit": 0,
        "codec_name": compressor[1 : compressor[0] + 1].decode("utf-8", "replace").strip("\0 ") or None,
    }


def _read_crop(clap, width, height):
    crop = dict.fromkeys(("top", "bottom", "left", "right"), 0)
    values = clap.unpack(">LLLLlLlL") if clap else ()
    if not values or not all(values[1::2]):
        return crop
    clap_width, clap_height, x, y = (n / d for n, d in zip(values[::2], values[1::2], strict=True))
    crop["left"] = round((width - clap_width) / 2 + x)
    crop["right"] = round(width - clap_width) - crop["left"]
    crop["top"] = round((height - clap_height) / 2 + y)
    crop["bottom"] = round(height - clap_height) - crop["top"]
    return crop


def _read_extensions(entry, offset):
    boxes = {}
    try:
        for box in entry.children(offset):
            boxes[box.type] = box
            if box.type == "wave":
                boxes |= {child.type: child for child in box.children()}
    except ParserError as e:
        logger.warning("Skipping the end of a damaged sample entry: %r", e)
    return boxes


def _get_audio_boxes_offset(entry, stsd_version):
    # QuickTime files extend the entry; ISO files have a version 1 too, in a `stsd` of version 1, that does not
    version = entry.unpack(">H", 8)[0] if stsd_version == 0 else 0
    return {1: 44, 2: 64}.get(version, 28)


def _read_audio(entry, boxes, quicktime_v2):
    channels, sample_size, frequency = entry.unpack(">HH4xL", 16)
    # AMR is always mono, but its entry has to say 2
    if entry.type in ("samr", "sawb"):
        channels = 1
    frequency /= 2**16
    bit_depth = PCM_BIT_DEPTHS.get(entry.type, sample_size if entry.type in ("raw ", "twos", "sowt") else None)
    if quicktime_v2:
        frequency, channels, bit_depth = entry.unpack(">dL4xL", 32)
    if "srat" in boxes:
        frequency = float(boxes["srat"].unpack(">L", 4)[0])
    if "pcmC" in boxes:
        bit_depth = boxes["pcmC"].read(5, 1)[0]
    config = _read_optional(isobmff.read_audio_config, boxes.values(), default=isobmff.AudioConfig())
    return {
        "sampling_frequency": config.sampling_frequency or frequency,
        "channels": config.channels or channels or None,
        "bit_depth": config.bit_depth or bit_depth or None,
        "output_sampling_frequency": config.output_sampling_frequency,
    }


def _read_track(trak, type, forced):
    tkhd = trak.get("tkhd")
    enabled, number = isobmff.read_track_header(tkhd)
    mdhd = trak.get("mdia", "mdhd")
    elng = trak.find("mdia", "elng")
    stsd = trak.get("mdia", "minf", "stbl", "stsd")
    entry = next(stsd.children(8), None)
    if entry is None:
        raise MalformedMP4Error(f"No sample entry in track {number}")
    # The structure of the others depends on their type
    offset = entry.size
    if type == VIDEO_TRACK:
        offset = 78
    elif type == AUDIO_TRACK:
        offset = _get_audio_boxes_offset(entry, stsd.read(0, 1)[0])
    boxes = _read_extensions(entry, offset)
    codec_id = entry.type
    if "sinf" in boxes and (frma := boxes["sinf"].find("frma")):
        codec_id = frma.read(0, 4).decode("latin-1")
    if codec_id in ("mp4a", "mp4v") and "esds" in boxes:
        object_type = _read_optional(isobmff.read_object_type, boxes["esds"])
        codec_id = f"{codec_id}.{object_type}" if object_type else codec_id
    track = {
        "type": type,
        "number": number,
        "name": _read_optional(_read_name, trak),
        "language": isobmff.read_language(mdhd.unpack(">H", 32 if mdhd.read(0, 1)[0] == 1 else 20)[0]),
        "language_ietf": elng.read(4).split(b"\0")[0].decode("ascii", "replace") or None if elng else None,
        "enabled": enabled,
        "default": enabled,
        "forced": forced or _read_optional(_is_forced, trak, entry, default=False),
        "codec_id": codec_id,
    }
    if type == VIDEO_TRACK:
        return VideoTrack(**track, **_read_video(entry, boxes, tkhd))
    if type == AUDIO_TRACK:
        return AudioTrack(**track, **_read_audio(entry, boxes, offset == 64))
    return SubtitleTrack(**track)


def _read_samples(trak):
    """Return the time in the media, the duration and the content of each sample"""
    stbl = trak.get("mdia", "minf", "stbl")
    stsz, stts, stsc = (stbl.get(type) for type in ("stsz", "stts", "stsc"))
    size, count = stsz.unpack(">LL", 4)
    if count > MAX_CHAPTERS:
        raise ParserError(f"Too many chapters: {count}")
    sizes = repeat(size, count) if size else (n for (n,) in iter_unpack(">L", stsz.read(12, count * 4)))
    deltas = chain.from_iterable(
        repeat(delta, n) for n, delta in iter_unpack(">LL", stts.read(8, stts.unpack(">L", 4)[0] * 8))
    )
    time = 0
    for box, delta in zip(_locate_samples(trak.stream, stbl, stsc, sizes), deltas, strict=False):
        yield time, delta, box
        time += delta


def _locate_samples(stream, stbl, stsc, sizes):
    stco = stbl.find("stco")
    chunks = stco or stbl.get("co64")
    code, width = ("L", 4) if stco else ("Q", 8)
    runs = deque(iter_unpack(">LLL", stsc.read(8, stsc.unpack(">L", 4)[0] * 12)))
    samples_per_chunk = 0
    for number, (position,) in enumerate(iter_unpack(f">{code}", chunks.read(8, chunks.unpack(">L", 4)[0] * width)), 1):
        if runs and runs[0][0] <= number:
            samples_per_chunk = runs.popleft()[1]
        for size in islice(sizes, samples_per_chunk):
            yield isobmff.Box(stream, "text", position, size)
            position += size


def _read_chapter_track(trak):
    timescale = isobmff.read_header(trak.get("mdia", "mdhd"))[1]
    for time, delta, sample in _read_samples(trak):
        start, duration = _read_duration(time, timescale), _read_duration(delta, timescale)
        if start is None or duration is None:
            raise ParserError(f"Invalid chapter time: {time}")
        text = isobmff.read_text(sample.read(2, sample.unpack(">H")[0]))
        yield Chapter(start, enabled=True, end=start + duration, string=text)


def _read_chapter_list(chpl):
    # Not in the specification: the chapters of Nero
    position = 8 if chpl.read(0, 1)[0] else 4
    for _ in range(chpl.read(position, 1)[0]):
        start, size = chpl.unpack(">QB", position + 1)
        string = chpl.read(position + 10, size).decode("utf-8", "replace")
        yield Chapter(timedelta(microseconds=start // 10), enabled=True, string=string)
        position += 9 + size


class MP4:
    """MP4 and QuickTime files. It has the attributes of `MKV`, except `tags`."""

    def __init__(self, stream: BinaryIO):
        self.info = None
        self.video_tracks = []
        self.audio_tracks = []
        self.subtitle_tracks = []
        self.chapters = []

        try:
            boxes = isobmff.parse(stream)
            moov = next((box for box in boxes if box.type == "moov"), None)
            if moov is None:
                raise MalformedMP4Error("No moov found")
            self._read_tracks(moov)
        except ParserError as e:
            raise MalformedMP4Error(f"Parsing error: {e}") from e
        try:
            self.info = _read_info(moov, boxes)
        except ParserError as e:
            logger.warning("Skipping damaged mvhd: %r", e)

    def _read_tracks(self, moov):
        traks = [box for box in moov.children() if box.type == "trak"]
        chapter_ids = {i for trak in traks for i in _read_optional(_read_references, trak, "chap", default=())}
        forced_ids = {i for trak in traks for i in _read_optional(_read_references, trak, "forc", default=())}
        chapter_trak = None
        for trak in traks:
            handler = trak.get("mdia", "hdlr").read(8, 4).decode("latin-1")
            type = TRACK_TYPES.get(handler)
            if type is None:
                logger.debug("Track with handler %s ignored", handler)
                continue
            _, number = isobmff.read_track_header(trak.get("tkhd"))
            if number in chapter_ids:
                if type == SUBTITLE_TRACK:
                    chapter_trak = chapter_trak or trak
                continue
            track = _read_track(trak, type, number in forced_ids)
            {
                VIDEO_TRACK: self.video_tracks,
                AUDIO_TRACK: self.audio_tracks,
                SUBTITLE_TRACK: self.subtitle_tracks,
            }[type].append(track)
        self._read_chapters(moov, chapter_trak)

    def _read_chapters(self, moov, chapter_trak):
        try:
            if chapter_trak:
                self.chapters = list(_read_chapter_track(chapter_trak))
            elif chpl := moov.find("udta", "chpl"):
                self.chapters = list(_read_chapter_list(chpl))
        except ParserError as e:
            logger.warning("Skipping damaged chapters: %r", e)

    def to_dict(self):
        return {
            "info": dict(vars(self.info)) if self.info else None,
            "video_tracks": [dict(vars(t)) for t in self.video_tracks],
            "audio_tracks": [dict(vars(t)) for t in self.audio_tracks],
            "subtitle_tracks": [dict(vars(t)) for t in self.subtitle_tracks],
            "chapters": [dict(vars(c)) for c in self.chapters],
        }

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} "
            f"[{self.info!r}, {self.video_tracks!r}, {self.audio_tracks!r}, {self.subtitle_tracks!r}]>"
        )
