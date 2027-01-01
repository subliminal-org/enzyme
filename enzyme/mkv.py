import io
import logging
import zlib
from dataclasses import dataclass
from datetime import timedelta
from enum import IntEnum
from typing import BinaryIO

from .exceptions import MalformedMKVError, ParserError, ReadError
from .parsers import ebml

__all__ = [
    "AUDIO_TRACK",
    "MKV",
    "SUBTITLE_TRACK",
    "VIDEO_TRACK",
    "AudioTrack",
    "Chapter",
    "Colour",
    "Info",
    "MasteringMetadata",
    "SimpleTag",
    "SubtitleTrack",
    "Tag",
    "Targets",
    "Track",
    "TransferCharacteristics",
    "VideoTrack",
]
logger = logging.getLogger(__name__)


VIDEO_TRACK, AUDIO_TRACK, SUBTITLE_TRACK = 0x01, 0x02, 0x11
MAX_JUNK = 4096
# For the whole file: positions in a SeekHead can lead to the same data many times
MAX_ELEMENTS = 250_000
MAX_DATA_SIZE = 16 * 1024 * 1024
MAX_CRC_SIZE = 16 * 1024 * 1024


def _get_languages(element, name):
    # A chapter can have several of each: use the first one
    first = {e.name: e.data for e in reversed(element.data)}
    language_ietf = first.get(f"{name}BCP47")
    # The specification ignores `name`, and so its default, next to its BCP 47 version
    default = element.defaults.get(name) if language_ietf is None else None
    return first.get(name, default), language_ietf


def _get_optional_flag(element, name):
    value = element.get(name)
    return None if value is None else bool(value)


def _find_segment(stream, specs, limits):
    # Stop at the Segment: going past it fails when its size is unknown, as in a live recording
    while True:
        try:
            element = ebml.parse_element_header(stream, specs, limits)
            if element is None:
                continue
            if element.name == "Segment":
                return element
            ebml.seek(stream, element.size, io.SEEK_CUR)
        except ReadError as e:
            raise MalformedMKVError("No Segment found") from e


def _skip_junk(stream):
    # The official test4.mkv has 134 line feeds at the start of its Segment
    for _ in range(MAX_JUNK):
        position = stream.tell()
        if ebml.read_element_id(stream) is not None:
            ebml.seek(stream, position)
            return


def _iter_segment(stream, specs, position, limits):
    """Give the name and position of the elements before the first Cluster."""
    while True:
        try:
            ebml.seek(stream, position)
            _skip_junk(stream)
            position = stream.tell()
            element = ebml.parse_element_header(stream, specs, limits)
            if element is not None:
                # The size of the Segment can be unknown: only another root element ends it
                if element.name == "Cluster" or element.level == 0:
                    return
                yield element.name, position
                ebml.seek(stream, element.position + element.size)
            position = stream.tell()
        except ParserError:
            return


def _has_wrong_crc(stream, specs, element):
    if element.size == 0:
        return False
    ebml.seek(stream, element.position)
    crc = ebml.parse_element_header(stream, specs)
    if crc is None or crc.name != "CRC-32" or crc.size > element.size:
        return False
    expected = int.from_bytes(stream.read(crc.size), "little")
    data = stream.read(max(element.position + element.size - stream.tell(), 0))
    return zlib.crc32(data) != expected


def _load_element(stream, specs, name, position, limits):
    ebml.seek(stream, position)
    element = ebml.parse_element_header(stream, specs, limits)
    if element is None or element.name != name:
        raise MalformedMKVError(f"No {name} found")
    element.load(stream, specs, ignore_element_names=["Void", "CRC-32"], limits=limits)
    return element


def _read_seekhead(seek_head, specs):
    seeks = []
    for seek in seek_head:
        if seek.name != "Seek":
            continue
        element_id = ebml.read_element_id(seek["SeekID"].data)
        if element_id not in specs:
            logger.warning("Skipping an element that is not in the specs")
            continue
        seeks.append((specs[element_id].name, seek["SeekPosition"].data))
    return seeks


def _to_dict(value):
    if isinstance(value, list):
        return [_to_dict(v) for v in value]
    if isinstance(value, dict):
        return {k: _to_dict(v) for k, v in value.items()}
    if isinstance(value, (Info, Track, Colour, MasteringMetadata, Chapter, Tag, Targets, SimpleTag)):
        return _to_dict(vars(value))
    return value


class MKV:
    def __init__(self, stream: BinaryIO):
        self.info = None
        self.video_tracks = []
        self.audio_tracks = []
        self.subtitle_tracks = []
        self.chapters = []
        self.tags = []

        self._parsed_positions = set()
        self._parsed_names = set()
        self._tracks_error = None
        self._limits = ebml.Limits(MAX_ELEMENTS, MAX_DATA_SIZE)
        self._crc_size = MAX_CRC_SIZE

        try:
            logger.info("Reading Segment element")
            specs = ebml.get_matroska_specs()
            segment = _find_segment(stream, specs, self._limits)
            self._read_segment(segment, stream, specs)
        except (ParserError, RecursionError) as e:
            raise MalformedMKVError(f"Parsing error: {e}") from e
        except KeyError as e:
            raise MalformedMKVError(f"Missing or repeated element: {e}") from e

    def _read_segment(self, segment, stream, specs):
        for name, position in _iter_segment(stream, specs, segment.position, self._limits):
            self._read_position(name, position, segment, stream, specs)
            if "SeekHead" in self._parsed_names:
                break
        if "Tracks" in self._parsed_names:
            return
        if self._tracks_error:
            raise MalformedMKVError(f"Damaged Tracks element: {self._tracks_error}")
        if "SeekHead" not in self._parsed_names:
            raise MalformedMKVError("No SeekHead or Tracks found")

    def _read_position(self, name, position, segment, stream, specs):
        if name not in ("SeekHead", "Info", "Tracks", "Chapters", "Tags"):
            logger.debug("Element %s ignored", name)
            return
        if (name, position) in self._parsed_positions:
            logger.warning("Skipping already parsed %s element at position %d", name, position)
            return
        # These can be repeated: the first valid one counts
        if name in ("Info", "Tracks", "Chapters") and name in self._parsed_names:
            logger.debug("Skipping repeated %s element at position %d", name, position)
            return
        self._parsed_positions.add((name, position))
        logger.info("Processing element %s at position %d", name, position)
        seeks = []
        try:
            element = _load_element(stream, specs, name, position, self._limits)
            self._check_crc(element, stream, specs, position)
            if name == "SeekHead":
                seeks = _read_seekhead(element, specs)
            else:
                self._read_element(element)
        except (MalformedMKVError, ParserError, KeyError, RecursionError) as e:
            logger.warning("Skipping damaged %s element at position %d: %r", name, position, e)
            if name == "Tracks":
                self._tracks_error = self._tracks_error or repr(e)
            return
        self._parsed_names.add(name)
        for seek_name, seek_position in seeks:
            self._read_position(seek_name, segment.position + seek_position, segment, stream, specs)

    def _check_crc(self, element, stream, specs, position):
        if element.size > self._crc_size:
            return
        self._crc_size -= element.size
        if _has_wrong_crc(stream, specs, element):
            logger.warning("The %s element at position %d doesn't match its CRC-32", element.name, position)

    def _read_element(self, element):
        if element.name == "Info":
            self.info = Info.fromelement(element)
        elif element.name == "Tracks":
            tracks = [t for t in element if t.name == "TrackEntry"]
            self.video_tracks, self.audio_tracks, self.subtitle_tracks = (
                [cls.fromelement(t) for t in tracks if t["TrackType"].data == type]
                for cls, type in ((VideoTrack, VIDEO_TRACK), (AudioTrack, AUDIO_TRACK), (SubtitleTrack, SUBTITLE_TRACK))
            )
        elif element.name == "Chapters":
            editions = [e for e in element if e.name == "EditionEntry"]
            if editions:
                self.chapters = [Chapter.fromelement(c) for c in editions[0] if c.name == "ChapterAtom"]
        elif element.name == "Tags":
            self.tags.extend([Tag.fromelement(t) for t in element if t.name == "Tag"])

    def to_dict(self):
        names = ("info", "video_tracks", "audio_tracks", "subtitle_tracks", "chapters", "tags")
        return {name: _to_dict(getattr(self, name)) for name in names}

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} "
            f"[{self.info!r}, {self.video_tracks!r}, {self.audio_tracks!r}, {self.subtitle_tracks!r}]>"
        )


class Info:
    def __init__(
        self, title=None, duration=None, date_utc=None, timestamp_scale=None, muxing_app=None, writing_app=None
    ):
        self.title = title
        try:
            self.duration = (
                timedelta(microseconds=duration * (timestamp_scale or 1000000) // 1000) if duration else None
            )
        except (OverflowError, ValueError) as e:
            raise MalformedMKVError(f"Invalid duration: {duration}") from e
        self.date_utc = date_utc
        self.muxing_app = muxing_app
        self.writing_app = writing_app

    @classmethod
    def fromelement(cls, element: ebml.MasterElement):
        title = element.get("Title")
        duration = element.get("Duration")
        date_utc = element.get("DateUTC")
        timestamp_scale = element.get("TimestampScale")
        muxing_app = element.get("MuxingApp")
        writing_app = element.get("WritingApp")
        return cls(title, duration, date_utc, timestamp_scale, muxing_app, writing_app)

    def __repr__(self):
        return f"<{self.__class__.__name__} [title={self.title!r}, duration={self.duration}, date={self.date_utc}]>"

    def __str__(self):
        return repr(self.__dict__)


class Track:
    """The flags from `hearing_impaired` to `commentary` are None when they are not in the file.

    `default_duration` is the duration of a frame, in nanoseconds.
    """

    def __init__(
        self,
        type=None,
        number=None,
        name=None,
        language=None,
        enabled=None,
        default=None,
        forced=None,
        lacing=None,
        codec_id=None,
        codec_name=None,
        language_ietf=None,
        uid=None,
        hearing_impaired=None,
        visual_impaired=None,
        text_descriptions=None,
        original=None,
        commentary=None,
        default_duration=None,
    ):
        self.type = type
        self.number = number
        self.name = name
        self.language = language
        self.language_ietf = language_ietf
        self.enabled = enabled
        self.default = default
        self.forced = forced
        self.lacing = lacing
        self.codec_id = codec_id
        self.codec_name = codec_name
        self.uid = uid
        self.hearing_impaired = hearing_impaired
        self.visual_impaired = visual_impaired
        self.text_descriptions = text_descriptions
        self.original = original
        self.commentary = commentary
        self.default_duration = default_duration

    @classmethod
    def fromelement(cls, element: ebml.MasterElement):
        type = element.get("TrackType")
        number = element.get("TrackNumber", 0)
        name = element.get("Name")
        language, language_ietf = _get_languages(element, "Language")
        enabled = bool(element.get("FlagEnabled"))
        default = bool(element.get("FlagDefault"))
        forced = bool(element.get("FlagForced"))
        lacing = bool(element.get("FlagLacing"))
        codec_id = element.get("CodecID")
        codec_name = element.get("CodecName")
        return cls(
            type=type,
            number=number,
            name=name,
            language=language,
            language_ietf=language_ietf,
            enabled=enabled,
            default=default,
            forced=forced,
            lacing=lacing,
            codec_id=codec_id,
            codec_name=codec_name,
            uid=element.get("TrackUID"),
            hearing_impaired=_get_optional_flag(element, "FlagHearingImpaired"),
            visual_impaired=_get_optional_flag(element, "FlagVisualImpaired"),
            text_descriptions=_get_optional_flag(element, "FlagTextDescriptions"),
            original=_get_optional_flag(element, "FlagOriginal"),
            commentary=_get_optional_flag(element, "FlagCommentary"),
            # The specification forbids 0
            default_duration=element.get("DefaultDuration") or None,
        )

    def __repr__(self):
        return f"<{self.__class__.__name__} [{self.number}, name={self.name!r}, language={self.language!r}]>"

    def __str__(self):
        return str(self.__dict__)


@dataclass(kw_only=True)
class MasteringMetadata:
    """The screen on which the colours were chosen. The luminances are in cd/m²."""

    primary_r_chromaticity_x: float | None = None
    primary_r_chromaticity_y: float | None = None
    primary_g_chromaticity_x: float | None = None
    primary_g_chromaticity_y: float | None = None
    primary_b_chromaticity_x: float | None = None
    primary_b_chromaticity_y: float | None = None
    white_point_chromaticity_x: float | None = None
    white_point_chromaticity_y: float | None = None
    luminance_max: float | None = None
    luminance_min: float | None = None

    @classmethod
    def fromelement(cls, element: ebml.MasterElement):
        return cls(
            primary_r_chromaticity_x=element.get("PrimaryRChromaticityX"),
            primary_r_chromaticity_y=element.get("PrimaryRChromaticityY"),
            primary_g_chromaticity_x=element.get("PrimaryGChromaticityX"),
            primary_g_chromaticity_y=element.get("PrimaryGChromaticityY"),
            primary_b_chromaticity_x=element.get("PrimaryBChromaticityX"),
            primary_b_chromaticity_y=element.get("PrimaryBChromaticityY"),
            white_point_chromaticity_x=element.get("WhitePointChromaticityX"),
            white_point_chromaticity_y=element.get("WhitePointChromaticityY"),
            luminance_max=element.get("LuminanceMax"),
            luminance_min=element.get("LuminanceMin"),
        )


class TransferCharacteristics(IntEnum):
    """PQ and HLG are for HDR videos."""

    BT709 = 1
    UNSPECIFIED = 2
    GAMMA22 = 4
    GAMMA28 = 5
    SMPTE170M = 6
    SMPTE240M = 7
    LINEAR = 8
    LOG = 9
    LOG_SQRT = 10
    IEC61966_2_4 = 11
    BT1361 = 12
    SRGB = 13
    BT2020_10BIT = 14
    BT2020_12BIT = 15
    PQ = 16
    SMPTE428 = 17
    HLG = 18


def _get_transfer_characteristics(element):
    value = element.get("TransferCharacteristics")
    return TransferCharacteristics(value) if value in set(TransferCharacteristics) else value


@dataclass(kw_only=True)
class Colour:
    """The numbers are those of the specification.

    When unspecified, `matrix_coefficients` and `primaries` are 2, and `bits_per_channel`, `range` and the chroma
    sitings are 0. `transfer_characteristics` is a plain number when it is not one of `TransferCharacteristics`.
    """

    matrix_coefficients: int | None = None
    bits_per_channel: int | None = None
    chroma_subsampling_horz: int | None = None
    chroma_subsampling_vert: int | None = None
    cb_subsampling_horz: int | None = None
    cb_subsampling_vert: int | None = None
    chroma_siting_horz: int | None = None
    chroma_siting_vert: int | None = None
    range: int | None = None
    transfer_characteristics: TransferCharacteristics | int | None = None
    primaries: int | None = None
    max_cll: int | None = None
    max_fall: int | None = None
    mastering_metadata: MasteringMetadata | None = None

    @classmethod
    def fromelement(cls, element: ebml.MasterElement):
        return cls(
            matrix_coefficients=element.get("MatrixCoefficients"),
            bits_per_channel=element.get("BitsPerChannel"),
            chroma_subsampling_horz=element.get("ChromaSubsamplingHorz"),
            chroma_subsampling_vert=element.get("ChromaSubsamplingVert"),
            cb_subsampling_horz=element.get("CbSubsamplingHorz"),
            cb_subsampling_vert=element.get("CbSubsamplingVert"),
            chroma_siting_horz=element.get("ChromaSitingHorz"),
            chroma_siting_vert=element.get("ChromaSitingVert"),
            range=element.get("Range"),
            transfer_characteristics=_get_transfer_characteristics(element),
            primaries=element.get("Primaries"),
            max_cll=element.get("MaxCLL"),
            max_fall=element.get("MaxFALL"),
            mastering_metadata=(
                MasteringMetadata.fromelement(element["MasteringMetadata"]) if "MasteringMetadata" in element else None
            ),
        )


class VideoTrack(Track):
    def __init__(
        self,
        width=0,
        height=0,
        interlaced=False,
        stereo_mode=None,
        crop=None,
        display_width=None,
        display_height=None,
        display_unit=None,
        aspect_ratio_type=None,
        colour=None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.width = width
        self.height = height
        self.interlaced = interlaced
        self.stereo_mode = stereo_mode
        self.crop = crop
        self.display_width = display_width
        self.display_height = display_height
        self.display_unit = display_unit
        self.aspect_ratio_type = aspect_ratio_type
        self.colour = colour

    @classmethod
    def fromelement(cls, element: ebml.MasterElement):
        videotrack = super().fromelement(element)
        videotrack.width = element["Video"].get("PixelWidth", 0)
        videotrack.height = element["Video"].get("PixelHeight", 0)
        videotrack.interlaced = element["Video"].get("FlagInterlaced") == 1
        videotrack.stereo_mode = element["Video"].get("StereoMode")
        videotrack.crop = {
            side: element["Video"].get(f"PixelCrop{side.capitalize()}") for side in ("top", "bottom", "left", "right")
        }
        videotrack.display_width = element["Video"].get("DisplayWidth")
        videotrack.display_height = element["Video"].get("DisplayHeight")
        videotrack.display_unit = element["Video"].get("DisplayUnit")
        videotrack.aspect_ratio_type = element["Video"].get("AspectRatioType")
        if "Colour" in element["Video"]:
            videotrack.colour = Colour.fromelement(element["Video"]["Colour"])
        return videotrack

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} [{self.number}, {self.width}x{self.height}, {self.codec_id!r}, "
            f"name={self.name!r}, language={self.language!r}]>"
        )

    def __str__(self):
        return str(self.__dict__)


class AudioTrack(Track):
    def __init__(
        self, sampling_frequency=None, channels=None, output_sampling_frequency=None, bit_depth=None, **kwargs
    ):
        super().__init__(**kwargs)
        self.sampling_frequency = sampling_frequency
        self.channels = channels
        self.output_sampling_frequency = output_sampling_frequency
        self.bit_depth = bit_depth

    @classmethod
    def fromelement(cls, element: ebml.MasterElement):
        audiotrack = super().fromelement(element)
        audiotrack.sampling_frequency = element["Audio"].get("SamplingFrequency")
        audiotrack.channels = element["Audio"].get("Channels")
        audiotrack.output_sampling_frequency = element["Audio"].get("OutputSamplingFrequency")
        audiotrack.bit_depth = element["Audio"].get("BitDepth")
        return audiotrack

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} [{self.number}, {self.channels} channel(s), {self.sampling_frequency:.0f}Hz, "
            f"{self.codec_id!r}, name={self.name!r}, language={self.language!r}]>"
        )


class SubtitleTrack(Track):
    pass


class Tag:
    def __init__(self, targets=None, simpletags=None):
        self.targets = targets if targets is not None else Targets()
        self.simpletags = simpletags if simpletags is not None else []

    @classmethod
    def fromelement(cls, element: ebml.MasterElement):
        targets = Targets.fromelement(element["Targets"]) if "Targets" in element else None
        simpletags = [SimpleTag.fromelement(s) for s in element if s.name == "SimpleTag"]
        return cls(targets, simpletags)

    def __repr__(self):
        return f"<{self.__class__.__name__} [targets={self.targets!r}, simpletags={self.simpletags!r}]>"


class Targets:
    """What a tag describes: everything in the file when it has no UID."""

    def __init__(
        self, type_value=50, type=None, track_uids=None, edition_uids=None, chapter_uids=None, attachment_uids=None
    ):
        self.type_value = type_value
        self.type = type
        self.track_uids = track_uids if track_uids is not None else []
        self.edition_uids = edition_uids if edition_uids is not None else []
        self.chapter_uids = chapter_uids if chapter_uids is not None else []
        self.attachment_uids = attachment_uids if attachment_uids is not None else []

    @classmethod
    def fromelement(cls, element: ebml.MasterElement):
        uids = {
            f"{name.lower()}_uids": [e.data for e in element if e.name == f"Tag{name}UID"]
            for name in ("Track", "Edition", "Chapter", "Attachment")
        }
        return cls(element.get("TargetTypeValue"), element.get("TargetType"), **uids)

    def __repr__(self):
        return f"<{self.__class__.__name__} [{self.type_value}, type={self.type!r}]>"


class SimpleTag:
    def __init__(self, name, language="und", default=True, string=None, binary=None, language_ietf=None):
        self.name = name
        self.language = language
        self.language_ietf = language_ietf
        self.default = default
        self.string = string
        self.binary = binary

    @classmethod
    def fromelement(cls, element: ebml.MasterElement):
        name = element.get("TagName")
        language, language_ietf = _get_languages(element, "TagLanguage")
        default = bool(element.get("TagDefault"))
        string = element.get("TagString")
        binary = element.get("TagBinary")
        if binary is not None:
            binary = binary.getvalue()
        return cls(name, language, default, string, binary, language_ietf)

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} "
            f"[{self.name!r}, language={self.language!r}, default={self.default}, string={self.string!r}]>"
        )


class Chapter:
    """Only has the first ChapterDisplay of the ChapterAtom."""

    def __init__(self, start, hidden=False, enabled=False, end=None, string=None, language=None, language_ietf=None):
        self.start = start
        self.hidden = hidden
        self.enabled = enabled
        self.end = end
        self.string = string
        self.language = language
        self.language_ietf = language_ietf

    @classmethod
    def fromelement(cls, element: ebml.MasterElement):
        start = timedelta(microseconds=element["ChapterTimeStart"].data // 1000)
        hidden = bool(element.get("ChapterFlagHidden"))
        enabled = bool(element.get("ChapterFlagEnabled"))
        end = element.get("ChapterTimeEnd")
        if end is not None:
            end = timedelta(microseconds=end // 1000)
        chapterdisplays = [c for c in element if c.name == "ChapterDisplay"]
        if len(chapterdisplays) > 1:
            logger.warning(
                "More than 1 (%d) ChapterDisplay element in the ChapterAtom, using the first one", len(chapterdisplays)
            )
        if chapterdisplays:
            string = chapterdisplays[0].get("ChapString")
            language, language_ietf = _get_languages(chapterdisplays[0], "ChapLanguage")
            return cls(start, hidden, enabled, end, string, language, language_ietf)
        return cls(start, hidden, enabled, end)

    def __repr__(self):
        return f"<{self.__class__.__name__} [{self.start}, enabled={self.enabled}]>"
