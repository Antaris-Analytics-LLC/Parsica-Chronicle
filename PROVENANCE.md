# Provenance

Parsica Chronicle is an open-source release by **Antaris Analytics**, which owns the copyright in all
included code and releases it under **Apache-2.0** (see `LICENSE` and `NOTICE`). This note records
where each part comes from.

## Code

- **The service** (the store, the tools, the write gates, the hook routes, the enrichment worker, the
  journal page, the OAuth door) and **its tests** were written by the same author for a private
  journal server and are released here under a new name, with a fresh history. Everything that
  belonged to that private deployment was taken out before the first commit: its hostnames, its
  data, its benchmark queries and its design notes.
- **The ranker** (`src/parsica_chronicle/engine/ranker.py`) implements BM25F from the published
  papers it cites. **The stemmer** (`engine/words.py`) is written from M. F. Porter's published
  algorithm and follows SQLite's `porter` tokenizer, which the tests check against SQLite itself.
- **Shared with Parsica Spirit** (public, Apache-2.0, same author), on purpose:
  - the first category rules, categories-1: 21 category names, their keyword lists and the order of
    the tags (in Spirit, `src/parsica_spirit/engine/category_tagger.py`). They have since been
    replaced by categories-2, which was written new for this store (`categories.py`);
  - the weights of the three enrichment fields in ranking, 2, 2 and 3 (`engine/fts.py` and
    `engine/ranker.py`; in Spirit, `engine/search.py`);
  - the category boost of 1.3, which is off by default here (`engine/ranker.py`; in Spirit,
    `engine/search.py`);
  - the core of the credential patterns (`gates.py`; in Spirit, `engine/core.py`), extended here;
  - the idea of enriching an entry with a summary in other words, tags, keywords and the questions
    it answers (`enrich.py`; in Spirit, `src/parsica_spirit/enrich/`).
- **Written new for this release:** the enrichment prompt (`enrich.py`), the duplicate check
  (`gates.py`), the default in which each session describes its own entries and nothing runs in
  the background (`tools.py`, `config.py`), and the list of providers with the calls that reach
  them (`providers.py`, `llm.py`). Each provider's row was written from that provider's own public
  documentation.

## Fonts and brand art

- **The fonts** in `src/parsica_chronicle/static/fonts/` are Cormorant Garamond, Jost and JetBrains
  Mono, each under the SIL Open Font License 1.1, whose text sits beside it. They are the Latin and
  Latin Extended files Google Fonts serves, unchanged, and the pages load them from the service
  itself, never from elsewhere.
- **The Chronicle wordmark, mark, icon and banner** in `src/parsica_chronicle/static/brand/` are marks
  of the copyright holder named in `NOTICE`. The Apache License does not grant the use of them as marks
  (its section 6).

### Every file, by its checksum

Each file under `src/parsica_chronicle/static/`, with its SHA-256, where it came from and its
version. `tools/check_tree.py` holds the tree to this table: a file that differs from its line, is
empty, or has no line fails the check, and so does a line for a file the tree does not hold. A file
that changes on purpose changes its line in the same pull request. Git is told never to change a
line ending in these files (`.gitattributes`), so a checkout on any system gives them back byte for
byte.

| File | SHA-256 | Where it came from | Version |
|---|---|---|---|
| `fonts/cormorant-garamond-latin.woff2` | `d80df8ff5aecd299a61549f9e29ab1ed0b9b05f4ea71d50fe978e07d5240b235` | Google Fonts: Cormorant Garamond, weights 300 to 700, the Latin file, unchanged | v21 |
| `fonts/cormorant-garamond-latin-ext.woff2` | `cfa9a397d86f66c5c51775a2500a712d5f632a04f0c5eca6930dfaf612d4566d` | Google Fonts: Cormorant Garamond, weights 300 to 700, the Latin Extended file, unchanged | v21 |
| `fonts/cormorant-garamond-OFL.txt` | `60700d351cac4650c51f3f9db318d2a420f8b45052dba2715eb5fec41f0f6956` | Google Fonts' own repository of its fonts on GitHub: `ofl/cormorantgaramond/OFL.txt`, unchanged | SIL Open Font License 1.1 |
| `fonts/jost-latin.woff2` | `7726a5cd6f3c0e876c028ea2a643d45f7aad4b0f164b70966c669f4a4668f4b9` | Google Fonts: Jost, weights 100 to 900, the Latin file, unchanged | v20 |
| `fonts/jost-latin-ext.woff2` | `312ef2b80cefd8d6fd0e8553536862e7103f80be117a5aeba333dac68e4c0a6a` | Google Fonts: Jost, weights 100 to 900, the Latin Extended file, unchanged | v20 |
| `fonts/jost-OFL.txt` | `1af3438a4d5f0ed2bdbc5751a5a67ebf6d537334161184b7fbb68503ef0ea0c5` | Google Fonts' own repository of its fonts on GitHub: `ofl/jost/OFL.txt`, unchanged | SIL Open Font License 1.1 |
| `fonts/jetbrains-mono-latin.woff2` | `18be452724bfdc236c074ca94a249a7f41a86752c7d04ab258ce9ed5651f6a7e` | Google Fonts: JetBrains Mono, weights 100 to 800, the Latin file, unchanged | v24 |
| `fonts/jetbrains-mono-latin-ext.woff2` | `79bfdab9ba467e26eea4122e6f2567e188dd8a09a8c730d501fc487c4ab99c6e` | Google Fonts: JetBrains Mono, weights 100 to 800, the Latin Extended file, unchanged | v24 |
| `fonts/jetbrains-mono-OFL.txt` | `b2fe5e8987594e9ffd1d2ca52a2f5d73eb8335243893c5d6254b5ad69269591d` | Google Fonts' own repository of its fonts on GitHub: `ofl/jetbrainsmono/OFL.txt`, unchanged | SIL Open Font License 1.1 |
| `brand/chronicle-wordmark.svg` | `de494a462c81d9d42db3b8c12749d4102acd297e49901ac2602fa12b6934550f` | The copyright holder's brand art, as supplied, unchanged | The first |
| `brand/chronicle-mark.svg` | `4dc6dd9c0dc5e0de8d0c27c29feb69522a0288892f3917112ecd1ad266cca662` | The copyright holder's brand art, as supplied, unchanged | The first |
| `brand/chronicle-mark-small.svg` | `ea5f82e1e57fad8cb07c6d3b40d29b130e69ff9f6246df5258b74bfcb979ca4d` | The copyright holder's brand art, as supplied, unchanged | The first |
| `brand/chronicle-icon.svg` | `23d86a1b494534d036435ea14deb5731fcbab2dccee9d3e8fc81a857c7886f98` | The copyright holder's brand art, as supplied, unchanged | The first |
| `brand/chronicle-banner.svg` | `0236f71ce39b3d4c257373be4961940b7f158a1f24a550e220aac91db9b7f209` | The copyright holder's brand art, as supplied, unchanged | The first |

## Data

No user data ships. A store starts empty and holds only what you write to it. The test fixtures are
made up.

## Deliberately not here

The private deployment's hosting files, its benchmark queries and its design notes are not part of
this release.

## Versioning

This is a new, standalone product, and its numbering starts at 1.0.0b1, the first beta of 1.0.0,
whatever history the code had before it.
