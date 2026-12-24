"""Logins made from Ukrainian names, by the official romanisation (Cabinet of Ministers, 2010)."""

import re
import unicodedata

LOGIN = re.compile(r"[a-z][a-z0-9-]*(\.[a-z0-9-]+)*")

_SOUNDS = "a b v h g d e zh z y i k l m n o p r s t u f kh ts ch sh shch"
_LETTERS = dict(zip("абвгґдежзиіклмнопрстуфхцчшщ", _SOUNDS.split(), strict=True))
# These five sound different at the start of a word.
_AT_START = {"є": "ye", "ї": "yi", "й": "y", "ю": "yu", "я": "ya"}
_INSIDE = {"є": "ie", "ї": "i", "й": "i", "ю": "iu", "я": "ia"}


def romanise(word: str) -> str:
    """`Згорський` -> `zghorskyi`. Letters of other alphabets keep their Latin base."""
    word = word.casefold().replace("зг", "z\0")
    result = []
    for index, letter in enumerate(word):
        if letter == "\0":
            result.append("gh")
        elif letter in _AT_START:
            result.append((_AT_START if index == 0 else _INSIDE)[letter])
        else:
            result.append(_LETTERS.get(letter, letter))
    plain = unicodedata.normalize("NFKD", "".join(result))
    # The soft sign and the apostrophe have no letter of their own and go with everything else.
    return re.sub(r"[^a-z0-9-]", "", plain)


def login_for(full_name: str) -> str:
    """`Оксана Гриценко` -> `oksana.hrytsenko`."""
    words = [romanise(word) for word in full_name.split()]
    if len(words) < 2 or not words[0] or not words[-1]:
        raise ValueError(f"'{full_name}' needs a first and a last name")
    return f"{words[0]}.{words[-1]}"
