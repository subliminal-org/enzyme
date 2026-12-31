from typing import NamedTuple

from .core import Box

__all__ = ["Header", "TrackHeader", "read_header", "read_track_header"]


class Header(NamedTuple):
    creation_time: int
    modification_time: int
    timescale: int
    # 0 when unknown
    duration: int


class TrackHeader(NamedTuple):
    creation_time: int
    modification_time: int
    track_id: int
    alternate_group: int
    matrix: tuple[float, ...]
    width: float
    height: float
    enabled: bool
    in_movie: bool


def read_header(box: Box) -> Header:
    """`box` is `mvhd` or `mdhd`."""
    version = box.read(0, 1)[0]
    creation_time, modification_time, timescale, duration = box.unpack(">QQLQ" if version == 1 else ">LLLL", 4)
    if duration == (2**64 - 1 if version == 1 else 2**32 - 1):
        duration = 0
    return Header(creation_time, modification_time, timescale, duration)


def read_track_header(tkhd: Box) -> TrackHeader:
    version, flags = tkhd.unpack(">B2xB")
    creation_time, modification_time, track_id, alternate_group, *values, width, height = tkhd.unpack(
        ">QQL22xh4x9lLL" if version == 1 else ">LLL18xh4x9lLL", 4
    )
    # The last value of each row has 30 bits after the point, the others 16
    matrix = tuple(value / (2**30 if i % 3 == 2 else 2**16) for i, value in enumerate(values))
    return TrackHeader(
        creation_time,
        modification_time,
        track_id,
        alternate_group,
        matrix,
        width / 2**16,
        height / 2**16,
        enabled=bool(flags & 1),
        in_movie=bool(flags & 2),
    )
