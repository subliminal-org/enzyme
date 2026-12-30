import io
import logging
from datetime import timedelta

from .exceptions import MalformedMKVError, ParserError, ReadError
from .parsers import ebml

__all__ = [
    "AUDIO_TRACK",
    "MKV",
    "SUBTITLE_TRACK",
    "VIDEO_TRACK",
    "AudioTrack",
    "Chapter",
    "Info",
    "SimpleTag",
    "SubtitleTrack",
    "Tag",
    "Track",
    "VideoTrack",
]
logger = logging.getLogger(__name__)


# Track types
VIDEO_TRACK, AUDIO_TRACK, SUBTITLE_TRACK = 0x01, 0x02, 0x11


def _get_languages(element, name):
    # A chapter can have several of each: use the first one
    first = {e.name: e.data for e in reversed(element.data)}
    language_ietf = first.get(f"{name}BCP47")
    # The specification ignores `name`, and so its default, next to its BCP 47 version
    default = element.defaults.get(name) if language_ietf is None else None
    return first.get(name, default), language_ietf


def _find_segment(stream, specs):
    # Stop at the Segment: going past it fails when its size is unknown, as in a live recording
    while True:
        try:
            element = ebml.parse_element(stream, specs)
            if element is None:
                continue
            if element.name == "Segment":
                return element
            if element.type == ebml.MASTER:
                ebml.seek(stream, element.size, io.SEEK_CUR)
        except ReadError as e:
            raise MalformedMKVError("No Segment found") from e


def _load_element(stream, specs, name, position):
    ebml.seek(stream, position)
    element = ebml.parse_element(stream, specs)
    if element is None or element.name != name:
        raise MalformedMKVError(f"No {name} found")
    element.load(stream, specs, ignore_element_names=["Void", "CRC-32"])
    return element


class MKV:
    """Matroska Video file

    :param stream: seekable file-like object

    """

    def __init__(self, stream, recurse_seek_head=False):
        # default attributes
        self.info = None
        self.video_tracks = []
        self.audio_tracks = []
        self.subtitle_tracks = []
        self.chapters = []
        self.tags = []

        # keep track of the elements parsed
        self.recurse_seek_head = recurse_seek_head
        self._parsed_positions = set()

        try:
            # get the Segment element
            logger.info("Reading Segment element")
            specs = ebml.get_matroska_specs()
            segment = _find_segment(stream, specs)

            # get and recursively parse the SeekHead element
            logger.info("Reading SeekHead element")
            seek_head = _load_element(stream, specs, "SeekHead", segment.position)
            self._parse_seekhead(seek_head, segment, stream, specs)
        except (ParserError, RecursionError) as e:
            raise MalformedMKVError(f"Parsing error: {e}") from e
        except KeyError as e:
            raise MalformedMKVError(f"Missing or repeated element: {e}") from e

    def _parse_seekhead(self, seek_head, segment, stream, specs):
        for seek in seek_head:
            if seek.name != "Seek":
                continue
            element_id = ebml.read_element_id(seek["SeekID"].data)
            if element_id not in specs:
                logger.warning("Skipping an element that is not in the specs")
                continue
            element_name = specs[element_id].name
            element_position = seek["SeekPosition"].data + segment.position
            if (element_name, element_position) in self._parsed_positions:
                logger.warning("Skipping already parsed %s element at position %d", element_name, element_position)
                continue
            self._parsed_positions.add((element_name, element_position))
            if element_name not in ("Info", "Tracks", "Chapters", "Tags") and not (
                element_name == "SeekHead" and self.recurse_seek_head
            ):
                logger.debug("Element %s ignored", element_name)
                continue
            logger.info("Processing element %s from SeekHead at position %d", element_name, element_position)
            try:
                element = _load_element(stream, specs, element_name, element_position)
                self._read_element(element)
            except (MalformedMKVError, ParserError, KeyError, RecursionError) as e:
                if element_name == "Tracks":
                    raise
                logger.warning("Skipping damaged %s element at position %d: %r", element_name, element_position, e)
                continue
            # Not in the try block: damaged tracks in this SeekHead are an error
            if element_name == "SeekHead":
                self._parse_seekhead(element, segment, stream, specs)

    def _read_element(self, element):
        if element.name == "Info":
            self.info = Info.fromelement(element)
        elif element.name == "Tracks":
            tracks = [t for t in element if t.name == "TrackEntry"]
            self.video_tracks.extend([VideoTrack.fromelement(t) for t in tracks if t["TrackType"].data == VIDEO_TRACK])
            self.audio_tracks.extend([AudioTrack.fromelement(t) for t in tracks if t["TrackType"].data == AUDIO_TRACK])
            self.subtitle_tracks.extend(
                [SubtitleTrack.fromelement(t) for t in tracks if t["TrackType"].data == SUBTITLE_TRACK]
            )
        elif element.name == "Chapters":
            editions = [e for e in element if e.name == "EditionEntry"]
            if editions:
                self.chapters.extend([Chapter.fromelement(c) for c in editions[0] if c.name == "ChapterAtom"])
        elif element.name == "Tags":
            self.tags.extend([Tag.fromelement(t) for t in element if t.name == "Tag"])

    def to_dict(self):
        return {
            "info": self.info.__dict__ if self.info else None,
            "video_tracks": [t.__dict__ for t in self.video_tracks],
            "audio_tracks": [t.__dict__ for t in self.audio_tracks],
            "subtitle_tracks": [t.__dict__ for t in self.subtitle_tracks],
            "chapters": [c.__dict__ for c in self.chapters],
            "tags": [t.__dict__ for t in self.tags],
        }

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} "
            f"[{self.info!r}, {self.video_tracks!r}, {self.audio_tracks!r}, {self.subtitle_tracks!r}]>"
        )


class Info:
    """Object for the Info EBML element"""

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
    def fromelement(cls, element):
        """Load the :class:`Info` from an :class:`~enzyme.parsers.ebml.Element`

        :param element: the Info element
        :type element: :class:`~enzyme.parsers.ebml.Element`

        """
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
    """Base object for the Tracks EBML element"""

    def __init__(
        self,
        type=None,
        number=None,
        name=None,
        language=None,
        enabled=None,
        default=None,
        forced=None,
        lacing=None,  # @ReservedAssignment
        codec_id=None,
        codec_name=None,
        language_ietf=None,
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

    @classmethod
    def fromelement(cls, element):
        """Load the :class:`Track` from an :class:`~enzyme.parsers.ebml.Element`

        :param element: the Track element
        :type element: :class:`~enzyme.parsers.ebml.Element`

        """
        type = element.get("TrackType")  # @ReservedAssignment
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
        )

    def __repr__(self):
        return f"<{self.__class__.__name__} [{self.number}, name={self.name!r}, language={self.language}]>"

    def __str__(self):
        return str(self.__dict__)


class VideoTrack(Track):
    """Object for the Tracks EBML element with :data:`VIDEO_TRACK` TrackType"""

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

    @classmethod
    def fromelement(cls, element):
        """Load the :class:`VideoTrack` from an :class:`~enzyme.parsers.ebml.Element`

        :param element: the Track element with :data:`VIDEO_TRACK` TrackType
        :type element: :class:`~enzyme.parsers.ebml.Element`

        """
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
        return videotrack

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} [{self.number}, {self.width}x{self.height}, {self.codec_id}, "
            f"name={self.name!r}, language={self.language}]>"
        )

    def __str__(self):
        return str(self.__dict__)


class AudioTrack(Track):
    """Object for the Tracks EBML element with :data:`AUDIO_TRACK` TrackType"""

    def __init__(
        self, sampling_frequency=None, channels=None, output_sampling_frequency=None, bit_depth=None, **kwargs
    ):
        super().__init__(**kwargs)
        self.sampling_frequency = sampling_frequency
        self.channels = channels
        self.output_sampling_frequency = output_sampling_frequency
        self.bit_depth = bit_depth

    @classmethod
    def fromelement(cls, element):
        """Load the :class:`AudioTrack` from an :class:`~enzyme.parsers.ebml.Element`

        :param element: the Track element with :data:`AUDIO_TRACK` TrackType
        :type element: :class:`~enzyme.parsers.ebml.Element`

        """
        audiotrack = super().fromelement(element)
        audiotrack.sampling_frequency = element["Audio"].get("SamplingFrequency")
        audiotrack.channels = element["Audio"].get("Channels")
        audiotrack.output_sampling_frequency = element["Audio"].get("OutputSamplingFrequency")
        audiotrack.bit_depth = element["Audio"].get("BitDepth")
        return audiotrack

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} [{self.number}, {self.channels} channel(s), {self.sampling_frequency:.0f}Hz, "
            f"{self.codec_id}, name={self.name!r}, language={self.language}]>"
        )


class SubtitleTrack(Track):
    """Object for the Tracks EBML element with :data:`SUBTITLE_TRACK` TrackType"""

    pass


class Tag:
    """Object for the Tag EBML element"""

    def __init__(self, targets=None, simpletags=None):
        self.targets = targets if targets is not None else []
        self.simpletags = simpletags if simpletags is not None else []

    @classmethod
    def fromelement(cls, element):
        """Load the :class:`Tag` from an :class:`~enzyme.parsers.ebml.Element`

        :param element: the Tag element
        :type element: :class:`~enzyme.parsers.ebml.Element`

        """
        # get() raises on master elements
        targets = element["Targets"] if "Targets" in element else []  # noqa: SIM401
        simpletags = [SimpleTag.fromelement(s) for s in element if s.name == "SimpleTag"]
        return cls(targets, simpletags)

    def __repr__(self):
        return f"<{self.__class__.__name__} [targets={self.targets!r}, simpletags={self.simpletags!r}]>"


class SimpleTag:
    """Object for the SimpleTag EBML element"""

    def __init__(self, name, language="und", default=True, string=None, binary=None, language_ietf=None):
        self.name = name
        self.language = language
        self.language_ietf = language_ietf
        self.default = default
        self.string = string
        self.binary = binary

    @classmethod
    def fromelement(cls, element):
        """Load the :class:`SimpleTag` from an :class:`~enzyme.parsers.ebml.Element`

        :param element: the SimpleTag element
        :type element: :class:`~enzyme.parsers.ebml.Element`

        """
        name = element.get("TagName")
        language = element.get("TagLanguage")
        language_ietf = element.get("TagLanguageBCP47")
        default = bool(element.get("TagDefault"))
        string = element.get("TagString")
        binary = element.get("TagBinary")
        return cls(name, language, default, string, binary, language_ietf)

    def __repr__(self):
        return (
            f"<{self.__class__.__name__} "
            f"[{self.name}, language={self.language}, default={self.default}, string={self.string}]>"
        )


class Chapter:
    """Object for the ChapterAtom and ChapterDisplay EBML element

    .. note::
        For the sake of simplicity, it is assumed that the ChapterAtom element
        has no more than 1 ChapterDisplay child element and informations it contains
        are merged into the :class:`Chapter`

    """

    def __init__(self, start, hidden=False, enabled=False, end=None, string=None, language=None, language_ietf=None):
        self.start = start
        self.hidden = hidden
        self.enabled = enabled
        self.end = end
        self.string = string
        self.language = language
        self.language_ietf = language_ietf

    @classmethod
    def fromelement(cls, element):
        """Load the :class:`Chapter` from an :class:`~enzyme.parsers.ebml.Element`

        :param element: the ChapterAtom element
        :type element: :class:`~enzyme.parsers.ebml.Element`

        """
        start = timedelta(microseconds=element["ChapterTimeStart"].data // 1000)
        hidden = bool(element.get("ChapterFlagHidden"))
        enabled = bool(element.get("ChapterFlagEnabled"))
        end = element.get("ChapterTimeEnd")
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
