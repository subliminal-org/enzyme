# 🎬 Enzyme

[![CI](https://github.com/subliminal-org/enzyme/actions/workflows/ci.yaml/badge.svg)](https://github.com/subliminal-org/enzyme/actions/workflows/ci.yaml)
[![PyPI](https://img.shields.io/pypi/v/enzyme)](https://pypi.org/project/enzyme/)
[![Python](https://img.shields.io/pypi/pyversions/enzyme)](https://pypi.org/project/enzyme/)
[![License](https://img.shields.io/pypi/l/enzyme)](https://github.com/subliminal-org/enzyme/blob/main/LICENSE)

Enzyme is a Python library that reads the metadata of Matroska (`.mkv`) files: duration, video, audio and subtitle
tracks, chapters and tags. It is written in Python, has no dependencies and needs no external program.

It reads no other video format, and it doesn't write files.

## 📦 Installation

```sh
uv add enzyme
# or
pip install enzyme
```

## 🚀 Usage

`MKV` takes a file opened in binary mode:

```python
>>> import enzyme
>>> with open('test5.mkv', 'rb') as f:
...     mkv = enzyme.MKV(f)
>>> mkv.info
<Info [title=None, duration=0:00:46.665000, date=2010-08-21 18:06:43]>
```

### 🎞️ Tracks

```python
>>> mkv.video_tracks
[<VideoTrack [1, 1024x576, 'V_MPEG4/ISO/AVC', name=None, language='und']>]
>>> video = mkv.video_tracks[0]
>>> video.width, video.height, video.codec_id
(1024, 576, 'V_MPEG4/ISO/AVC')
>>> [track.channels for track in mkv.audio_tracks]
[2, 1]
>>> [track.language for track in mkv.subtitle_tracks]
['eng', 'hun', 'ger', 'fre', 'spa', 'ita', 'jpn', 'und']
```

A track without a language is in English: values missing from the file are the defaults of the Matroska specification.

Newer files also have an IETF language tag, such as `pt-BR`, in `track.language_ietf`. It is `None` when the file has
none, and more precise than `language` otherwise. Chapters and tags have one too.

The flags `hearing_impaired`, `visual_impaired`, `text_descriptions`, `original` and `commentary` are `None` when they are
not in the file, as in many files: `False` means that the file says so.

`track.default_duration` is the duration of a frame in nanoseconds, or `None`. For a video with a constant frame rate, it
gives the frames per second:

```python
>>> round(1_000_000_000 / video.default_duration, 3)
24.0
```

`video.colour` has the colour information, or is `None`. Its numbers are those of the
[Matroska specification](https://www.rfc-editor.org/rfc/rfc9559.html#name-colour-element), which tell if a video is HDR:

```python
>>> def get_hdr(video):
...     return {16: 'PQ', 18: 'HLG'}.get(video.colour.transfer_characteristics) if video.colour else None
```

HDR10 is PQ, and usually comes with `video.colour.mastering_metadata`.

### 🏷️ Tags and chapters

The tags of a track have its `uid` in `tag.targets.track_uids`.

```python
>>> {tag.name: tag.string for tag in mkv.tags[0].simpletags}['TITLE']
'Big Buck Bunny - test 8'
>>> mkv.chapters
[]
```

### 🧬 EBML

Matroska files are made of EBML elements. The parser behind `MKV` can read them directly:

```python
>>> from enzyme.parsers import ebml
>>> with open('test5.mkv', 'rb') as f:
...     header, segment = ebml.parse(f, ebml.get_matroska_specs(), max_level=1)
>>> header['DocType'].data
'matroska'
>>> segment[0].name
'SeekHead'
```

### ⚠️ Errors

`MKV` raises `enzyme.MalformedMKVError` when it finds no Matroska content:

```python
>>> import io
>>> enzyme.MKV(io.BytesIO(b'not a video'))
Traceback (most recent call last):
    ...
enzyme.exceptions.MalformedMKVError: No Segment found
```

It is the only exception to expect from a damaged file, when its tracks can't be read. Other damaged parts are left out with
a warning in the logs, as are those that would take too much memory, and `�` replaces the invalid characters of a text.
Data that doesn't match its CRC-32 is kept, also with a warning.

## 🤝 Contributing

Read the [contributing guidelines](https://github.com/subliminal-org/.github/blob/main/CONTRIBUTING.md) first. With
[uv](https://docs.astral.sh/uv/) installed:

```sh
uv run pytest --cov      # run the tests; the first run downloads 185 MB of sample files
uv run ruff format       # format the code
uv run ruff check --fix  # lint, and fix what can be fixed
uv run ty check          # check types
```

## 📄 License

[MIT](https://github.com/subliminal-org/enzyme/blob/main/LICENSE) © Antoine Bertin

The bundled [EBML](https://github.com/ietf-wg-cellar/ebml-specification) and
[Matroska](https://github.com/ietf-wg-cellar/matroska-specification) specifications are the work of the IETF CELLAR
working group, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
