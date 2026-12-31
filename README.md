# 🎬 Enzyme

[![CI](https://github.com/subliminal-org/enzyme/actions/workflows/ci.yaml/badge.svg)](https://github.com/subliminal-org/enzyme/actions/workflows/ci.yaml)
[![PyPI](https://img.shields.io/pypi/v/enzyme)](https://pypi.org/project/enzyme/)
[![Python](https://img.shields.io/pypi/pyversions/enzyme)](https://pypi.org/project/enzyme/)
[![License](https://img.shields.io/pypi/l/enzyme)](https://github.com/subliminal-org/enzyme/blob/main/LICENSE)

Enzyme is a Python library that reads the metadata of Matroska (`.mkv`, `.webm`) and MP4 (`.mp4`, `.m4v`, `.mov`) files:
duration, video, audio and subtitle tracks, chapters and tags. It is written in Python, has no dependencies and needs no
external program.

It reads no other video format, and it doesn't write files.

## 📦 Installation

```sh
uv add enzyme
# or
pip install enzyme
```

## 🚀 Usage

`parse` takes a file opened in binary mode. It finds the format from the content of the file, and returns an `MKV` or an
`MP4`:

```python
>>> import enzyme
>>> with open('test5.mkv', 'rb') as f:
...     mkv = enzyme.parse(f)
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

A Matroska track without a language is in English: values missing from the file are the defaults of the specification.

Newer files also have an IETF language tag, such as `pt-BR`, in `track.language_ietf`. It is `None` when the file has
none, and more precise than `language` otherwise. Chapters and tags have one too.

### 🏷️ Tags and chapters

```python
>>> {tag.name: tag.string for tag in mkv.tags[0].simpletags}['TITLE']
'Big Buck Bunny - test 8'
>>> mkv.chapters
[]
```

### 🍎 MP4

`MP4` and `MKV` have the same names for what both formats have:

```python
>>> with open('tracks.mp4', 'rb') as f:
...     mp4 = enzyme.parse(f)
>>> mp4.info.title
'Un Été'
>>> [(track.codec_id, track.language) for track in mp4.audio_tracks]
[('mp4a.40.2', 'fra'), ('alac', 'eng')]
>>> [chapter.string for chapter in mp4.chapters]
['Début', 'Fin 日本', 'Three']
```

The rest has the names of the MP4 specification:

```python
>>> mp4.major_brand
'isom'
>>> video = mp4.video_tracks[0]
>>> video.handler_type, video.alternate_group, video.pixel_aspect_ratio
('vide', 0, PixelAspectRatio(h_spacing=1, v_spacing=1))
```

The values are those of the file, so they differ between formats: French is `fra` in an MP4 file and `fre` in a Matroska
file, and codecs have other names.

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

`MKV` raises `enzyme.MalformedMKVError`, and `MP4` raises `enzyme.MalformedMP4Error`, when the tracks of a damaged file
can't be read. `parse` also raises `enzyme.UnknownFormatError` for other formats. All of them are an `enzyme.Error`:

```python
>>> import io
>>> enzyme.parse(io.BytesIO(b'not a video'))
Traceback (most recent call last):
    ...
enzyme.exceptions.UnknownFormatError: Neither a Matroska nor an MP4 file
```

These are the only exceptions to expect from a damaged file. Other damaged parts are left out with
a warning in the logs, as are those that would take too much memory, and `�` replaces the invalid characters of a text.
Matroska data that doesn't match its CRC-32 is kept, also with a warning.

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
