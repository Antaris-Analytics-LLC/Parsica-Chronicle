"""The colors a subject can carry on the pages: eight, like a pad of post-its, in the watercolor manner of the Parsica
site, and gray, which every subject has until a session colors it on the user's own words. A
color reaches a page only as one of the sheet's classes, c-<name>, looked up here from this fixed list, never from
stored text: a name the list does not hold is gray.

Each color has the plain name a user may say for it, the light value its words are written in, as the Parsica site
writes each of its pillars' words in its pigment's light value, and the body of the pigment, red, green and blue, that
its washes and rim are laid in. Five are the site's own pigments, one for each pillar: ochre, rose, violet,
ultramarine and verdigris. Three come from its ground washes: sienna, made redder so that it tells apart from ochre at
a glance; sea; and wine, lifted so that its words read on the dark page. Four light values are lifted a little more,
their hue kept (rose, wine, violet and ultramarine), so that the words read on their own wash where it is strongest:
a contrast of 4.8 or more for each color, gray among them.
"""

from __future__ import annotations

PALETTE: dict[str, tuple[str, str, str]] = {
    "ochre": ("yellow", "#ecc468", "196,142,48"),
    "sienna": ("orange", "#ec9a60", "184,100,48"),
    "rose": ("pink", "#dd7c90", "156,50,84"),
    "wine": ("plum", "#d080b3", "142,58,112"),
    "violet": ("purple", "#ab87d3", "104,60,152"),
    "ultramarine": ("blue", "#758edd", "40,62,160"),
    "sea": ("teal", "#66b8c2", "46,120,132"),
    "verdigris": ("green", "#54bea0", "24,124,110"),
}
GRAY = "gray"
GRAY_VALUES = ("gray", "#c8cdd5", "146,152,163")
COLORS = tuple(PALETTE)                      # the eight a session may set
CHOICES = COLORS + (GRAY,)                   # and gray, which takes a subject back to none


def css_class(color: str | None) -> str:
    """The sheet's class for a color: c-<name> for one of the eight, and c-gray for anything else, a stored name the
    list does not hold among them."""
    return f"c-{color}" if color in PALETTE else f"c-{GRAY}"


def said() -> str:
    """The choices as a sentence says them, each name with its plain color: for a tool's description and a refusal."""
    return ", ".join(f"{name} ({plain})" for name, (plain, _ink, _body) in PALETTE.items()) + f", or {GRAY}"
