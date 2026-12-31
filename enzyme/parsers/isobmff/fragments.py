import logging
from collections.abc import Iterable
from struct import iter_unpack

from ...exceptions import ParserError
from .core import Box
from .headers import read_header, read_track_header

__all__ = ["read_fragments_duration"]
logger = logging.getLogger(__name__)


def read_fragments_duration(moov: Box, boxes: Iterable[Box]) -> float:
    """Return the time between the first and the last sample of the longest track, in seconds.

    `boxes` has the `moof` boxes.
    """
    tracks = {}
    for trak in moov.children():
        if trak.type == "trak":
            mdhd = read_header(trak.get("mdia", "mdhd"))
            track_id = read_track_header(trak.get("tkhd")).track_id
            tracks[track_id] = _FragmentedTrack(mdhd.timescale, mdhd.duration)
    for box in moov.get("mvex").children():
        track_id, sample_duration = box.unpack(">L4xL", 4) if box.type == "trex" else (None, 0)
        if track_id in tracks:
            tracks[track_id].sample_duration = sample_duration
    try:
        for moof in boxes:
            for traf in moof.children() if moof.type == "moof" else ():
                if traf.type == "traf" and (track := tracks.get(traf.get("tfhd").unpack(">L", 4)[0])):
                    track.read_fragment(traf)
    except ParserError as e:
        logger.warning("Skipping the fragments after a damaged one: %r", e)
    return max(((t.end - (t.start or 0)) / t.timescale for t in tracks.values() if t.timescale), default=0)


class _FragmentedTrack:
    def __init__(self, timescale, duration):
        self.timescale = timescale
        self.sample_duration = 0
        # The fragments of a live recording can start at any time
        self.start = 0 if duration else None
        self.end = duration

    def read_fragment(self, traf):
        tfhd = traf.get("tfhd")
        flags = tfhd.unpack(">L")[0]
        sample_duration = self.sample_duration
        if flags & 0x08:
            sample_duration = tfhd.unpack(">L", 8 + (8 if flags & 0x01 else 0) + (4 if flags & 0x02 else 0))[0]
        for box in traf.children():
            if box.type == "tfdt":
                self.end = box.unpack(">Q" if box.read(0, 1)[0] == 1 else ">L", 4)[0]
                if self.start is None:
                    self.start = self.end
            elif box.type == "trun":
                self.end += _read_run_duration(box, sample_duration)


def _read_run_duration(trun, sample_duration):
    flags, count = trun.unpack(">LL")
    if not flags & 0x100:
        return count * sample_duration
    offset = 8 + (4 if flags & 0x01 else 0) + (4 if flags & 0x04 else 0)
    fields = sum(1 for flag in (0x100, 0x200, 0x400, 0x800) if flags & flag)
    return sum(sample[0] for sample in iter_unpack(f">{fields}L", trun.read(offset, count * fields * 4)))
