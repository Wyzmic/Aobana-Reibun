# Aobana Reibun

An Anki add-on that fills your notes with **Japanese example sentences**, with **audio and
images**, automatically. It is for sentence mining and sentence cards: point it at the word
field of a deck (Yomitan cards, for example) and it backfills a sentence, its screenshot, its
audio clip, its translation and where it comes from, for every note at once or for the card
you are reviewing. *Reibun* (例文) is Japanese for "example sentence".

Three sources, each optional:

- **[Nadeshiko](https://nadeshiko.co)**: sentences with a screenshot and audio from anime,
  live action, YouTube and audiobooks, through the Nadeshiko API (needs an API key).
- **[Immersion Kit](https://www.immersionkit.com)**: sentences with a screenshot, audio and an
  English translation from anime, drama and games. No key.
- **[Aobana](https://github.com/Wyzmic/Aobana)**: your own subtitles, books, manga, audiobooks and
  Custom files, searched on your computer. Sentences with furigana, their source title, context
  lines, a manga page's image and an audiobook sentence's audio; with *i+1 only*, only sentences
  where the word is the one you don't know yet, by the known words Aobana imported from your decks.

On every source, a *Reading field*, or furigana in the word field (`的[まと]`), gives only
sentences where the word is read that way: 的 read まと, not 目的 or 的 read てき.

Aobana Reibun started from the code of [AnkiAutoImage](https://github.com/swagercode/AnkiAutoImage)
by swagercode, with the author's permission, and has grown into its own add-on: it keeps
AnkiAutoImage's Nadeshiko source, reworks it for the current API, adds Immersion Kit and
Aobana, and drops image search and image generation. For those, install AnkiAutoImage as well:
the two add-ons have different names, folders, settings, logs, hotkeys and ports, so they sit
side by side.

What is different from AnkiAutoImage, item by item: the
[1.0 release notes](https://github.com/Wyzmic/Aobana-Reibun/releases/tag/1.0).

## Install

From [AnkiWeb](https://ankiweb.net/shared/info/1429349152): in Anki, open **Tools → Add-ons**,
press **Get Add-ons...**, enter the code **1429349152** and restart Anki. Or download
`AobanaReibun.ankiaddon` from the [release](https://github.com/Wyzmic/Aobana-Reibun/releases/latest)
and open it with Anki, then restart. Requires Anki with Qt 6 (tested on 26.11) and, for the
Aobana source, Aobana 2.0 or later (1.9 works without Custom, the reading field and i+1 only);
audiobooks need Aobana 3.2 or later.

## Setup

1. Open `Tools → Aobana Reibun → Settings`, and paste your Nadeshiko API key
   (`Get key` opens https://nadeshiko.co/user/developer).
2. Aobana needs no setup when it is installed: the add-on finds it. For a portable or source
   copy, set `Aobana folder` to the folder that holds the `aobana` folder. A source copy runs with
   its own `.venv` or `venv` Python when it has one, else with `python` (`python3` on a Mac or
   Linux that has no `python`).
3. Set default fields in Settings, or choose them in the run dialog.

## Running

- `Tools → Aobana Reibun → Run` fills a deck. In the Browser, `Edit → Aobana Reibun` or
  right-click `Aobana Reibun` fills the selected notes. The Browser entries sit under
  AnkiAutoImage's `Auto Images` when that add-on is installed.
- Pick the source with the tabs at the top, then the `Query field` holding the word.
  - `Nadeshiko`: `Anime`, `Live Action`, `YouTube`, `Audiobooks` (off by default) and `Req. Image & Audio`; sentence, image and
    audio fields, and optionally a `Translation` field for the sentence's English (or Spanish)
    translation. `Bold` marks the word, and `Bold ending` (on) marks a verb's or adjective's ending
    with it, 食べました, not only 食べ; the particles after it never are.
  - `Aobana`: `Subtitles`, `Books`, `Manga`, `Audiobooks` and `Custom` (your own `.txt` and `.md`
    files in Aobana); a sentence field, and optionally a source field for the episode or book
    title, an image field for a manga sentence's page and an audio field for an audiobook
    sentence's audio.
    `Audiobooks` (off by default, Aobana 3.2 or later) searches your audiobooks too. Each of their sentences
    comes with its audio, cut from the book's audio file: into the `Audio` field, or after the
    sentence when that is `(none)`. `Req. Audio` picks only a sentence that has audio; when none
    has, the note is left as it is and the summary says why.
    `Context` puts the lines before and after the sentence into the sentence field with it,
    a full-width space between them, none after a line that already ends in 。、！？」』） and the
    like, and none between a book's or an audiobook's lines. With `Context media`'s `Audio` ticked,
    the context lines' audio goes with the sentence's, in reading order.
    `i+1 only` (off by default) picks only a sentence where the searched word is the only one you
    don't know, by the known words you imported in Aobana (Settings → Data → Known words, from your
    decks or a file). With none imported, the run stops before any note is searched and says
    why; `If none found` does not fill those notes either. A note with no i+1 sentence gets
    nothing, and the summary says why: the word is already known, the query is not one word, or
    the word has sentences but none is i+1. The reading field is ignored under i+1 only, and
    `Exact search` is grayed out.
    `No note numbers` (on) drops a leading note number from a book sentence: （27）さやうにて…
    becomes さやうにて…. Context lines keep theirs, and a line that is only a number is never
    picked.
  - `Immersion Kit`: `Anime`, `Drama`, `Games` and `Req. Image`; sentence, image, audio,
    translation and source fields (each may be `(none)`), context, furigana, bold and
    `No (names)`. With `Context` on, the lines around the sentence go into the sentence field,
    and their images and audio go into the image and audio fields with the sentence's, in
    reading order. Untick `Images` or `Audio` under it to keep only the sentence's own. A progress window shows the run and can cancel it.
- `Reading field` (under the query field on every tab, `(none)` by default) names a field holding
  the word's reading: kana, katakana, Anki furigana (`的[まと]`) or ruby. Each source then gives
  only sentences where the word is read that way: 好く with すく skips 好く read よく, and 的 with
  まと skips 目的 and 的 read てき. Aobana searches by the reading; Nadeshiko and Immersion Kit
  keep the sentences their own furigana reads so, for a word all in kanji a compound it begins
  included (日本 with にほん finds 日本語 read にほんご). A word field in furigana (`的[まと]`) gives its
  reading too, and its brackets are never searched; the Reading field wins when both have one.
  Katakana counts as hiragana, Yomitan's pitch fields are read, and a note beside the reading is
  passed over (`(的 only) まと` and `［的のみ］まと` read まと). A note whose Reading field
  holds anything else (`たべ↓る`, `heiban`) is skipped, and the summary asks for the reading in kana.
  When no sentence reads the word that way, or the reading fits no form of the word
  (辛い with たべる), the note is left as it is and the summary counts it: "No sentence with the
  word in that reading". Each tab keeps its own Reading field, and a source under `If none found`
  uses its own tab's.
- `If filled`: Skip a field that already has content, Replace it, or Append to it. With Skip, a note
  that has its sentence gets only that sentence's own audio, picture and source, never another
  sentence's; when there is none, the field stays empty and the summary says so. Append never
  adds a sentence the note already has. Aobana also offers `Add context`,
  which keeps the sentence already on the card, finds it in your library and puts its context
  around it. Running it again replaces that context instead of stacking it, unless you wrote
  something of your own into it: then the note is left as it is.
- Replace clears a chosen image or audio field when the new sentence has no file for it.
  The old file stays in Anki's media folder. A run is one undo step (Edit → Undo Aobana Reibun).
  Replace does not run while two fields it would write are the same one. When the new
  image or audio exists but cannot be downloaded or saved, or its volume cannot be changed, the
  note is left as it was.
- `If none found`: tick the other sources to try them in turn when the tab's own finds nothing
  for a note, and `⇄` swaps their order. Settings can set it too. Each writes to the fields on its own tab. One summary
  and one undo step for the whole run. The tab's Replace hotkey follows the same order.
- `No repeats` (Aobana): no sentence goes to two notes in one run.
- `Add context` ticks `Include context` and locks it while chosen; another choice puts your own tick back.
- The dialog remembers each source's choices and stays open after a run. A field you pick is
  kept when you switch tabs, and saved when you run or close the dialog. On notes of one note type
  the fields are kept for that type: select notes of that type again and they come back. With
  several types selected, a field they all saved alike stays.
- A note whose type lacks one of the chosen fields is left as it was, never partly filled.
- The summary counts what was written and, when there are any, the notes left alone: skipped,
  already filled (no search sent); skipped, the note type has no field of that name (named);
  skipped, the note type has none of the fields; found, but nothing to write; deleted or changed
  during the run; an image or audio that could not be downloaded or saved. A query field with only
  a picture or a sound in it counts as empty.

Review hotkeys (change them in Settings → General; on a Mac, ⌘ instead of Ctrl):
- Aobana sentence: `Ctrl+Shift+W` replaces, `Ctrl+Alt+W` appends
- Nadeshiko sentence, image and audio: `Ctrl+Shift+O` replaces, `Ctrl+Alt+O` appends
- Immersion Kit sentence, image and audio: `Ctrl+Shift+K` replaces, `Ctrl+Alt+K` appends

Each fills the current card with the fields and options its tab last saved, on Run or when the
run dialog closed (corpora or categories, furigana, bold, Exact search, the Reading field, the
context window, and Aobana's sentences per note), or Settings' before any run. A Replace hotkey replaces what the card had. An
Append hotkey adds its sentence under the card's own, never one the card already has, and its image
and audio after the card's; when it finds nothing, the sources under `If none found` are not tried.
Each press is one undo step (Edit → Undo Aobana Reibun). If a Replace hotkey's search fails, a
source ticked under `If none found` is tried next and the error is shown with its result, except
when i+1 only cannot run (no known words in Aobana): then nothing else runs. When a hotkey
finds nothing, its message has a `Settings` button left of OK: it opens the run dialog on that
card, on the hotkey's tab, to change an option and try again. Run fills the card; Cancel goes back
to it. They work in Anki's main window, not in the Browser.
Saved hotkey changes take effect at once; a blank shortcut disables the hotkey. The fields saved for the
card's note type come first, then the tab's last saved ones. A field that the card's note type lacks is taken from Settings instead, then guessed by name
(Sentence1, Sentence, Text). The sentence field must differ from the query field. If no
suitable field is on the card, set the default sentence field in Settings.

## Settings

`Tools → Aobana Reibun → Settings`, or the add-on's `Config` button. Four tabs, each
one page in sections. The run dialog and the hotkeys remember your last choices; an option you
change in Settings and save replaces that remembered choice, and options you leave alone keep it.

- `General`: *Run dialog* (whether If filled starts on Replace, and the default Reading field for
  every source), *Written to notes (all sources)* (the audio's volume and the tags, below),
  *Reviewer hotkeys: Replace* and *Reviewer hotkeys: Append* (three shortcuts each).
- `Aobana`: *Server*: where Aobana is (blank finds the installed one; `Browse...` picks a folder),
  its URL (shown, not typed: the add-on starts its own Aobana on port 5010, or the free port it
  moved to, so your Aobana app keeps its own), auto-start and console window. *Search*: the Subtitles, Books, Manga, Audiobooks and Custom
  corpora (Aobana searches only those ticked; with none ticked, all but Audiobooks), Require
  Audio, i+1 only, a limit to one or more titles (`Choose...` lists the titles in your Aobana to
  tick, and `Clear` searches everything again; a title that is no longer there is named in the
  run's summary), length limits, pool size and pick strategy. *Fallback*: its switch,
  limits and strategy, and If none found. *Fields & output*: furigana, bold, `No （names）`, No
  note numbers, sentences per note, No repeats, the context window with its lines' audio, and
  default fields.
  *Known words for Aobana*: see below.
- `Nadeshiko`: *Account*: API key and URL. *Search*: categories, Require Image & Audio, length
  limits, pool size, pick strategy and requests per note for a reading. *Fallback*: its switch
  (`Search again with the fallback settings`), limits and strategy, and If none found. *Fields &
  output*: bold, bold ending, furigana, the translation language and default fields.
- `Immersion Kit`: *Search*: categories, Require an image, length limits, examples per title and pick
  strategy. *Fallback*: its switch (on), limits and strategy, and If none found. *Fields & output*:
  default fields, furigana, bold, No (names), and the context window with its lines' images and audio.

- **Audio volume** (100, 75, 50 or 25%): how loud the audio written to a note is, from any source.
  100% is the source's own file, byte for byte; the other steps are quieter, never louder, and lose
  no quality, since the file's own volume setting is changed and nothing is encoded again. The file's
  name tells the volume (`nade_….v50.mp3`), so audio already on your cards stays as it is. When a
  file's volume cannot be changed, the note gets no audio and the summary says so.
- **Tags for filled notes** (`aobana` to begin with; a space between two, blank for none): every note
  the add-on writes to gets them, in the same undo step. A note that was skipped, or that nothing was
  found for, gets none. When you run it on notes that an earlier run filled, those get the tags too,
  and the summary counts them apart: "Tagged, filled by an earlier run". They are known by the names
  of the add-on's own files (`aobana_…`, `nade_…`, `ik_…`) or by the mark around an Aobana sentence.
  So a tag you take off a filled note comes back when you run the add-on on that note again.

## Shipped settings

The add-on ships with the developer's recommended settings. Change any of them in Settings, and
`Restore Defaults` brings these back.

| | Nadeshiko | Aobana | Immersion Kit |
|---|---|---|---|
| sentence length | 27 to 50 | 6 to 50 | 6 to 50 |
| pool, pick | 25, random from pool | 500, random from pool | 5 per title, random from pool |
| fallback | **off** (25, 2 to 200, random when on) | **on** (500, 2 to 200, random; on your computer) | **on** (2 to 200, random; no extra request) |
| sources | anime, live action, YouTube; audiobooks off | Subtitles, Books, Manga, Custom; Audiobooks off | anime, drama, games |
| options | bold; furigana off | furigana, bold, No note numbers; i+1 only off | bold; furigana off |

Every source writes its audio at 100% of its volume, and the notes filled get the tag `aobana`.

Aobana counts sentence length without furigana readings or most punctuation. Fields left blank in
Settings are chosen in the run dialog.

## How Aobana is used

- **Found automatically.** On Windows through its installer's registration, on Linux in
  `~/.local/share/aobana-app`, on macOS in `Aobana.app`, and started with Aobana's own Python.
  If there are two installs, or the folder in Settings is missing, the add-on says so.
  Aobana 1.9 still gives sentences, but Custom, the Reading field and i+1 only need 2.0 or
  later, and audiobooks 3.2 or later: the summary says when one of them was not used.
- **Started for the run, then stopped.** If Aobana already answers on the add-on's port (5010),
  it is used as it is and left running. Otherwise the add-on starts it and stops it when you
  close the summary. If another program holds 5010, or the system won't let Aobana use it, the
  add-on moves to the next free port (5011 up to 5039, never 5020) and keeps it: Settings shows
  it, and later runs start there. *Restore Defaults* puts 5010 back. It stops only what it started. The console can be shown, started
  minimized, or never shown (`Aobana terminal window`). The summary is always kept above it.
  The terminal is hidden by default. The review hotkey starts and stops its server per press.
- **One request at a time.** Aobana cancels an earlier search from the same computer, so
  parallel requests would silently skip notes.
- **One search at a time, with a window that cancels.** A hotkey holds Anki until its sentence
  arrives (the card can't be answered meanwhile): nothing shows for the first second, then a small
  window, "Searching...", whose bar for Aobana follows Aobana's own estimate from 3 seconds. It
  closes itself when done; **Cancel** or Esc stops the search and leaves the card as it was. A run
  shows a progress window with the time left for the whole run, from the average per note so
  far, and whose Cancel stops at once. A hotkey or a run started while another
  search is going starts nothing and says "Still searching...". Errors are a message naming the
  cause. A long Aobana search may run for up to an hour.
- **Sentences as Aobana renders them.** Furigana is real `<ruby>`; bold marks the matched word.
- **Pool size** is how deep the add-on looks before picking: default 500, maximum 2,000.
- **Manga page images.** With an `Image` field chosen, a sentence from a manga brings its page
  image (Aobana keeps it beside the `.mokuro` file). A page without one is counted in the
  summary.
- **Audiobook sentences and their audio.** With `Audiobooks` ticked, a sentence from an audiobook
  brings its audio: Aobana cuts the sentence out of the book's audio file, and the add-on saves it
  in Anki's media folder as `aobana_book_….ogg`, one file per sentence however often it is picked.
  Aobana 3.6 and later bring the ffmpeg that cuts it; an older Aobana needs ffmpeg on your computer. Without ffmpeg, when a cut fails, or when the
  book's audio file is not in Aobana's Audiobooks folder or Audio folders, the note still gets its sentence and the summary says which of the three it was. Unticked, no audiobook
  sentence is picked.
- **Text, not markup.** A line that quotes Anki's own syntax, `[sound:…]` or `{{c1::…}}`, reaches
  the card as text: it plays nothing and makes no cloze.

## Known words for Aobana

While Anki is open, the add-on responds to Aobana on `127.0.0.1:5020`, so Aobana's Settings → Data →
Known words can list your decks and import the words of the decks you pick (for the i+N levels,
difficulty sorting and known-word counts). It is on by default. It reads your collection and never changes it, and only programs on this computer can
ask; Aobana sends a header no web page can. Turn it off, or move it to another port, under
Settings → Aobana → *Known words for Aobana*. Aobana has no field for the port: set `reibun_port`
to the same number in Aobana's `config.json`. If another program already holds the port, the
add-on says so when Anki starts and in Settings.

## How Nadeshiko is used

- Each key may send 150 requests a minute, and each account 10,000 a month (more for Nadeshiko's
  Patreon supporters). Searches are spaced at least
  0.4 seconds apart across the add-on. A rate-limited request waits `Retry-After`, or 20 then
  40 seconds, before retrying. Repeated limits stop the run and keep what was found. A spent
  quota or a rejected key also stops the run, and the summary says why.
- A search draws a pool of candidates and picks from it. If none fits the length limits and
  the fallback is on, a second search with looser limits runs: one more request from the
  monthly quota.
- With a reading, Nadeshiko is asked for 50 sentences at a time until one reads the word that
  way, at most `Requests per note for a reading` (4 by default), each from the monthly quota.
  Most words find one in the first 50, so they cost one request; a rare reading, such as 的 read
  まと, can cost more.
- `Req. Image & Audio` (off by default) picks only a sentence that has both a screenshot and
  audio, in the fallback too. When none has both, the note is left as it is and the summary
  counts it.
- `Audiobooks` (off by default) searches Nadeshiko's audiobooks too. Off, the search asks only
  for the categories ticked, so no audiobook sentence is picked.
- Only the Japanese text is searched: a query never matches a sentence's English or Spanish
  translation.
- A run's summary ends with the month's quota as Nadeshiko last reported it, for example
  `Nadeshiko quota: 120 of 10,000 used this month.` Reading it costs no request.

## How Immersion Kit is used

- No key or account. The free API allows about one request every 2 seconds, so a run goes one
  note at a time, about 3.5 minutes per 100 notes (twice that with context, which is one more
  request per note). Media downloads, the context lines' included, come from another host:
  they cost no request and are not slowed.
- One search returns every title's top examples (`Examples per title`, 5 to 50), the shortest
  ones when the pick is Shortest and the longest otherwise; the length limits and the pick are
  applied to that pool. The fallback picks again from the same pool,
  so it sends no request, which is why it is on by default.
- With a reading, when no example in that pool reads the word that way, the add-on asks once
  more, at 50 examples per title: one more request, which can take up to 90 seconds.
- If Immersion Kit refuses with its rate limit anyway, the add-on waits 10 seconds and tries
  again, up to three times, then stops the run and says so; what was found is kept.

## Files

- Log: `user_files/aobana-reibun.log`
- Last run's choices: `user_files/last_settings.json`

## Repository layout

| path | what it is |
|---|---|
| `__init__.py` | entry point: menus, the browser action, reviewer hotkeys |
| `tools.py` | the run dialog, the Settings dialog, the three batches and the six hotkeys |
| `aobana_api.py` | the Aobana client: start/stop, search, context, locate, sentence rendering |
| `discovery.py` | finds the installed Aobana program and its Python (no Qt) |
| `audio_volume.py` | makes an mp3 or an Ogg file quieter without decoding it |
| `known_server.py` | responds to Aobana's known-words import on 127.0.0.1:5020 while Anki is open: your decks, read-only |
| `nadeshiko_api.py` | the Nadeshiko API client |
| `immersionkit_api.py` | the Immersion Kit client (paced to one request every 2 s), context media URLs, and its sentence rendering: bold, furigana, cleaning |
| `anki_util.py`, `logger.py` | note/field helpers, the add-on's own log |
| `config.json`, `manifest.json` | shipped defaults (the developer's recommended settings: Nadeshiko's fallback off, Aobana's and Immersion Kit's on); the add-on's identity for Anki |

## Credits

- [AnkiAutoImage](https://github.com/swagercode/AnkiAutoImage) by swagercode: Aobana Reibun
  started from its code, with the author's permission.
- [Immersion Kit](https://www.immersionkit.com): the sentences, screenshots, audio,
  translations and readings on the Immersion Kit tab, through its free public API.
- [Nadeshiko](https://nadeshiko.co): the sentences, screenshots, audio and translations on the
  Nadeshiko tab, through the Nadeshiko API.
- [Aobana](https://github.com/Wyzmic/Aobana): the local search behind the Aobana tab.
- [backfill-anki-yomitan](https://github.com/Manhhao/backfill-anki-yomitan): the design the run
  dialog followed.
