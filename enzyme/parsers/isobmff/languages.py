__all__ = ["is_macintosh_language", "read_language"]

# The Macintosh language codes of the QuickTime File Format, in ISO 639-2/T: from 0, then from 128
LANGUAGES = """
eng fra deu ita nld swe spa dan por nor heb jpn ara fin ell isl mlt tur hrv zho urd hin tha kor lit pol hun est lav sme
fao fas rus zho nld gle sqi ron ces slk slv yid srp mkd bul ukr bel uzb kaz aze aze hye kat ron kir tgk tuk mon mon pus
kur kas snd bod nep san mar ben asm guj pan ori mal kan tam tel sin mya khm lao vie ind tgl msa msa amh tir orm som swa
kin run nya mlg epo
"""
MORE_LANGUAGES = "cym eus cat lat que grn aym tat uig dzo jav"
MACINTOSH_LANGUAGES = dict(enumerate(LANGUAGES.split())) | dict(enumerate(MORE_LANGUAGES.split(), 128))


def is_macintosh_language(code: int) -> bool:
    return code < 0x400 or code == 0x7FFF


def read_language(code: int) -> str:
    if is_macintosh_language(code):
        return MACINTOSH_LANGUAGES.get(code, "und")
    letters = [(code >> shift & 0x1F) + 0x60 for shift in (10, 5, 0)]
    language = bytes(letters).decode("ascii", "replace")
    return language if language.isalpha() and language.islower() else "und"
