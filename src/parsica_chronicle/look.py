"""The look every page in a browser shares: one style sheet, the header with the way around, and the footer.

Every page a person reads in a browser carries this one style sheet inline: the board, the journal, the store's
pages, the sign-in pages and the page that approves a connector. Its hash stands in each page's policy, so the
browser applies no other style. The fonts and the brand art are files this service serves itself, at /static/
(app.py), to anyone: they hold nothing private, and the sign-in pages show them before anyone signs in. So a page
runs no script and loads nothing from elsewhere. Its style, its fonts and its pictures all come from this service.

Dark only, in the Parsica style: the void, the gold and the white, with Cormorant Garamond for titles, Jost for
everything else, the text of entries among it, and JetBrains Mono for ids and times. Only the seat tags carry
other colors: clay for the two Claude seats, and Recall's blue for the three OpenAI ones.

    header(base, here)      the wordmark and the way around: Board, Journal, Store, Search
    brand_only()            the wordmark alone, for the pages shown before anyone signs in
    footer()                the small mark, what the pages promise, and the way to the rest of Parsica
    policy(form_action)     a page's Content-Security-Policy
    static_file(kind, name) one of the files /static/ serves, or None
"""

from __future__ import annotations

import base64
import hashlib
import html
from pathlib import Path

from . import colors

STATIC_DIR = Path(__file__).with_name("static")

# The fonts, each a variable font cut in two: Latin, and Latin Extended for the rest of Europe's letters. A browser
# fetches a cut only when the page holds a letter in its range.
_CUTS = {
    "latin": ("U+0000-00FF,U+0131,U+0152-0153,U+02BB-02BC,U+02C6,U+02DA,U+02DC,U+0304,U+0308,U+0329,U+2000-206F,"
              "U+20AC,U+2122,U+2191,U+2193,U+2212,U+2215,U+FEFF,U+FFFD"),
    "latin-ext": ("U+0100-02BA,U+02BD-02C5,U+02C7-02CC,U+02CE-02D7,U+02DD-02FF,U+0304,U+0308,U+0329,U+1D00-1DBF,"
                  "U+1E00-1E9F,U+1EF2-1EFF,U+2020,U+20A0-20AB,U+20AD-20C4,U+2113,U+2C60-2C7F,U+A720-A7FF"),
}
_FONTS = (("Cormorant Garamond", "cormorant-garamond", "300 700"), ("Jost", "jost", "100 900"),
          ("JetBrains Mono", "jetbrains-mono", "100 800"))
FONT_FACES = "".join(
    f"@font-face{{font-family:'{family}';font-style:normal;font-weight:{weights};font-display:swap;"
    f"src:url(/static/fonts/{slug}-{cut}.woff2) format('woff2');unicode-range:{codes}}}\n"
    for family, slug, weights in _FONTS for cut, codes in _CUTS.items())

WORDMARK = "/static/brand/chronicle-wordmark.svg"
MARK = "/static/brand/chronicle-mark.svg"
MARK_SMALL = "/static/brand/chronicle-mark-small.svg"
ICON = "/static/brand/chronicle-icon.svg"
PARSICA = "https://parsica.ai"

# A bar of the store's week-by-week chart is as tall as one of these classes says, in steps of 2%: a page may not
# carry a style of its own, so the sheet holds every height a bar can take. The tallest is 90%, leaving room above
# it for its number.
BAR_STEPS = 45
_BARS = "".join(f".h{step}{{height:{step * 2}%}}" for step in range(BAR_STEPS + 1)) + "\n"

# A subject's color (colors.py): its own two values, then the wash every color and gray share, in the watercolor manner
# of the Parsica site, "thin layers of pigment whose edges do not agree, the way a wash dries": two soft layers of the
# pigment at low strength laid a little apart, a rim that pools darker along one edge than the other, and an edge that
# is not quite even, from side to side and corner to corner. The words are in the color's light value.
_WASHES = ("".join(f".c-{name}{{--ink:{ink};--body:{body}}}" for name, (_plain, ink, body)
                   in {**colors.PALETTE, colors.GRAY: colors.GRAY_VALUES}.items()) + "\n"
           + ",".join(f".c-{name}" for name in colors.CHOICES)
           + "{color:var(--ink);\n"
           "border-color:rgba(var(--body),.74) rgba(var(--body),.56) rgba(var(--body),.8) rgba(var(--body),.6);\n"
           "background:radial-gradient(120% 160% at 26% 30%,rgba(var(--body),.3),rgba(var(--body),.1) 55%,transparent 80%),"
           "\nradial-gradient(100% 140% at 76% 72%,rgba(var(--body),.26),rgba(var(--body),.06) 60%,transparent 78%);\n"
           "box-shadow:inset 1px 2px 0 rgba(var(--body),.18),inset -2px -3px 7px rgba(var(--body),.55),"
           "inset 2px 1px 4px rgba(var(--body),.28);\n"
           "border-radius:15px 19px 14px 18px/18px 14px 19px 15px}\n"
           # The subject the page is on keeps its gold, and a thin gold ring outside the wash, so that it reads on
           # every color, ochre's own yellow among them.
           + ",".join(f".chip.here.c-{name}" for name in colors.CHOICES) + "{outline:2px solid var(--gold);outline-offset:2px}\n")

STYLE = FONT_FACES + """:root{color-scheme:dark;--void:#04060b;--gold:#c9b06c;--white:#f0f4f4;--read:rgba(255,255,255,.87);
--soft:rgba(255,255,255,.74);--muted:rgba(255,255,255,.56);--rule:rgba(255,255,255,.14);--rule2:rgba(255,255,255,.28);
--panel:rgba(255,255,255,.018);--claude:rgba(217,119,87,.75);--claude-text:#e08a6c;--openai:rgba(147,172,214,.6);
--openai-text:#93acd6;--serif:'Cormorant Garamond',Georgia,serif;--sans:'Jost',system-ui,-apple-system,'Segoe UI',sans-serif;
--mono:'JetBrains Mono',ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
*{box-sizing:border-box}
html{background:#04060b}
body{margin:0;min-height:100vh;color:var(--read);font:19px/1.55 var(--sans);overflow-wrap:anywhere;
background-color:var(--void);
background-image:radial-gradient(118% 88% at 50% 46%,transparent 52%,rgba(1,2,5,.5) 82%,rgba(1,2,5,.9) 100%),
radial-gradient(70vmax 56vmax at 50% 42%,#0a0a0e 0%,#04060b 52%,#010205 100%);background-attachment:fixed;
background-repeat:no-repeat}
a{color:var(--gold)}
a:hover{color:var(--white)}
.wrap{max-width:1120px;margin:0 auto;padding:0 32px 80px;container-type:inline-size}
header.site{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:16px 40px;padding:28px 0 22px;
border-bottom:1px solid var(--rule)}
.brand{display:block;flex:0 1 auto;max-width:100%}
.brand img{display:block;width:600px;max-width:100%;height:auto}
nav.site-nav{display:flex;flex-wrap:wrap;gap:4px 36px}
nav.site-nav a{font-size:21px;font-weight:500;letter-spacing:.02em;color:var(--soft);text-decoration:none;padding:10px 0 8px;
border-bottom:2px solid transparent}
nav.site-nav a:hover{color:var(--white)}
nav.site-nav a.here{color:var(--white);border-bottom-color:var(--gold)}
.eyebrow{font-size:15px;font-weight:500;letter-spacing:.22em;text-transform:uppercase;color:var(--gold);margin:56px 0 12px}
h1{font-family:var(--serif);font-weight:500;font-size:56px;line-height:1.08;color:var(--white);margin:0 0 14px}
.summary{font-size:19px;color:var(--soft);margin:0 0 6px;max-width:820px}
.asof{font-size:17px;color:var(--muted);margin:0}
h2{font-family:var(--serif);font-weight:500;font-size:36px;line-height:1.2;color:var(--white);margin:60px 0 14px}
h3{font-family:var(--serif);font-weight:600;font-size:26px;line-height:1.25;color:var(--white);margin:28px 0 8px}
.caps{font-size:14px;font-weight:600;letter-spacing:.2em;text-transform:uppercase}
.dim{color:var(--muted)}
.gold{color:var(--gold)}
.chips{display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px;margin:28px 0 0}
.chips+.chips{margin-top:12px}
.hint{margin:10px 0 0;font-size:15px;color:var(--muted)}
.hint+.chips{margin-top:12px}
.chip{display:inline-block;font-size:17px;color:var(--soft);text-decoration:none;border:1px solid var(--rule2);
border-radius:999px;padding:3px 14px}
.chip .n{color:var(--muted);margin-left:7px;font-size:15px}
.chip:hover{color:var(--white);border-color:var(--white)}
.seat{display:inline-block;font-size:15px;font-weight:500;text-decoration:none;border:1px solid var(--rule2);
border-radius:999px;padding:1px 12px;color:var(--soft)}
.seat-chat,.seat-code{border-color:var(--claude);color:var(--claude-text)}
.seat-chatgpt,.seat-work,.seat-codex{border-color:var(--openai);color:var(--openai-text)}
.chip.here{color:var(--white);border-color:var(--gold)}
.subject{display:inline-block;font:15px/1.5 var(--mono);color:var(--soft);text-decoration:none;
border:1px solid var(--rule2);border-radius:999px;padding:1px 12px}
.subject:hover{color:var(--white);border-color:var(--white)}
""" + _WASHES + """.back,.more{margin:18px 0 0;font-size:18px}
.panel{margin:44px 0 0;border:1px solid var(--rule);border-radius:18px;background:var(--panel)}
.panel-top{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:6px 24px;padding:16px 28px;
border-bottom:1px solid var(--rule)}
.panel-top a{text-decoration:none;font-weight:500}
.brow{display:grid;grid-template-columns:120px minmax(0,1fr) auto auto;align-items:baseline;gap:6px 20px;padding:14px 28px}
.brow+.brow{border-top:1px solid var(--rule)}
.btitle{font-family:var(--serif);font-weight:600;font-size:25px;line-height:1.2;color:var(--white);text-decoration:none;
overflow-wrap:anywhere}
.btitle:hover{color:var(--white);text-decoration:underline;text-decoration-color:var(--gold);text-underline-offset:5px}
.pempty{display:flex;flex-wrap:wrap;align-items:center;gap:14px 24px;padding:20px 28px 22px}
.pempty img{display:block;height:46px;width:auto}
.pempty p{margin:0;flex:1 1 420px;color:var(--soft)}
.say{font:16px/1.5 var(--mono);color:var(--white)}
.entry{padding:22px 0 24px;border-top:1px solid var(--rule)}
.top{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px}
.top time{font:16px/1.5 var(--mono);color:var(--white)}
.age{font-size:16px;color:var(--muted)}
.kind{font-size:14px;font-weight:600;letter-spacing:.2em;text-transform:uppercase;color:var(--muted)}
.kind-handoff .kind{color:var(--gold)}
.kind-note .kind{color:var(--white)}
.meta{font:15px/1.5 var(--mono);color:var(--muted);margin:10px 0;overflow-wrap:anywhere}
.text{white-space:pre-wrap;overflow-wrap:anywhere;margin:0;max-width:880px;color:var(--read)}
.pages{list-style:none;padding:0;margin:0;font-size:17px}
.pages li{padding:4px 0;color:var(--muted)}
.pages a{display:inline-block;min-width:84px}
.pages .here a{color:var(--white)}
.board{margin:44px 0 0;border:1px solid var(--rule);border-radius:18px;background:var(--panel)}
.board-top{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:6px 24px;padding:18px 30px;
border-bottom:1px solid var(--rule)}
.items{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}
.item{padding:26px 30px 30px;min-width:0}
.item:nth-child(even){border-left:1px solid var(--rule)}
.item:nth-child(n+3){border-top:1px solid var(--rule)}
.item .head{display:flex;flex-wrap:wrap;align-items:center;gap:8px 14px}
.item .kind{color:var(--gold)}
.item .status{font-size:14px;font-weight:600;letter-spacing:.16em;text-transform:uppercase;color:var(--muted)}
.item .id{font:15px/1.5 var(--mono);color:var(--muted);margin-left:auto}
.item .title{display:block;font-family:var(--serif);font-weight:600;font-size:31px;line-height:1.15;color:var(--white);
text-decoration:none;margin:14px 0 8px;overflow-wrap:anywhere}
.item .title:hover{text-decoration:underline;text-decoration-color:var(--gold);text-underline-offset:6px}
.item .desc{margin:0 0 14px;color:var(--soft);overflow-wrap:anywhere}
.item ul{margin:0 0 14px;padding:0;list-style:none;font-size:17px;color:var(--muted)}
.item .tags{margin:14px 0 0}
.item .filed{color:var(--gold);text-decoration:none;font-weight:500}
.item .filed:hover{color:var(--white)}
.item .pins{margin:18px 0 0;padding:14px 0 0;border-top:1px solid var(--rule);font-size:17px;color:var(--soft)}
.item .pins ul{margin:6px 0 0}
.empty{display:flex;flex-wrap:wrap;align-items:center;gap:24px 52px;padding:40px 48px 44px}
.halo{flex:0 0 auto;display:flex;align-items:center;justify-content:center;width:230px;height:250px;
background:radial-gradient(closest-side,rgba(201,176,108,.14),rgba(201,176,108,.045) 46%,transparent 72%)}
.halo img{display:block;height:156px;width:auto}
.words{flex:1 1 440px;min-width:0}
.big{font-family:var(--serif);font-weight:500;font-size:42px;line-height:1.12;color:var(--white);margin:0 0 14px}
.words p{margin:0 0 16px}
.words .say{display:block;border:1px solid var(--rule2);border-radius:10px;padding:14px 18px;font-size:17px}
.none{font-size:19px;color:var(--muted);margin:0;padding:20px 0;border-top:1px solid var(--rule)}
.tabs{display:flex;flex-wrap:wrap;gap:4px 30px;margin:30px 0 0;border-bottom:1px solid var(--rule)}
.tabs a{font-size:18px;font-weight:500;color:var(--soft);text-decoration:none;padding:8px 0 10px;
border-bottom:2px solid transparent;margin-bottom:-1px}
.tabs a:hover{color:var(--white)}
.tabs a.here{color:var(--white);border-bottom-color:var(--gold)}
main>p.summary:first-child{margin-top:28px}
.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));margin:36px 0 0;border-top:1px solid var(--rule);
border-bottom:1px solid var(--rule)}
.stats.three{grid-template-columns:repeat(3,minmax(0,1fr))}
.stat{padding:22px 24px 24px;min-width:0}
.stat+.stat{border-left:1px solid var(--rule)}
.num{font-family:var(--serif);font-weight:500;font-size:52px;line-height:1;color:var(--white);
font-variant-numeric:lining-nums tabular-nums}
.stat p{margin:12px 0 0}
.chart{position:relative;height:250px;margin:8px 0 0;border-bottom:1px solid var(--rule2)}
.bars{position:absolute;inset:0;display:flex;align-items:flex-end;gap:8px}
.col{flex:1 1 0;min-width:0;height:100%;display:flex;flex-direction:column;align-items:center;justify-content:flex-end}
.b{width:100%;max-width:46px;background:var(--gold);border-radius:4px 4px 0 0}
.b.part{background:rgba(201,176,108,.4)}
.val{font:15px/1.4 var(--mono);color:var(--white);margin-bottom:6px;white-space:nowrap}
.col:first-child .val{align-self:flex-start}.col:last-child .val{align-self:flex-end}
.xl{display:flex;gap:8px;margin:10px 0 0}
.xl span{flex:1 1 0;min-width:0;display:flex;justify-content:center;font:14px/1.4 var(--mono);color:var(--muted);
white-space:nowrap;overflow:visible}
.xl span:first-child{justify-content:flex-start}.xl span:last-child{justify-content:flex-end}
details.more summary{cursor:pointer;color:var(--gold);font-weight:500}
details.more table{margin-top:14px}
.wide{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:18px;margin:6px 0 18px}
th{overflow-wrap:normal;font-size:14px;font-weight:600;letter-spacing:.18em;text-transform:uppercase;
color:var(--muted);text-align:left;padding:10px 16px 10px 0;border-bottom:1px solid var(--rule2);vertical-align:bottom}
td{overflow-wrap:normal;padding:11px 16px 11px 0;border-bottom:1px solid var(--rule);vertical-align:top}
.long{overflow-wrap:anywhere}
.subject:has(.long){display:inline;font:inherit;padding:1px 0}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums;padding-right:0;padding-left:16px}
.tag{display:inline-block;font:15px/1.5 var(--mono);color:var(--soft);border:1px solid var(--rule2);border-radius:999px;
padding:0 10px;margin:0 6px 4px 0}
pre{white-space:pre-wrap;word-break:break-word;font:15px/1.6 var(--mono);color:var(--muted);margin:10px 0 18px;
padding:4px 0 4px 16px;border-left:2px solid var(--rule2)}
code{font:.9em var(--mono)}
dl{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:8px 22px;margin:6px 0 18px}
dt{color:var(--muted)}
dd{margin:0;word-break:break-word}
ol.hits{list-style:none;margin:0;padding:0}
ol.hits li{padding:20px 0 22px;border-top:1px solid var(--rule)}
ul.versions li.here{color:var(--white)}
form.search{display:flex;flex-wrap:wrap;gap:12px 22px;align-items:center;margin:36px 0 0;padding:26px 30px 24px;
border:1px solid var(--rule);border-radius:18px;background:var(--panel)}
form.search+p{margin-top:40px}
input,button{font:inherit;color:var(--white);background:rgba(0,0,0,.25);border:1px solid var(--rule2);border-radius:12px;
padding:10px 16px}
input[type=search]{flex:1 1 420px;min-width:0;font-size:21px}
input[type=text],input[type=password]{flex:0 1 240px;min-width:0}
input:focus,button:focus{outline:2px solid var(--gold);outline-offset:2px}
input::placeholder{color:var(--muted)}
input[type=checkbox]{accent-color:#c9b06c;width:17px;height:17px;padding:0;margin:0}
label{display:inline-flex;align-items:center;gap:8px;font-size:17px;color:var(--soft);white-space:nowrap}
button{color:var(--gold);background:none;border-color:var(--gold);font-weight:500;cursor:pointer}
button:hover{color:var(--white);border-color:var(--white)}
.consent{max-width:560px;margin:44px 0 0;padding:30px 34px;border:1px solid var(--rule);border-radius:18px;
background:var(--panel)}
.consent p{margin:12px 0}
.consent label{display:block;margin:22px 0 8px;font-size:14px;font-weight:600;letter-spacing:.18em;text-transform:uppercase;
color:var(--muted)}
.consent input{width:100%}
.consent .row{display:flex;gap:12px;margin-top:24px}
.consent button{flex:1;color:var(--soft);border-color:var(--rule2)}
.consent button.allow{color:var(--gold);border-color:var(--gold)}
.consent a.go{flex:1;padding:10px 16px;border:1px solid var(--gold);border-radius:12px;text-align:center;
text-decoration:none;font-weight:500}
.consent a.go:hover{color:var(--white);border-color:var(--white)}
.consent a.go:focus{outline:2px solid var(--gold);outline-offset:2px}
.consent .warn{color:var(--gold)}
.consent .who{font-family:var(--serif);font-weight:600;font-size:30px;color:var(--white)}
footer.site-foot{margin-top:88px;padding-top:22px;border-top:1px solid var(--rule);font-size:16px;color:var(--muted);
display:flex;flex-wrap:wrap;align-items:center;gap:10px 22px}
footer.site-foot img{display:block;height:30px;width:auto}
.plug{margin-left:auto}
.plug a{text-decoration:none;font-weight:500}
@media (max-width:760px){.wrap{padding:0 16px 56px}header.site{padding-top:20px}nav.site-nav{gap:2px 22px}
nav.site-nav a{font-size:19px}.eyebrow{margin-top:36px}h1{font-size:min(40px,calc(100cqi*.092))}
h2{font-size:min(30px,calc(100cqi*.069));margin-top:44px}.item .title{font-size:min(31px,calc(100cqi*.0713))}
.consent .who{font-size:min(30px,calc(100cqi*.069))}
.brow{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 12px;padding-left:16px;padding-right:16px}
.brow .btitle{order:1;flex-basis:100%;font-size:23px}.brow .say{margin-left:auto}.panel-top,.pempty,.board-top{padding-left:16px;
padding-right:16px}.items{grid-template-columns:minmax(0,1fr)}.item:nth-child(even){border-left:0}
.item+.item{border-top:1px solid var(--rule)}.item{padding:22px 16px 24px}.empty{padding:28px 16px 32px}.big{font-size:min(34px,calc(100cqi*.0782))}
.stats,.stats.three{grid-template-columns:repeat(2,minmax(0,1fr))}.stat:nth-child(3){border-left:0}
.stat:nth-child(n+3){border-top:1px solid var(--rule)}.num{font-size:40px}.bars,.xl{gap:3px}.val{font-size:12px}
.xl span{font-size:11px}form.search{padding:20px 16px}table{font-size:16px}dl{grid-template-columns:1fr}
.plug{margin-left:0;flex-basis:100%}}
@media (max-width:600px){.xl .minor{visibility:hidden}}
""" + _BARS

STYLE_SRC = "'sha256-" + base64.b64encode(hashlib.sha256(STYLE.encode()).digest()).decode() + "'"


def policy(form_action: str = "'none'") -> str:
    """A page's Content-Security-Policy: no script; this one style sheet; fonts and pictures from this service
    alone; never framed; and *form_action* for where a form on the page may go, 'none' for a page without one."""
    return (f"default-src 'none'; style-src {STYLE_SRC}; font-src 'self'; img-src 'self'; base-uri 'none'; "
            f"form-action {form_action}; frame-ancestors 'none'")


def file_policy() -> str:
    """The policy of a page written to a file and opened from there, carried in the page itself: this one style
    sheet and the pictures the page carries in it, and nothing else. A file is no page of this service, so 'self'
    names nothing it could use, and the service's own files are not lent to other pages: no font can come, and the
    page shows in the system's own type. A policy in a page cannot forbid framing, and a file needs no such rule."""
    return f"default-src 'none'; style-src {STYLE_SRC}; img-src data:; base-uri 'none'; form-action 'none'"


def _picture(address: str, inline: bool) -> str:
    """Where a page finds one of the brand files: its address under /static/, or, for a page that is a file opened
    in a browser and can fetch nothing, the file itself as a data: address."""
    if not inline:
        return address
    return "data:image/svg+xml;base64," + base64.b64encode((STATIC_DIR / address.removeprefix("/static/")).read_bytes()
                                                          ).decode()


# The way around, on every page a signed-in browser reads: its key, its name and where it is.
NAV = (("board", "Board", "/"), ("journal", "Journal", "/journal.md"), ("store", "Store", "/store"),
       ("search", "Search", "/store/search"))


def head(title: str, *, inline: bool = False) -> list[str]:
    """A page's opening, up to its body: the title, the tab's icon and the style sheet. *inline* carries the icon
    in the page, for a page that is a file (_picture)."""
    return ["<!doctype html>", '<html lang="en">', "<head>", '<meta charset="utf-8">',
            '<meta name="viewport" content="width=device-width, initial-scale=1">', f"<title>{html.escape(title)}</title>",
            f'<link rel="icon" href="{_picture(ICON, inline)}" type="image/svg+xml">', f"<style>{STYLE}</style>",
            "</head>"]


def _wordmark(inline: bool = False) -> str:
    return f'<img src="{_picture(WORDMARK, inline)}" alt="Chronicle" width="600" height="132">'


def header(base: str, here: str | None) -> str:
    """The wordmark, a link to the board, and the way around, with *here* (a key of NAV) marked as this page."""
    links = []
    for key, label, path in NAV:
        mark = ' class="here" aria-current="page"' if key == here else ""
        links.append(f'<a{mark} href="{html.escape(base + path)}">{label}</a>')
    return (f'<header class="site"><a class="brand" href="{html.escape(base)}/" aria-label="Chronicle, the board">'
            f'{_wordmark()}</a><nav class="site-nav" aria-label="Chronicle">{"".join(links)}</nav></header>')


def brand_only(*, inline: bool = False) -> str:
    """The wordmark alone: the header of a page shown before anyone signs in, which has nowhere to lead yet.
    *inline* carries the wordmark in the page (_picture)."""
    return f'<header class="site"><span class="brand">{_wordmark(inline)}</span></header>'


def footer(read_only: bool = True, *, inline: bool = False) -> str:
    """The foot of a page: the small mark, what the pages promise when they only read, and the way to the rest of
    Parsica. The link opens in a new tab and says nothing of where it was followed from. *inline* carries the mark
    in the page (_picture)."""
    promise = "<span>Read only. Nothing on these pages changes the store.</span>" if read_only else ""
    return (f'<footer class="site-foot"><img src="{_picture(MARK_SMALL, inline)}" alt="" width="28" height="33">{promise}'
            f'<span class="plug">More from Parsica at <a href="{PARSICA}" rel="noopener noreferrer" target="_blank">'
            "parsica.ai</a></span></footer>")


# ---------------------------------------------------------------------- the files /static/ serves

_TYPES = {".woff2": "font/woff2", ".svg": "image/svg+xml"}
# Every file /static/ serves, by its address under /static/, with its media type: the fonts and the brand art in
# the package, and nothing else. An address that is not a key here is not served.
STATIC_FILES = {f"{path.parent.name}/{path.name}": _TYPES[path.suffix]
                for path in sorted(STATIC_DIR.glob("*/*"))
                if path.parent.name in ("fonts", "brand") and path.suffix in _TYPES}
STATIC_HEADERS = {"Cache-Control": "public, max-age=604800", "X-Content-Type-Options": "nosniff",
                  "Cross-Origin-Resource-Policy": "same-origin",
                  "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"}


def static_file(kind: str, name: str) -> tuple[bytes, str] | None:
    """The bytes and media type of /static/<kind>/<name>, or None when that is not one of STATIC_FILES."""
    media = STATIC_FILES.get(f"{kind}/{name}")
    return ((STATIC_DIR / kind / name).read_bytes(), media) if media else None
