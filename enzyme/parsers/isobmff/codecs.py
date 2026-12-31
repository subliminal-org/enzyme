from typing import NamedTuple

from ...exceptions import ReadError

__all__ = ["AudioConfig", "read_audio_config", "read_object_type"]


class AudioConfig(NamedTuple):
    """What the configuration of a codec says, which replaces the values of the sample entry"""

    sampling_frequency: float | None = None
    channels: int | None = None
    bit_depth: int | None = None
    extension_sampling_frequency: float | None = None


class _Bits:
    def __init__(self, data):
        self.value = int.from_bytes(data)
        self.left = len(data) * 8

    def read(self, count):
        self.left -= count
        if self.left < 0:
            raise ReadError("Codec configuration too short")
        return self.value >> self.left & (1 << count) - 1


def _read_descriptors(data):
    descriptors = {}
    position = 0
    while len(data) - position >= 2:
        tag, size = data[position], 0
        for _ in range(4):
            position += 1
            if position >= len(data):
                raise ReadError("Descriptor too short")
            size = size << 7 | data[position] & 0x7F
            if not data[position] & 0x80:
                break
        position += 1
        if tag not in descriptors:
            descriptors[tag] = data[position : position + size]
        position += size
    return descriptors


def _read_decoder_config(esds):
    """Return the `objectTypeIndication` and the `DecoderSpecificInfo`"""
    descriptor = _read_descriptors(esds.read(4)).get(0x03, b"")
    if len(descriptor) < 3:
        raise ReadError("No ES_Descriptor")
    flags, start = descriptor[2], 3
    if flags & 0x80:
        start += 2
    if flags & 0x40:
        start += 1 + int.from_bytes(descriptor[start : start + 1])
    if flags & 0x20:
        start += 2
    decoder = _read_descriptors(descriptor[start:]).get(0x04, b"")
    if len(decoder) < 13:
        raise ReadError("No DecoderConfigDescriptor")
    return decoder[0], _read_descriptors(decoder[13:]).get(0x05, b"")


SAMPLING_FREQUENCIES = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350)
AAC_CHANNELS = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 7: 8, 11: 7, 12: 8, 13: 24, 14: 8}
# Main, LC, SSR and LTP
AAC_OBJECT_TYPES = (1, 2, 3, 4)
SBR, PS = 5, 29


def _read_audio_object_type(bits):
    audio_object_type = bits.read(5)
    return 32 + bits.read(6) if audio_object_type == 31 else audio_object_type


def _read_sampling_frequency(bits):
    index = bits.read(4)
    if index == 15:
        return float(bits.read(24))
    return float(SAMPLING_FREQUENCIES[index]) if index < len(SAMPLING_FREQUENCIES) else None


def _read_aac(data):
    bits = _Bits(data)
    first_object_type = audio_object_type = _read_audio_object_type(bits)
    frequency = _read_sampling_frequency(bits)
    configuration = bits.read(4)
    channels = AAC_CHANNELS.get(configuration)
    extension_frequency = None
    has_ps = first_object_type == PS
    if first_object_type in (SBR, PS):
        extension_frequency = _read_sampling_frequency(bits)
        audio_object_type = _read_audio_object_type(bits)
    if audio_object_type in AAC_OBJECT_TYPES and bits.left >= 3:
        _, depends_on_core_coder = bits.read(1), bits.read(1)
        bits.read(15 if depends_on_core_coder else 1)
        if configuration == 0:
            channels = _read_program_channels(bits)
        # SBR and PS can also come last, where old decoders ignore them
        elif first_object_type == audio_object_type and bits.left >= 22 and bits.read(11) == 0x2B7:
            if _read_audio_object_type(bits) == SBR and bits.read(1):
                extension_frequency = _read_sampling_frequency(bits)
            if bits.left >= 12 and bits.read(11) == 0x548 and bits.read(1):
                has_ps = True
    return AudioConfig(frequency, 2 if has_ps else channels, None, extension_frequency)


def _read_program_channels(bits):
    """`bits` starts at a `program_config_element`."""
    bits.read(10)
    front, side, back, lfe, _, _ = (bits.read(n) for n in (4, 4, 4, 2, 3, 4))
    for size in (4, 4, 3):
        if bits.read(1):
            bits.read(size)
    channels = lfe
    for _ in range(front + side + back):
        is_pair = bits.read(1)
        bits.read(4)
        channels += 1 + is_pair
    return channels


def _read_ac3(fscod, acmod, lfeon):
    frequency = (48000.0, 44100.0, 32000.0, None)[fscod]
    return AudioConfig(frequency, (2, 1, 2, 3, 3, 4, 4, 5)[acmod] + lfeon)


def _read_dac3(box):
    bits = _Bits(box.read(0, 3))
    fscod, _, _, acmod, lfeon = (bits.read(n) for n in (2, 5, 3, 3, 1))
    return _read_ac3(fscod, acmod, lfeon)


def _read_dec3(box):
    bits = _Bits(box.read())
    _, fscod, _, _, acmod, lfeon = (bits.read(n) for n in (16, 2, 5, 5, 3, 1))
    config = _read_ac3(fscod, acmod, lfeon)
    _, dependent_substreams = bits.read(3), bits.read(4)
    if dependent_substreams:
        chan_loc = bits.read(9)
        # Lc/Rc, Lrs/Rrs, Lsd/Rsd, Lw/Rw and Lvh/Rvh are pairs
        channels = chan_loc.bit_count() + (chan_loc & 0b001110011).bit_count()
        config = config._replace(channels=config.channels + channels)
    return config


def _read_dmlp(box):
    # Of the 8-channel presentation, else of the 6-channel one. The `channelcount` of the entry has no meaning
    format_info = box.unpack(">L")[0]
    assignment = format_info & 0x1FFF or format_info >> 15 & 0x1F
    # L/R, Ls/Rs, Lvh/Rvh, Lc/Rc, Lrs/Rrs, Lsd/Rsd and Lw/Rw are pairs
    return AudioConfig(channels=assignment.bit_count() + (assignment & 0b0011001111001).bit_count())


def _read_ddts(box):
    # The `samplerate` of the entry can't be above 48000
    return AudioConfig(float(box.unpack(">L")[0]))


def _read_alac(box):
    bit_depth, channels, frequency = box.unpack(">5xB3xB10xL", 4)
    return AudioConfig(float(frequency), channels, bit_depth)


def _read_dops(box):
    return AudioConfig(48000.0, box.unpack(">xB")[0])


def _read_dfla(box):
    bits = _Bits(box.read(18, 5))
    return AudioConfig(float(bits.read(20)), bits.read(3) + 1, bits.read(5) + 1)


def _read_esds(box):
    object_type_indication, config = _read_decoder_config(box)
    # MPEG-4 audio, and the profiles of MPEG-2 AAC
    if object_type_indication in (0x40, 0x66, 0x67, 0x68) and config:
        return _read_aac(config)
    return AudioConfig()


_READERS = {
    "esds": _read_esds,
    "dac3": _read_dac3,
    "dec3": _read_dec3,
    "ddts": _read_ddts,
    "dmlp": _read_dmlp,
    "alac": _read_alac,
    "dOps": _read_dops,
    "dfLa": _read_dfla,
}


def read_audio_config(boxes) -> AudioConfig:
    for box in boxes:
        if box.type in _READERS:
            return _READERS[box.type](box)
    return AudioConfig()


def read_object_type(esds) -> str:
    """Return the end of the RFC 6381 codec, such as `40.2` for AAC"""
    object_type_indication, config = _read_decoder_config(esds)
    if object_type_indication == 0x40 and config:
        return f"40.{_read_audio_object_type(_Bits(config))}"
    return f"{object_type_indication:02x}"
