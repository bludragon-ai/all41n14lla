"""What a text looks like to its reader. The owner decides about what is on the screen, so nothing
that is not on the screen may be saved with it, and the lists show it the same way."""
from __future__ import annotations

import re

# Everything a terminal acts on instead of showing, and everything that takes no room: C0 and C1
# controls (ESC included), the line and paragraph separators, the whole Default_Ignorable_Code_Point
# list of Unicode (soft hyphen, zero-width spaces, marks that reorder text, fillers, selectors, tag
# letters), and the format characters that list leaves out. Any of them could hide words from the
# reader, and a model still reads them.
_UNSEEN = (
    r"[\x00-\x1f\x7f-\x9f\xad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u2028-\u202e"
    r"\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufffb\U00013430-\U00013440\U00016fe4"
    r"\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)
# Arabic, Syriac, the scripts of India and Sri Lanka, Burmese and Khmer join or part letters with a joiner.
_JOINING = r"\u0600-\u0dff\u1000-\u109f\u1780-\u17ff\ufb50-\ufdff\ufe70-\ufefc"
_PICTURE = (
    r"\xa9\xae\u203c\u2049\u2122\u2139\u2190-\u2bff\u3030\u303d\u3297\u3299\U0001f000-\U0001faff"
)
# The places where writing needs one of them. Of a run, only the first can stay.
_STAYS = "|".join((
    rf"(?<=[{_JOINING}])[\u200c\u200d](?=[\u200c\u200d]*[{_JOINING}A-Za-z0-9])",  # inside a word
    rf"(?<=[A-Za-z0-9])[\u200c\u200d](?=[\u200c\u200d]*[{_JOINING}])",  # "API" with a Persian ending
    rf"(?<=[{_PICTURE}\ufe0f])\u200d(?=[\u200c\u200d]*[{_PICTURE}])",  # one picture made of two
    rf"(?<=[{_PICTURE}])[\ufe0e\ufe0f]",  # a sign as text or in colour
    r"(?<=[#*0-9])\ufe0f(?=\u20e3)",  # a keycap
))
_HIDDEN = re.compile(f"(?={_UNSEEN})(?!{_STAYS}).", re.DOTALL)


def visible(text: str, keep: str = "") -> str:
    """*text* without the characters that could hide part of it. Tabs and line ends become spaces."""
    while True:  # what goes can leave a joiner or a selector without its neighbour
        clean = _HIDDEN.sub(lambda m: m[0] if m[0] in keep else " " if m[0].isspace() else "", text)
        if clean == text:
            return clean
        text = clean
