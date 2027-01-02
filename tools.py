from __future__ import annotations
import os
import json
import random
import threading
import time
import types
from contextlib import contextmanager
from typing import Any, Dict, List, Optional
import re
import unicodedata
from html import escape as _html_escape, unescape as _html_unescape
from aqt.qt import QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QComboBox, QPushButton, QCheckBox, QSpinBox
from aqt.qt import QDialogButtonBox, QFormLayout, QFrame, QScrollArea, QWidget
from aqt.qt import QButtonGroup, QGridLayout, QTabBar, QGroupBox, QRadioButton, QSizePolicy, QStackedWidget
from aqt.qt import QFileDialog, QKeySequence, QKeySequenceEdit, QSlider, QTabWidget, Qt
from aqt.qt import qconnect
from aqt import mw
from aqt.utils import openLink, showInfo, showWarning
from .logger import get_logger, user_files_dir
from .anki_util import MENU_NAME, get_selected_note_ids, get_deck_note_ids, add_image_to_note, ensure_media_filename_safe, get_field_value, add_audio_to_note
from .nadeshiko_api import NadeshikoApiClient, NadeshikoApiError, NadeshikoCancelled, last_quota, reset_quota
from . import audio_volume
from . import immersionkit_api as ik
from .immersionkit_api import ImmersionKitClient, ImmersionKitError
from .aobana_api import AobanaBusy, AobanaClient, AobanaError, AobanaNoAnswer, DEFAULT_BASE_URL, NO_ANSWER_MESSAGE, TITLES_GONE, TITLE_MEDIA, IPlusOneRefused, NoKnownWords, ReadingUnfit, own_port_url, render_sentence, context_windows, context_wrap, field_plain, held_sentences, is_blank, only_context, sentence_key, locate_sentence, sentence_window, split_field_lines, split_sounds, strip_context, plain_text, reading_query, reading_unreadable, card_word, reads_as, strip_book_number, strip_speaker_tags, tag_sentence, title_label, untag_sentence
_NADE_SELECTION_CHOICES = [('Random from pool', 'random'), ('Longest', 'longest'), ('Shortest', 'smallest'), ('Median', 'median'), ('Best match (no variety)', 'none'), ('Random across corpus', 'corpus_random')]
_SUBS_SELECTION_CHOICES = [('Random from pool', 'random'), ('Longest', 'longest'), ('Shortest', 'smallest'), ('Median', 'median'), ('Best match (no variety)', 'none'), ('Random across all matches', 'corpus_random')]
_FALLBACK_SWITCH_OF = {key: prefix + '_fallback_enabled' for prefix in ('nadeshiko', 'subs', 'immersionkit') for key in (prefix + '_fallback_pool_size', prefix + '_fallback_min_length', prefix + '_fallback_max_length', prefix + '_fallback_selection') if key != 'immersionkit_fallback_pool_size'}
_IK_SELECTION_CHOICES = _NADE_SELECTION_CHOICES[:5]
_IK_FALLBACK_TIP = 'When no sentence fits the main limits, pick again from the same search with the\nfallback limits below. It costs no extra request: Immersion Kit returns the whole\npool at once, so this only re-filters what already arrived. On by default.'
_READING_FIELD_TIP = "A field with the word's reading in kana (furigana and ruby work too).\nEvery source then gives only sentences where the word is read that way."
_SUBS_LENGTH_TIP = "Counted as Aobana counts a sentence's length: the readings of furigana and\npunctuation are not counted, only the text itself."
_PROVIDER_NADESHIKO = 'Nadeshiko'
_PROVIDER_SUBS = 'Aobana'
_PROVIDER_IMMERSIONKIT = 'Immersion Kit'
_PROVIDERS = [_PROVIDER_SUBS, _PROVIDER_NADESHIKO, _PROVIDER_IMMERSIONKIT]
_PROVIDER_BLOCK = {_PROVIDER_NADESHIKO: 'nadeshiko', _PROVIDER_SUBS: 'subs', _PROVIDER_IMMERSIONKIT: 'immersionkit'}
_NO_FIELD = '(none)'
_SUBS_MAX_TAKE = 2000
_SUBS_CONTEXT_CAP = 10

def _addon_package_name() -> str:
    try:
        return os.path.basename(os.path.dirname(__file__))
    except Exception:
        return ''

def _read_config() -> Dict[str, Any]:
    try:
        pkg = _addon_package_name()
        if pkg:
            cfg = mw.addonManager.getConfig(pkg)
            if isinstance(cfg, dict) and cfg:
                return _normalize_config(cfg)
    except Exception:
        pass
    try:
        base_dir = os.path.dirname(__file__)
        config_path = os.path.join(base_dir, 'config.json')
        with open(config_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
            return _normalize_config(data if isinstance(data, dict) else {})
    except Exception:
        return {}

def _normalize_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(cfg)
    out.pop('ddg_locale', None)
    if str(out.get('nadeshiko_sentence_selection', '') or '').strip().lower() == 'no sorting':
        out['nadeshiko_sentence_selection'] = 'random'
    for key in ('nadeshiko_api_key',):
        value = str(out.get(key, '') or '').strip()
        if value.upper().startswith('REPLACE_'):
            out[key] = ''
    return out

def _read_default_config() -> Dict[str, Any]:
    try:
        base_dir = os.path.dirname(__file__)
        config_path = os.path.join(base_dir, 'config.json')
        with open(config_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def _write_config(data: Dict[str, Any]) -> bool:
    try:
        pkg = _addon_package_name()
        if pkg:
            mw.addonManager.writeConfig(pkg, data)
            return True
    except Exception as exc:
        get_logger().error('The settings could not be saved: %s', exc)
    return False

def _user_files_dir() -> str:
    return user_files_dir()

def _last_settings_path() -> str:
    return os.path.join(_user_files_dir(), 'last_settings.json')

def _read_last_settings() -> Dict[str, Any]:
    try:
        with open(_last_settings_path(), 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}

def _write_last_settings(data: Dict[str, Any]) -> None:
    path = _last_settings_path()
    part = path + '.part'
    try:
        with open(part, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(part, path)
    except Exception:
        try:
            os.remove(part)
        except Exception:
            pass

def _chain_choices(provider: str) -> List[tuple]:
    a, b = [name for name in _PROVIDERS if name != provider]
    return [('Nothing (leave the note)', ''), (a, a), (b, b), ('%s, then %s' % (a, b), '%s,%s' % (a, b)), ('%s, then %s' % (b, a), '%s,%s' % (b, a))]

def _chain_saved(provider: str, last: Optional[Dict[str, Any]]=None, cfg: Optional[Dict[str, Any]]=None) -> tuple:
    if last is None:
        last = _read_last_settings() or {}
    key = _PROVIDER_BLOCK.get(provider, '')
    block = last.get(key)
    block = block if isinstance(block, dict) else {}
    others = [name for name in _PROVIDERS if name != provider]
    saved = block.get('chain_order')
    ticked = block.get('chain_on')
    if not isinstance(saved, list) and (not isinstance(ticked, list)):
        if cfg is None:
            cfg = _read_config()
        default = [name.strip() for name in str(cfg.get(key + '_if_none_found', '') or '').split(',')]
        saved = ticked = [name for name in default if name in others]
    order = [name for name in saved if name in others] if isinstance(saved, list) else []
    order = list(dict.fromkeys(order + others))
    on = [name for name in order if isinstance(ticked, list) and name in ticked]
    return (order, on)

def _note_type_id(note) -> str:
    mid = getattr(note, 'mid', None)
    return str(mid) if mid else ''

def _note_type_ids(col, nids) -> List[str]:
    if not nids:
        return []
    try:
        from anki.utils import ids2str
        return [str(mid) for mid in col.db.list('select distinct mid from notes where id in ' + ids2str(nids))]
    except Exception:
        pass
    seen: Dict[str, None] = {}
    for nid in nids:
        try:
            mid = _note_type_id(col.get_note(nid))
        except Exception:
            continue
        if mid:
            seen[mid] = None
    return list(seen)

def _is_field_key(name: str) -> bool:
    return name == 'query_field' or name.endswith('_field')

def _typed_fields(block: Dict[str, Any], types) -> Dict[str, Any]:
    saved = block.get('note_types') if isinstance(block.get('note_types'), dict) else {}
    sets = [saved[t] for t in types if t and isinstance(saved.get(t), dict)]
    if not sets:
        return block
    out = dict(block)
    for name in dict.fromkeys((name for s in sets for name in s)):
        values = [s.get(name) for s in sets]
        if all((name in s for s in sets)) and all((v == values[0] for v in values)):
            out[name] = values[0]
    return out

def _settings_to_last(changed: Dict[str, Any]) -> None:
    if not changed:
        return
    data = _read_last_settings() or {}
    touched = False
    for provider, block_name in _PROVIDER_BLOCK.items():
        toggles, spins = BackfillImagesDialog._options_of(block_name)
        block = data.get(block_name) if isinstance(data.get(block_name), dict) else {}
        prefix = block_name + '_'
        for name in toggles + spins:
            if prefix + name in changed:
                value = changed[prefix + name]
                block[name] = bool(value) if name in toggles else int(value)
                touched = True
        if prefix + 'if_none_found' in changed:
            order, on = _chain_saved(provider, {}, {prefix + 'if_none_found': changed[prefix + 'if_none_found']})
            block['chain_order'], block['chain_on'] = (order, on)
            touched = True
        if block:
            data[block_name] = block
    if touched:
        _write_last_settings(data)
_HAS_AUDIO = 'Audiobook sentences have audio'
_BOOK_NUMBERS_TIP = 'A book sentence loses the note number it starts with: （27）さやうにて… becomes\nさやうにて…. A number that belongs to the sentence stays, as in (2)は…; so do the\nnumbers in the context lines. Lines that are only a number are never picked.'
_NADE_NO_KEY = 'Nadeshiko needs an API key: paste it in Tools → Aobana Reibun → Settings → Nadeshiko.'
_NADE_BOLD_TAIL_TIP = "With Bold: a verb's or adjective's ending is bold with it, 食べました, not only 食べ.\nThe particles after it never are."
_APPEND_TIP = "Adds %s sentence under the ones the card has, never one it already has,\nwith the options of that tab's last run. If none found does not run."
_CHAIN_TIP = "The other sources to search, in order, for the notes this one found nothing for,\neach writing to the fields on its own tab of the Run dialog. The Run dialog's\nIf none found row starts from this, and the hotkey follows it, until a run there\nsaves its own choice."

def _limit_titles(value: Any) -> List[str]:
    names = value if isinstance(value, list) else [value]
    return list(dict.fromkeys((str(name).strip() for name in names if name is not None and str(name).strip())))

def _titles_in(names: List[str], titles: List[str]) -> tuple:
    bare = lambda title: title.partition('::')[2] if title.partition('::')[0] in TITLE_MEDIA else title
    found, gone = ([], [])
    for name in names:
        same = [name] if name in titles else [title for title in titles if name == bare(title) or title == bare(name)]
        (found if same else gone).extend(same or [name])
    return (list(dict.fromkeys(found)), gone)

def _titles_shown(titles: List[str], most: int=6) -> str:
    shown = ', '.join((title_label(title) for title in titles[:most]))
    return shown if len(titles) <= most else '%s and %d more' % (shown, len(titles) - most)

class _FilterLine(QLineEdit):

    def __init__(self, parent=None, to_list=None) -> None:
        super().__init__(parent)
        self._to_list = to_list

    def keyPressEvent(self, event) -> None:
        if self._to_list is not None and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Down):
            event.accept()
            self._to_list()
        else:
            super().keyPressEvent(event)

def _titles_outside(diagnostics: List[Dict[str, Any]]) -> List[str]:
    return list(dict.fromkeys((str(name) for one in diagnostics if isinstance(one.get('outside_media'), list) for name in one['outside_media'])))

def _pick_titles(parent, titles: List[str], current: List[str]) -> Optional[List[str]]:
    from aqt.qt import QListWidget, QListWidgetItem
    dialog = QDialog(parent)
    dialog.setWindowTitle('Limit to title')
    dialog.setMinimumWidth(460)
    dialog.setMinimumHeight(520)
    layout = QVBoxLayout(dialog)
    current, gone = _titles_in(current, titles)
    if gone:
        warning = QLabel('"%s" is not a title in Aobana, so a search limited to it finds nothing. Untick it, or pick others.' % title_label(gone[0]) if len(gone) == 1 else '%d titles are not in Aobana, so a search limited to them finds nothing. Untick them, or pick others: %s.' % (len(gone), _titles_shown(gone)), dialog)
        warning.setWordWrap(True)
        layout.addWidget(warning)
    top = QHBoxLayout()
    picked = QLabel('', dialog)
    picked.setWordWrap(True)
    clear = QPushButton('Clear', dialog)
    clear.setToolTip('Untick every title, to search everything')
    clear.setAutoDefault(False)
    top.addWidget(picked, 1)
    top.addWidget(clear, 0, Qt.AlignmentFlag.AlignTop)
    layout.addLayout(top)
    listing = QListWidget(dialog)

    def to_list() -> None:
        row = next((row for row in range(listing.count()) if not listing.item(row).isHidden()), None)
        if row is not None:
            listing.setCurrentRow(row)
            listing.setFocus()
    search = _FilterLine(dialog, to_list)
    search.setPlaceholderText('Type to filter')
    layout.addWidget(search)
    first = gone + [name for name in titles if name in set(current)]
    for name in first + [name for name in titles if name not in set(current)]:
        item = QListWidgetItem(title_label(name) + (' (not in Aobana)' if name in gone else ''))
        item.setData(Qt.ItemDataRole.UserRole, name)
        item.setCheckState(Qt.CheckState.Checked if name in first else Qt.CheckState.Unchecked)
        listing.addItem(item)
    layout.addWidget(listing)

    def ticked() -> List[str]:
        items = [listing.item(row) for row in range(listing.count())]
        return [str(item.data(Qt.ItemDataRole.UserRole)) for item in items if item.checkState() == Qt.CheckState.Checked]

    def show_ticked(_item=None) -> None:
        names = ticked()
        picked.setText('%d picked: %s' % (len(names), _titles_shown(names)) if names else 'None picked: everything is searched.')
        picked.setToolTip('\n'.join(map(title_label, names)))
        clear.setEnabled(bool(names))
    pressed: Dict[str, Any] = {}

    def press(item) -> None:
        pressed['state'] = item.checkState()

    def click(item) -> None:
        if item.checkState() == pressed.get('state'):
            item.setCheckState(Qt.CheckState.Unchecked if item.checkState() == Qt.CheckState.Checked else Qt.CheckState.Checked)

    def clear_all(_checked=False) -> None:
        for row in range(listing.count()):
            listing.item(row).setCheckState(Qt.CheckState.Unchecked)

    def filter_titles(text: str) -> None:
        needle = text.strip().casefold()
        for row in range(listing.count()):
            item = listing.item(row)
            item.setHidden(bool(needle) and needle not in item.text().casefold())
    qconnect(listing.itemPressed, press)
    qconnect(listing.itemClicked, click)
    qconnect(listing.itemChanged, show_ticked)
    qconnect(clear.clicked, clear_all)
    qconnect(search.textChanged, filter_titles)
    show_ticked()
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    qconnect(buttons.accepted, dialog.accept)
    qconnect(buttons.rejected, dialog.reject)
    layout.addWidget(buttons)
    search.setFocus()
    return ticked() if dialog.exec() else None

class _TitlesLabel(QLabel):

    def __init__(self, value: Any='', parent=None) -> None:
        super().__init__('', parent)
        self.titles: List[str] = []
        self.changed = None
        self.tip = ''
        self.setWordWrap(True)
        self.show_titles(value)

    def show_titles(self, value: Any) -> None:
        self.titles = _limit_titles(value)
        self.setText(_titles_shown(self.titles) if self.titles else 'Everything is searched')
        self.setToolTip('\n'.join(map(title_label, self.titles)) or self.tip)
        if self.changed is not None:
            self.changed()

    def value(self) -> Any:
        return self.titles[0] if len(self.titles) == 1 else list(self.titles) or ''

class _VolumeSlider(QWidget):

    def __init__(self, value: Any, parent=None) -> None:
        super().__init__(parent)
        self._steps = sorted(audio_volume.STEPS)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.slider = _FocusWheelSlider(Qt.Orientation.Horizontal, self)
        self.slider.setRange(0, len(self._steps) - 1)
        self.slider.setPageStep(1)
        self.slider.setTickInterval(1)
        self.slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.slider.setMinimumWidth(160)
        self.percent = QLabel('', self)
        layout.addWidget(self.slider)
        layout.addWidget(self.percent)
        layout.addStretch(1)
        qconnect(self.slider.valueChanged, lambda _value: self._show())
        self.setValue(value)
        self._show()

    def _show(self) -> None:
        self.percent.setText('%d%%' % self.value())

    def value(self) -> int:
        return self._steps[self.slider.value()]

    def setValue(self, value: Any) -> None:
        self.slider.setValue(self._steps.index(audio_volume.step(value)))

class _UrlLabel(QLabel):

    def __init__(self, url: str, parent=None) -> None:
        self.url = url if own_port_url(url) else DEFAULT_BASE_URL
        super().__init__(self.url, parent)

    def show_url(self, url: str) -> None:
        self.url = url if own_port_url(url) else DEFAULT_BASE_URL
        self.setText(self.url)

class _FocusWheelCombo(QComboBox):

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event) -> None:
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()

class _FocusWheelSlider(QSlider):

    def __init__(self, orientation, parent=None) -> None:
        super().__init__(orientation, parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event) -> None:
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()

class SettingsDialog(QDialog):
    _TAB_ORDER = [('General', [('Run dialog', ['default_replace', 'subs_reading_field']), ('Written to notes (all sources)', ['audio_volume', 'note_tags']), ('Reviewer hotkeys: Replace', ['reviewer_hotkey_subs', 'reviewer_hotkey_nadeshiko', 'reviewer_hotkey_immersionkit']), ('Reviewer hotkeys: Append', ['reviewer_hotkey_subs_append', 'reviewer_hotkey_nadeshiko_append', 'reviewer_hotkey_immersionkit_append'])]), ('Aobana', [('Server', ['subs_base_url', 'subs_project_dir', 'subs_python', 'subs_autostart', 'subs_terminal']), ('Search', ['subs_cat_subs', 'subs_cat_epub', 'subs_cat_manga', 'subs_cat_audio', 'subs_cat_custom', 'subs_require_audio', 'subs_iplusone', 'subs_folder', 'subs_min_length', 'subs_max_length', 'subs_pool_size', 'subs_sentence_selection']), ('Fallback', ['subs_fallback_enabled', 'subs_fallback_pool_size', 'subs_fallback_min_length', 'subs_fallback_max_length', 'subs_fallback_selection', 'subs_if_none_found']), ('Fields && output', ['subs_furigana', 'subs_bold', 'subs_strip_names', 'subs_strip_book_numbers', 'subs_multi_count', 'subs_no_repeats', 'subs_context', 'subs_context_before', 'subs_context_after', 'subs_context_audio', 'subs_sentence_field', 'subs_source_field', 'subs_image_field', 'subs_audio_field']), ('Known words for Aobana', ['known_words_server', 'known_words_port'])]), ('Nadeshiko', [('Account', ['nadeshiko_api_key', 'nadeshiko_base_url']), ('Search', ['nadeshiko_cat_anime', 'nadeshiko_cat_live', 'nadeshiko_cat_yt', 'nadeshiko_cat_audiobook', 'nadeshiko_require_media', 'nadeshiko_min_length', 'nadeshiko_max_length', 'nadeshiko_pool_size', 'nadeshiko_sentence_selection', 'nadeshiko_reading_pages']), ('Fallback', ['nadeshiko_fallback_enabled', 'nadeshiko_fallback_pool_size', 'nadeshiko_fallback_min_length', 'nadeshiko_fallback_max_length', 'nadeshiko_fallback_selection', 'nadeshiko_if_none_found']), ('Fields && output', ['nadeshiko_bold', 'nadeshiko_bold_tail', 'nadeshiko_furigana', 'nadeshiko_sentence_en_lang', 'nadeshiko_sentence_field', 'nadeshiko_image_field', 'nadeshiko_audio_field', 'nadeshiko_sentence_en_field'])]), ('Immersion Kit', [('Search', ['immersionkit_cat_anime', 'immersionkit_cat_drama', 'immersionkit_cat_games', 'immersionkit_require_image', 'immersionkit_min_length', 'immersionkit_max_length', 'immersionkit_per_title', 'immersionkit_sentence_selection']), ('Fallback', ['immersionkit_fallback_enabled', 'immersionkit_fallback_min_length', 'immersionkit_fallback_max_length', 'immersionkit_fallback_selection', 'immersionkit_if_none_found']), ('Fields && output', ['immersionkit_furigana', 'immersionkit_bold', 'immersionkit_strip_names', 'immersionkit_context', 'immersionkit_context_before', 'immersionkit_context_after', 'immersionkit_context_images', 'immersionkit_context_audio', 'immersionkit_sentence_field', 'immersionkit_image_field', 'immersionkit_audio_field', 'immersionkit_translation_field', 'immersionkit_source_field'])])]
    _LABELS = {'default_replace': 'If filled: Replace by default (all sources)', 'audio_volume': 'Audio volume', 'note_tags': 'Tags for filled notes', 'nadeshiko_api_key': 'Nadeshiko API key', 'nadeshiko_base_url': 'Nadeshiko base URL', 'nadeshiko_min_length': 'Minimum sentence length', 'nadeshiko_max_length': 'Maximum sentence length', 'nadeshiko_pool_size': 'Candidate pool size', 'nadeshiko_sentence_selection': 'Sentence selection', 'nadeshiko_reading_pages': 'Requests per note for a reading (4 recommended)', 'nadeshiko_fallback_enabled': 'Search again with the fallback settings', 'nadeshiko_fallback_pool_size': 'Fallback pool size', 'nadeshiko_fallback_min_length': 'Fallback minimum length', 'nadeshiko_fallback_max_length': 'Fallback maximum length', 'nadeshiko_fallback_selection': 'Fallback selection', 'nadeshiko_sentence_field': 'Default sentence field', 'nadeshiko_image_field': 'Default image field', 'nadeshiko_audio_field': 'Default sentence audio field', 'nadeshiko_sentence_en_field': 'Default translation field', 'nadeshiko_sentence_en_lang': 'Translation language', 'nadeshiko_cat_anime': 'Category: Anime', 'nadeshiko_cat_live': 'Category: Live Action', 'nadeshiko_cat_yt': 'Category: YouTube', 'nadeshiko_cat_audiobook': 'Category: Audiobooks', 'nadeshiko_require_media': 'Require Image & Audio', 'subs_require_audio': 'Require Audio', 'subs_iplusone': 'i+1 sentences only', 'nadeshiko_bold': 'Bold the target word', 'nadeshiko_bold_tail': "Bold the word's ending too", 'nadeshiko_furigana': 'Furigana', 'subs_base_url': 'Aobana URL', 'subs_project_dir': 'Aobana folder', 'subs_python': 'Python command', 'subs_autostart': 'Start Aobana automatically', 'subs_terminal': 'Aobana terminal window', 'subs_min_length': 'Minimum sentence length', 'subs_max_length': 'Maximum sentence length', 'subs_pool_size': 'Candidate pool size', 'subs_sentence_selection': 'Sentence selection', 'subs_fallback_pool_size': 'Fallback pool size', 'subs_fallback_min_length': 'Fallback minimum length', 'subs_fallback_max_length': 'Fallback maximum length', 'subs_fallback_selection': 'Fallback selection', 'subs_cat_subs': 'Subtitles corpus', 'subs_cat_epub': 'Books corpus', 'subs_cat_manga': 'Manga corpus', 'subs_cat_audio': 'Audiobooks corpus', 'subs_cat_custom': 'Custom corpus', 'subs_fallback_enabled': 'Search again with the fallback settings', 'subs_image_field': 'Default image field (Manga page)', 'subs_audio_field': 'Default audio field', 'subs_reading_field': 'Default reading field (all sources)', 'subs_furigana': 'Furigana', 'subs_strip_names': 'No （names）: strip speaker tags from subtitle lines', 'subs_strip_book_numbers': 'No leading note numbers in book sentences', 'subs_multi_count': 'Sentences per note (1-100)', 'subs_bold': 'Bold the target word', 'subs_folder': 'Limit to title', 'subs_sentence_field': 'Default sentence field', 'subs_source_field': 'Default source field', 'subs_no_repeats': 'No repeats within a run', 'subs_context': 'Include context', 'subs_context_before': 'Context lines before', 'subs_context_after': 'Context lines after', 'subs_context_audio': "Context lines' audio", 'known_words_server': 'Let Aobana read my decks for known words', 'known_words_port': 'Port for Aobana', 'reviewer_hotkey_subs': 'Reviewer hotkey: Aobana, Replace', 'reviewer_hotkey_nadeshiko': 'Reviewer hotkey: Nadeshiko, Replace', 'reviewer_hotkey_immersionkit': 'Reviewer hotkey: Immersion Kit, Replace', 'reviewer_hotkey_subs_append': 'Reviewer hotkey: Aobana, Append', 'reviewer_hotkey_nadeshiko_append': 'Reviewer hotkey: Nadeshiko, Append', 'reviewer_hotkey_immersionkit_append': 'Reviewer hotkey: Immersion Kit, Append', 'immersionkit_cat_anime': 'Category: Anime', 'immersionkit_cat_drama': 'Category: Drama', 'immersionkit_cat_games': 'Category: Games', 'immersionkit_require_image': 'Require an image', 'immersionkit_min_length': 'Minimum sentence length', 'immersionkit_max_length': 'Maximum sentence length', 'immersionkit_per_title': 'Examples per title', 'immersionkit_sentence_selection': 'Sentence selection', 'immersionkit_fallback_enabled': 'Pick again with the fallback settings', 'immersionkit_fallback_min_length': 'Fallback minimum length', 'immersionkit_fallback_max_length': 'Fallback maximum length', 'immersionkit_fallback_selection': 'Fallback selection', 'immersionkit_sentence_field': 'Default sentence field', 'immersionkit_image_field': 'Default image field', 'immersionkit_audio_field': 'Default sentence audio field', 'immersionkit_translation_field': 'Default translation field', 'immersionkit_source_field': 'Default source field', 'immersionkit_furigana': 'Furigana', 'immersionkit_bold': 'Bold the target word', 'immersionkit_strip_names': 'No (names): strip speaker tags', 'immersionkit_context': 'Include context', 'immersionkit_context_before': 'Context lines before', 'immersionkit_context_after': 'Context lines after', 'immersionkit_context_images': "Context lines' images", 'immersionkit_context_audio': "Context lines' audio", 'subs_if_none_found': 'If none found, then try', 'nadeshiko_if_none_found': 'If none found, then try', 'immersionkit_if_none_found': 'If none found, then try'}
    _CHOICES = {'nadeshiko_sentence_en_lang': (False, [('English', 'en'), ('Spanish', 'es')]), 'nadeshiko_sentence_selection': (False, _NADE_SELECTION_CHOICES), 'nadeshiko_fallback_selection': (False, _NADE_SELECTION_CHOICES), 'subs_terminal': (False, [('Show it', 'visible'), ('Start minimized', 'minimized'), ('Never show it', 'hidden')]), 'subs_sentence_selection': (False, _SUBS_SELECTION_CHOICES), 'subs_fallback_selection': (False, _SUBS_SELECTION_CHOICES), 'immersionkit_sentence_selection': (False, _IK_SELECTION_CHOICES), 'subs_if_none_found': (False, _chain_choices(_PROVIDER_SUBS)), 'nadeshiko_if_none_found': (False, _chain_choices(_PROVIDER_NADESHIKO)), 'immersionkit_if_none_found': (False, _chain_choices(_PROVIDER_IMMERSIONKIT)), 'immersionkit_fallback_selection': (False, _IK_SELECTION_CHOICES)}
    _SPIN_RANGES = {'nadeshiko_min_length': (0, 5000, ''), 'nadeshiko_max_length': (0, 5000, 'No maximum'), 'nadeshiko_pool_size': (1, 50, ''), 'nadeshiko_fallback_pool_size': (1, 50, ''), 'nadeshiko_reading_pages': (1, 20, ''), 'nadeshiko_fallback_min_length': (0, 5000, ''), 'nadeshiko_fallback_max_length': (0, 5000, 'No maximum'), 'subs_multi_count': (1, 100, ''), 'subs_min_length': (0, 5000, ''), 'subs_max_length': (0, 5000, 'No maximum'), 'subs_pool_size': (1, _SUBS_MAX_TAKE, ''), 'subs_fallback_pool_size': (1, _SUBS_MAX_TAKE, ''), 'subs_fallback_min_length': (0, 5000, ''), 'subs_fallback_max_length': (0, 5000, 'No maximum'), 'subs_context_before': (0, _SUBS_CONTEXT_CAP, ''), 'subs_context_after': (0, _SUBS_CONTEXT_CAP, ''), 'immersionkit_min_length': (0, 5000, ''), 'immersionkit_max_length': (0, 5000, 'No maximum'), 'immersionkit_per_title': (5, 50, ''), 'immersionkit_fallback_min_length': (0, 5000, ''), 'immersionkit_fallback_max_length': (0, 5000, 'No maximum'), 'immersionkit_context_before': (0, ik.CONTEXT_CAP, ''), 'immersionkit_context_after': (0, ik.CONTEXT_CAP, ''), 'known_words_port': (1024, 65535, '')}
    _HOTKEY_KEYS = {'reviewer_hotkey_subs', 'reviewer_hotkey_nadeshiko', 'reviewer_hotkey_immersionkit', 'reviewer_hotkey_subs_append', 'reviewer_hotkey_nadeshiko_append', 'reviewer_hotkey_immersionkit_append'}
    _PLACEHOLDERS = {'nadeshiko_api_key': 'Paste Nadeshiko API key', 'nadeshiko_base_url': 'https://api.nadeshiko.co/v1', 'nadeshiko_sentence_field': 'Blank = choose in Run dialog', 'nadeshiko_image_field': 'Blank = choose in Run dialog', 'nadeshiko_audio_field': 'Blank = choose in Run dialog', 'nadeshiko_sentence_en_field': 'Blank = choose in Run dialog', 'subs_base_url': 'http://127.0.0.1:5010', 'subs_project_dir': 'Blank = the installed Aobana (2.0 or later)', 'subs_python': 'python', 'note_tags': 'Blank = no tags', 'subs_sentence_field': 'Blank = choose in Run dialog', 'subs_source_field': 'Blank = choose in Run dialog', 'subs_image_field': 'Blank = choose in Run dialog', 'subs_audio_field': 'Blank = choose in Run dialog', 'subs_reading_field': 'Blank = choose in Run dialog', 'reviewer_hotkey_subs': 'Ctrl+Shift+W', 'reviewer_hotkey_nadeshiko': 'Ctrl+Shift+O', 'reviewer_hotkey_immersionkit': 'Ctrl+Shift+K', 'reviewer_hotkey_subs_append': 'Ctrl+Alt+W', 'reviewer_hotkey_nadeshiko_append': 'Ctrl+Alt+O', 'reviewer_hotkey_immersionkit_append': 'Ctrl+Alt+K', 'immersionkit_sentence_field': 'Blank = choose in Run dialog', 'immersionkit_image_field': 'Blank = choose in Run dialog', 'immersionkit_audio_field': 'Blank = choose in Run dialog', 'immersionkit_translation_field': 'Blank = choose in Run dialog', 'immersionkit_source_field': 'Blank = choose in Run dialog'}
    _TOOLTIPS = {'reviewer_hotkey_subs_append': _APPEND_TIP % 'an Aobana', 'reviewer_hotkey_nadeshiko_append': _APPEND_TIP % 'a Nadeshiko', 'reviewer_hotkey_immersionkit_append': _APPEND_TIP % 'an Immersion Kit', 'subs_base_url': 'The add-on starts its own Aobana on this port for each run,\nso your Aobana app keeps its own port. If another program uses it,\nthe add-on moves to the next free port and shows it here.', 'nadeshiko_sentence_en_field': "The sentence's translation, from Nadeshiko, goes into this field.\nThe Run dialog can choose another field, or (none), each run.", 'nadeshiko_fallback_enabled': 'When the main search finds no sentence, search once more with the\nfallback settings below. Untick to leave the note as it is instead.\nEach fallback is a second request, counted against the monthly quota.', 'subs_fallback_enabled': 'When the main search finds no sentence, search once more with the\nfallback settings below. Untick to leave the note as it is instead.', 'known_words_server': "While Anki is open, Aobana's Settings → Data → Known words can list your decks\nand import the words of the decks you pick, for i+1 sentences.\nOnly this computer can ask, and nothing in your collection changes.", 'known_words_port': 'Aobana asks on this port (5020 unless you change it).\nChange it only if another program uses 5020. Aobana has no field for it:\nset "reibun_port" to the same number in Aobana\'s config.json.', 'immersionkit_fallback_enabled': _IK_FALLBACK_TIP, 'subs_if_none_found': _CHAIN_TIP, 'nadeshiko_if_none_found': _CHAIN_TIP, 'immersionkit_if_none_found': _CHAIN_TIP, 'immersionkit_context_images': "With context on, add the context lines' screenshots after the sentence's.\nOff: only the sentence's own. The Run dialog's Context media row starts from this.", 'immersionkit_context_audio': "With context on, add the context lines' audio after the sentence's.\nOff: only the sentence's own. The Run dialog's Context media row starts from this.", 'subs_context_audio': "With context on, add the context lines' audio around the sentence's, in reading order.\nOff: only the sentence's own. The Run dialog's Context media row starts from this.\n" + _HAS_AUDIO + '.', 'subs_cat_audio': "Search your audiobooks too (Aobana 3.2): each sentence comes with its audio, cut\nfrom the book's audio file. Off, no audiobook sentence is picked.", 'immersionkit_per_title': "Immersion Kit returns this many examples from each title (about 95 titles) in one\nrequest; they are the pool every pick is made from. 5 is the API's smallest.", 'subs_require_audio': 'Only pick a sentence that has audio. When none in the pool has audio, the note is\nleft as it is and the summary says why.\n' + _HAS_AUDIO + '.', 'subs_iplusone': "Only pick an i+1 sentence: the searched word is the only one in it you don't know.\nNeeds Aobana 2.0 or later with your known words imported (Aobana's Settings → Data → Known words).\nA word you already know, or a query of more than one word, gets no sentence; the\nsummary says why. The Reading field is not used: 猫＝ねこ is searched as 猫.", 'nadeshiko_require_media': 'Only pick a sentence that has both a screenshot and audio. When none in the pool\nhas both, the note is left as it is and the summary says why.', 'immersionkit_require_image': 'Only pick a sentence that has a screenshot (7 of 33 sampled for 病人 had none).\nEvery Immersion Kit sentence has audio.', 'immersionkit_furigana': 'Readings from Immersion Kit, as <ruby> over the kanji. Off by default.', 'immersionkit_strip_names': "Drop a (speaker) tag when words follow it, by the same rule as Aobana's No （names）.\nImmersion Kit also uses parentheses for sound cues and glosses, so it is off by default.", 'immersionkit_context': "Put the lines before and after the sentence around it, in the sentence field, and\ntheir images and audio with the sentence's, in reading order.\nOne more request per note, so a run takes about twice as long; the media adds none.", 'nadeshiko_bold_tail': _NADE_BOLD_TAIL_TIP, 'nadeshiko_cat_audiobook': "Search Nadeshiko's audiobooks too. Off, no audiobook sentence is picked.", 'nadeshiko_furigana': "Readings from Nadeshiko's word analysis, as <ruby> over the kanji.\nA sentence without that analysis is written as before, without readings.", 'subs_min_length': _SUBS_LENGTH_TIP, 'subs_max_length': _SUBS_LENGTH_TIP, 'subs_fallback_min_length': _SUBS_LENGTH_TIP, 'subs_fallback_max_length': _SUBS_LENGTH_TIP, 'subs_strip_book_numbers': _BOOK_NUMBERS_TIP, 'subs_folder': 'Only sentences from these titles in your Aobana library: shows, books,\nmanga series, audiobooks or Custom categories.\nChoose... lists them, to tick as many as you want; Clear searches everything again.', 'audio_volume': "How loud the audio written to a note is: 100% is the source's own file,\nthe other steps are quieter, never louder. For Aobana's, Nadeshiko's and\nImmersion Kit's audio. Audio already on your cards stays as it is.", 'note_tags': 'Every note Aobana Reibun writes to gets these tags; put a space between two.\nA note in the run that an earlier run filled gets them too: it is known by its\nfile names (aobana_, nade_, ik_) or its Aobana sentence. So a tag you take off\na filled note comes back when you run Aobana Reibun on that note again.\nBlank: no tags are added, and none are taken off.', 'subs_image_field': "A Manga sentence's page image goes into this field.\nOther media have no image and leave it alone.", 'subs_audio_field': "A sentence's audio goes into this field. Blank puts it after the sentence.\n" + _HAS_AUDIO + '; other sentences leave the field alone.', 'subs_reading_field': _READING_FIELD_TIP, 'nadeshiko_reading_pages': 'With a reading (the Reading field, or furigana such as 的[まと] in the word field),\nNadeshiko is asked for 50 sentences at a time until one reads the word that way,\nat most this many requests per note. Each request counts against the monthly quota.\nMost words find one in the first 50, so they cost one request as before;\na rare reading can cost more.\nNone in that many: the note is left as it is. Without a reading, one request,\nand one more for the fallback search when it is ticked.', 'subs_project_dir': 'Leave blank to use the installed Aobana 2.0 or later, found automatically.\nSet it for a portable or source copy, or to choose between two installs:\nthe folder that holds the aobana folder.', 'subs_python': 'At python, an installed Aobana runs with its own Python, and a source copy\nwith its .venv or venv folder, else python (python3 on a Mac or Linux).\nChange it only to run a source copy with another interpreter.', 'subs_terminal': 'Only applies when this add-on starts Aobana itself. If a server already\nresponds at the Aobana URL (port 5010 by default), it is used as it is.\n"Start minimized" is best-effort: Windows Terminal may ignore it.\nWindows only — elsewhere the server always starts in its own session.'}
    _BROWSE_KEYS = ('subs_project_dir',)
    _TAB_NOTES = {'General': [('What each source needs', ['<b>Aobana</b>: Aobana 2.0 or later on this computer, found automatically. No key and no quota. One search at a time; its fallback is a second search on your computer, which costs nothing.', '<b>Nadeshiko</b>: an API key. Each key may send 150 requests a minute; each account, 10,000 a month. Each note is one request; with a reading, up to <i>Requests per note for a reading</i> (4), though most words find theirs in the first. <b>Its fallback sends a second request</b> for every note the main search left empty, which counts against the monthly quota.', "<b>Immersion Kit</b>: no key. It allows about one request every 2 seconds, so a run goes one note at a time: about 3.5 minutes per 100 notes, twice that with context (one more request per note; the context lines' images and audio add none). <b>Its fallback sends no request</b>: the one search already returned every candidate, and the fallback picks again from them. With a reading, a note none of whose candidates reads the word that way asks once more, at 50 a title. If it still rate-limits, the run stops and keeps what it found."])]}
    _HELP_LINKS = {'nadeshiko_api_key': ('Get key', 'https://nadeshiko.co/user/developer')}

    def __init__(self, parent=None) -> None:
        super().__init__(parent or mw)
        self.setWindowTitle(MENU_NAME + ' Settings')
        self.defaults = _read_default_config()
        current = _read_config()
        self.extra_config = {k: v for k, v in current.items() if k not in self.defaults}
        self.values = dict(self.defaults)
        self.values.update({k: v for k, v in current.items() if k in self.defaults})
        self.widgets: Dict[str, Any] = {}
        self.labels: Dict[str, Any] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        self.setMinimumWidth(720)
        self.setMinimumHeight(520)
        layout = QVBoxLayout(self)
        tabs = QTabWidget(self)
        added: set[str] = set()
        for title, sections in self._TAB_ORDER:
            tab, page = self._make_page()
            labels = []
            for section, keys in sections:
                if section:
                    box = QGroupBox(section, tab)
                    form = QFormLayout(box)
                    page.addWidget(box)
                else:
                    form = QFormLayout()
                    page.addLayout(form)
                form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
                labels.extend(self._add_rows(form, keys, added))
            for section, lines in self._TAB_NOTES.get(title, []):
                box = QGroupBox(section, tab)
                box_layout = QVBoxLayout(box)
                for line in lines:
                    note = QLabel(line, box)
                    note.setWordWrap(True)
                    box_layout.addWidget(note)
                page.addWidget(box)
            page.addStretch(1)
            self._align_labels(labels)
            tabs.addTab(tab, title)
        advanced_keys = [key for key in self.defaults if key not in added]
        if advanced_keys:
            tab, page = self._make_page()
            form = QFormLayout()
            page.addLayout(form)
            for key in advanced_keys:
                self._add_setting_row(form, key)
            page.addStretch(1)
            tabs.addTab(tab, 'Advanced')
        layout.addWidget(tabs)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.RestoreDefaults, self)
        qconnect(buttons.accepted, self._save)
        qconnect(buttons.rejected, self.reject)
        restore = buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults)
        if restore is not None:
            qconnect(restore.clicked, self._restore_defaults)
        layout.addWidget(buttons)

    def _add_rows(self, form: QFormLayout, keys: List[str], added: set) -> list:
        labels = []
        for key in keys:
            if key in self.defaults:
                self._add_setting_row(form, key)
                added.add(key)
                labels.append(self.labels[key])
        return labels

    def _make_page(self):
        tab = QWidget(self)
        layout = QVBoxLayout(tab)
        scroll = QScrollArea(tab)
        scroll.setWidgetResizable(True)
        try:
            scroll.setFrameShape(QFrame.Shape.NoFrame)
        except Exception:
            pass
        body = QWidget(scroll)
        page = QVBoxLayout(body)
        scroll.setWidget(body)
        layout.addWidget(scroll)
        return (tab, page)

    @staticmethod
    def _align_labels(labels: list) -> None:
        try:
            width = max((label.sizeHint().width() for label in labels))
        except Exception:
            return
        for label in labels:
            label.setMinimumWidth(width)

    def _add_setting_row(self, form: QFormLayout, key: str) -> None:
        default = self.defaults[key]
        value = self.values.get(key, default)
        widget = self._make_widget(key, default, value)
        self.widgets[key] = widget
        label = QLabel(self._label_for(key))
        tip = self._TOOLTIPS.get(key, key)
        label.setToolTip(tip)
        widget.setToolTip(tip)
        if isinstance(widget, _TitlesLabel):
            widget.tip = tip
            widget.show_titles(widget.titles)
        if key == 'subs_terminal' and os.name != 'nt':
            label.setEnabled(False)
            widget.setEnabled(False)
        form.addRow(label, self._wrap_widget_with_help(key, widget))
        self.labels[key] = label
        if key == 'known_words_port':
            try:
                from . import known_server
                taken = known_server.LAST_ERROR
            except Exception:
                taken = ''
            if taken:
                note = QLabel(taken)
                note.setWordWrap(True)
                form.addRow(QLabel(''), note)
        switch_key = _FALLBACK_SWITCH_OF.get(key)
        if switch_key:
            switch = self.widgets.get(switch_key)
            if isinstance(switch, QCheckBox):
                on = switch.isChecked()
                label.setEnabled(on)
                widget.setEnabled(on)
                qconnect(switch.toggled, label.setEnabled)
                qconnect(switch.toggled, widget.setEnabled)

    def _label_for(self, key: str) -> str:
        if key in self._LABELS:
            return self._LABELS[key]
        return key.replace('_', ' ').capitalize()

    def _make_widget(self, key: str, default: Any, value: Any):
        value = self._display_value(key, default, value)
        if key in self._CHOICES:
            editable, choices = self._CHOICES[key]
            return self._make_choice_widget(value, choices, editable)
        if key in self._HOTKEY_KEYS:
            return self._make_hotkey_widget(value)
        if key == 'subs_base_url':
            return _UrlLabel(_subs_base_url(dict(self.values, subs_base_url=value)), self)
        if key == 'subs_folder':
            return _TitlesLabel(value, self)
        if key == 'audio_volume':
            return _VolumeSlider(value, self)
        if isinstance(default, bool):
            widget = QCheckBox(self)
            widget.setChecked(bool(value))
            return widget
        if isinstance(default, int) and (not isinstance(default, bool)):
            widget = QSpinBox(self)
            min_val, max_val, special_text = self._SPIN_RANGES.get(key, (-1000000, 1000000, ''))
            widget.setRange(min_val, max_val)
            if special_text:
                widget.setSpecialValueText(special_text)
            try:
                widget.setValue(int(value))
            except Exception:
                widget.setValue(default)
            return widget
        if isinstance(default, list):
            widget = QLineEdit(self)
            if isinstance(value, list):
                widget.setText(', '.join((str(item) for item in value)))
            else:
                widget.setText(str(value or ''))
            self._apply_placeholder(key, widget)
            return widget
        widget = QLineEdit(self)
        widget.setText('' if value is None else str(value))
        self._apply_placeholder(key, widget)
        return widget

    def _wrap_widget_with_help(self, key: str, widget):
        if key in self._BROWSE_KEYS:
            return self._with_button(widget, 'Browse...', 'Choose the folder', lambda _checked=False, k=key: self._browse(k))
        if key == 'subs_folder':
            clear = QPushButton('Clear', self)
            clear.setToolTip('Search everything again')
            qconnect(clear.clicked, lambda _checked=False: widget.show_titles(''))
            container = self._with_button(widget, 'Choose...', 'Choose from the titles in Aobana', lambda _checked=False: self._choose_title(), clear)
            widget.changed = lambda: clear.setEnabled(bool(widget.titles))
            widget.changed()
            return container
        link_info = self._HELP_LINKS.get(key)
        if not link_info:
            return widget
        button_text, url = link_info
        container = QWidget(self)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(widget)
        button = QPushButton(button_text, container)
        button.setToolTip(url)
        qconnect(button.clicked, lambda _checked=False, link=url: openLink(link))
        layout.addWidget(button)
        return container

    def _with_button(self, widget, text: str, tip: str, on_click, last=None):
        container = QWidget(self)
        layout = QHBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(widget, 1)
        button = QPushButton(text, container)
        button.setToolTip(tip)
        qconnect(button.clicked, on_click)
        layout.addWidget(button)
        if last is not None:
            layout.addWidget(last)
        return container

    def _browse(self, key: str) -> None:
        field = self.widgets.get(key)
        if not isinstance(field, QLineEdit):
            return
        current = field.text().strip()
        start = current if os.path.isdir(current) else os.path.expanduser('~')
        picked = QFileDialog.getExistingDirectory(self, 'Aobana folder', start)
        if picked:
            field.setText(os.path.normpath(picked))

    def _choose_title(self) -> None:
        field = self.widgets.get('subs_folder')
        if not isinstance(field, _TitlesLabel):
            return
        cfg = dict(self.values)
        for key in ('subs_base_url', 'subs_project_dir', 'subs_python', 'subs_terminal', 'subs_autostart'):
            if key in self.widgets:
                cfg[key] = self._value_from_widget(key, self.defaults.get(key))
        client = _subs_make_client(cfg, get_logger())
        try:
            from aqt.qt import QApplication
            client.ensure_running(autostart=bool(cfg.get('subs_autostart', True)), tick=QApplication.processEvents)
            label = self.widgets.get('subs_base_url')
            if isinstance(label, _UrlLabel):
                label.show_url(client.base_url)
            titles = client.titles()
        except AobanaError as exc:
            showWarning(str(exc))
            return
        finally:
            client.shutdown()
        picked = _pick_titles(self, titles, field.titles)
        if picked is not None:
            field.show_titles(picked)

    def _display_value(self, key: str, default: Any, value: Any) -> Any:
        if isinstance(default, str) and _is_placeholder_config_value(str(value)) and str(value).strip().upper().startswith('REPLACE_'):
            return ''
        return value

    def _apply_placeholder(self, key: str, widget: QLineEdit) -> None:
        placeholder = self._PLACEHOLDERS.get(key, '')
        if placeholder:
            widget.setPlaceholderText(placeholder)

    def _make_choice_widget(self, value: Any, choices: List[tuple[str, str]], editable: bool) -> QComboBox:
        widget = _FocusWheelCombo(self)
        widget.setEditable(editable)
        for label, data in choices:
            widget.addItem(label, data)
        self._set_combo_value(widget, str(value or ''))
        return widget

    def _make_hotkey_widget(self, value: Any) -> QKeySequenceEdit:
        widget = QKeySequenceEdit(self)
        widget.setKeySequence(QKeySequence(str(value or '')))
        try:
            widget.setClearButtonEnabled(True)
        except Exception:
            pass
        try:
            widget.setMaximumSequenceLength(1)
        except Exception:
            pass
        return widget

    def _restore_defaults(self) -> None:
        for key, default in self.defaults.items():
            self._set_widget_value(self.widgets[key], default)

    def _set_widget_value(self, widget, value: Any) -> None:
        value = '' if isinstance(value, str) and value.strip().upper().startswith('REPLACE_') else value
        if isinstance(widget, QCheckBox):
            widget.setChecked(bool(value))
        elif isinstance(widget, QSpinBox):
            try:
                widget.setValue(int(value))
            except Exception:
                widget.setValue(0)
        elif isinstance(widget, QKeySequenceEdit):
            widget.setKeySequence(QKeySequence('' if value is None else str(value)))
        elif isinstance(widget, QLineEdit):
            if isinstance(value, list):
                widget.setText(', '.join((str(item) for item in value)))
            else:
                widget.setText('' if value is None else str(value))
        elif isinstance(widget, QComboBox):
            self._set_combo_value(widget, str(value or ''))
        elif isinstance(widget, _UrlLabel):
            widget.show_url(str(value or ''))
        elif isinstance(widget, _TitlesLabel):
            widget.show_titles(value)
        elif isinstance(widget, _VolumeSlider):
            widget.setValue(value)

    def _set_combo_value(self, widget: QComboBox, value: str) -> None:
        for idx in range(widget.count()):
            if str(widget.itemData(idx) or '') == value:
                widget.setCurrentIndex(idx)
                return
        if widget.isEditable():
            widget.setEditText(value)

    def _value_from_widget(self, key: str, default: Any) -> Any:
        widget = self.widgets[key]
        if key == 'subs_base_url' and (not isinstance(widget, QComboBox)):
            return widget.url if isinstance(widget, _UrlLabel) else DEFAULT_BASE_URL
        if isinstance(widget, _TitlesLabel):
            return widget.value()
        if isinstance(widget, QKeySequenceEdit):
            return str(widget.keySequence().toString()).strip()
        if isinstance(widget, QComboBox):
            idx = widget.currentIndex()
            text = widget.currentText().strip()
            if idx >= 0 and text == widget.itemText(idx):
                data = widget.itemData(idx)
                if data is not None:
                    return data
            return '' if text.upper().startswith('REPLACE_') else text
        if isinstance(default, bool):
            return bool(widget.isChecked())
        if isinstance(default, int) and (not isinstance(default, bool)):
            return int(widget.value())
        if isinstance(default, list):
            raw = widget.text().strip()
            return [part.strip() for part in raw.split(',') if part.strip()]
        raw = widget.text()
        if raw.strip().upper().startswith('REPLACE_'):
            return ''
        if default is None:
            raw = raw.strip()
            return raw if raw else None
        return raw

    def _save(self) -> None:
        data = {k: v for k, v in self.extra_config.items() if k != 'ddg_locale'}
        for key, default in self.defaults.items():
            data[key] = self._value_from_widget(key, default)
        if _write_config(data):
            _settings_to_last({key: value for key, value in data.items() if key in self.defaults and value != self.values.get(key)})
            for shortcut in getattr(mw, '_aobana_reibun_shortcuts', []):
                key = getattr(shortcut, '_aobana_reibun_config_key', '')
                if key in data:
                    shortcut.setKey(QKeySequence(str(data[key] or '').strip()))
                    shortcut.setEnabled(bool(str(data[key] or '').strip()))
            taken = ''
            try:
                from . import known_server
                known_server.apply_config(data)
                taken = known_server.LAST_ERROR
            except Exception:
                pass
            showInfo('Settings saved.' + ('\n\n' + taken if taken else ''))
            self.accept()
        else:
            showWarning('Could not save the settings.')

class BackfillImagesDialog(QDialog):

    def __init__(self, mw, mode: str, browser=None, nids=None, provider: str='') -> None:
        super().__init__(browser or mw)
        self.mw = mw
        self.mode = mode
        self.browser = browser
        self.nids = list(nids) if nids is not None else None
        self.provider = provider
        self.logger = get_logger()
        self.cfg = _read_config()
        self.setWindowTitle(MENU_NAME)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        self.provider_combo = QComboBox(self)
        self.provider_combo.addItems(_PROVIDERS)
        self.provider_combo.hide()
        _last_prov_raw = str(_read_last_settings().get('last_provider', '')).strip()
        opened = getattr(self, 'provider', '')
        self.provider_combo.setCurrentText(opened if opened in _PROVIDERS else _last_prov_raw if _last_prov_raw in _PROVIDERS else _PROVIDER_SUBS)
        switch = QHBoxLayout()
        self.provider_tabs = QTabBar(self)
        self.provider_tabs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.provider_tabs.setExpanding(False)
        self.provider_tabs.setDrawBase(False)
        for name in _PROVIDERS:
            self.provider_tabs.addTab(name)
        self.provider_tabs.setCurrentIndex(_PROVIDERS.index(self.provider_combo.currentText()))
        qconnect(self.provider_tabs.currentChanged, lambda i: self.provider_combo.setCurrentText(_PROVIDERS[i]) if 0 <= i < len(_PROVIDERS) else None)
        switch.addWidget(self.provider_tabs)
        switch.addStretch(1)
        layout.addLayout(switch)
        notes_box = QGroupBox('Notes', self)
        notes = QFormLayout(notes_box)
        if self.mode == 'deck':
            self.deck_combo = QComboBox(self)
            try:
                items = list(self.mw.col.decks.all_names_and_ids())
            except Exception:
                items = []
            for item in items:
                name = getattr(item, 'name', None)
                if not name and isinstance(item, (list, tuple)) and (len(item) >= 1):
                    name = item[0] if isinstance(item[0], str) else None
                if name:
                    self.deck_combo.addItem(name)
            try:
                active_deck_name = self.mw.col.decks.name(self.mw.col.decks.get_current_id())
                idx = self.deck_combo.findText(active_deck_name)
                if idx >= 0:
                    self.deck_combo.setCurrentIndex(idx)
            except Exception:
                pass
            notes.addRow('Deck', self.deck_combo)
        self.query_field = QComboBox(self)
        notes.addRow('Query field', self.query_field)
        self.lbl_subs_reading = QLabel('Reading field', self)
        self.subs_reading_field = QComboBox(self)
        self.subs_reading_field.setToolTip(_READING_FIELD_TIP + "\n(none): the word field's own furigana, if it has any.")
        notes.addRow(self.lbl_subs_reading, self.subs_reading_field)
        layout.addWidget(notes_box)
        self.lbl_target = QLabel('Target field', self)
        self.lbl_target.hide()
        self.target_field = QComboBox(self)
        self.target_field.hide()
        self._chains: Dict[str, Dict[str, Any]] = {}
        self.provider_pages = QStackedWidget(self)
        pages = {_PROVIDER_NADESHIKO: self._build_nadeshiko_page, _PROVIDER_SUBS: self._build_subs_page, _PROVIDER_IMMERSIONKIT: self._build_immersionkit_page}
        for name in _PROVIDERS:
            self.provider_pages.addWidget(pages[name]())
        layout.addWidget(self.provider_pages)
        shared = QHBoxLayout()
        self.exact_chk = QCheckBox('Exact search', self)
        self.exact_chk.setChecked(False)
        shared.addWidget(QLabel('If filled:', self))
        self.fill_skip = QRadioButton('Skip', self)
        self.fill_replace = QRadioButton('Replace', self)
        self.fill_append = QRadioButton('Append', self)
        self.fill_context = QRadioButton('Add context', self)
        self.fill_context.setToolTip('For notes that already have a sentence, find that sentence in the corpus\nand add the before/after context lines without replacing the sentence.\nEmpty notes get a new sentence with context. Running it again replaces the context.')
        self.fill_group = QButtonGroup(self)
        for rb in (self.fill_skip, self.fill_replace, self.fill_append, self.fill_context):
            self.fill_group.addButton(rb)
            shared.addWidget(rb)
        (self.fill_replace if bool(self.cfg.get('default_replace', False)) else self.fill_skip).setChecked(True)
        qconnect(self.fill_context.toggled, self._lock_subs_context)
        shared.addStretch(1)
        layout.addLayout(shared)
        self.replace_chk = self.fill_replace
        self.append_chk = self.fill_append
        bottom = QHBoxLayout()
        self.settings_btn = QPushButton('Settings...', self)
        qconnect(self.settings_btn.clicked, self._open_settings)
        bottom.addWidget(self.settings_btn)
        self.note_count_label = QLabel('', self)
        bottom.addWidget(self.note_count_label)
        bottom.addStretch(1)
        buttons = QDialogButtonBox(self)
        self.run_btn = buttons.addButton('Run', QDialogButtonBox.ButtonRole.AcceptRole)
        self.cancel_btn = buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.run_btn.setDefault(True)
        bottom.addWidget(buttons)
        layout.addLayout(bottom)
        qconnect(self.cancel_btn.clicked, self.reject)
        qconnect(self.run_btn.clicked, lambda: _on_run(self))
        try:
            qconnect(self.provider_combo.currentTextChanged, lambda _=None: self._switch_provider())
        except Exception:
            pass
        try:
            _refresh_field_dropdowns(self)
        except Exception:
            pass
        if hasattr(self, 'deck_combo'):
            try:
                qconnect(self.deck_combo.currentTextChanged, lambda _=None: (_refresh_field_dropdowns(self), self._apply_saved_fields(), self._update_note_count()))
            except Exception:
                pass
        self._restore_toggles()
        self._apply_saved_fields()
        self._update_note_count()
        _toggle_provider_fields(self)
        self._shown_provider = _selected_provider(self)

    def _apply_saved_fields(self) -> None:
        self._held_fields = {}
        self._first_fields = {}
        for other in _PROVIDERS:
            if other != _selected_provider(self):
                self._apply_last_settings_for_provider(other, query=False)
        self._apply_last_settings_for_provider()
        self._note_first_fields()

    def _note_first_fields(self) -> None:
        shown, first = (_selected_provider(self), getattr(self, '_first_fields', None))
        if first is None:
            first = self._first_fields = {}
        if shown not in first:
            first[shown] = _field_choices(self, shown, self._query_text())

    def _picked_fields(self) -> Dict[str, Dict[str, str]]:
        shown, picked = (_selected_provider(self), {})
        for provider, first in (getattr(self, '_first_fields', None) or {}).items():
            now = _field_choices(self, shown, self._query_text()) if provider == shown else (getattr(self, '_held_fields', None) or {}).get(provider)
            if now and now != first:
                picked[provider] = now
        return picked

    def _query_text(self) -> str:
        combo = self.query_field
        return (combo.currentText() if hasattr(combo, 'currentText') else str(combo.text())).strip()

    def _switch_provider(self) -> None:
        old = getattr(self, '_shown_provider', None)
        if old and old != _selected_provider(self):
            self._held_fields[old] = _field_choices(self, old, self._query_text())
            _remember_run_settings(self, old, self._query_text(), fields=False)
        self._shown_provider = _selected_provider(self)
        self._apply_last_settings_for_provider()
        self._note_first_fields()
        self._restore_shared(self._shown_provider)
        _toggle_provider_fields(self)

    def done(self, result) -> None:
        try:
            _remember_run_settings(self, _selected_provider(self), self._query_text(), fields=False)
            for provider, fields in self._picked_fields().items():
                _remember_fields(self, provider, fields)
        except Exception:
            pass
        super().done(result)

    def _build_nadeshiko_page(self):
        page = QWidget(self)
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        source_box = QGroupBox('Source', page)
        source = QHBoxLayout(source_box)
        self.nade_cat_anime = QCheckBox('Anime', page)
        self.nade_cat_anime.setChecked(bool(self.cfg.get('nadeshiko_cat_anime', True)))
        self.nade_cat_live = QCheckBox('Live Action', page)
        self.nade_cat_live.setChecked(bool(self.cfg.get('nadeshiko_cat_live', True)))
        self.nade_cat_yt = QCheckBox('YouTube', page)
        self.nade_cat_yt.setChecked(bool(self.cfg.get('nadeshiko_cat_yt', True)))
        self.nade_cat_audio = QCheckBox('Audiobooks', page)
        self.nade_cat_audio.setChecked(bool(self.cfg.get('nadeshiko_cat_audiobook', False)))
        self.nade_cat_audio.setToolTip("Search Nadeshiko's audiobooks too. Off, no audiobook sentence is picked.")
        self.nade_req_media = QCheckBox('Req. Image && Audio', page)
        self.nade_req_media.setChecked(bool(self.cfg.get('nadeshiko_require_media', False)))
        self.nade_req_media.setToolTip('Only pick a sentence that has both a screenshot and audio.')
        for w in (self.nade_cat_anime, self.nade_cat_live, self.nade_cat_yt, self.nade_cat_audio, self.nade_req_media):
            source.addWidget(w)
        source.addStretch(1)
        col.addWidget(source_box)
        col.addWidget(self._build_chain_box(page, _PROVIDER_NADESHIKO))
        write_box = QGroupBox('Write to', page)
        write = QFormLayout(write_box)
        self.lbl_nade_img = QLabel('Image', page)
        self.nade_image_field = QComboBox(page)
        write.addRow(self.lbl_nade_img, self.nade_image_field)
        self.lbl_nade_audio = QLabel('Audio', page)
        self.nade_audio_field = QComboBox(page)
        write.addRow(self.lbl_nade_audio, self.nade_audio_field)
        self.lbl_nade_sentence = QLabel('Sentence', page)
        self.nade_sentence_field = QComboBox(page)
        write.addRow(self.lbl_nade_sentence, self.nade_sentence_field)
        self.lbl_nade_translation = QLabel('Translation', page)
        self.nade_translation_field = QComboBox(page)
        self.nade_translation_field.setToolTip("The sentence's English (or Spanish, in Settings) translation.")
        write.addRow(self.lbl_nade_translation, self.nade_translation_field)
        col.addWidget(write_box)
        opts_box = QGroupBox('Options', page)
        opts = QGridLayout(opts_box)
        self.nade_bold = QCheckBox('Bold', page)
        self.nade_bold.setChecked(bool(self.cfg.get('nadeshiko_bold', True)))
        opts.addWidget(self.nade_bold, 0, 0)
        self.nade_furigana = QCheckBox('Furigana', page)
        self.nade_furigana.setChecked(bool(self.cfg.get('nadeshiko_furigana', False)))
        self.nade_furigana.setToolTip("Add readings over the kanji, from Nadeshiko's word analysis.\nA sentence without that analysis is written without them.")
        opts.addWidget(self.nade_furigana, 0, 1)
        self.nade_bold_tail = QCheckBox('Bold ending', page)
        self.nade_bold_tail.setChecked(bool(self.cfg.get('nadeshiko_bold_tail', True)))
        self.nade_bold_tail.setToolTip(_NADE_BOLD_TAIL_TIP)
        self.nade_bold_tail.setEnabled(self.nade_bold.isChecked())
        qconnect(self.nade_bold.toggled, self.nade_bold_tail.setEnabled)
        opts.addWidget(self.nade_bold_tail, 1, 1)
        self._nade_opts = opts
        col.addWidget(opts_box)
        return page

    def _build_immersionkit_page(self):
        page = QWidget(self)
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        source_box = QGroupBox('Source', page)
        source = QHBoxLayout(source_box)
        self.ik_cat_anime = QCheckBox('Anime', page)
        self.ik_cat_anime.setChecked(bool(self.cfg.get('immersionkit_cat_anime', True)))
        self.ik_cat_drama = QCheckBox('Drama', page)
        self.ik_cat_drama.setChecked(bool(self.cfg.get('immersionkit_cat_drama', True)))
        self.ik_cat_games = QCheckBox('Games', page)
        self.ik_cat_games.setChecked(bool(self.cfg.get('immersionkit_cat_games', True)))
        self.ik_req_image = QCheckBox('Req. Image', page)
        self.ik_req_image.setChecked(bool(self.cfg.get('immersionkit_require_image', False)))
        self.ik_req_image.setToolTip('Only pick a sentence that has a screenshot. Every one has audio.')
        for w in (self.ik_cat_anime, self.ik_cat_drama, self.ik_cat_games, self.ik_req_image):
            source.addWidget(w)
        source.addStretch(1)
        col.addWidget(source_box)
        col.addWidget(self._build_chain_box(page, _PROVIDER_IMMERSIONKIT))
        write_box = QGroupBox('Write to', page)
        write = QFormLayout(write_box)
        self.ik_sentence_field = QComboBox(page)
        write.addRow(QLabel('Sentence', page), self.ik_sentence_field)
        self.ik_image_field = QComboBox(page)
        write.addRow(QLabel('Image', page), self.ik_image_field)
        self.ik_audio_field = QComboBox(page)
        write.addRow(QLabel('Audio', page), self.ik_audio_field)
        self.ik_translation_field = QComboBox(page)
        self.ik_translation_field.setToolTip("The sentence's English translation.")
        write.addRow(QLabel('Translation', page), self.ik_translation_field)
        self.ik_source_field = QComboBox(page)
        self.ik_source_field.setToolTip('The title the sentence comes from.')
        write.addRow(QLabel('Source', page), self.ik_source_field)
        ctx_row = QHBoxLayout()
        self.ik_context_chk = QCheckBox('Include context', page)
        self.ik_context_chk.setChecked(bool(self.cfg.get('immersionkit_context', False)))
        self.ik_context_chk.setToolTip("Put the lines before and after the sentence around it, in the sentence field, and\n(with Images and Audio) their images and audio with the sentence's, in reading order.\nOne more request per note, so a run takes about twice as long; the media adds none.")
        ctx_row.addWidget(self.ik_context_chk, 1)
        self.ik_ctx_images = QCheckBox('Images', page)
        self.ik_ctx_images.setChecked(bool(self.cfg.get('immersionkit_context_images', True)))
        self.ik_ctx_images.setToolTip("Add the context lines' screenshots too. Off: only the sentence's.")
        self.ik_ctx_audio = QCheckBox('Audio', page)
        self.ik_ctx_audio.setChecked(bool(self.cfg.get('immersionkit_context_audio', True)))
        self.ik_ctx_audio.setToolTip("Add the context lines' audio too. Off: only the sentence's.")
        ctx_media = QHBoxLayout()
        for w in (self.ik_ctx_images, self.ik_ctx_audio):
            ctx_media.addWidget(w)
        ctx_media.addStretch(1)
        self._ik_context_media_enabled()
        qconnect(self.ik_context_chk.toggled, lambda _=None: self._ik_context_media_enabled())
        ctx_row.addWidget(QLabel('before', page))
        self.ik_context_before = QSpinBox(page)
        self.ik_context_before.setRange(0, ik.CONTEXT_CAP)
        self.ik_context_before.setValue(_ik_context_span(self.cfg, 'immersionkit_context_before', 2))
        ctx_row.addWidget(self.ik_context_before)
        ctx_row.addWidget(QLabel('after', page))
        self.ik_context_after = QSpinBox(page)
        self.ik_context_after.setRange(0, ik.CONTEXT_CAP)
        self.ik_context_after.setValue(_ik_context_span(self.cfg, 'immersionkit_context_after', 1))
        ctx_row.addWidget(self.ik_context_after)
        write.addRow(QLabel('Context', page), ctx_row)
        col.addWidget(write_box)
        opts_box = QGroupBox('Options', page)
        opts = QGridLayout(opts_box)
        self.ik_furigana = QCheckBox('Furigana', page)
        self.ik_furigana.setChecked(bool(self.cfg.get('immersionkit_furigana', False)))
        self.ik_bold = QCheckBox('Bold', page)
        self.ik_bold.setChecked(bool(self.cfg.get('immersionkit_bold', True)))
        self.ik_strip_names = QCheckBox('No (names)', page)
        self.ik_strip_names.setChecked(bool(self.cfg.get('immersionkit_strip_names', False)))
        self.ik_strip_names.setToolTip("Drop a (speaker) tag when words follow it, as Aobana's No （names） does.\nImmersion Kit also puts sound cues and glosses in parentheses.")
        media_row = QHBoxLayout()
        media_row.addWidget(QLabel('Context media', page))
        media_row.addLayout(ctx_media)
        opts.addLayout(media_row, 0, 0, 1, 2)
        opts.addWidget(self.ik_furigana, 1, 0)
        opts.addWidget(self.ik_bold, 1, 1)
        opts.addWidget(self.ik_strip_names, 2, 1)
        self._ik_opts = opts
        col.addWidget(opts_box)
        return page

    def _build_subs_page(self):
        page = QWidget(self)
        col = QVBoxLayout(page)
        col.setContentsMargins(0, 0, 0, 0)
        source_box = QGroupBox('Source', page)
        source = QGridLayout(source_box)
        self.subs_cat_subs = QCheckBox('Subtitles', page)
        self.subs_cat_subs.setChecked(bool(self.cfg.get('subs_cat_subs', True)))
        self.subs_cat_epub = QCheckBox('Books', page)
        self.subs_cat_epub.setChecked(bool(self.cfg.get('subs_cat_epub', True)))
        self.subs_cat_manga = QCheckBox('Manga', page)
        self.subs_cat_manga.setChecked(bool(self.cfg.get('subs_cat_manga', True)))
        self.subs_cat_custom = QCheckBox('Custom', page)
        self.subs_cat_custom.setChecked(bool(self.cfg.get('subs_cat_custom', True)))
        self.subs_cat_audio = QCheckBox('Audiobooks', page)
        self.subs_cat_audio.setChecked(_subs_ticked(self.cfg, 'subs_cat_audio'))
        self.subs_cat_audio.setToolTip('Audiobook sentences, each with its audio. Needs Aobana 3.2 or later.')
        self.subs_req_audio = QCheckBox('Req. Audio', page)
        self.subs_req_audio.setChecked(bool(self.cfg.get('subs_require_audio', False)))
        self.subs_req_audio.setToolTip('Only pick a sentence that has audio.')
        for i, box in enumerate((self.subs_cat_subs, self.subs_cat_epub, self.subs_cat_manga, self.subs_cat_audio, self.subs_cat_custom, self.subs_req_audio)):
            source.addWidget(box, i // 3, i % 3)
        source.setColumnStretch(3, 1)
        col.addWidget(source_box)
        col.addWidget(self._build_chain_box(page, _PROVIDER_SUBS))
        write_box = QGroupBox('Write to', page)
        write = QFormLayout(write_box)
        self.lbl_subs_sentence = QLabel('Sentence', page)
        self.subs_sentence_field = QComboBox(page)
        write.addRow(self.lbl_subs_sentence, self.subs_sentence_field)
        self.lbl_subs_source = QLabel('Source', page)
        self.subs_source_field = QComboBox(page)
        write.addRow(self.lbl_subs_source, self.subs_source_field)
        self.lbl_subs_image = QLabel('Image', page)
        self.subs_image_field = QComboBox(page)
        self.subs_image_field.setToolTip("A Manga sentence's page image goes here. Other media have none.")
        write.addRow(self.lbl_subs_image, self.subs_image_field)
        self.lbl_subs_audio = QLabel('Audio', page)
        self.subs_audio_field = QComboBox(page)
        self.subs_audio_field.setToolTip("A sentence's audio goes here. (none) puts it after the sentence.\n" + _HAS_AUDIO + '.')
        write.addRow(self.lbl_subs_audio, self.subs_audio_field)
        ctx_row = QHBoxLayout()
        self.subs_context_chk = QCheckBox('Include context', page)
        self.subs_context_chk.setChecked(bool(self.cfg.get('subs_context', False)))
        self.subs_context_chk.setToolTip('Include surrounding context lines when writing a sentence to a note,\njoined with a full-width space.\nTo add context to sentences already on your cards, use If filled: Add context.')
        ctx_row.addWidget(self.subs_context_chk, 1)
        ctx_row.addWidget(QLabel('before', page))
        self.subs_context_before = QSpinBox(page)
        self.subs_context_before.setRange(0, _SUBS_CONTEXT_CAP)
        self.subs_context_before.setValue(_subs_context_span(self.cfg, 'subs_context_before', 2))
        ctx_row.addWidget(self.subs_context_before)
        ctx_row.addWidget(QLabel('after', page))
        self.subs_context_after = QSpinBox(page)
        self.subs_context_after.setRange(0, _SUBS_CONTEXT_CAP)
        self.subs_context_after.setValue(_subs_context_span(self.cfg, 'subs_context_after', 1))
        ctx_row.addWidget(self.subs_context_after)
        self.lbl_subs_context = QLabel('Context', page)
        write.addRow(self.lbl_subs_context, ctx_row)
        col.addWidget(write_box)
        self.subs_ctx_audio = QCheckBox('Audio', page)
        self.subs_ctx_audio.setChecked(bool(self.cfg.get('subs_context_audio', True)))
        self.subs_ctx_audio.setToolTip("Add the context lines' audio too. Off: only the sentence's.\n" + _HAS_AUDIO + '.')
        self._subs_context_media_enabled()
        qconnect(self.subs_context_chk.toggled, lambda _=None: self._subs_context_media_enabled())
        opts_box = QGroupBox('Options', page)
        opts = QGridLayout(opts_box)
        self.subs_multi_label = QLabel('Sentences per note', page)
        self.subs_multi = QSpinBox(page)
        self.subs_multi.setRange(1, _SUBS_MULTI_CAP)
        self.subs_multi.setValue(_subs_multi_count(self.cfg))
        self.subs_multi.setToolTip('How many example sentences to put in the sentence field, one per line.\nEvery one contains the word. With i+1 only, every one is i+1.')
        self.subs_iplusone_chk = QCheckBox('i+1 only', page)
        self.subs_iplusone_chk.setChecked(bool(self.cfg.get('subs_iplusone', False)))
        self.subs_iplusone_chk.setToolTip("Only pick a sentence where the searched word is the only one you don't know.\nUses the known words imported in Aobana. Exact search is off meanwhile.")
        qconnect(self.subs_iplusone_chk.toggled, lambda _=None: self._lock_exact())
        multi = QHBoxLayout()
        multi.addWidget(self.subs_iplusone_chk)
        multi.addSpacing(24)
        multi.addWidget(self.subs_multi_label)
        multi.addWidget(self.subs_multi)
        multi.addStretch(1)
        self.subs_furigana = QCheckBox('Furigana', page)
        self.subs_furigana.setChecked(bool(self.cfg.get('subs_furigana', True)))
        self.subs_bold = QCheckBox('Bold', page)
        self.subs_bold.setChecked(bool(self.cfg.get('subs_bold', True)))
        self.subs_strip_names = QCheckBox('No （names）', page)
        self.subs_strip_names.setChecked(bool(self.cfg.get('subs_strip_names', False)))
        self.subs_strip_names.setToolTip('Drop a （speaker） tag when words follow it; keep sound cues such as （足音） that\nstand before another tag or end the line. Two speakers on one line become\n「line one」「line two」. Books are never touched.')
        self.subs_no_repeats = QCheckBox('No repeats', page)
        self.subs_no_repeats.setChecked(bool(self.cfg.get('subs_no_repeats', False)))
        self.subs_no_repeats.setToolTip("Within one run, never give the same corpus sentence to two notes.\nWhen a word's pool runs out, a repeat is allowed and counted in the summary.")
        self.subs_strip_book_numbers = QCheckBox('No note numbers', page)
        self.subs_strip_book_numbers.setChecked(_subs_strip_book_numbers(self.cfg))
        self.subs_strip_book_numbers.setToolTip(_BOOK_NUMBERS_TIP)
        media_row = QHBoxLayout()
        media_row.addWidget(QLabel('Context media', page))
        media_row.addWidget(self.subs_ctx_audio)
        media_row.addStretch(1)
        opts.addLayout(media_row, 0, 0, 1, 2)
        opts.addWidget(self.subs_furigana, 1, 0)
        opts.addWidget(self.subs_bold, 1, 1)
        opts.addWidget(self.subs_strip_names, 2, 0)
        opts.addWidget(self.subs_strip_book_numbers, 2, 1)
        opts.addWidget(self.subs_no_repeats, 3, 1)
        opts.addLayout(multi, 4, 0, 1, 2)
        self._subs_opts = opts
        col.addWidget(opts_box)
        return page
    _NADE_TOGGLES = [('cat_anime', 'nade_cat_anime'), ('cat_live', 'nade_cat_live'), ('cat_yt', 'nade_cat_yt'), ('cat_audiobook', 'nade_cat_audio'), ('require_media', 'nade_req_media'), ('bold', 'nade_bold'), ('furigana', 'nade_furigana'), ('bold_tail', 'nade_bold_tail')]
    _SUBS_TOGGLES = [('cat_subs', 'subs_cat_subs'), ('cat_epub', 'subs_cat_epub'), ('cat_manga', 'subs_cat_manga'), ('cat_audio', 'subs_cat_audio'), ('cat_custom', 'subs_cat_custom'), ('require_audio', 'subs_req_audio'), ('furigana', 'subs_furigana'), ('bold', 'subs_bold'), ('strip_names', 'subs_strip_names'), ('no_repeats', 'subs_no_repeats'), ('context', 'subs_context_chk'), ('strip_book_numbers', 'subs_strip_book_numbers'), ('context_audio', 'subs_ctx_audio'), ('iplusone', 'subs_iplusone_chk')]
    _SUBS_SPINS = [('multi_count', 'subs_multi'), ('context_before', 'subs_context_before'), ('context_after', 'subs_context_after')]
    _IK_TOGGLES = [('cat_anime', 'ik_cat_anime'), ('cat_drama', 'ik_cat_drama'), ('cat_games', 'ik_cat_games'), ('require_image', 'ik_req_image'), ('furigana', 'ik_furigana'), ('bold', 'ik_bold'), ('strip_names', 'ik_strip_names'), ('context', 'ik_context_chk'), ('context_images', 'ik_ctx_images'), ('context_audio', 'ik_ctx_audio')]
    _IK_SPINS = [('context_before', 'ik_context_before'), ('context_after', 'ik_context_after')]

    @classmethod
    def _options_of(cls, block: str) -> tuple:
        toggles, spins = {'nadeshiko': (cls._NADE_TOGGLES, []), 'subs': (cls._SUBS_TOGGLES, cls._SUBS_SPINS), 'immersionkit': (cls._IK_TOGGLES, cls._IK_SPINS)}[block]
        return ([name for name, _attr in toggles], [name for name, _attr in spins])

    def _restore_toggles(self) -> None:
        last = _read_last_settings() or {}
        for block, toggles, spins in (('nadeshiko', self._NADE_TOGGLES, []), ('subs', self._SUBS_TOGGLES, self._SUBS_SPINS), ('immersionkit', self._IK_TOGGLES, self._IK_SPINS)):
            saved = last.get(block, {}) if isinstance(last.get(block), dict) else {}
            for key, attr in toggles:
                if isinstance(saved.get(key), bool):
                    getattr(self, attr).setChecked(saved[key])
            for key, attr in spins:
                if isinstance(saved.get(key), int) and (not isinstance(saved.get(key), bool)):
                    getattr(self, attr).setValue(saved[key])
        self._restore_shared(_selected_provider(self))

    def _restore_shared(self, provider: str) -> None:
        last = _read_last_settings() or {}
        prov = _PROVIDER_BLOCK[provider]
        shared = last.get(prov, {}) if isinstance(last.get(prov), dict) else {}
        getattr(self, '_set_exact', self.exact_chk.setChecked)(shared.get('exact') is True)
        fill = shared.get('if_filled')
        if fill in ('skip', 'replace', 'append', 'context'):
            {'skip': self.fill_skip, 'replace': self.fill_replace, 'append': self.fill_append, 'context': self.fill_context}[fill].setChecked(True)

    def _ik_field_combos(self):
        return [('sentence_field', self.ik_sentence_field), ('image_field', self.ik_image_field), ('audio_field', self.ik_audio_field), ('translation_field', self.ik_translation_field), ('source_field', self.ik_source_field)]

    def _lock_subs_context(self, checked: bool) -> None:
        chk = getattr(self, 'subs_context_chk', None)
        if chk is None:
            return
        if checked:
            if getattr(self, '_subs_context_own', None) is None:
                self._subs_context_own = chk.isChecked()
            chk.setChecked(True)
            chk.setEnabled(False)
        else:
            chk.setEnabled(True)
            own = getattr(self, '_subs_context_own', None)
            if own is not None:
                chk.setChecked(own)
            self._subs_context_own = None

    def _subs_context_choice(self) -> bool:
        own = getattr(self, '_subs_context_own', None)
        return bool(self.subs_context_chk.isChecked()) if own is None else bool(own)

    def _lock_exact(self) -> None:
        chk = getattr(self, 'exact_chk', None)
        iplusone = getattr(self, 'subs_iplusone_chk', None)
        if chk is None or iplusone is None:
            return
        locked = iplusone.isChecked() and _selected_provider(self) == _PROVIDER_SUBS
        own = getattr(self, '_exact_own', None)
        if locked:
            if own is None:
                self._exact_own = chk.isChecked()
            chk.setChecked(False)
            chk.setEnabled(False)
            chk.setToolTip('Off while i+1 only is ticked: i+1 searches one word, not a phrase.')
        else:
            chk.setEnabled(True)
            chk.setToolTip('')
            if own is not None:
                chk.setChecked(own)
            self._exact_own = None

    def _set_exact(self, value: bool) -> None:
        if getattr(self, '_exact_own', None) is not None:
            self._exact_own = bool(value)
        else:
            self.exact_chk.setChecked(bool(value))

    def _exact_choice(self) -> bool:
        own = getattr(self, '_exact_own', None)
        return bool(self.exact_chk.isChecked()) if own is None else bool(own)

    def _subs_context_media_enabled(self) -> None:
        self.subs_ctx_audio.setEnabled(self.subs_context_chk.isChecked())

    def _ik_context_media_enabled(self) -> None:
        on = self.ik_context_chk.isChecked()
        self.ik_ctx_images.setEnabled(on)
        self.ik_ctx_audio.setEnabled(on)

    def _build_chain_box(self, page, provider: str):
        order, on = _chain_saved(provider)
        box = QGroupBox('If none found', page)
        row = QHBoxLayout(box)
        own = QCheckBox('1. ' + provider, page)
        own.setChecked(True)
        own.setEnabled(False)
        own.setToolTip("This tab's source always runs first.")
        row.addWidget(own)
        checks = {}
        for name in order:
            chk = QCheckBox(name, page)
            chk.setChecked(name in on)
            chk.setToolTip('Search %s for the notes the sources before it found nothing for,\nwriting to the fields on its own tab.' % name)
            checks[name] = chk
            row.addWidget(chk)
        swap = QPushButton('⇄', page)
        swap.setToolTip('Swap the order of the other two.')
        swap.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        qconnect(swap.clicked, lambda: self._swap_chain(provider))
        row.addWidget(swap)
        row.addStretch(1)
        self._chains[provider] = {'order': order, 'checks': checks, 'row': row}
        self._number_chain(provider)
        return box

    def _number_chain(self, provider: str) -> None:
        chain = self._chains[provider]
        for i, name in enumerate(chain['order']):
            chain['checks'][name].setText('%d. %s' % (i + 2, name))

    def _swap_chain(self, provider: str) -> None:
        chain = self._chains[provider]
        chain['order'].reverse()
        row = chain['row']
        for i, name in enumerate(chain['order']):
            row.removeWidget(chain['checks'][name])
            row.insertWidget(1 + i, chain['checks'][name])
        self._number_chain(provider)

    def _chain_after(self, provider: str) -> List[str]:
        chain = self._chains.get(provider)
        if not chain:
            return []
        return [name for name in chain['order'] if chain['checks'][name].isChecked()]

    def _open_settings(self) -> None:
        try:
            _remember_run_settings(self, _selected_provider(self), self._query_text(), fields=False)
        except Exception:
            pass
        dlg = SettingsDialog(self)
        if dlg.exec():
            self.cfg = _read_config()
            self._reload_saved_options()

    def _reload_saved_options(self) -> None:
        locked = getattr(self, '_subs_context_own', None) is not None
        if locked:
            self._lock_subs_context(False)
        self._restore_toggles()
        if getattr(self, 'fill_context', None) is not None and self.fill_context.isChecked() and (getattr(self, '_subs_context_own', None) is None):
            self._lock_subs_context(True)
        last = _read_last_settings() or {}
        for provider in list(getattr(self, '_chains', {})):
            order, on = _chain_saved(provider, last)
            self._set_chain(provider, order, on)

    def _set_chain(self, provider: str, order: List[str], on: List[str]) -> None:
        chain = self._chains[provider]
        chain['order'] = list(order)
        row = chain['row']
        for i, name in enumerate(chain['order']):
            row.removeWidget(chain['checks'][name])
            row.insertWidget(1 + i, chain['checks'][name])
            chain['checks'][name].setChecked(name in on)
        self._number_chain(provider)

    def _update_note_count(self) -> None:
        try:
            if getattr(self, 'nids', None) is not None:
                n = len(self.nids)
            elif self.mode == 'browser' and self.browser is not None:
                n = len(get_selected_note_ids(self.browser))
            else:
                deck_name = self.deck_combo.currentText() if hasattr(self, 'deck_combo') else ''
                n = len(get_deck_note_ids(self.mw.col, deck_name))
            self.note_count_label.setText(f"{n:,} note{('s' if n != 1 else '')}")
        except Exception:
            self.note_count_label.setText('')

    def _restore_reading_field(self, block: Dict[str, Any]) -> None:
        combo = getattr(self, 'subs_reading_field', None)
        if combo is None or 'reading_field' not in block:
            return
        rdf = str(block.get('reading_field') or '')
        idx = combo.findText(rdf) if rdf else 0
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _apply_last_settings_for_provider(self, provider: Optional[str]=None, query: bool=True) -> None:
        provider = provider or _selected_provider(self)
        try:
            last = _read_last_settings() or {}
            types = getattr(self, '_note_types', None) or []
            for name in ('subs', 'immersionkit', 'nadeshiko'):
                if isinstance(last.get(name), dict):
                    last[name] = _typed_fields(last[name], types)
            held = (getattr(self, '_held_fields', None) or {}).get(provider)
            if held:
                block = _PROVIDER_BLOCK[provider]
                last[block] = dict(last[block] if isinstance(last.get(block), dict) else {}, **held)
            fields: List[str] = []
            for i in range(self.query_field.count()):
                fields.append(self.query_field.itemText(i))

            def _index_of(name: str, default_idx: int=0) -> int:
                if not name:
                    return default_idx
                try:
                    return fields.index(name)
                except Exception:
                    return default_idx
            if provider == _PROVIDER_SUBS:
                ls = last.get('subs', {}) if isinstance(last.get('subs'), dict) else {}
                qf = str(ls.get('query_field', ''))
                sentf = str(ls.get('sentence_field', ''))
                srcf = str(ls.get('source_field', ''))
                if 'image_field' in ls:
                    imgf = str(ls.get('image_field') or '')
                    idx = self.subs_image_field.findText(imgf) if imgf else 0
                    self.subs_image_field.setCurrentIndex(idx if idx >= 0 else 0)
                if 'audio_field' in ls and hasattr(self, 'subs_audio_field'):
                    audf = str(ls.get('audio_field') or '')
                    idx = self.subs_audio_field.findText(audf) if audf else 0
                    self.subs_audio_field.setCurrentIndex(idx if idx >= 0 else 0)
                self._restore_reading_field(ls)
                if qf and query:
                    self.query_field.setCurrentIndex(_index_of(qf, self.query_field.currentIndex()))
                if sentf:
                    self.subs_sentence_field.setCurrentIndex(_index_of(sentf, self.subs_sentence_field.currentIndex()))
                if srcf:
                    idx = self.subs_source_field.findText(srcf)
                    self.subs_source_field.setCurrentIndex(idx if idx >= 0 else 0)
                return
            if provider == _PROVIDER_IMMERSIONKIT:
                li = last.get('immersionkit', {}) if isinstance(last.get('immersionkit'), dict) else {}
                qf = str(li.get('query_field', ''))
                if qf and query:
                    self.query_field.setCurrentIndex(_index_of(qf, self.query_field.currentIndex()))
                for name, combo in self._ik_field_combos():
                    if name in li:
                        chosen = str(li.get(name) or '')
                        idx = combo.findText(chosen) if chosen else 0
                        if name == 'sentence_field' and idx < 0:
                            continue
                        combo.setCurrentIndex(idx if idx >= 0 else 0)
                self._restore_reading_field(li)
                return
            ln = last.get('nadeshiko', {}) if isinstance(last.get('nadeshiko'), dict) else {}
            self._restore_reading_field(ln)
            qf = str(ln.get('query_field', ''))
            sentf = str(ln.get('sentence_field', ''))
            transf = str(ln.get('translation_field', ''))
            if qf and query:
                self.query_field.setCurrentIndex(_index_of(qf, self.query_field.currentIndex()))
            for key, combo in (('image_field', self.nade_image_field), ('audio_field', self.nade_audio_field)):
                if key in ln:
                    chosen = str(ln.get(key) or '')
                    idx = combo.findText(chosen) if chosen else 0
                    combo.setCurrentIndex(idx if idx >= 0 else 0)
            if sentf:
                self.nade_sentence_field.setCurrentIndex(_index_of(sentf, self.nade_sentence_field.currentIndex()))
            if 'translation_field' in ln:
                idx = self.nade_translation_field.findText(transf) if transf else 0
                self.nade_translation_field.setCurrentIndex(idx if idx >= 0 else 0)
        except Exception:
            pass

def _strip_tags(text: str) -> str:
    try:
        return re.sub('<[^>]+>', '', text or '')
    except Exception:
        return text or ''

def _image_extension_from_bytes(content: bytes) -> str:
    if content.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if content.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png'
    if content.startswith(b'GIF87a') or content.startswith(b'GIF89a'):
        return '.gif'
    if content.startswith(b'RIFF') and content[8:12] == b'WEBP':
        return '.webp'
    return '.jpg'

def _is_placeholder_config_value(value: str) -> bool:
    text = str(value or '').strip()
    return not text or text.upper().startswith('REPLACE_')

def _field_or_blank(name: str) -> str:
    name = str(name or '').strip()
    return '' if name == _NO_FIELD else name

def _nade_translation_lang(cfg: Dict[str, Any]) -> str:
    lang = str(cfg.get('nadeshiko_sentence_en_lang', 'en') or 'en').strip().lower()
    return lang if lang in ('en', 'es') else 'en'

def _nade_quota_line(quota: Optional[Dict[str, Any]]) -> str:
    if not quota:
        return ''
    return '\nNadeshiko quota: %s of %s used this month.' % (format(quota['used'], ','), format(quota['limit'], ','))

def _nadeshiko_own_segment(client: NadeshikoApiClient, line: str, lang_code: str) -> Optional[Dict[str, Any]]:
    want = _same_text(line)
    found = (client.search(query=_own_query(line), take=_NADE_MAX_TAKE) or {}).get('segments') or []
    same = [seg for seg in found if isinstance(seg, dict) and _same_text(_postprocess_sentence(_nade_format_sentence(seg, lang_code, bold=False))) == want]
    return next((seg for seg in same if _nadeshiko_has_media(seg)), same[0] if same else None)

def _nade_translation(segment: Optional[Dict[str, Any]], lang: str) -> str:
    if not isinstance(segment, dict):
        return ''
    obj = segment.get('textEs' if lang == 'es' else 'textEn') or {}
    return str(obj.get('content', '') or '').strip() if isinstance(obj, dict) else ''
_NADE_HL_TAG_RE = re.compile('</?(?:em|mark|b)>')
_NADE_TAIL_RE = re.compile('<span class="highlight-tail">(.*?)</span>', re.S)
_NADE_ANY_TAG_RE = re.compile('<[^>]+>')
_NADE_KEPT_TAG_RE = re.compile('(</?(?:em|mark)>|<span class="highlight-tail">|</span>)')

def _nade_escape(text: str, keep_tags: bool=False) -> str:
    if not keep_tags:
        return _html_escape(text, quote=False)
    pieces = _NADE_KEPT_TAG_RE.split(text)
    return ''.join((p if k % 2 else _html_escape(p, quote=False) for k, p in enumerate(pieces)))
_NADE_TAIL_STOP = ('助詞', '補助記号', '記号', '空白')

def _nade_highlight(hl: str, tokens: Any=None, tail: bool=True) -> str:
    stops = []
    for tok in tokens if isinstance(tokens, list) else []:
        try:
            if str(tok.get('p', '') or '').startswith(_NADE_TAIL_STOP):
                stops.append(int(tok['b']))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue

    def one(m):
        text = m.group(1)
        if not tail:
            return text
        start = len(_html_unescape(_NADE_ANY_TAG_RE.sub('', hl[:m.start()])))
        keep = min([b - start for b in stops if start <= b < start + len(text)] + [len(text)])
        return ('<em>%s</em>' % text[:keep] if keep else '') + text[keep:]
    return _NADE_TAIL_RE.sub(one, hl).replace('</em><em>', '')

def _nade_ruby_spans(text_obj: Dict[str, Any]) -> Dict[int, tuple]:
    content = str(text_obj.get('content', '') or '')
    tokens = text_obj.get('tokens')
    if not content or not isinstance(tokens, list) or (not tokens):
        return {}
    spans: Dict[int, tuple] = {}
    try:
        for tok in sorted(tokens, key=lambda t: int(t['b'])):
            start, end = (int(tok['b']), int(tok['e']))
            surface = tok.get('s')
            if not 0 <= start <= end <= len(content) or (surface is not None and content[start:end] != surface):
                return {}
            pos = start
            for run in tok.get('f') or []:
                t, r = (str(run.get('t', '') or ''), str(run.get('r', '') or ''))
                if content[pos:pos + len(t)] != t:
                    return {}
                if t and r:
                    spans[pos] = (pos + len(t), r)
                pos += len(t)
    except (KeyError, TypeError, ValueError, AttributeError):
        return {}
    return spans

def _nade_reads_as(segment: Dict[str, Any], word: str, reading: str) -> bool:
    text_obj = segment.get('textJa') if isinstance(segment, dict) else None
    if not isinstance(text_obj, dict):
        return False
    return reads_as(str(text_obj.get('content', '') or ''), _nade_ruby_spans(text_obj), word, reading)

def _nade_furigana(text_obj: Dict[str, Any], bold: bool, tail: bool=True) -> Optional[str]:
    content = str(text_obj.get('content', '') or '')
    tokens = text_obj.get('tokens')
    spans = _nade_ruby_spans(text_obj)
    if not spans:
        return None
    bolds: set = set()
    hl = _nade_highlight(str(text_obj.get('highlight', '') or ''), tokens, tail)
    if bold and hl:
        pos, inside = (0, False)
        for piece in re.split('(</?(?:em|mark|b)>)', hl):
            if _NADE_HL_TAG_RE.fullmatch(piece or ''):
                inside = not piece.startswith('</')
                continue
            if inside:
                bolds.update(range(pos, pos + len(piece)))
            pos += len(piece)
        if _NADE_HL_TAG_RE.sub('', hl) != content:
            return None
    return ik.markup(list(content), spans, bolds).strip()

def _nade_format_sentence(segment: Dict[str, Any], lang_code: str, bold: bool=True, furigana: bool=False, query: str='', tail: bool=True) -> str:
    try:
        lc = (lang_code or 'jp').lower()
        text_key = f"text{('En' if lc == 'en' else 'Es' if lc == 'es' else 'Ja')}"
        text_obj = segment.get(text_key) or {}
        query = str(query or '').strip()
        content_ja = str(text_obj.get('content', '') or '') if isinstance(text_obj, dict) else ''
        if bold and query and (text_key == 'textJa') and (not text_obj.get('highlight')) and (query in content_ja) and ('<' not in content_ja):
            text_obj = dict(text_obj, highlight=content_ja.replace(query, '<em>%s</em>' % query))
        if furigana and text_key == 'textJa':
            with_ruby = _nade_furigana(text_obj, bold, tail)
            if with_ruby:
                return with_ruby
        hl = _nade_escape(str(text_obj.get('highlight', '') or ''), keep_tags=True)
        hl = _nade_highlight(hl, text_obj.get('tokens'), tail).strip()
        content = _nade_escape(str(text_obj.get('content', '') or '')).strip()
        if hl:
            if not bold:
                return content or re.sub('</?(em|mark|b)>', '', hl)
            for tag in ('em', 'mark'):
                hl = hl.replace(f'<{tag}>', '<b>').replace(f'</{tag}>', '</b>')
            return hl.replace('</b><b>', '')
        return content
    except Exception:
        return str((segment.get('textJa') or {}).get('content', '') or '').strip()
_SENTENCE_REPLACEMENTS: List[tuple[str, str]] = [('?\u3000', '？'), ('? ', '？'), ('?', '？'), ('!\u3000', '！'), ('! ', '！'), ('!', '！'), ('-\u3000', '――'), ('- ', '――'), ('-', '――'), ('...\u3000', '…'), ('... ', '…'), ('...', '…'), ('➨\u3000', '――'), ('➨ ', '――'), ('➨', '――'), ('\\', '')]
_WORD_HYPHEN_RE = re.compile('(?<=[A-Za-z0-9])-(?=[A-Za-z0-9])')
_HELD_HYPHEN = '\ue000'
_MARKUP_RE = re.compile('(<[^>]*>)')

def _postprocess_sentence(text: str) -> str:
    pieces = _MARKUP_RE.split(text)
    for k in range(0, len(pieces), 2):
        piece = _WORD_HYPHEN_RE.sub(_HELD_HYPHEN, pieces[k])
        for src, dst in _SENTENCE_REPLACEMENTS:
            piece = piece.replace(src, dst)
        pieces[k] = piece.replace(_HELD_HYPHEN, '-')
    return ''.join(pieces)
_NADE_SELECTION_MODES = {'none', 'longest', 'random', 'smallest', 'median', 'corpus_random'}
_NADE_MAX_TAKE = 50
_NADE_READING_PAGES = 4
_IK_WIDE_TIMEOUT_S = 90.0

def _nadeshiko_selection_mode(cfg: Dict[str, Any], key: str='nadeshiko_sentence_selection', default: str='random') -> str:
    mode = str(cfg.get(key, default) or default).strip().lower()
    aliases = {'short': 'smallest', 'shortest': 'smallest', 'small': 'smallest', 'min': 'smallest', 'minimum': 'smallest', 'middle': 'median', 'no sorting': 'none', 'best': 'none', 'best match': 'none', 'corpus': 'corpus_random'}
    mode = aliases.get(mode, mode)
    return mode if mode in _NADE_SELECTION_MODES else default

def _nadeshiko_pool_size(cfg: Dict[str, Any], key: str, default: int) -> int:
    try:
        size = int(cfg.get(key, default) or default)
    except Exception:
        size = default
    return max(1, min(size, _NADE_MAX_TAKE))

def _nadeshiko_reading_pages(cfg: Dict[str, Any]) -> int:
    try:
        pages = int(cfg.get('nadeshiko_reading_pages', _NADE_READING_PAGES) or _NADE_READING_PAGES)
    except Exception:
        pages = _NADE_READING_PAGES
    return max(1, min(pages, 20))

def _nadeshiko_build_kwargs(cfg, exact, query, min_len, max_len):
    selection_mode, search_take, search_sort = _nadeshiko_search_options(cfg)
    kwargs = {'query': query, 'take': search_take, 'sort_mode': search_sort, 'exact_match': bool(exact), 'min_length': min_len, 'max_length': max_len}
    cat = _nadeshiko_categories(cfg)
    if cat:
        kwargs['category'] = cat
    return (kwargs, selection_mode)

def _nadeshiko_categories(cfg: Dict[str, Any]) -> Optional[List[str]]:
    cat = []
    if cfg.get('nadeshiko_cat_anime', True):
        cat.append('ANIME')
    if cfg.get('nadeshiko_cat_live', True):
        cat.append('JDRAMA')
    if cfg.get('nadeshiko_cat_yt', True):
        cat.append('YOUTUBE')
    if cfg.get('nadeshiko_cat_audiobook', False):
        cat.append('AUDIOBOOK')
    return None if len(cat) == 4 else cat or ['ANIME', 'JDRAMA', 'YOUTUBE']

def _nadeshiko_search_options(cfg: Dict[str, Any]) -> tuple[str, int, str]:
    mode = _nadeshiko_selection_mode(cfg)
    take = _nadeshiko_pool_size(cfg, 'nadeshiko_pool_size', 25)
    return (mode, take, 'RANDOM' if mode == 'corpus_random' else 'RELEVANCE')

def _nadeshiko_fallback_options(cfg: Dict[str, Any]) -> tuple[str, int, str, int, Optional[int]]:
    mode = _nadeshiko_selection_mode(cfg, 'nadeshiko_fallback_selection', 'random')
    take = _nadeshiko_pool_size(cfg, 'nadeshiko_fallback_pool_size', 50)
    try:
        min_len = max(0, int(cfg.get('nadeshiko_fallback_min_length', 2) or 0))
    except Exception:
        min_len = 2
    try:
        max_len = int(cfg.get('nadeshiko_fallback_max_length', 200) or 0) or None
    except Exception:
        max_len = 200
    return (mode, take, 'RANDOM' if mode == 'corpus_random' else 'RELEVANCE', min_len, max_len)

def _nadeshiko_segment_length(segment: Dict[str, Any], lang_code: str) -> int:
    try:
        return len(_strip_tags(_nade_format_sentence(segment, lang_code)))
    except Exception:
        return 0

def _nadeshiko_pick_segment(segments: List[Dict[str, Any]], mode: str, lang_code: str='jp') -> Optional[Dict[str, Any]]:
    candidates = [seg for seg in segments or [] if isinstance(seg, dict)]
    if not candidates:
        return None
    if mode not in _NADE_SELECTION_MODES:
        mode = 'random'
    if mode in ('none', 'corpus_random'):
        return candidates[0]
    if mode == 'random':
        try:
            return random.choice(candidates)
        except Exception:
            return candidates[0]
    ranked = sorted(candidates, key=lambda seg: _nadeshiko_segment_length(seg, lang_code))
    if mode == 'smallest':
        return ranked[0]
    if mode == 'median':
        return ranked[len(ranked) // 2]
    return ranked[-1]

def _nadeshiko_has_media(segment: Any) -> bool:
    urls = (segment.get('urls') if isinstance(segment, dict) else None) or {}
    return bool(str(urls.get('imageUrl', '') or '').strip() and str(urls.get('audioUrl', '') or '').strip())

def _nadeshiko_fetch_segment(client: NadeshikoApiClient, cfg: Dict[str, Any], query: str, exact: bool, min_len: Optional[int], max_len: Optional[int], lang_code: str='jp', misses: Optional[List[str]]=None, held: Optional[set]=None, reading: str='') -> Optional[Dict[str, Any]]:
    kwargs, selection_mode = _nadeshiko_build_kwargs(cfg, exact, query, min_len, max_len)
    pages_left = [_nadeshiko_reading_pages(cfg)]

    def _search(kw: Dict[str, Any]) -> List[Dict[str, Any]]:
        if not reading:
            return (client.search(**kw) or {}).get('segments') or []
        kw = dict(kw, take=_NADE_MAX_TAKE)
        if kw.get('sort_mode') == 'RANDOM':
            kw['seed'] = random.randrange(2 ** 31)
        seen = 0
        found: List[Dict[str, Any]] = []
        cursor = None
        while pages_left[0] > 0:
            pages_left[0] -= 1
            data = client.search(cursor=cursor, **kw) or {}
            page = [seg for seg in data.get('segments') or [] if isinstance(seg, dict)]
            seen += len(page)
            found.extend((seg for seg in page if _nade_reads_as(seg, query, reading)))
            pagination = data.get('pagination') or {}
            cursor = pagination.get('cursor')
            if found or not pagination.get('hasMore') or (not cursor):
                break
        if seen and (not found) and (misses is not None) and ('reading' not in misses):
            misses.append('reading')
        return found
    require_media = bool(cfg.get('nadeshiko_require_media', False))

    def _pick(segments: List[Dict[str, Any]], mode: str) -> Optional[Dict[str, Any]]:
        if held:
            segments = [seg for seg in segments if field_plain(_postprocess_sentence(_nade_format_sentence(seg, lang_code, bold=False))) not in held]
        if require_media:
            with_media = [seg for seg in segments if _nadeshiko_has_media(seg)]
            if segments and (not with_media) and (misses is not None) and ('no_media' not in misses):
                misses.append('no_media')
            segments = with_media
        return _nadeshiko_pick_segment(segments, mode, lang_code)
    segments = _search(kwargs)
    segment = _pick(segments, selection_mode)
    if segment:
        return segment
    if not bool(cfg.get('nadeshiko_fallback_enabled', True)) or (reading and pages_left[0] <= 0):
        return None
    fb_mode, fb_take, fb_sort, fb_min, fb_max = _nadeshiko_fallback_options(cfg)
    fb_kwargs = dict(kwargs)
    fb_kwargs.update({'take': fb_take, 'sort_mode': fb_sort, 'min_length': fb_min, 'max_length': fb_max})
    segments = _search(fb_kwargs)
    return _pick(segments, fb_mode)

def _subs_selection_mode(cfg: Dict[str, Any], key: str='subs_sentence_selection', default: str='random') -> str:
    return _nadeshiko_selection_mode(cfg, key, default)

def _subs_pool_size(cfg: Dict[str, Any], key: str, default: int) -> int:
    try:
        size = int(cfg.get(key, default) or default)
    except Exception:
        size = default
    return max(1, min(size, _SUBS_MAX_TAKE))

def _subs_sort_mode(mode: str) -> str:
    if mode == 'corpus_random':
        return 'random'
    if mode == 'longest':
        return 'desc'
    if mode == 'smallest':
        return 'asc'
    return 'recommended'
_SUBS_CORPORA = (('subs_cat_subs', 'subs'), ('subs_cat_epub', 'epub'), ('subs_cat_manga', 'manga'), ('subs_cat_audio', 'audio'), ('subs_cat_custom', 'custom'))
_SUBS_UNTICKED = ('subs_cat_audio',)
_SUBS_BEFORE_AUDIO = tuple((media for key, media in _SUBS_CORPORA if key not in _SUBS_UNTICKED))

def _subs_ticked(cfg: Dict[str, Any], key: str) -> bool:
    return bool(cfg.get(key, key not in _SUBS_UNTICKED))

def _subs_wanted_media(cfg: Dict[str, Any]) -> set:
    wanted = {media for key, media in _SUBS_CORPORA if _subs_ticked(cfg, key)}
    return wanted or set(_SUBS_BEFORE_AUDIO)

def _subs_media_param(cfg: Dict[str, Any]) -> str:
    wanted = _subs_wanted_media(cfg)
    if len(wanted) == 1:
        return next(iter(wanted))
    if wanted == set(_SUBS_BEFORE_AUDIO):
        return 'all'
    return ','.join((media for _key, media in _SUBS_CORPORA if media in wanted))

def _subs_keep_audio(rows, cfg: Dict[str, Any]):
    if not bool(cfg.get('subs_require_audio', False)):
        return rows
    return [row for row in rows if str(row.get('audio') or '').strip() not in ('', '[]')]

def _subs_keep_media(rows, cfg: Dict[str, Any]):
    wanted = _subs_wanted_media(cfg)
    if len(wanted) == len(_SUBS_CORPORA):
        return rows
    return [row for row in rows or [] if isinstance(row, dict) and str(row.get('media_type') or 'subs') in wanted]

def _subs_row_length(row: Dict[str, Any]) -> int:
    try:
        return int(row.get('char_count') or 0)
    except Exception:
        return len(plain_text(row.get('display_line') or ''))

def _subs_filter_by_length(rows: List[Dict[str, Any]], min_len: Optional[int], max_len: Optional[int]) -> List[Dict[str, Any]]:
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        n = _subs_row_length(row)
        if min_len and n < int(min_len):
            continue
        if max_len and n > int(max_len):
            continue
        out.append(row)
    return out

def _subs_pick_row(rows: List[Dict[str, Any]], mode: str) -> Optional[Dict[str, Any]]:
    candidates = [row for row in rows or [] if isinstance(row, dict)]
    if not candidates:
        return None
    if mode not in _NADE_SELECTION_MODES:
        mode = 'random'
    if mode in ('none', 'corpus_random'):
        return candidates[0]
    if mode == 'random':
        try:
            return random.choice(candidates)
        except Exception:
            return candidates[0]
    ranked = sorted(candidates, key=_subs_row_length)
    if mode == 'smallest':
        return ranked[0]
    if mode == 'median':
        return ranked[len(ranked) // 2]
    return ranked[-1]
_SUBS_MULTI_CAP = 100

def _subs_multi_count(cfg: Dict[str, Any]) -> int:
    try:
        value = int(cfg.get('subs_multi_count', 1) or 1)
    except Exception:
        value = 1
    return max(1, min(_SUBS_MULTI_CAP, value))

def _subs_context_span(cfg: Dict[str, Any], key: str, default: int) -> int:
    try:
        value = int(cfg.get(key, default))
    except Exception:
        value = default
    return max(0, min(_SUBS_CONTEXT_CAP, value))

def _subs_pick_rows(rows, mode: str, count: int):
    pool = [row for row in rows or [] if isinstance(row, dict)]
    picked = []
    seen = set()
    while pool and len(picked) < count:
        row = _subs_pick_row(pool, mode)
        if row is None:
            break
        key, text = ((row.get('media_type'), row.get('rowid')), _row_text(row))
        if key not in seen and text not in seen:
            seen.update((key, text))
            picked.append(row)
        pool = [r for r in pool if r is not row]
    return picked

def _row_text(row) -> str:
    text = sentence_key(render_sentence(row.get('display_line') or '', furigana=False, bold=False))
    return text or repr((row.get('media_type'), row.get('rowid')))

def _subs_search_options(cfg: Dict[str, Any]) -> tuple[str, int, str]:
    mode = _subs_selection_mode(cfg)
    take = _subs_pool_size(cfg, 'subs_pool_size', 500)
    return (mode, take, _subs_sort_mode(mode))

def _subs_fallback_options(cfg: Dict[str, Any]) -> tuple[str, int, str, int, Optional[int]]:
    mode = _subs_selection_mode(cfg, 'subs_fallback_selection', 'random')
    take = _subs_pool_size(cfg, 'subs_fallback_pool_size', 500)
    try:
        min_len = max(0, int(cfg.get('subs_fallback_min_length', 2) or 0))
    except Exception:
        min_len = 2
    try:
        max_len = int(cfg.get('subs_fallback_max_length', 200) or 0) or None
    except Exception:
        max_len = 200
    return (mode, take, _subs_sort_mode(mode), min_len, max_len)

def _subs_apply_tag_mode(rows, enabled: bool):
    if not enabled:
        return rows
    kept = []
    for row in rows:
        if str(row.get('media_type') or '') != 'subs':
            kept.append(row)
            continue
        original = row.get('display_line') or ''
        text, usable = strip_speaker_tags(original)
        if not usable or not text.strip():
            continue
        if '<b>' in original and '<b>' not in text:
            continue
        new_row = dict(row)
        new_row['display_line'] = text
        if isinstance(row.get('char_count'), int):
            removed = _subs_display_length(original) - _subs_display_length(text)
            new_row['char_count'] = max(0, row['char_count'] - removed)
        kept.append(new_row)
    return kept

def _subs_apply_book_numbers(rows, enabled: bool):
    kept = []
    for row in rows:
        if str(row.get('media_type') or '') != 'epub':
            kept.append(row)
            continue
        original = row.get('display_line') or ''
        text, usable = strip_book_number(original)
        if not usable:
            continue
        if not enabled or text == original:
            kept.append(row)
            continue
        new_row = dict(row)
        new_row['display_line'] = text
        if isinstance(row.get('char_count'), int):
            removed = _subs_display_length(original) - _subs_display_length(text)
            new_row['char_count'] = max(0, row['char_count'] - removed)
        kept.append(new_row)
    return kept

def _subs_strip_book_numbers(cfg) -> bool:
    return bool(cfg.get('subs_strip_book_numbers', True))

def _subs_display_length(text: str) -> int:
    return len(re.sub('[^\\w、\\.,]', '', field_plain(text)))

def _subs_strip_names(cfg) -> bool:
    return bool(cfg.get('subs_strip_names', False))
_READING_NEEDS_20 = 'Searched without the reading (a reading needs Aobana 2.0 or later):'
_READING_NEEDS_20_PRESS = 'A reading (the Reading field, or furigana in the word field) needs Aobana 2.0 or later, so the word was searched without it.'

def _reading_dropped(client: Any) -> int:
    return _client_count(client, 'reading_dropped')

def _client_count(client: Any, name: str) -> int:
    count = getattr(client, name, 0)
    return count if isinstance(count, int) and (not isinstance(count, bool)) else 0
_CUSTOM_NEEDS_20 = 'Custom needs Aobana 2.0 or later, so it was not searched:'
_CUSTOM_NEEDS_20_PRESS = 'Custom needs Aobana 2.0 or later, so it was not searched.'
_AUDIO_NEEDS_32 = 'Audiobooks need Aobana 3.2 or later, so they were not searched:'
_AUDIO_NEEDS_32_PRESS = 'Audiobooks need Aobana 3.2 or later, so they were not searched.'
_NO_FFMPEG = 'Audio not added, Aobana needs ffmpeg to cut it and found none on this computer:'
_NO_FFMPEG_PRESS = 'Audio not added: Aobana needs ffmpeg to cut it and found none on this computer.'
_CUT_FAILED = 'Audio not added, Aobana could not cut it:'
_CUT_FAILED_PRESS = 'Audio not added: Aobana could not cut it.'
_NO_BOOK_AUDIO = "Audio not added, the audiobook's audio file is not in Aobana's Audiobooks folder or Audio folders:"
_NO_BOOK_AUDIO_PRESS = "Audio not added: the audiobook's audio file is not in Aobana's Audiobooks folder or Audio folders."
_VOLUME_FAILED = 'Audio not added, its volume could not be changed:'
_VOLUME_FAILED_PRESS = 'Audio not added: its volume could not be changed.'
_CLIP_LOST = 'Audio not added, it could not be downloaded from Aobana:'
_CLIP_LOST_PRESS = 'Audio not added: it could not be downloaded from Aobana.'
_CLIP_LINES = (_NO_FFMPEG, _CUT_FAILED, _NO_BOOK_AUDIO, _VOLUME_FAILED, _CLIP_LOST)
_CLIP_LINES_PRESS = (_NO_FFMPEG_PRESS, _CUT_FAILED_PRESS, _NO_BOOK_AUDIO_PRESS, _VOLUME_FAILED_PRESS, _CLIP_LOST_PRESS)
_BUSY_BATCH = 'Not searched, Aobana is indexing your library:'
_BUSY_AGAIN = 'Try again when it has finished.'
_NO_ANSWER_BATCH = 'Not searched, Aobana did not respond in time:'
_NO_ANSWER_AGAIN = 'Try again.'
_IPLUSONE_WHY = {'known': 'the word is already known', 'unsupported': 'i+1 needs one word', 'others': 'the word has sentences, but none is i+1', 'others_audio': 'the word has sentences with audio, but none is i+1', 'none_i1': 'no i+1 sentence found'}
_IPLUSONE_PRESS = {'known': 'No i+1 sentence: the word is already known.', 'unsupported': 'No i+1 sentence: i+1 needs one word.', 'others': 'No i+1 sentence: the word has sentences, but none is i+1 (i+1 only is on).', 'others_audio': 'No i+1 sentence: the word has sentences with audio, but none is i+1 (i+1 only is on).'}

def _iplusone_line(why: str, notes: int) -> str:
    return 'i+1 only, %d %s got nothing: %s.' % (notes, 'note' if notes == 1 else 'notes', _IPLUSONE_WHY[why])

class _NotIPlusOne(Exception):

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
_READING_TERM_RE = re.compile('([^=＝\\s]+)[=＝][^=＝\\s]+')

def _subs_iplusone(cfg: Dict[str, Any]) -> bool:
    return bool(cfg.get('subs_iplusone', False))

def _subs_fetch_rows(client: AobanaClient, cfg: Dict[str, Any], query: str, exact: bool, min_len: Optional[int], max_len: Optional[int], count: int=1, used: Optional[set]=None, held: Optional[tuple]=None, held_hits: Optional[list]=None, diagnostics: Optional[list]=None, not_iplusone: Optional[list]=None, lost_custom: Optional[list]=None, lost_audio: Optional[list]=None) -> List[Dict[str, Any]]:
    count = max(1, int(count or 1))
    kinds = getattr(client, 'media_kinds', None)
    kinds = kinds() if callable(kinds) else None
    asked = _subs_wanted_media(cfg)
    served = {name for _key, name in _SUBS_CORPORA}
    for key, name, lost in (('subs_cat_custom', 'custom', lost_custom), ('subs_cat_audio', 'audio', lost_audio)):
        if isinstance(kinds, list) and name in kinds:
            continue
        if getattr(client, 'capabilities_known', True) is False and name in asked:
            raise AobanaNoAnswer(NO_ANSWER_MESSAGE)
        served.discard(name)
        if lost is not None and isinstance(kinds, list) and _subs_ticked(cfg, key):
            lost.append('some')
    wanted = asked & served
    if not wanted:
        for lost in (lost_custom, lost_audio):
            if lost:
                lost[-1] = 'all'
        return []
    cfg = dict(cfg, **{key: name in wanted for key, name in _SUBS_CORPORA})
    wide = media = 'all' if wanted == served - {'audio'} else _subs_media_param(cfg)
    voiced = wanted & set(_VOICED_MEDIA) if bool(cfg.get('subs_require_audio', False)) else set()
    if voiced:
        media = ','.join((name for _key, name in _SUBS_CORPORA if name in voiced))
    narrowed = media != wide
    titles = _limit_titles(cfg.get('subs_folder'))
    folder = titles[0] if len(titles) == 1 else titles or ''
    strip_names = _subs_strip_names(cfg)
    book_numbers = _subs_strip_book_numbers(cfg)
    learn = {'learn': 'only'} if _subs_iplusone(cfg) else {}
    word = _READING_TERM_RE.fullmatch(query.strip()) if learn else None
    if word:
        query = word.group(1)
    if learn:
        exact = False
    asked: Dict[tuple, Any] = {}

    def search(limit, sort):
        if (limit, sort) in asked:
            return asked[limit, sort]
        rows = client.search(query, exact=exact, media=media, limit=limit, sort=sort, folder=folder, **learn)
        if learn:
            info = getattr(rows, 'learn', None)
            if not isinstance(info, dict) or info.get('unsupported') or info.get('target_known'):
                raise _NotIPlusOne('known' if isinstance(info, dict) and info.get('target_known') else 'unsupported')
        if diagnostics is not None:
            outside_of = getattr(client, 'titles_outside', None) if narrowed and titles else None
            outside = outside_of(titles, wide) if callable(outside_of) else []
            diagnostics.append({'has_results': bool(rows), 'outside_media': (outside if isinstance(outside, list) else []) if narrowed else getattr(rows, 'outside_media', []), 'global_total': getattr(rows, 'global_total', None)})
        rows = _subs_apply_tag_mode(_subs_keep_audio(_subs_keep_media(rows, cfg), cfg), strip_names)
        asked[limit, sort] = _subs_apply_book_numbers(rows, book_numbers)
        return asked[limit, sort]
    picked: List[Dict[str, Any]] = []
    seen = set()
    stages = []

    def on_note(row):
        if held is None:
            return False
        keys, texts = held
        if (row.get('media_type'), row.get('rowid')) in keys or sentence_key(render_sentence(row.get('display_line') or '', furigana=False, bold=False)) in texts:
            if held_hits is not None:
                held_hits.append(row.get('rowid'))
            return True
        return False

    def take_from(rows, mode, lo, hi, allow_used=False):
        if not allow_used:
            stages.append((rows, mode, lo, hi))
        wanted = count - len(picked)
        if wanted <= 0:
            return
        pool = [row for row in _subs_filter_by_length(rows, lo, hi) if (row.get('media_type'), row.get('rowid')) not in seen and _row_text(row) not in seen and (allow_used or used is None or ((row.get('media_type'), row.get('rowid')) not in used and _row_text(row) not in used)) and (not on_note(row))]
        for row in _subs_pick_rows(pool, mode, wanted):
            seen.update(((row.get('media_type'), row.get('rowid')), _row_text(row)))
            picked.append(row)

    def repeats_if_short():
        if used is not None and len(picked) < count:
            for rows, mode, lo, hi in list(stages):
                take_from(rows, mode, lo, hi, allow_used=True)
    mode, take, sort = _subs_search_options(cfg)
    try:
        take_from(search(take, sort), mode, min_len, max_len)
    except _NotIPlusOne as why:
        if not_iplusone is not None:
            not_iplusone.append(why.reason)
        return []
    if len(picked) >= count:
        return picked
    if mode in ('longest', 'smallest'):
        take_from(search(take, 'recommended'), mode, min_len, max_len)
        if len(picked) >= count:
            return picked
    if bool(cfg.get('subs_fallback_enabled', True)):
        fb_mode, fb_take, fb_sort, fb_min, fb_max = _subs_fallback_options(cfg)
        take_from(search(fb_take, fb_sort), fb_mode, fb_min, fb_max)
    repeats_if_short()
    if learn and (not picked) and (not_iplusone is not None) and (not any((rows for rows, *_ in stages))):
        rows = _subs_keep_audio(_subs_keep_media(client.search(query, exact=exact, media=media, limit=take, sort=sort, folder=folder), cfg), cfg)
        not_iplusone.append(('others_audio' if cfg.get('subs_require_audio') else 'others') if rows else 'none')
    if narrowed and (not picked) and (diagnostics is not None) and (not any((rows for rows, *_ in stages))):
        rows = client.search(query, exact=exact, media=wide, limit=1, sort='recommended', folder=folder)
        diagnostics.append({'has_results': bool(rows), 'outside_media': getattr(rows, 'outside_media', []), 'global_total': getattr(rows, 'global_total', None)})
    return picked

def _subs_is_manga(row: Dict[str, Any]) -> bool:
    return str(row.get('media_type') or '') == 'manga'

def _subs_context_html(client, row, before: int, after: int, furigana: bool, bold: bool, strip_names: bool) -> Optional[str]:
    got = client.context(row, before, after)
    if got is None:
        return None
    window = getattr(client, 'context_rows', None)
    if row.get('media_type') in _CLIP_MEDIA and isinstance(window, list) and (len(window) == len(got[0])):
        near = [dict(r, media_type=row.get('media_type')) for r in window]
        row['_context_rows'] = (near[:got[1]], near[got[1] + 1:])
    sentence = render_sentence(row.get('display_line') or '', furigana=furigana, bold=bold)
    tagged_sentence = tag_sentence(sentence, row.get('rowid'), row.get('media_type', 'subs'))
    return context_wrap(tagged_sentence, got[0], got[1], furigana=furigana, strip_names=strip_names and row.get('media_type') == 'subs', media=row.get('media_type', 'subs'))

class _NotSaved(Exception):
    pass

def _save_media(col, name: str, data: bytes) -> str:
    try:
        return col.media.write_data(name, data)
    except Exception as exc:
        get_logger().error('Media could not be saved: %s', exc)
        raise _NotSaved(str(exc) or type(exc).__name__) from exc

def _subs_rendered(rows, furigana: bool, bold: bool, col=None, logger=None, sounds=None) -> tuple:
    rendered = []
    titles = []
    for row in rows:
        one = row.get('_with_context')
        if not one:
            raw_sent = render_sentence(row.get('display_line') or '', furigana=furigana, bold=bold)
            one = tag_sentence(raw_sent, row.get('rowid'), row.get('media_type', 'subs')) if raw_sent else ''
        if not one:
            continue
        before, after = row.get('_context_audio') or ([], [])
        clips = list(before) + ([row['_native_audio']] if row.get('_native_audio') else []) + list(after)
        if col is not None and clips:
            for content in clips:
                tag = '[sound:%s]' % _save_media(col, _clip_file(content)[0], content)
                if sounds is None:
                    one += tag
                else:
                    sounds.append(tag)
        rendered.append(one)
        titles.append(str(row.get('title') or '').strip())
    return ('<br>'.join(rendered), '<br>'.join((t for t in titles if t)))

def _subs_write_sounds(note, field: str, sounds: List[str], replace: bool, append: bool) -> bool:
    if field not in note or not sounds:
        return False
    cur = note[field]
    if cur and (not replace) and (not append):
        return False
    html = ''.join(sounds)
    note[field] = cur + html if append and cur and (not replace) else html
    return True

def _subs_write_page_images(col, note, field: str, images: List[bytes], rowids: List[int], replace: bool, append: bool) -> bool:
    if field not in note or not images:
        return False
    cur = note[field]
    if cur and (not replace) and (not append):
        return False
    tags = []
    for content, rowid in zip(images, rowids):
        name = ensure_media_filename_safe('aobana_manga_%d%s' % (int(rowid), _image_extension_from_bytes(content)))
        tags.append('<img src="%s">' % _save_media(col, name, content))
    html = ''.join(tags)
    note[field] = cur + html if append and cur and (not replace) else html
    return True

def _subs_base_url(cfg: Dict[str, Any]) -> str:
    url = str(cfg.get('subs_base_url', '') or '').strip().rstrip('/')
    return url if own_port_url(url) else DEFAULT_BASE_URL

def _keep_port(cfg: Dict[str, Any], url: str) -> None:
    cfg['subs_base_url'] = url

    def save() -> None:
        data = _read_config()
        data['subs_base_url'] = url
        if _write_config(data):
            get_logger().info('Kept port %s as the Aobana URL' % url.rsplit(':', 1)[-1])
    on_main = getattr(getattr(mw, 'taskman', None), 'run_on_main', None)
    if callable(on_main):
        on_main(save)
    else:
        save()

def _volume(cfg: Dict[str, Any]) -> int:
    return audio_volume.step(cfg.get('audio_volume', 100))

def _subs_make_client(cfg: Dict[str, Any], logger: Any=None) -> AobanaClient:
    client = AobanaClient(base_url=_subs_base_url(cfg), project_dir=str(cfg.get('subs_project_dir', '') or '').strip(), python_exe=str(cfg.get('subs_python', 'python') or 'python').strip(), window=str(cfg.get('subs_terminal', 'hidden') or 'hidden').strip().lower(), logger=logger, on_move=lambda url: _keep_port(cfg, url))
    client.volume = _volume(cfg)
    return client
_CLIP_MEDIA = ('audio',)
_VOICED_MEDIA = ('audio',)

def _subs_with_clip(rows, cfg: Dict[str, Any]):
    if not bool(cfg.get('subs_require_audio', False)):
        return rows
    return [row for row in rows if row.get('_native_audio')]

def _clip_misses(client) -> tuple:
    no_ffmpeg = _client_count(client, 'no_ffmpeg')
    return (no_ffmpeg, _client_count(client, 'cuts_failed') - no_ffmpeg, _client_count(client, 'clips_gone'), _client_count(client, 'volume_failed'), _client_count(client, 'clips_lost'))

def _clips_missed(client, before: tuple, rows=()) -> tuple:
    now = _clip_misses(client)
    bookless = any((row.get('media_type') == 'audio' and (not row.get('audio')) for row in rows or ()))
    return tuple((n > b or (i == 2 and bookless) for i, (n, b) in enumerate(zip(now, before))))

def _clip_failed(client, before: tuple) -> bool:
    return any(_clips_missed(client, before)[3:])

def _clip_file(content: bytes, held: str='') -> tuple:
    import hashlib
    source, volume = (getattr(content, 'source', None) or content, getattr(content, 'volume', 100))
    name = getattr(content, 'name', None) or 'aobana_clip_%s.ogg' % hashlib.sha256(source).hexdigest()[:24]
    for percent in dict.fromkeys((volume,) + audio_volume.STEPS) if held else ():
        if '[sound:%s]' % audio_volume.named(name, percent) in held:
            same = content if percent == volume else audio_volume.at_volume(source, percent) or content
            return (audio_volume.named(name, percent), same)
    return (audio_volume.named(name, volume), content)

def _clip_tag(content: bytes, held: str='') -> str:
    return '[sound:%s]' % _clip_file(content, held)[0]

def _only_old_context(client, row, line: str, got) -> bool:
    windows = context_windows(line)
    if all((only_context(window, got[0]) for window in windows)):
        return True
    rows, reason = (getattr(client, 'context_rows', None), getattr(client, 'context_missing_reason', ''))
    wide = client.context(row, _SUBS_CONTEXT_CAP, _SUBS_CONTEXT_CAP)
    client.context_rows, client.context_missing_reason = (rows, reason)
    return wide is not None and all((only_context(window, wide[0]) for window in windows))

def _window_clips(client, got, media: str):
    window = getattr(client, 'context_rows', None)
    if not isinstance(window, list) or len(window) != len(got[0]):
        return None
    rows = [dict(r, media_type=media) for r in window]

    def clip(r):
        return client.native_audio(r) if r.get('audio') else None
    return ([c for c in map(clip, rows[:got[1]]) if c], clip(rows[got[1]]), [c for c in map(clip, rows[got[1] + 1:]) if c])

def _place_clips(html: str, before: List[str], own: Optional[str], after: List[str]) -> str:
    present = set(re.findall('\\[sound:[^\\]]+\\]', html))
    b = ''.join((t for t in before if t not in present))
    a = ''.join((t for t in after if t not in present))
    if own and own in present:
        return html.replace(own, b + own + a, 1)
    return html + b + (own or '') + a

def _subs_own_rows(client, cfg: Dict[str, Any], lines: List[str], titles: List[str], wants: set) -> List[Dict[str, Any]]:
    kinds = getattr(client, 'media_kinds', None)
    kinds = kinds() if callable(kinds) else None
    voiced = _subs_wanted_media(cfg) & set(_VOICED_MEDIA) & set(kinds if isinstance(kinds, list) else ())
    out = []
    for i, line in enumerate(lines):
        bare, _sounds = split_sounds(strip_context(line))
        hint = titles[i] if i < len(titles) else ''
        row = got = None
        if wants & {'source', 'image'} or 'data-rowid' in bare:
            row, _amb, got = sentence_window(client, bare, hint, 0, 0, quick=True)
        row = _own_row(client, row, got) if row is not None else None
        if 'audio' in wants and voiced and (not (row or {}).get('audio')):
            spoken, _amb = locate_sentence(client, bare, hint, audio=True, voiced_only=True, quick=True)
            if spoken is not None and spoken.get('media_type') in voiced:
                spoken = _own_row(client, spoken, client.context(spoken, 0, 0))
                if spoken.get('audio'):
                    row = dict(row or spoken, media_type=spoken['media_type'], rowid=spoken['rowid'], audio=spoken['audio'], file=spoken.get('file', ''), title=(row or {}).get('title') or spoken.get('title') or '')
        if row is None:
            continue
        if 'source' in wants and (not row.get('title')):
            found, _amb = locate_sentence(client, bare, '', custom=row['media_type'] == 'custom', audio=row['media_type'] == 'audio')
            row['title'] = (found or {}).get('title') or ''
        if 'image' in wants and _subs_is_manga(row):
            row['_page_image'] = client.page_image(int(row['rowid']))
        row['display_line'] = bare
        out.append(row)
    return out

def _own_row(client, row: Dict[str, Any], got) -> Dict[str, Any]:
    near = getattr(client, 'context_rows', None)
    if got is None or not isinstance(near, list) or len(near) != len(got[0]):
        return dict(row)
    return {**row, **{k: v for k, v in near[got[1]].items() if v not in (None, '')}, 'title': row.get('title') or '', 'media_type': row.get('media_type')}

def _subs_fetch_native_audio(client, rows, logger, context_audio=False):
    fetch = getattr(client, 'native_audio', None)
    if not callable(fetch):
        return
    for row in rows:
        before = _clip_misses(client)
        if row.get('media_type') in _CLIP_MEDIA and row.get('audio'):
            row['_native_audio'] = fetch(row)
            row['_clip_lost'] = not row['_native_audio'] and _clip_failed(client, before)
            if not row['_native_audio'] and logger:
                logger.error('Aobana native audio missing for row %s' % row.get('rowid'))
        near = row.get('_context_rows')
        if context_audio and near:
            row['_context_audio'] = tuple(([clip for clip in (fetch(r) for r in side if r.get('audio')) if clip] for side in near))
        if not row.get('audio') and (not any(row.get('_context_audio') or ())):
            row['_clip_lost'] = _clip_failed(client, before)

def _save_note(col, note) -> None:
    _add_tags(note, _UNDO.tags)
    _UNDO.pending.append(note)

def _tags_to_add() -> List[str]:
    return list(dict.fromkeys(unicodedata.normalize('NFC', str(_read_config().get('note_tags') or '')).split()))

def _lacks_tags(note, tags: List[str]) -> List[str]:
    held = {str(tag).casefold() for tag in getattr(note, 'tags', None) or []}
    return [tag for tag in tags if tag.casefold() not in held]

def _add_tags(note, tags: List[str]) -> bool:
    new = _lacks_tags(note, tags)
    if new and isinstance(getattr(note, 'tags', None), list):
        note.tags.extend(new)
        return True
    return False
_FILLED_RE = re.compile('(?:\\[sound:|\\bsrc=["\\\']?)(?:aobana_(?:book|custom)_[0-9a-f]{24}|aobana_manga_\\d|nade_\\d{10,}|ik_(?:%s)_)|<span\\b[^>]*\\bclass="[^"]*\\bsubs-sentence\\b' % '|'.join(ik.CATEGORIES), re.IGNORECASE)

def _tag_earlier(col, nids, skipped: Dict[str, Any]) -> None:
    if not _UNDO.tags:
        return
    written = {getattr(note, 'id', None) for note in _UNDO.pending + [note for note, _before in _UNDO.held]}
    for nid in nids:
        note = None if nid in written else _live_note(col, nid)
        if note is None or not _lacks_tags(note, _UNDO.tags):
            continue
        if any((_FILLED_RE.search(str(note[name] or '')) for name in note.keys())) and _add_tags(note, _UNDO.tags):
            _UNDO.pending.append(note)
            skipped['tagged'] = skipped.get('tagged', 0) + 1

def _tag_only(self, nids, skipped: Dict[str, Any]) -> None:
    with _batch_undo(self.mw):
        _tag_earlier(self.mw.col, nids, skipped)
    if skipped.get('tagged'):
        _refresh_after_batch(self.mw, self.browser)

def _values(note) -> Dict[str, str]:
    return {name: note[name] for name in note.keys()}

def _held_back(col, notes) -> List[tuple]:
    out = []
    for note in notes:
        now = _live_note(col, getattr(note, 'id', None))
        out.append((note, None if now is None or now is note else _values(now)))
    return out

def _still_ours(col, note, before):
    if before is None:
        return note
    now = _live_note(col, note.id)
    if now is None or list(now.keys()) != list(before):
        return None
    ours = {name: value for name, value in _values(note).items() if value != before[name]}
    if any((now[name] != before[name] for name in ours)):
        return None
    for name, value in ours.items():
        now[name] = value
    _add_tags(now, [str(tag) for tag in getattr(note, 'tags', None) or []])
    return now

def _write_batch(col, notes) -> None:
    try:
        _write_notes(col, notes)
        return
    except Exception as exc:
        get_logger().error('The batch could not be written: %s', exc)
    for note in notes:
        try:
            _write_notes(col, [note])
        except Exception as exc:
            _UNDO.refused.append(str(exc) or type(exc).__name__)

def _write_notes(col, notes) -> None:
    if not notes:
        return
    update_notes = getattr(col, 'update_notes', None)
    for part in [notes] if callable(update_notes) else [[note] for note in notes]:
        if _UNDO.begin is not None:
            _UNDO.begin()
        try:
            if callable(update_notes):
                update_notes(part)
            else:
                try:
                    col.update_note(part[0])
                except AttributeError:
                    part[0].flush()
        finally:
            if _UNDO.merge is not None:
                _UNDO.merge()
_UNDO = types.SimpleNamespace(begin=None, merge=None, pending=None, tags=[], held=[], refused=[], changed=0)

@contextmanager
def _batch_undo(mw):
    col = mw.col
    outer = _UNDO.pending
    _UNDO.pending = []
    _UNDO.tags = _tags_to_add()
    if outer is not None:
        try:
            yield
        finally:
            mine, _UNDO.pending = (_UNDO.pending, outer)
            _UNDO.held.extend(_held_back(col, mine))
        return
    _UNDO.held, _UNDO.refused, _UNDO.changed = ([], [], 0)
    add = getattr(col, 'add_custom_undo_entry', None)
    merge = getattr(col, 'merge_undo_entries', None)
    opened: List[Any] = []

    def begin() -> None:
        if not opened:
            opened.append(add('Aobana Reibun'))

    def merge_now() -> None:
        if opened:
            try:
                merge(opened[0])
            except Exception as exc:
                opened.clear()
                get_logger().error("The run's undo steps could not be joined: %s", exc)
    usable = callable(add) and callable(merge)
    _UNDO.begin = begin if usable else None
    _UNDO.merge = merge_now if usable else None
    try:
        yield
    finally:
        mine, _UNDO.pending = (_UNDO.pending, None)
        try:
            held = [_still_ours(col, note, before) for note, before in _UNDO.held]
            _UNDO.changed, _UNDO.held = (held.count(None), [])
            _write_batch(col, [note for note in held if note is not None] + mine)
        finally:
            _UNDO.begin = None
            _UNDO.merge = None
            if opened:
                refresh = getattr(mw, 'update_undo_actions', None)
                if callable(refresh):
                    refresh()
_KEPT_PRESS = 'The card was left as it was. '

def _clear_missing_media(note, field: str, replace: bool) -> bool:
    if replace and field and (field in note) and note[field]:
        note[field] = ''
        return True
    return False
_WINDOW_AFTER_S = 1.0
_ESTIMATE_AFTER_S = 3.0
_ESTIMATE_EVERY_S = 1.0
_TICK_MS = 250
_TOOLTIP_PERIOD_MS = 10 * 60 * 1000
_BAR_STEPS = 1000

class _Estimate:

    def __init__(self, poll=None) -> None:
        self.poll = poll
        self.reset()

    def reset(self) -> None:
        self.started = time.monotonic()
        self.remaining: Optional[float] = None
        self.answered = 0.0
        self.asking = False
        self.last_ask = 0.0
        self.fraction = 0.0
        self.token = object()

    def tick(self) -> None:
        now = time.monotonic()
        if self.poll is None or self.asking or now - self.started < _ESTIMATE_AFTER_S or (now - self.last_ask < _ESTIMATE_EVERY_S):
            return
        self.asking = True
        self.last_ask = now
        token, poll = (self.token, self.poll)

        def ask() -> None:
            try:
                remaining = poll()
            except Exception:
                remaining = None
            if self.token is not token:
                return
            if remaining is not None:
                self.remaining = float(remaining)
                self.answered = time.monotonic()
            self.asking = False
        threading.Thread(target=ask, daemon=True).start()

    def left(self) -> Optional[float]:
        if self.remaining is None:
            return None
        return max(0.0, self.remaining - (time.monotonic() - self.answered))

    def share(self) -> Optional[float]:
        left = self.left()
        if left is None:
            return None
        elapsed = time.monotonic() - self.started
        total = elapsed + left
        self.fraction = max(self.fraction, min(elapsed / total if total > 0 else 1.0, 0.99))
        return self.fraction

    def text(self) -> str:
        left = self.left()
        return ' about %d s left' % int(round(left)) if left is not None and left >= 1 else ''

class _Busy:

    def __init__(self) -> None:
        self.generation = 0
        self.reset()

    def reset(self) -> None:
        self.label = ''
        self.started = 0.0
        self.hotkey = False
        self.shown = ''
        self.still = False
        self.estimate = _Estimate()
        self.cancel = None
        self.timer = None
        self.window = None
        self.blocker = None

    @property
    def active(self) -> bool:
        return bool(self.label)
_BUSY = _Busy()

def _show_tooltip(text: str) -> None:
    try:
        from aqt.utils import tooltip
        tooltip(text, period=_TOOLTIP_PERIOD_MS, parent=mw)
    except Exception:
        pass

def _close_tooltip() -> None:
    try:
        from aqt.utils import closeTooltip
        closeTooltip()
    except Exception:
        pass

def _busy_refuse() -> bool:
    if not _BUSY.active:
        return False
    _BUSY.still = True
    if _BUSY.window is not None:
        _window_update(_busy_text(), _BUSY.estimate.share())
    else:
        _BUSY.shown = 'Still searching...'
        _show_tooltip(_BUSY.shown)
    return True

def _busy_text() -> str:
    text = 'Still searching...' if _BUSY.still else 'Searching %s...' % _BUSY.label
    return text + _BUSY.estimate.text()

def _busy_begin(label: str, hotkey: bool=True, poll=None, cancel=None) -> None:
    _BUSY.reset()
    _BUSY.generation += 1
    _BUSY.label = label
    _BUSY.started = time.monotonic()
    _BUSY.hotkey = hotkey
    _BUSY.estimate = _Estimate(poll)
    _BUSY.cancel = cancel
    if not hotkey:
        return
    _BUSY.window, _BUSY.blocker = _open_window()
    try:
        from aqt.qt import QTimer
        timer = QTimer(mw)
        qconnect(timer.timeout, _busy_tick)
        timer.start(_TICK_MS)
        _BUSY.timer = timer
    except Exception:
        _BUSY.timer = None

def _busy_end() -> None:
    timer, window, blocker, tip = (_BUSY.timer, _BUSY.window, _BUSY.blocker, _BUSY.shown)
    _BUSY.reset()
    if timer is not None:
        try:
            timer.stop()
            timer.deleteLater()
        except Exception:
            pass
    _close_window(window, blocker)
    if tip:
        _close_tooltip()

def _busy_cancel() -> None:
    if not _BUSY.active:
        return
    cancel = _BUSY.cancel
    _BUSY.generation += 1
    _busy_end()
    _call_quietly(cancel)

def _call_quietly(fn) -> None:
    if fn is None:
        return

    def run() -> None:
        try:
            fn()
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()

def _busy_tick() -> None:
    if not _BUSY.active or not _BUSY.hotkey:
        return
    try:
        if _BUSY.window is not None and _BUSY.window.wasCanceled():
            _busy_cancel()
            return
    except Exception:
        pass
    _BUSY.estimate.tick()
    if time.monotonic() - _BUSY.started >= _WINDOW_AFTER_S or _BUSY.still:
        _window_update(_busy_text(), _BUSY.estimate.share())

def _open_window():
    try:
        from aqt.qt import QApplication, QEvent, QObject, QProgressDialog, QPushButton, QWidget as _QWidget
    except Exception:
        return (None, None)
    try:
        window = QProgressDialog('Searching %s...' % _BUSY.label, 'Cancel', 0, 0, mw)
        window.setWindowTitle(MENU_NAME)
        button = window.findChild(QPushButton)
        button.setAutoDefault(False)
        button.setDefault(False)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        window.setAutoClose(False)
        window.setAutoReset(False)
        window.setMinimumDuration(24 * 3600 * 1000)
        _stop_timers(window)
        window.setMinimumWidth(320)
        window.setWindowModality(Qt.WindowModality.ApplicationModal)
        window.cancel_button = button
        qconnect(window.canceled, _busy_cancel)
        qconnect(window.rejected, _busy_cancel)
    except Exception:
        return (None, None)
    blocked = {QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.ShortcutOverride, QEvent.Type.Shortcut, QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick, QEvent.Type.Wheel, QEvent.Type.ContextMenu, QEvent.Type.InputMethod}

    class Blocker(QObject):

        def eventFilter(self, obj, event):
            try:
                if event.type() not in blocked:
                    return False
                if obj is window.windowHandle():
                    return False
                if isinstance(obj, _QWidget):
                    return obj.window() is not window
                owner = obj.parent() if hasattr(obj, 'parent') else None
                return owner is not window
            except Exception:
                return False
    blocker = Blocker()
    try:
        QApplication.instance().installEventFilter(blocker)
    except Exception:
        blocker = None
    return (window, blocker)

def _window_update(text: str, share: Optional[float]) -> None:
    window = _BUSY.window
    if window is None:
        return
    try:
        if share is None:
            window.setRange(0, 0)
        else:
            window.setRange(0, _BAR_STEPS)
            window.setValue(int(share * _BAR_STEPS))
        window.setLabelText(text)
        if not window.isVisible():
            window.show()
    except Exception:
        pass

def _close_window(window, blocker) -> None:
    if blocker is not None:
        try:
            from aqt.qt import QApplication
            QApplication.instance().removeEventFilter(blocker)
        except Exception:
            pass
    if window is not None:
        for signal in (window.canceled, window.rejected):
            try:
                signal.disconnect()
            except Exception:
                pass
        _stop_timers(window)
        try:
            window.hide()
            window.deleteLater()
        except Exception:
            pass

def _stop_timers(window) -> None:
    try:
        from aqt.qt import QTimer
        for timer in window.findChildren(QTimer):
            timer.stop()
    except Exception:
        pass

def _start_worker(run) -> None:
    threading.Thread(target=run, daemon=True, name='AobanaReibun').start()

def _in_background(fn, on_done) -> None:
    on_main = getattr(getattr(mw, 'taskman', None), 'run_on_main', None)
    if callable(on_main):

        def run() -> None:
            try:
                result, error = (fn(), None)
            except Exception as exc:
                result, error = (None, exc)
            on_main(lambda: on_done(result, error))
        _start_worker(run)
        return
    try:
        result = fn()
    except Exception as exc:
        on_done(None, exc)
        return
    on_done(result, None)

def _no_answer(exc: BaseException) -> bool:
    try:
        import requests
        kinds = (requests.Timeout, requests.ConnectionError, TimeoutError, ConnectionError)
    except Exception:
        kinds = (TimeoutError, ConnectionError)
    seen = 0
    while exc is not None and seen < 5:
        if isinstance(exc, kinds):
            return True
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return False

def _error_text(source: str, exc: BaseException) -> str:
    if isinstance(exc, NadeshikoApiError):
        if exc.rate_limited:
            return 'Nadeshiko is rate-limiting. Try again in a minute.'
        if exc.code == 'QUOTA_EXCEEDED':
            return "This month's Nadeshiko quota is spent."
        if exc.status in (401, 403):
            return 'Nadeshiko refused the API key. Check it in Settings.'
    if isinstance(exc, AobanaError):
        return str(exc)
    if _no_answer(exc):
        return '%s did not respond. Check the connection and try again.' % source
    if isinstance(exc, ImmersionKitError):
        return str(exc)
    return '%s: %s' % (source, exc)

def _hotkey_search(label: str, fetch, apply, poll=None, cancel=None, on_error=None) -> None:
    _busy_begin(label, poll=poll, cancel=cancel)
    generation = _BUSY.generation

    def done(result, error) -> None:
        if _BUSY.generation != generation:
            return
        _busy_end()
        if error is not None:
            text = _error_text(label, error)
            if on_error is not None:
                on_error(text)
            else:
                showWarning(text)
            return
        apply(result)
    _in_background(fetch, done)

def _hotkey_save(mw_, col, note) -> None:
    with _batch_undo(mw_):
        _save_note(col, note)
    if _UNDO.refused:
        raise RuntimeError(_UNDO.refused[0])

def _hotkey_note(mw_, nid):
    col = getattr(mw_, 'col', None)
    if col is None:
        return (None, None)
    try:
        return (col, col.get_note(nid))
    except Exception:
        showInfo('Nothing was updated. The note was deleted during the search.')
        return (col, None)

def _run_left_text(done_elapsed: float, count: int, total: int, since_done: float=0.0, note_left: Optional[float]=None) -> str:
    if count < 1 or count >= total or done_elapsed <= 0:
        return ''
    average = done_elapsed / count
    current = note_left if note_left is not None else max(0.0, average - since_done)
    left = current + average * (total - count - 1)
    if left < 60:
        return 'about %d s left' % max(1, int(round(left)))
    minutes = int(round(left / 60))
    if minutes < 60:
        return 'about %d min left' % minutes
    return 'about %d h %d min left' % divmod(minutes, 60)

def _batch_label(source: str, count: int, total: int, run_left: str, note_left: str) -> str:
    text = 'Searching %s... %d of %d notes' % (source, count, total)
    if run_left:
        text += ', ' + run_left
        if note_left:
            text += ' (this note: %s)' % note_left
    elif note_left:
        text += ' (this note: about %s left)' % note_left
    return text

def _run_with_progress(self, source: str, total: int, work, stop, done_count, cancel=None, poll=None) -> bool:
    from aqt.qt import QApplication, QProgressDialog
    steps = max(1, total) * _BAR_STEPS
    progress = QProgressDialog('Searching %s...' % source, 'Cancel', 0, steps, self)
    progress.setWindowTitle(MENU_NAME)
    try:
        progress.setWindowModality(Qt.WindowModality.WindowModal)
    except Exception:
        pass
    progress.setMinimumDuration(0)
    try:
        widest = _batch_label(source, total, total, 'about 99 h 59 min left', '9999 s')
        progress.setMinimumWidth(progress.fontMetrics().horizontalAdvance(widest) + 60)
    except Exception:
        pass
    progress.setValue(0)
    estimate = _Estimate(poll)
    seen = 0
    run_started = time.monotonic()
    done_at = run_started
    cancelled = False
    finished = threading.Event()
    failed: List[BaseException] = []

    def run() -> None:
        try:
            work()
        except BaseException as exc:
            failed.append(exc)
        finally:
            finished.set()
    try:
        threading.Thread(target=run, daemon=True, name='AobanaReibun batch').start()
        while not finished.is_set():
            QApplication.processEvents()
            if progress.wasCanceled():
                cancelled = True
                stop.set()
                _call_quietly(cancel)
                break
            count = min(done_count(), total)
            if count != seen:
                seen = count
                done_at = time.monotonic()
                estimate.reset()
            estimate.tick()
            share = estimate.share() if count < total else None
            progress.setValue(min(steps - 1, int((count + (share or 0.0)) * _BAR_STEPS)))
            left = estimate.left()
            note_left = '%d s' % int(round(left)) if left is not None and left >= 1 else ''
            now = time.monotonic()
            run_left = _run_left_text(done_at - run_started, count, total, now - done_at, left)
            progress.setLabelText(_batch_label(source, count, total, run_left, note_left))
            time.sleep(0.05)
        if not cancelled and failed:
            raise failed[0]
    finally:
        progress.setValue(steps)
        progress.close()
    return cancelled

class _Kept:

    def __init__(self, stop, keep_after_stop=lambda: False) -> None:
        self._stop = stop
        self._keep_after_stop = keep_after_stop
        self._lock = threading.Lock()
        self._items: List[Any] = []

    def add(self, item) -> bool:
        with self._lock:
            if self._stop.is_set() and (not self._keep_after_stop()):
                return False
            self._items.append(item)
            return True

    def __len__(self) -> int:
        return len(self._items)

    def snapshot(self) -> List[Any]:
        with self._lock:
            return list(self._items)

def _refresh_after_batch(mw, browser=None) -> None:
    try:
        ed = getattr(browser, 'editor', None) if browser is not None else None
        if ed is not None and getattr(ed, 'note', None) is not None:
            reload_fn = getattr(ed, 'loadNoteKeepingFocus', None) or getattr(ed, 'loadNote', None)
            if callable(reload_fn):
                reload_fn()
    except Exception:
        pass
    try:
        mw.reset()
    except Exception:
        pass

def _batch_report(chain, msg: str, missed=(), cancelled: bool=False, show=None, parent=None) -> None:
    if chain is None:
        (show or (lambda text: _subs_show_summary(text, parent)))(msg)
        return
    chain.update(msg=msg, missed=list(missed), cancelled=bool(cancelled))

def _run_chain(self, chain: List[str], nids, query_field, target_field, replace) -> None:
    runners = {_PROVIDER_NADESHIKO: lambda ids, out: _run_nadeshiko_batch(self, ids, query_field, target_field, replace, chain=out), _PROVIDER_SUBS: lambda ids, out: _run_subs_batch(self, ids, query_field, replace, chain=out), _PROVIDER_IMMERSIONKIT: lambda ids, out: _run_immersionkit_batch(self, ids, query_field, replace, chain=out)}
    pending = list(nids)
    parts: List[str] = []
    try:
        with _batch_undo(self.mw):
            for i, name in enumerate(chain):
                if not pending:
                    break
                out: Dict[str, Any] = {'msg': '', 'missed': [], 'cancelled': False}
                if i:
                    out['reading_field'] = _own_reading_field(self, name)
                runners[name](pending, out)
                head = name if i == 0 else 'Then %s, for %d note%s with no result yet' % (name, len(pending), '' if len(pending) == 1 else 's')
                parts.append(head + '\n' + out['msg'])
                if out['cancelled']:
                    break
                pending = out['missed']
    finally:
        _refresh_after_batch(self.mw, self.browser)
    if pending and (not out['cancelled']) and (len(parts) == len(chain)):
        parts.append('Nothing found in any source: %d' % len(pending))
    if _UNDO.changed:
        parts.append('Not updated after all, changed or deleted during the run: %d' % _UNDO.changed)
    if _UNDO.refused:
        parts.append('%s %d\n%s' % (_NOT_WRITTEN_LINE, len(_UNDO.refused), _UNDO.refused[0]))
    _subs_show_summary('\n\n'.join(parts), self)

def _subs_show_summary(msg: str, parent=None) -> None:
    try:
        from aqt.qt import QMessageBox, Qt
        box = QMessageBox(parent or mw)
        box.setWindowTitle(MENU_NAME)
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(msg)
        box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        box.raise_()
        box.activateWindow()
        box.exec()
    except Exception:
        showInfo(msg)

def _collect_field_names(self, nids: List[int]) -> List[str]:
    col = self.mw.col
    seen: Dict[str, None] = {}
    for nid in (nids or [])[:1000]:
        try:
            note = col.get_note(nid)
            try:
                for name in list(note.keys()):
                    if isinstance(name, str) and name and (name not in seen):
                        seen[name] = None
            except Exception:
                try:
                    model = note.note_type()
                    for fld in (model or {}).get('flds', []):
                        name = fld.get('name')
                        if isinstance(name, str) and name and (name not in seen):
                            seen[name] = None
                except Exception:
                    pass
        except Exception:
            continue
    return list(seen.keys())

def _refresh_field_dropdowns(self) -> None:
    col = self.mw.col
    if getattr(self, 'nids', None) is not None:
        nids = list(self.nids)
    elif self.mode == 'browser' and self.browser is not None:
        nids = get_selected_note_ids(self.browser)
    else:
        deck_name = self.deck_combo.currentText() if hasattr(self, 'deck_combo') else ''
        nids = get_deck_note_ids(col, deck_name)
    self._note_types = _note_type_ids(col, nids)
    fields = _collect_field_names(self, nids) if nids else []
    if not fields:
        fields = ['Front', 'Back', 'Expression', 'Picture']

    def _setting_first(key: str, preferred: List[str]) -> List[str]:
        chosen = str(self.cfg.get(key, '') or '').strip()
        return [chosen] + preferred if chosen else preferred

    def _pick_default(candidates: List[str], preferred: List[str]) -> int:
        for pref in preferred:
            if pref in candidates:
                return candidates.index(pref)
        return 0
    self.query_field.blockSignals(True)
    self.target_field.blockSignals(True)
    self.nade_image_field.blockSignals(True)
    self.nade_audio_field.blockSignals(True)
    self.nade_sentence_field.blockSignals(True)
    self.nade_translation_field.blockSignals(True)
    self.query_field.clear()
    self.target_field.clear()
    self.nade_image_field.clear()
    self.nade_audio_field.clear()
    self.nade_sentence_field.clear()
    self.nade_translation_field.clear()
    self.query_field.addItems(fields)
    self.target_field.addItems(fields)
    self.nade_image_field.addItem(_NO_FIELD)
    self.nade_image_field.addItems(fields)
    self.nade_audio_field.addItem(_NO_FIELD)
    self.nade_audio_field.addItems(fields)
    self.nade_sentence_field.addItems(fields)
    self.nade_translation_field.addItem(_NO_FIELD)
    self.nade_translation_field.addItems(fields)
    self.query_field.setCurrentIndex(_pick_default(fields, ['Front', 'Expression', 'Word', 'Term']))
    self.target_field.setCurrentIndex(_pick_default(fields, ['Picture', 'Image', 'Images', 'Back']))
    for combo, key, guesses in ((self.nade_image_field, 'nadeshiko_image_field', ['Image1', 'Picture', 'Image', 'Images']), (self.nade_audio_field, 'nadeshiko_audio_field', ['Audio1', 'Audio', 'Sound', '音声'])):
        guess = next((f for f in _setting_first(key, guesses) if f in fields), '')
        combo.setCurrentIndex(combo.findText(guess) if guess else 0)
    self.nade_sentence_field.setCurrentIndex(_pick_default(fields, _setting_first('nadeshiko_sentence_field', ['Sentence1', 'Sentence', 'Text', 'Front', 'Expression'])))
    self.query_field.blockSignals(False)
    self.target_field.blockSignals(False)
    self.nade_image_field.blockSignals(False)
    self.nade_audio_field.blockSignals(False)
    cfg_translation = str(self.cfg.get('nadeshiko_sentence_en_field', '') or '').strip()
    self.nade_translation_field.setCurrentIndex(self.nade_translation_field.findText(cfg_translation) if cfg_translation in fields else 0)
    self.nade_sentence_field.blockSignals(False)
    self.nade_translation_field.blockSignals(False)
    self.subs_sentence_field.blockSignals(True)
    self.subs_source_field.blockSignals(True)
    self.subs_image_field.blockSignals(True)
    self.subs_sentence_field.clear()
    self.subs_source_field.clear()
    self.subs_image_field.clear()
    self.subs_sentence_field.addItems(fields)
    self.subs_source_field.addItem(_NO_FIELD)
    self.subs_source_field.addItems(fields)
    self.subs_image_field.addItem(_NO_FIELD)
    self.subs_image_field.addItems(fields)
    if hasattr(self, 'subs_audio_field'):
        self.subs_audio_field.blockSignals(True)
        self.subs_audio_field.clear()
        self.subs_audio_field.addItem(_NO_FIELD)
        self.subs_audio_field.addItems(fields)
    self.subs_sentence_field.setCurrentIndex(_pick_default(fields, _setting_first('subs_sentence_field', ['Sentence1', 'Sentence', 'Text', 'Front', 'Expression'])))
    optional = [(self.subs_source_field, 'subs_source_field'), (self.subs_image_field, 'subs_image_field')]
    if hasattr(self, 'subs_audio_field'):
        optional.append((self.subs_audio_field, 'subs_audio_field'))
    if hasattr(self, 'subs_reading_field'):
        self.subs_reading_field.blockSignals(True)
        self.subs_reading_field.clear()
        self.subs_reading_field.addItem(_NO_FIELD)
        self.subs_reading_field.addItems(fields)
        optional.append((self.subs_reading_field, 'subs_reading_field'))
    for combo, key in optional:
        chosen = str(self.cfg.get(key, '') or '').strip()
        combo.setCurrentIndex(combo.findText(chosen) if chosen in fields else 0)
    if hasattr(self, 'subs_reading_field'):
        self.subs_reading_field.blockSignals(False)
    self.subs_sentence_field.blockSignals(False)
    self.subs_source_field.blockSignals(False)
    self.subs_image_field.blockSignals(False)
    if hasattr(self, 'subs_audio_field'):
        self.subs_audio_field.blockSignals(False)
    ik_guess = {'sentence_field': ['Sentence1', 'Sentence', 'Text', 'Front', 'Expression'], 'image_field': ['Image1', 'Picture', 'Image', 'Images'], 'audio_field': ['Audio1', 'Audio', 'Sound', '音声']}
    for name, combo in self._ik_field_combos():
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(_NO_FIELD)
        combo.addItems(fields)
        chosen = str(self.cfg.get('immersionkit_' + name, '') or '').strip()
        if chosen in fields:
            combo.setCurrentIndex(combo.findText(chosen))
        else:
            guess = [f for f in ik_guess.get(name, []) if f in fields]
            combo.setCurrentIndex(combo.findText(guess[0]) if guess else 0)
        combo.blockSignals(False)

def _toggle_provider_fields(self) -> None:
    name = _selected_provider(self)
    is_subs = name == _PROVIDER_SUBS
    try:
        current = _PROVIDERS.index(name)
        for i in range(self.provider_pages.count()):
            pol = QSizePolicy.Policy.Preferred if i == current else QSizePolicy.Policy.Ignored
            self.provider_pages.widget(i).setSizePolicy(pol, pol)
        self.provider_pages.setCurrentIndex(current)
        if is_subs:
            self._subs_opts.addWidget(self.exact_chk, 3, 0)
        elif name == _PROVIDER_IMMERSIONKIT:
            self._ik_opts.addWidget(self.exact_chk, 2, 0)
        else:
            self._nade_opts.addWidget(self.exact_chk, 1, 0)
        self.exact_chk.show()
        self.fill_context.setVisible(is_subs)
        if not is_subs and self.fill_context.isChecked():
            self.fill_skip.setChecked(True)
        if self.provider_tabs.currentIndex() != current:
            self.provider_tabs.setCurrentIndex(current)
        self.adjustSize()
        self._lock_exact()
    except Exception:
        pass

def _fill_mode(self) -> str:
    if self.fill_replace.isChecked():
        return 'replace'
    if self.fill_append.isChecked():
        return 'append'
    if getattr(self, 'fill_context', None) is not None and self.fill_context.isChecked():
        return 'context'
    return 'skip'

def _nothing_to_fill(note, fields, fill_mode: str) -> Optional[str]:
    present = [f for f in fields if f and f in note]
    if not present:
        return 'no_fields'
    if fill_mode == 'skip' and (not any((is_blank(note[f]) for f in present))):
        return 'filled'
    return None

def _empty_blanks(note, fields) -> None:
    for field in fields:
        if field and field in note and note[field] and is_blank(note[field]):
            note[field] = ''

def _own_lines(note, sent_field: str, fill_mode: str) -> List[str]:
    if fill_mode != 'skip' or not sent_field or sent_field not in note:
        return []
    return [line for line in split_field_lines(note[sent_field]) if field_plain(strip_context(line))]

def _count_left(note, own, fields, skipped: Dict[str, Any]) -> None:
    if own and any((f and f in note and is_blank(note[f]) for f in fields)):
        skipped['own_left'] = skipped.get('own_left', 0) + 1

def _same_text(html: str) -> str:
    return re.sub('\\s+', '', unicodedata.normalize('NFKC', field_plain(strip_context(html))))

def _own_query(line: str) -> str:
    return re.sub('\\s+', ' ', field_plain(strip_context(line)))

def _lacks(note, fields, skipped: Dict[str, Any]) -> bool:
    gone = [f for f in dict.fromkeys(fields) if f and f not in note]
    if not gone:
        return False
    skipped['missing'] = skipped.get('missing', 0) + 1
    names = skipped.setdefault('lacking', [])
    names.extend((f for f in gone if f not in names))
    return True

def _run_reading_field(self, chain=None) -> str:
    if chain and 'reading_field' in chain:
        return chain['reading_field']
    combo = getattr(self, 'subs_reading_field', None)
    return _field_or_blank(combo.currentText()) if combo is not None else ''

def _own_reading_field(self, provider: str) -> str:
    held = (getattr(self, '_held_fields', None) or {}).get(provider) or {}
    if 'reading_field' in held:
        return held['reading_field']
    block = (_read_last_settings() or {}).get(_PROVIDER_BLOCK.get(provider, ''))
    if isinstance(block, dict):
        block = _typed_fields(block, getattr(self, '_note_types', None) or [])
    if isinstance(block, dict) and 'reading_field' in block:
        return str(block.get('reading_field') or '')
    return _field_or_blank(str((getattr(self, 'cfg', None) or {}).get('subs_reading_field') or '').strip())

def _note_reading(note, reading_field: str, query_field: str) -> str:
    if not reading_field or reading_field == query_field:
        return ''
    return get_field_value(note, reading_field)

def _miss_reason(misses: List[str]) -> Optional[str]:
    for why in ('no_media', 'no_image', 'reading'):
        if why in misses:
            return why
    return None
_NO_READING_LINE = 'No sentence with the word in that reading'
_BAD_READING_LINE = 'Skipped, the Reading field could not be read (write the reading in kana, e.g. たべる)'
_BAD_READING_PRESS = 'The Reading field could not be read. Write the reading in kana, e.g. たべる.'
_NO_READING_PRESS = 'No %s sentence with the word read %s.'
_OWN_LEFT_LINE = 'Left empty, nothing found for the sentence already on the note'
_TAGGED_LINE = 'Tagged, filled by an earlier run'
_NOT_SAVED_LINE = 'Left as they were, Anki could not save the new image or audio:'
_NOT_WRITTEN_LINE = 'Not updated, an error on the note:'
_CHANGED_LINE = 'Left as they were, changed during the run:'
_KEPT_LINE = 'Left as they were, the new image or audio could not be added:'
_REQ_LOST_LINE = 'Left as they were, the image or audio could not be downloaded (%s is on):'
_CONTEXT_OWN_LINE = 'Left as it was, the context around the sentence holds text Aobana does not have there:'

@contextmanager
def _one_note(skipped: Dict[str, Any], logger, q: str):
    try:
        yield
    except _NotSaved as exc:
        skipped.setdefault('unsaved', []).append(str(exc))
    except Exception as exc:
        logger.error(f"The note of '{q}' was not updated: {exc}")
        skipped.setdefault('bad', []).append(str(exc) or type(exc).__name__)

def _refused(skipped: Dict[str, Any]) -> int:
    if _UNDO.pending is not None:
        return 0
    skipped.setdefault('bad', []).extend(_UNDO.refused)
    return len(_UNDO.refused)

def _skipped_lines(skipped: Dict[str, Any], deleted: int=0, unwritten: int=0) -> str:
    msg = _skip_lines(skipped['filled'], skipped['no_fields'], deleted, unwritten, skipped['reading'], skipped.get('missing', 0), skipped.get('lacking', ()))
    if skipped.get('own_left'):
        msg += f"\n{_OWN_LEFT_LINE}: {skipped['own_left']}"
    if skipped.get('tagged'):
        msg += f"\n{_TAGGED_LINE}: {skipped['tagged']}"
    if skipped.get('changed'):
        msg += f"\n{_CHANGED_LINE} {skipped['changed']}"
    if skipped.get('kept'):
        msg += f"\n{_KEPT_LINE} {skipped['kept']}"
    for line, key in ((_NOT_SAVED_LINE, 'unsaved'), (_NOT_WRITTEN_LINE, 'bad')):
        if skipped.get(key):
            msg += f'\n{line} {len(skipped[key])}\n{skipped[key][0]}'
    return msg

def _skip_lines(filled: int, no_fields: int, deleted: int, unwritten: int, bad_reading: int=0, missing: int=0, lacking=()) -> str:
    msg = ''
    if filled:
        msg += f'\nSkipped, already filled (no search sent): {filled}'
    if missing:
        names = list(lacking)
        named = ' or '.join(names) if len(names) < 3 else ', '.join(names[:-1]) + ' or ' + names[-1]
        msg += f'\nSkipped, the note type has no {named} field: {missing}'
    if no_fields:
        msg += f'\nSkipped, the note type has none of the fields: {no_fields}'
    if bad_reading:
        msg += f'\n{_BAD_READING_LINE}: {bad_reading}'
    if unwritten:
        msg += f'\nFound, but nothing to write: {unwritten}'
    if deleted:
        msg += f'\nDeleted during the run: {deleted}'
    return msg

def _live_note(col, nid):
    try:
        return col.get_note(nid)
    except Exception:
        return None

def _selected_provider(self) -> str:
    try:
        name = str(self.provider_combo.currentText()).strip()
    except Exception:
        return _PROVIDER_NADESHIKO
    return name if name in _PROVIDERS else _PROVIDER_NADESHIKO

def _run_nadeshiko_batch(self, nids, query_field, target_field, replace, chain=None):
    from aqt.utils import showInfo
    import concurrent.futures
    col = self.mw.col
    empty_queries = 0
    nade_no_result = 0
    nade_no_media = 0
    nade_no_reading = 0
    nade_media_errors = 0
    volume, volume_failed = (_volume(self.cfg), 0)
    nade_errors = 0
    first_error = ''
    updated = 0
    media = self.mw.col.media
    min_len = int(self.cfg.get('nadeshiko_min_length', 27))
    max_len = int(self.cfg.get('nadeshiko_max_length', 0)) or None
    _exact_search = bool(self.exact_chk.isChecked()) if hasattr(self, 'exact_chk') else False
    _append_mode = bool(self.append_chk.isChecked()) if hasattr(self, 'append_chk') else False
    reading_field = _run_reading_field(self, chain)
    if hasattr(self, 'nade_cat_anime'):
        self.cfg['nadeshiko_cat_anime'] = self.nade_cat_anime.isChecked()
        self.cfg['nadeshiko_cat_live'] = self.nade_cat_live.isChecked()
        self.cfg['nadeshiko_cat_yt'] = self.nade_cat_yt.isChecked()
        if hasattr(self, 'nade_cat_audio'):
            self.cfg['nadeshiko_cat_audiobook'] = self.nade_cat_audio.isChecked()
        self.cfg['nadeshiko_require_media'] = self.nade_req_media.isChecked()
        self.cfg['nadeshiko_bold'] = self.nade_bold.isChecked()
        self.cfg['nadeshiko_furigana'] = self.nade_furigana.isChecked()
        if hasattr(self, 'nade_bold_tail'):
            self.cfg['nadeshiko_bold_tail'] = self.nade_bold_tail.isChecked()
    key = str(self.cfg.get('nadeshiko_api_key', '')).strip()
    base_url = str(self.cfg.get('nadeshiko_base_url', 'https://api.nadeshiko.co/v1')).strip() or 'https://api.nadeshiko.co/v1'
    img_field = _field_or_blank(self.nade_image_field.currentText()) if hasattr(self, 'nade_image_field') else target_field
    aud_field = _field_or_blank(self.nade_audio_field.currentText()) if hasattr(self, 'nade_audio_field') else target_field
    sent_field = self.nade_sentence_field.currentText().strip() if hasattr(self, 'nade_sentence_field') else query_field
    trans_field = _field_or_blank(self.nade_translation_field.currentText()) if hasattr(self, 'nade_translation_field') else ''
    trans_lang = _nade_translation_lang(self.cfg)
    lang = 'jp'
    fill_mode = 'replace' if replace else 'append' if _append_mode else 'skip'
    skipped = {'filled': 0, 'no_fields': 0, 'reading': 0}
    own: Dict[int, List[str]] = {}
    deleted = unwritten = 0
    tasks = []
    for nid in nids:
        note = _live_note(col, nid)
        if note is None:
            deleted += 1
            continue
        if _lacks(note, (query_field, reading_field, sent_field, img_field, aud_field, trans_field), skipped):
            continue
        q = get_field_value(note, query_field)
        if not q or (not card_word(q)[0] and (not _own_lines(note, sent_field, fill_mode))):
            empty_queries += 1
            continue
        why = _nothing_to_fill(note, (sent_field, img_field, aud_field, trans_field), fill_mode)
        if why:
            skipped[why] += 1
            continue
        own[nid] = _own_lines(note, sent_field, fill_mode)
        if own[nid]:
            tasks.append((nid, q, q, None, ''))
            continue
        held = None
        if _append_mode and sent_field in note and (not is_blank(note[sent_field])):
            held = {field_plain(strip_context(line)) for line in split_field_lines(note[sent_field])}
        reading_html = _note_reading(note, reading_field, query_field)
        if reading_unreadable(reading_html, q):
            skipped['reading'] += 1
            continue
        word, reading = card_word(q, reading_html)
        tasks.append((nid, q, word, held, reading))
    if not tasks:
        if empty_queries:
            self.logger.info(f"Skipped {empty_queries} {('note with an empty query field' if empty_queries == 1 else 'notes with empty query fields')}.")
        _tag_only(self, nids, skipped)
        _batch_report(chain, f'Updated 0 notes.\nSkipped empty: {empty_queries}' + _skipped_lines(skipped, deleted), parent=self)
        return
    stop = threading.Event()
    fatal_error: List[str] = []
    reset_quota()
    require_media = bool(self.cfg.get('nadeshiko_require_media', False))
    req_lost = 0
    download_errors = []

    def fetch_nade(task):
        nid, q, q_text, held, reading = task
        if stop.is_set():
            return None
        client = NadeshikoApiClient(key, base_url=base_url, stop=stop)
        try:
            misses: List[str] = []
            if own[nid]:
                segment = next(filter(None, (_nadeshiko_own_segment(client, line, lang) for line in own[nid])), None)
            else:
                segment = _nadeshiko_fetch_segment(client, self.cfg, q_text, _exact_search, min_len, max_len, lang, misses=misses, held=held, reading=reading)
            if not segment:
                return (nid, q, False, _miss_reason(misses), None, None, None, None)
            text = _nade_format_sentence(segment, lang, bold=bool(self.cfg.get('nadeshiko_bold', True)), furigana=bool(self.cfg.get('nadeshiko_furigana', False)), query=q_text, tail=bool(self.cfg.get('nadeshiko_bold_tail', True)))
            urls = segment.get('urls') or {}
            img_url = str(urls.get('imageUrl', '') or '').strip()
            aud_url = str(urls.get('audioUrl', '') or '').strip()

            def download(url):
                if not url:
                    return None
                try:
                    return client.download(url)
                except NadeshikoCancelled:
                    raise
                except Exception as exc:
                    download_errors.append((nid, str(exc)))
                    return None
            img_bytes = download(img_url) if img_field else None
            aud_bytes = download(aud_url) if aud_field else None
            return (nid, q, True, segment, text, img_bytes, aud_bytes, None)
        except NadeshikoCancelled:
            return None
        except NadeshikoApiError as e:
            if e.fatal and (not stop.is_set()):
                fatal_error.append('Nadeshiko is rate-limiting; what was found is kept. Wait a minute and run again.' if e.rate_limited else str(e))
                stop.set()
            return (nid, q, False, None, None, None, None, str(e))
        except Exception as e:
            return (nid, q, False, None, None, None, None, str(e))
    kept = _Kept(stop, keep_after_stop=lambda: bool(fatal_error))

    def work():
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
            futures = [executor.submit(fetch_nade, t) for t in tasks]
            for future in concurrent.futures.as_completed(futures):
                res = future.result()
                if res is not None:
                    kept.add(res)
    cancelled = _run_with_progress(self, 'Nadeshiko', len(tasks), work, stop, lambda: len(kept))
    results = kept.snapshot()
    not_searched = len(tasks) - len(results)
    failed = {nid for nid, _error in download_errors}
    lost = failed if require_media else set()
    nade_media_errors += sum((1 for nid, _error in download_errors if nid not in lost))
    found = {r[0] for r in results}
    missed = [] if cancelled else [t[0] for t in tasks if t[0] not in found]
    with _batch_undo(self.mw):
        for res in results:
            nid, q, success, segment, text, img_bytes, aud_bytes, err = res
            if err:
                self.logger.error(f"Nadeshiko batch error for '{q}': {err}")
                nade_errors += 1
                first_error = first_error or err
                missed.append(nid)
                continue
            if not success:
                missed.append(nid)
                if own[nid]:
                    skipped['own_left'] = skipped.get('own_left', 0) + 1
                elif segment == 'no_media':
                    nade_no_media += 1
                elif segment == 'reading':
                    nade_no_reading += 1
                else:
                    nade_no_result += 1
                continue
            if nid in lost:
                req_lost += 1
                missed.append(nid)
                continue
            if replace and nid in failed:
                skipped['kept'] = skipped.get('kept', 0) + 1
                missed.append(nid)
                continue
            with _one_note(skipped, self.logger, q):
                note = _live_note(col, nid)
                if note is None:
                    deleted += 1
                    continue
                if _lacks(note, (sent_field, img_field, aud_field, trans_field), skipped):
                    continue
                _empty_blanks(note, (sent_field, img_field, aud_field, trans_field))

                def save(name, data):
                    nonlocal nade_media_errors
                    try:
                        return _save_media(col, ensure_media_filename_safe(name), data)
                    except _NotSaved:
                        if replace or require_media:
                            raise
                        nade_media_errors += 1
                        return None
                note_changed = False
                if aud_bytes and (replace or _append_mode or (not note[aud_field])):
                    aud_bytes = audio_volume.at_volume(aud_bytes, volume)
                    volume_failed += aud_bytes is None
                    if aud_bytes is None and (replace or require_media):
                        skipped['kept'] = skipped.get('kept', 0) + 1
                        missed.append(nid)
                        continue
                img_name = save('nade_%s%s' % (nid, _image_extension_from_bytes(img_bytes)), img_bytes) if img_bytes else None
                aud_name = save(audio_volume.named(f'nade_{nid}.mp3', volume), aud_bytes) if aud_bytes else None
                if not img_bytes:
                    note_changed = _clear_missing_media(note, img_field, replace) or note_changed
                if not aud_bytes:
                    note_changed = _clear_missing_media(note, aud_field, replace) or note_changed
                changed_sentence = False
                if sent_field in note:
                    if replace:
                        note[sent_field] = _postprocess_sentence(text)
                        changed_sentence = True
                    elif _append_mode and note[sent_field]:
                        note[sent_field] = note[sent_field] + '<br>' + _postprocess_sentence(text)
                        changed_sentence = True
                    elif not note[sent_field]:
                        note[sent_field] = _postprocess_sentence(text)
                        changed_sentence = True
                translation = _nade_translation(segment, trans_lang)
                if trans_field and trans_field != sent_field and (trans_field in note) and translation:
                    if replace or not note[trans_field]:
                        note[trans_field] = translation
                        changed_sentence = True
                    elif _append_mode:
                        note[trans_field] = note[trans_field] + '<br>' + translation
                        changed_sentence = True
                if img_name:
                    if _append_mode and note[img_field] and (not replace):
                        note[img_field] += f'<img src="{img_name}">'
                        note_changed = True
                    elif add_image_to_note(note, img_field, img_name, replace=replace):
                        note_changed = True
                if aud_name:
                    if _append_mode and note[aud_field] and (not replace):
                        note[aud_field] += f'[sound:{aud_name}]'
                        note_changed = True
                    elif add_audio_to_note(note, aud_field, aud_name, replace=replace):
                        note_changed = True
                _count_left(note, own[nid], (img_field, aud_field), skipped)
                if changed_sentence or note_changed:
                    _save_note(col, note)
                    updated += 1
                elif own[nid]:
                    missed.append(nid)
                else:
                    unwritten += 1
        if not cancelled:
            _tag_earlier(col, nids, skipped)
    updated -= _refused(skipped)
    msg = f"Updated {updated} note{('s' if updated != 1 else '')}."
    if empty_queries:
        msg += f'\nSkipped empty: {empty_queries}'
    msg += _skipped_lines(skipped, deleted, unwritten)
    if nade_no_result > 0:
        msg += f'\nNo results: {nade_no_result}'
    if nade_no_reading > 0:
        msg += f'\n{_NO_READING_LINE}: {nade_no_reading}'
    if nade_no_media > 0:
        msg += f'\nNo sentence with image and audio (Req. Image & Audio is on): {nade_no_media}'
    if req_lost > 0:
        msg += f"\n{_REQ_LOST_LINE % 'Req. Image & Audio'} {req_lost}"
    if nade_media_errors > 0:
        msg += f'\nMedia download or save errors: {nade_media_errors}'
    if volume_failed > 0:
        msg += f'\n{_VOLUME_FAILED} {volume_failed}'
    if nade_errors > 0:
        msg += f'\nNadeshiko errors: {nade_errors}\n{(fatal_error[0] if fatal_error else first_error)}'
    if not_searched and (cancelled or fatal_error):
        msg += f"\nNot searched ({('canceled' if cancelled and (not fatal_error) else 'stopped')}): {not_searched}"
    msg += _nade_quota_line(last_quota())
    self.logger.info(f'Nadeshiko batch: updated={updated} empty={empty_queries} no_result={nade_no_result} no_media={nade_no_media} media_errors={nade_media_errors} errors={nade_errors}')
    _refresh_after_batch(self.mw, self.browser)
    _batch_report(chain, msg, missed, cancelled, parent=self)

def _run_subs_batch(self, nids, query_field, replace, chain=None):
    from aqt.utils import showInfo
    col = self.mw.col
    empty_queries = 0
    no_result = 0
    updated = 0
    errors = 0
    first_error = ''
    media_errors = 0
    context_own = 0
    busy = 0
    no_answer = 0
    try:
        min_len = int(self.cfg.get('subs_min_length', 6))
    except Exception:
        min_len = 6
    try:
        max_len = int(self.cfg.get('subs_max_length', 0)) or None
    except Exception:
        max_len = None
    _exact_search = bool(self.exact_chk.isChecked()) if hasattr(self, 'exact_chk') else False
    _append_mode = bool(self.append_chk.isChecked()) if hasattr(self, 'append_chk') else False
    if hasattr(self, 'subs_cat_subs'):
        self.cfg['subs_cat_subs'] = self.subs_cat_subs.isChecked()
        self.cfg['subs_cat_epub'] = self.subs_cat_epub.isChecked()
        self.cfg['subs_cat_manga'] = self.subs_cat_manga.isChecked()
        self.cfg['subs_cat_custom'] = self.subs_cat_custom.isChecked()
    if hasattr(self, 'subs_cat_audio'):
        self.cfg['subs_cat_audio'] = self.subs_cat_audio.isChecked()
    if hasattr(self, 'subs_req_audio'):
        self.cfg['subs_require_audio'] = self.subs_req_audio.isChecked()
    if hasattr(self, 'subs_iplusone_chk'):
        self.cfg['subs_iplusone'] = self.subs_iplusone_chk.isChecked()
    if hasattr(self, 'subs_ctx_audio'):
        self.cfg['subs_context_audio'] = self.subs_ctx_audio.isChecked()
    if hasattr(self, 'subs_strip_names'):
        self.cfg['subs_strip_names'] = self.subs_strip_names.isChecked()
    if hasattr(self, 'subs_strip_book_numbers'):
        self.cfg['subs_strip_book_numbers'] = self.subs_strip_book_numbers.isChecked()
    if hasattr(self, 'subs_multi'):
        self.cfg['subs_multi_count'] = int(self.subs_multi.value())
    multi_count = _subs_multi_count(self.cfg)
    furigana = bool(self.subs_furigana.isChecked()) if hasattr(self, 'subs_furigana') else True
    bold = bool(self.subs_bold.isChecked()) if hasattr(self, 'subs_bold') else True
    sent_field = self.subs_sentence_field.currentText().strip()
    source_field = self.subs_source_field.currentText().strip()
    if source_field == _NO_FIELD:
        source_field = ''
    image_field = _field_or_blank(self.subs_image_field.currentText()) if hasattr(self, 'subs_image_field') else ''
    audio_field = _field_or_blank(self.subs_audio_field.currentText()) if hasattr(self, 'subs_audio_field') else ''
    if audio_field in (sent_field, source_field, image_field):
        audio_field = ''
    reading_field = _run_reading_field(self, chain)
    images_added = 0
    images_missing = 0
    fill_mode = _fill_mode(self)
    add_context = fill_mode == 'context' or (bool(self.subs_context_chk.isChecked()) if hasattr(self, 'subs_context_chk') else False)
    context_audio = add_context and bool(self.cfg.get('subs_context_audio', True))
    strip_names = _subs_strip_names(self.cfg)
    ctx_before = int(self.subs_context_before.value()) if hasattr(self, 'subs_context_before') else 2
    ctx_after = int(self.subs_context_after.value()) if hasattr(self, 'subs_context_after') else 1
    no_repeats = bool(self.subs_no_repeats.isChecked()) if hasattr(self, 'subs_no_repeats') else False
    used = set() if no_repeats else None
    repeats = 0
    context_missing = 0
    context_outside_window = 0
    search_diagnostics = []
    context_added = 0
    not_found = 0
    ambiguous = 0
    nothing_new = set()
    require_audio = bool(self.cfg.get('subs_require_audio', False))
    no_audio = 0
    iplusone = _subs_iplusone(self.cfg)
    not_iplusone: Dict[int, str] = {}
    no_iplusone = 0
    no_reading = lost_custom = lost_audio = 0
    clips_missed = [0] * len(_CLIP_LINES)
    skipped = {'filled': 0, 'no_fields': 0, 'reading': 0}
    own: Dict[int, tuple] = {}
    as_read: Dict[int, tuple] = {}
    deleted = unwritten = 0
    tasks = []
    for nid in nids:
        note = _live_note(col, nid)
        if note is None:
            deleted += 1
            continue
        if _lacks(note, (sent_field, source_field, image_field, audio_field), skipped):
            continue
        if fill_mode == 'context' and (not is_blank(note[sent_field])):
            as_read[nid] = (note[sent_field], note[audio_field] if audio_field else None)
            hints = split_field_lines(note[source_field]) if source_field else []
            audio_now = note[audio_field] if audio_field else None
            tasks.append((nid, '', '', (split_field_lines(note[sent_field]), hints, audio_now), None))
            continue
        if _lacks(note, (query_field, reading_field), skipped):
            continue
        q = get_field_value(note, query_field)
        if not q or (not card_word(q)[0] and (not _own_lines(note, sent_field, fill_mode))):
            empty_queries += 1
            continue
        why = _nothing_to_fill(note, (sent_field, source_field, image_field, audio_field), fill_mode)
        if why:
            skipped[why] += 1
            continue
        lines = _own_lines(note, sent_field, fill_mode)
        if lines:
            own[nid] = (lines, split_field_lines(note[source_field]) if source_field else [], {name for name, field in (('audio', audio_field), ('source', source_field), ('image', image_field)) if field and is_blank(note[field])})
            tasks.append((nid, q, '', None, None))
            continue
        held = None
        if fill_mode == 'append' and sent_field in note and (not is_blank(note[sent_field])):
            held = held_sentences(note[sent_field])
        reading = get_field_value(note, reading_field) if reading_field and reading_field != query_field else ''
        if not iplusone and reading_unreadable(reading, q):
            skipped['reading'] += 1
            continue
        tasks.append((nid, q, reading_query(q.strip(), reading), None, held))
    if not tasks:
        if empty_queries:
            self.logger.info(f"Skipped {empty_queries} {('note with an empty query field' if empty_queries == 1 else 'notes with empty query fields')}.")
        _tag_only(self, nids, skipped)
        _batch_report(chain, f'Updated 0 notes.\nSkipped empty: {empty_queries}' + _skipped_lines(skipped, deleted), parent=self)
        return
    client = _subs_make_client(self.cfg, self.logger)
    stop = threading.Event()
    start_error: List[str] = []
    halted: List[str] = []
    try:

        def bump(tally, name, n=1):
            tally[name] = tally.get(name, 0) + n

        def wrap_existing(existing, tally):
            lines, hints, audio_now = existing
            media = {}
            out = []
            for i, line in enumerate(lines):
                bare, sounds = split_sounds(strip_context(line))
                if not bare.strip():
                    out.append(line)
                    continue
                row, amb, got = sentence_window(client, bare, hints[i] if i < len(hints) else '', ctx_before, ctx_after)
                if row is None:
                    bump(tally, 'not_found')
                    out.append(line)
                    continue
                bump(tally, 'ambiguous', int(amb))
                if got is None:
                    if getattr(client, 'context_missing_reason', '') == 'outside_window':
                        bump(tally, 'context_outside_window')
                    else:
                        bump(tally, 'context_missing')
                    out.append(line)
                    continue
                if not _only_old_context(client, row, line, got):
                    bump(tally, 'context_own')
                    out.append(line)
                    continue
                tagged_bare = tag_sentence(untag_sentence(bare), row['rowid'], row.get('media_type', 'subs'))
                clips = _window_clips(client, got, row.get('media_type')) if context_audio and row.get('media_type') in _CLIP_MEDIA else None
                if clips:
                    here = sounds + (audio_now or '')
                    before, own, after = ([_clip_tag(c, here) for c in clips[0]], _clip_tag(clips[1], here) if clips[1] else None, [_clip_tag(c, here) for c in clips[2]])
                    media.update((_clip_file(c, here) for c in clips[0] + clips[2] + ([clips[1]] if clips[1] else [])))
                    if audio_now is None or (own and own in sounds):
                        sounds = _place_clips(sounds, before, own, after)
                    else:
                        audio_now = _place_clips(audio_now, before, own, after)
                wrapped = context_wrap(tagged_bare, got[0], got[1], furigana=furigana, strip_names=strip_names and row.get('media_type', 'subs') == 'subs', media=row.get('media_type', 'subs')) + sounds
                out.append(wrapped)
                if wrapped != line:
                    bump(tally, 'context_added')
            return ('<br>'.join(out), audio_now, media)

        def fetch_subs(task):
            nid, q, q_text, existing, held = task
            tally: Dict[str, Any] = {}
            try:
                clips = _clip_misses(client)
                if existing is not None:
                    rewritten = wrap_existing(existing, tally)
                    tally['clips'] = _clips_missed(client, clips)
                    return (nid, q, None, None, rewritten, tally)
                if nid in own:
                    rows = _subs_own_rows(client, self.cfg, *own[nid])
                    _subs_fetch_native_audio(client, rows, self.logger)
                    tally['clips'] = _clips_missed(client, clips, rows)
                    return (nid, q, rows, None, None, tally)
                held_hits = []
                why = []
                lost = []
                lost_books = []
                searched = len(search_diagnostics)
                rows = _subs_fetch_rows(client, self.cfg, q_text, _exact_search, min_len, max_len, count=multi_count, used=used, held=held, held_hits=held_hits, diagnostics=search_diagnostics, not_iplusone=why, lost_custom=lost, lost_audio=lost_books)
                tally['why'] = why[0] if why else None
                tally['nothing_new'] = not rows and bool(held_hits)
                tally['had_rows'] = any((d.get('has_results') for d in search_diagnostics[searched:]))
                tally['lost_custom'] = lost[0] if lost else None
                tally['lost_audio'] = lost_books[0] if lost_books else None
                if used is not None:
                    keys = [((r.get('media_type'), r.get('rowid')), _row_text(r)) for r in rows]
                    bump(tally, 'repeats', sum((1 for k, text in keys if k in used or text in used)))
                    used.update((x for pair in keys for x in pair))
                if add_context:
                    for row in rows:
                        wrapped = _subs_context_html(client, row, ctx_before, ctx_after, furigana, bold, strip_names)
                        if wrapped is None:
                            if getattr(client, 'context_missing_reason', '') == 'outside_window':
                                bump(tally, 'context_outside_window')
                            else:
                                bump(tally, 'context_missing')
                            continue
                        row['_with_context'] = wrapped
                        bump(tally, 'context_added')
                if image_field:
                    for row in rows:
                        if _subs_is_manga(row):
                            row['_page_image'] = client.page_image(int(row.get('rowid')))
                _subs_fetch_native_audio(client, rows, self.logger, context_audio)
                tally['clips'] = _clips_missed(client, clips, rows)
                rows = _subs_with_clip(rows, self.cfg)
                return (nid, q, rows, None, None, tally)
            except NoKnownWords:
                raise
            except ReadingUnfit:
                tally['no_reading'] = True
                return (nid, q, [], None, None, tally)
            except Exception as exc:
                tally['busy'] = isinstance(exc, AobanaBusy)
                tally['no_answer'] = isinstance(exc, AobanaNoAnswer)
                return (nid, q, None, str(exc), None, tally)
        kept = _Kept(stop)
        refused: List[str] = []

        def work():
            try:
                client.ensure_running(autostart=bool(self.cfg.get('subs_autostart', True)))
                if iplusone and any((task[3] is None and task[0] not in own for task in tasks)):
                    client.iplusone_ready()
            except IPlusOneRefused as exc:
                refused.append(str(exc))
                start_error.append(str(exc))
                return
            except AobanaError as exc:
                start_error.append(str(exc))
                return
            for task in tasks:
                if stop.is_set():
                    return
                try:
                    got = fetch_subs(task)
                except NoKnownWords as exc:
                    halted.append(str(exc))
                    return
                if not kept.add(got):
                    return
        cancelled = _run_with_progress(self, 'Aobana', len(tasks), work, stop, lambda: len(kept), cancel=client.cancel, poll=client.progress)
        results = kept.snapshot()
        if start_error:
            if chain is None:
                showWarning(start_error[0])
            _batch_report(chain, start_error[0], [] if refused else [t[0] for t in tasks], show=lambda _text: None)
            return
        not_searched = len(tasks) - len(results)
        missed = []
        with _batch_undo(self.mw):
            for nid, q, rows, err, rewritten, tally in results:
                repeats += tally.get('repeats', 0)
                if rewritten is None:
                    context_added += tally.get('context_added', 0)
                context_missing += tally.get('context_missing', 0)
                context_outside_window += tally.get('context_outside_window', 0)
                context_own += tally.get('context_own', 0)
                not_found += tally.get('not_found', 0)
                ambiguous += tally.get('ambiguous', 0)
                lost_custom += bool(tally.get('lost_custom'))
                lost_audio += bool(tally.get('lost_audio'))
                clips_missed = [n + bool(hit) for n, hit in zip(clips_missed, tally.get('clips') or [0] * len(_CLIP_LINES))]
                if tally.get('why'):
                    not_iplusone[nid] = tally['why']
                if tally.get('nothing_new'):
                    nothing_new.add(nid)
                if err:
                    self.logger.error(f"Aobana error for '{q}': {err}")
                    if tally.get('busy'):
                        busy += 1
                    elif tally.get('no_answer'):
                        no_answer += 1
                    else:
                        errors += 1
                        first_error = first_error or err
                    missed.append(nid)
                    continue
                if rewritten is not None:
                    text, audio_html, media = rewritten
                    with _one_note(skipped, self.logger, nid):
                        note = _live_note(col, nid)
                        if note is None:
                            deleted += 1
                            continue
                        if _lacks(note, (sent_field, audio_field), skipped):
                            continue
                        sent_was, audio_was = as_read[nid]
                        if text == sent_was and audio_html == audio_was:
                            continue
                        if note[sent_field] != sent_was or (audio_field and note[audio_field] != audio_was):
                            skipped['changed'] = skipped.get('changed', 0) + 1
                            continue
                        for name, content in media.items():
                            _save_media(col, name, content)
                        note[sent_field] = text
                        if audio_field:
                            note[audio_field] = audio_html
                        _save_note(col, note)
                        updated += 1
                        context_added += tally.get('context_added', 0)
                    continue
                if not rows and nid in own:
                    skipped['own_left'] = skipped.get('own_left', 0) + 1
                    missed.append(nid)
                    continue
                if not rows:
                    if tally.get('no_reading'):
                        no_reading += 1
                        missed.append(nid)
                    elif 'all' in (tally.get('lost_custom'), tally.get('lost_audio')):
                        missed.append(nid)
                    elif not_iplusone.get(nid, 'none') != 'none':
                        missed.append(nid)
                    elif nid not in nothing_new and iplusone and (nid not in not_iplusone):
                        no_iplusone += 1
                        missed.append(nid)
                    elif nid not in nothing_new and require_audio and tally.get('had_rows'):
                        no_audio += 1
                        missed.append(nid)
                    elif nid not in nothing_new:
                        no_result += 1
                        missed.append(nid)
                    continue
                text, title = _subs_rendered(rows, furigana, bold)
                if not text:
                    no_result += 1
                    missed.append(nid)
                    continue
                if replace and any((row.get('_clip_lost') for row in rows)):
                    skipped['kept'] = skipped.get('kept', 0) + 1
                    context_added -= tally.get('context_added', 0)
                    missed.append(nid)
                    continue
                with _one_note(skipped, self.logger, q):
                    note = _live_note(col, nid)
                    if note is None:
                        deleted += 1
                        continue
                    chosen = (sent_field, source_field, image_field, audio_field)
                    if _lacks(note, chosen, skipped):
                        continue
                    _empty_blanks(note, chosen)
                    sounds = [] if audio_field else None
                    try:
                        text, title = _subs_rendered(rows, furigana, bold, col, self.logger, sounds)
                    except _NotSaved:
                        if replace or require_audio:
                            raise
                        media_errors += 1
                        sounds = None
                    changed = False
                    if sent_field and sent_field in note:
                        if replace:
                            note[sent_field] = text
                            changed = True
                        elif _append_mode and note[sent_field]:
                            note[sent_field] = note[sent_field] + '<br>' + text
                            changed = True
                        elif not note[sent_field]:
                            note[sent_field] = text
                            changed = True
                    if source_field and title and (source_field in note):
                        if replace:
                            note[source_field] = title
                            changed = True
                        elif _append_mode and note[source_field]:
                            note[source_field] = note[source_field] + '<br>' + title
                            changed = True
                        elif not note[source_field]:
                            note[source_field] = title
                            changed = True
                    if sounds is not None:
                        if sounds:
                            changed = _subs_write_sounds(note, audio_field, sounds, replace, _append_mode) or changed
                        else:
                            changed = _clear_missing_media(note, audio_field, replace) or changed
                    manga = [row for row in rows if _subs_is_manga(row)]
                    if not any((row.get('_page_image') for row in manga)):
                        changed = _clear_missing_media(note, image_field, replace) or changed
                    if image_field and manga:
                        found = [row for row in manga if row.get('_page_image')]
                        images_missing += len(manga) - len(found)
                        try:
                            if _subs_write_page_images(col, note, image_field, [r['_page_image'] for r in found], [r.get('rowid') for r in found], replace=replace, append=_append_mode):
                                images_added += len(found)
                                changed = True
                        except _NotSaved:
                            if replace:
                                raise
                            media_errors += 1
                    _count_left(note, own.get(nid), (audio_field,) if audio_field or changed else (image_field, source_field), skipped)
                    if changed:
                        _save_note(col, note)
                        updated += 1
                    elif nid in own:
                        missed.append(nid)
                    else:
                        unwritten += 1
            if not cancelled:
                _tag_earlier(col, nids, skipped)
        updated -= _refused(skipped)
        msg = f"Updated {updated} note{('s' if updated != 1 else '')}."
        if empty_queries:
            msg += f'\nSkipped empty: {empty_queries}'
        msg += _skipped_lines(skipped, deleted, unwritten)
        if no_result:
            msg += f'\nNo results: {no_result}'
        if no_reading:
            msg += f'\n{_NO_READING_LINE}: {no_reading}'
        if no_audio:
            msg += f'\nNo sentence with audio (Req. Audio is on): {no_audio}'
        for line, notes_for in zip(_CLIP_LINES, clips_missed):
            if notes_for:
                msg += f'\n{line} {notes_for}'
        if media_errors:
            msg += f'\nMedia download or save errors: {media_errors}'
        if lost_custom:
            msg += f'\n{_CUSTOM_NEEDS_20} {lost_custom}'
        if lost_audio:
            msg += f'\n{_AUDIO_NEEDS_32} {lost_audio}'
        for why in ('others', 'others_audio', 'known', 'unsupported'):
            notes_for = sum((1 for got in not_iplusone.values() if got == why))
            if notes_for:
                msg += '\n' + _iplusone_line(why, notes_for)
        if no_iplusone:
            msg += '\n' + _iplusone_line('none_i1', no_iplusone)
        if nothing_new:
            msg += f'\nNothing new (every match is already on the note): {len(nothing_new)}'
        if repeats:
            msg += f'\nRepeated sentences (pool ran out): {repeats}'
        if context_added:
            msg += f'\nContext added: {context_added}'
        if images_added:
            msg += f'\nManga page images added: {images_added}'
        if images_missing:
            msg += f'\nManga page image missing (the page has none): {images_missing}'
        if context_own:
            msg += f'\n{_CONTEXT_OWN_LINE} {context_own}'
        if not_found:
            msg += f'\nSentence not found in Aobana (left as it was): {not_found}'
        if ambiguous:
            msg += f'\nSame sentence in several episodes, first one used: {ambiguous}'
        if context_outside_window:
            msg += f'\nNo context (sentence outside the returned window): {context_outside_window}'
        if context_missing:
            msg += f'\nNo context (Aobana too old for it): {context_missing}'
        if _reading_dropped(client):
            msg += f'\n{_READING_NEEDS_20} {_reading_dropped(client)}'
        if search_diagnostics and (not errors) and (not busy) and (not cancelled) and all((not d['has_results'] for d in search_diagnostics)) and (not any((why.startswith('others') for why in not_iplusone.values()))):
            selected_media = [kind for kind, key in (('subs', 'subs_cat_subs'), ('books', 'subs_cat_epub'), ('manga', 'subs_cat_manga'), ('audio', 'subs_cat_audio'), ('custom', 'subs_cat_custom')) if _subs_ticked(self.cfg, key) and (not (kind == 'audio' and lost_audio))]
            try:
                msg += '\n' + client.empty_search_reason(search_diagnostics, selected_media or ['subs', 'books', 'manga', 'custom'], iplusone=iplusone, titles=len(_limit_titles(self.cfg.get('subs_folder'))))
            except AobanaError as exc:
                msg += '\n' + str(exc)
        elif _titles_outside(search_diagnostics):
            msg += '\n' + TITLES_GONE + _titles_shown(_titles_outside(search_diagnostics)) + '.'
        if busy:
            msg += f'\n{_BUSY_BATCH} {busy}\n{_BUSY_AGAIN}'
        if no_answer:
            msg += f'\n{_NO_ANSWER_BATCH} {no_answer}\n{_NO_ANSWER_AGAIN}'
        if errors:
            msg += f'\nErrors: {errors}\n{first_error}'
        if cancelled and not_searched:
            msg += f'\nNot searched (canceled): {not_searched}'
        elif halted and not_searched:
            msg += f'\nNot searched: {not_searched}\n{halted[0]}'
        self.logger.info(f'Subs batch: updated={updated} empty={empty_queries} no_result={no_result} errors={errors} field={sent_field!r} source={source_field!r} replace={replace}')
        _refresh_after_batch(self.mw, self.browser)
        _batch_report(chain, msg, missed, cancelled, parent=self)
    finally:
        client.shutdown()

def _ik_int(cfg: Dict[str, Any], key: str, default: int) -> int:
    try:
        return int(cfg.get(key, default))
    except Exception:
        return default

def _ik_context_span(cfg: Dict[str, Any], key: str, default: int) -> int:
    return max(0, min(_ik_int(cfg, key, default), ik.CONTEXT_CAP))

def _ik_selection_mode(cfg: Dict[str, Any], key: str) -> str:
    mode = _nadeshiko_selection_mode(cfg, key, 'random')
    return 'random' if mode == 'corpus_random' else mode

def _ik_categories(cfg: Dict[str, Any]) -> List[str]:
    cats = [c for c in ik.CATEGORIES if cfg.get('immersionkit_cat_' + c, True)]
    return cats or list(ik.CATEGORIES)

def _ik_pick(examples: List[Dict[str, Any]], mode: str, lo: int, hi: Optional[int]) -> Optional[Dict[str, Any]]:
    pool = [e for e in examples if ik.length(e) >= lo and (not hi or ik.length(e) <= hi)]
    if not pool:
        return None
    if mode == 'random':
        return random.choice(pool)
    if mode == 'none':
        return pool[0]
    ranked = sorted(pool, key=ik.length)
    if mode == 'smallest':
        return ranked[0]
    if mode == 'median':
        return ranked[len(ranked) // 2]
    return ranked[-1]

def _ik_fetch_example(client: ImmersionKitClient, cfg: Dict[str, Any], query: str, exact: bool, held: Optional[set]=None, misses: Optional[List[str]]=None, reading: str='') -> Optional[Dict[str, Any]]:
    cats = _ik_categories(cfg)
    mode = _ik_selection_mode(cfg, 'immersionkit_sentence_selection')
    category = cats[0] if len(cats) == 1 else None
    per_title = max(5, min(_ik_int(cfg, 'immersionkit_per_title', 5), 50))
    examples = client.search(query, exact=exact, category=category, per_title=per_title, shortest=mode == 'smallest')
    if reading:
        kept = [e for e in examples if reads_as(str(e.get('sentence', '') or ''), ik.ruby_spans(e), query, reading)]
        if examples and (not kept) and (per_title < 50):
            examples = client.search(query, exact=exact, category=category, per_title=50, shortest=mode == 'smallest', timeout=_IK_WIDE_TIMEOUT_S)
            kept = [e for e in examples if reads_as(str(e.get('sentence', '') or ''), ik.ruby_spans(e), query, reading)]
        if examples and (not kept) and (misses is not None):
            misses.append('reading')
        examples = kept
    if len(cats) == 2:
        examples = [e for e in examples if ik.category_of(e) in cats]
    strip = bool(cfg.get('immersionkit_strip_names', False))
    if strip:
        examples = [e for e in examples if not ik.match_only_in_tag(e, query)]
    if held:
        examples = [e for e in examples if ik.plain(ik.render(e, False, False, strip)) not in held]
    if cfg.get('immersionkit_require_image', False):
        with_image = [e for e in examples if str(e.get('image', '') or '').strip()]
        if examples and (not with_image) and (misses is not None):
            misses.append('no_image')
        examples = with_image
    lo = max(0, _ik_int(cfg, 'immersionkit_min_length', 6))
    hi = _ik_int(cfg, 'immersionkit_max_length', 50) or None
    picked = _ik_pick(examples, mode, lo, hi)
    if picked or not cfg.get('immersionkit_fallback_enabled', True):
        return picked
    return _ik_pick(examples, _ik_selection_mode(cfg, 'immersionkit_fallback_selection'), max(0, _ik_int(cfg, 'immersionkit_fallback_min_length', 2)), _ik_int(cfg, 'immersionkit_fallback_max_length', 200) or None)

def _ik_own_example(client: ImmersionKitClient, line: str) -> Optional[Dict[str, Any]]:
    want = _same_text(line)
    same = [e for e in client.search(_own_query(line)) if want in (_same_text(ik.render(e, False, False, False)), _same_text(ik.render(e, False, False, True)))]
    return max(same, key=lambda e: bool(e.get('image')) + bool(e.get('sound')), default=None)

def _ik_context(client: ImmersionKitClient, example: Dict[str, Any], cfg: Dict[str, Any]) -> tuple:
    if not cfg.get('immersionkit_context', False):
        return ([], [])
    n_before = _ik_context_span(cfg, 'immersionkit_context_before', 2)
    n_after = _ik_context_span(cfg, 'immersionkit_context_after', 1)
    if not n_before and (not n_after):
        return ([], [])
    before, after = client.context(str(example.get('id', '')))
    return (before[-n_before:] if n_before else [], after[:n_after])

def _ik_media(client: ImmersionKitClient, example: Dict[str, Any], context: tuple, kind: str, cfg: Optional[Dict[str, Any]]=None) -> List[tuple]:
    if cfg is not None and (not cfg.get('immersionkit_context_images' if kind == 'image' else 'immersionkit_context_audio', True)):
        context = ([], [])
    before, after = context
    named = [item for item in list(before) + [example] + list(after) if str(item.get(kind, '') or '').strip()]
    if not named:
        return []
    title = '' if '/' in str(example.get(kind, '') or '') else client.title_of(str(example.get('title', '') or ''))
    lines = [(item, ik.media_url(example, item, kind, title)) for item in named]
    if len(lines) == 1:
        return [(lines[0][0], client.download(lines[0][1]))]
    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(lines))) as pool:
        data = list(pool.map(lambda line: client.download(line[1]), lines))
    return [(item, got) for (item, _url), got in zip(lines, data)]

def _ik_lost(example: Dict[str, Any], named, came) -> bool:
    named = [item for item, _data in named or []]
    return bool(named) and (not came or (any((item is example for item in named)) and (not any((item is example for item in came)))))

def _ik_sentence_html(client: ImmersionKitClient, example: Dict[str, Any], cfg: Dict[str, Any], context: Optional[tuple]=None, query: str='') -> str:
    furigana = bool(cfg.get('immersionkit_furigana', False))
    strip = bool(cfg.get('immersionkit_strip_names', False))

    def one(e, bold):
        return ik.render(e, furigana=furigana, bold=bold, strip_names=strip, query=query)
    sentence = one(example, bool(cfg.get('immersionkit_bold', True)))
    before, after = context if context is not None else _ik_context(client, example, cfg)
    if not before and (not after):
        return sentence
    before = [one(e, False) for e in before]
    after = [one(e, False) for e in after]
    return context_wrap(sentence, before + [sentence] + after, len(before), furigana=True)

def _run_immersionkit_batch(self, nids, query_field, replace, chain=None):
    col = self.mw.col
    cfg = self.cfg
    for key, attr in (('cat_anime', 'ik_cat_anime'), ('cat_drama', 'ik_cat_drama'), ('cat_games', 'ik_cat_games'), ('require_image', 'ik_req_image'), ('furigana', 'ik_furigana'), ('bold', 'ik_bold'), ('strip_names', 'ik_strip_names'), ('context', 'ik_context_chk'), ('context_images', 'ik_ctx_images'), ('context_audio', 'ik_ctx_audio')):
        cfg['immersionkit_' + key] = bool(getattr(self, attr).isChecked())
    cfg['immersionkit_context_before'] = int(self.ik_context_before.value())
    cfg['immersionkit_context_after'] = int(self.ik_context_after.value())
    exact = bool(self.exact_chk.isChecked())
    append = bool(self.append_chk.isChecked())
    reading_field = _run_reading_field(self, chain)
    fields = {name: _field_or_blank(combo.currentText()) for name, combo in self._ik_field_combos()}
    sent_field = fields['sentence_field']
    empty_queries = 0
    fill_mode = 'replace' if replace else 'append' if append else 'skip'
    skipped = {'filled': 0, 'no_fields': 0, 'reading': 0}
    own: Dict[int, List[str]] = {}
    deleted = unwritten = 0
    tasks = []
    for nid in nids:
        note = _live_note(col, nid)
        if note is None:
            deleted += 1
            continue
        if _lacks(note, [query_field, reading_field] + list(fields.values()), skipped):
            continue
        q = get_field_value(note, query_field)
        if not q or (not card_word(q)[0] and (not _own_lines(note, sent_field, fill_mode))):
            empty_queries += 1
            continue
        why = _nothing_to_fill(note, list(fields.values()), fill_mode)
        if why:
            skipped[why] += 1
            continue
        own[nid] = _own_lines(note, sent_field, fill_mode)
        if own[nid]:
            tasks.append((nid, q, None, ''))
            continue
        held = None
        if append and sent_field and (sent_field in note) and (not is_blank(note[sent_field])):
            held = {field_plain(strip_context(line)) for line in split_field_lines(note[sent_field])}
        reading_html = _note_reading(note, reading_field, query_field)
        if reading_unreadable(reading_html, q):
            skipped['reading'] += 1
            continue
        word, reading = card_word(q, reading_html)
        tasks.append((nid, word, held, reading))
    if not tasks:
        _tag_only(self, nids, skipped)
        _batch_report(chain, f'Updated 0 notes.\nSkipped empty: {empty_queries}' + _skipped_lines(skipped, deleted), parent=self)
        return
    stop = threading.Event()
    client = ImmersionKitClient(sleep=stop.wait)
    kept = _Kept(stop)
    fatal: List[str] = []

    def keep(result) -> None:
        kept.add(result)

    def work():
        for nid, q, held, reading in tasks:
            if stop.is_set():
                return
            misses: List[str] = []
            try:
                if own[nid]:
                    example = next(filter(None, (_ik_own_example(client, line) for line in own[nid])), None)
                else:
                    example = _ik_fetch_example(client, cfg, q, exact, held=held, misses=misses, reading=reading)
                if example is None:
                    keep((nid, q, None, _miss_reason(misses) or '', None))
                    continue
                wants = sent_field or fields['image_field'] or fields['audio_field']
                context = _ik_context(client, example, cfg) if wants and (not own[nid]) else ([], [])
                got = {'sentence': _ik_sentence_html(client, example, cfg, context, q) if sent_field else ''}
                if fields['source_field']:
                    got['source'] = client.title_of(str(example.get('title', '') or ''))
                for kind, key in (('image', 'image_field'), ('sound', 'audio_field')):
                    if fields[key] and (not stop.is_set()):
                        got[kind] = _ik_media(client, example, context, kind, cfg)
                keep((nid, q, example, '', got))
            except ImmersionKitError as exc:
                if exc.fatal:
                    fatal.append(str(exc))
                    stop.set()
                    return
                if stop.is_set():
                    return
                keep((nid, q, None, 'error:' + str(exc), None))
            except Exception as exc:
                keep((nid, q, None, 'error:' + str(exc), None))
    cancelled = _run_with_progress(self, 'Immersion Kit', len(tasks), work, stop, lambda: len(kept))
    results = kept.snapshot()
    updated = no_result = no_image = no_reading = req_lost = media_errors = context_media_errors = errors = 0
    require_image = bool(cfg.get('immersionkit_require_image', False))
    volume, volume_failed = (_volume(self.cfg), 0)
    first_error = ''

    def write(note, field, value, sep='<br>') -> bool:
        if not field or field not in note or (not value):
            return False
        if replace or not note[field]:
            note[field] = value
        elif append:
            note[field] = note[field] + sep + value
        else:
            return False
        return True
    found = {r[0] for r in results}
    missed = [] if cancelled else [t[0] for t in tasks if t[0] not in found]
    with _batch_undo(self.mw):
        for nid, q, example, why, got in results:
            if example is None:
                missed.append(nid)
                if own[nid] and (not why.startswith('error:')):
                    skipped['own_left'] = skipped.get('own_left', 0) + 1
                elif why == 'no_image':
                    no_image += 1
                elif why == 'reading':
                    no_reading += 1
                elif why.startswith('error:'):
                    errors += 1
                    first_error = first_error or why[6:]
                    self.logger.error(f"Immersion Kit error for '{q}': {why[6:]}")
                else:
                    no_result += 1
                continue
            if require_image and any((item is example and data is None for item, data in got.get('image') or [])):
                req_lost += 1
                missed.append(nid)
                continue
            with _one_note(skipped, self.logger, q):
                note = _live_note(col, nid)
                if note is None:
                    deleted += 1
                    continue
                if _lacks(note, fields.values(), skipped):
                    continue
                _empty_blanks(note, fields.values())
                unchanged = False
                files: Dict[str, List[tuple]] = {'image': [], 'sound': []}
                for kind in files:
                    for item, data in got.get(kind) or []:
                        if data is None:
                            if item is example:
                                media_errors += 1
                            else:
                                context_media_errors += 1
                            continue
                        name = ik.media_name(item, kind)
                        if kind == 'sound':
                            name, data = (audio_volume.named(name, volume), audio_volume.at_volume(data, volume))
                            if data is None:
                                unchanged = True
                                continue
                        files[kind].append((item, name, data))
                volume_failed += unchanged
                if replace and any((_ik_lost(example, got.get(kind), [item for item, _name, _data in files[kind]]) for kind in files)):
                    skipped['kept'] = skipped.get('kept', 0) + 1
                    missed.append(nid)
                    continue
                saved: Dict[str, List[str]] = {'image': [], 'sound': []}
                for kind in saved:
                    for item, name, data in files[kind]:
                        try:
                            saved[kind].append(_save_media(col, ensure_media_filename_safe(name), data))
                        except _NotSaved:
                            if replace or (require_image and item is example and (kind == 'image')):
                                raise
                            media_errors += 1
                changed = write(note, sent_field, got.get('sentence', ''))
                changed = write(note, fields['translation_field'], str(example.get('translation', '') or '').strip()) or changed
                changed = write(note, fields['source_field'], got.get('source', '')) or changed
                for kind, key, tag in (('image', 'image_field', '<img src="%s">'), ('sound', 'audio_field', '[sound:%s]')):
                    if saved[kind]:
                        changed = write(note, fields[key], ''.join((tag % name for name in saved[kind])), sep='') or changed
                    else:
                        changed = _clear_missing_media(note, fields[key], replace) or changed
                _count_left(note, own[nid], (fields['image_field'], fields['audio_field']), skipped)
                if changed:
                    _save_note(col, note)
                    updated += 1
                elif own[nid]:
                    missed.append(nid)
                else:
                    unwritten += 1
        if not cancelled:
            _tag_earlier(col, nids, skipped)
    not_searched = len(tasks) - len(results)
    updated -= _refused(skipped)
    msg = f"Updated {updated} note{('s' if updated != 1 else '')}."
    if empty_queries:
        msg += f'\nSkipped empty: {empty_queries}'
    msg += _skipped_lines(skipped, deleted, unwritten)
    if no_result:
        msg += f'\nNo results: {no_result}'
    if no_reading:
        msg += f'\n{_NO_READING_LINE}: {no_reading}'
    if no_image:
        msg += f'\nNo sentence with an image (Req. Image is on): {no_image}'
    if req_lost:
        msg += f"\n{_REQ_LOST_LINE % 'Req. Image'} {req_lost}"
    if media_errors:
        msg += f'\nMedia download or save errors: {media_errors}'
    if context_media_errors:
        msg += f"\nContext lines' media not downloaded: {context_media_errors}"
    if volume_failed:
        msg += f'\n{_VOLUME_FAILED} {volume_failed}'
    if errors:
        msg += f'\nImmersion Kit errors: {errors}\n{first_error}'
    if fatal:
        msg += f'\n{fatal[0]}'
    if not_searched and (cancelled or fatal):
        msg += f"\nNot searched ({('canceled' if cancelled and (not fatal) else 'stopped')}): {not_searched}"
    self.logger.info(f'Immersion Kit batch: updated={updated} empty={empty_queries} no_result={no_result} no_image={no_image} media_errors={media_errors} errors={errors} not_searched={not_searched}')
    _refresh_after_batch(self.mw, self.browser)
    _batch_report(chain, msg, missed, cancelled, parent=self)

def _write_fields(self, provider: str) -> List[tuple]:
    if provider == _PROVIDER_SUBS:
        combos = [('Sentence', self.subs_sentence_field), ('Source', self.subs_source_field), ('Image', self.subs_image_field)]
        if hasattr(self, 'subs_audio_field'):
            combos.append(('Audio', self.subs_audio_field))
    elif provider == _PROVIDER_IMMERSIONKIT:
        combos = [(name.replace('_field', '').capitalize(), combo) for name, combo in self._ik_field_combos()]
    else:
        combos = [('Sentence', self.nade_sentence_field), ('Image', self.nade_image_field), ('Audio', self.nade_audio_field), ('Translation', self.nade_translation_field)]
    return [(label, field) for label, field in ((label, _field_or_blank(combo.currentText())) for label, combo in combos) if field]

def _write_field_on_query(self, provider: str, query_field: str) -> str:
    return next((label for label, field in _write_fields(self, provider) if field == query_field), '')

def _shared_field(self, provider: str) -> tuple:
    boxes: Dict[str, List[str]] = {}
    for label, field in _write_fields(self, provider):
        if not (provider == _PROVIDER_SUBS and label == 'Audio' and (field in boxes)):
            boxes.setdefault(field, []).append(label)
    return next(((labels, field) for field, labels in boxes.items() if len(labels) > 1), ([], ''))

def _on_run(self) -> None:
    query_field = self.query_field.currentText().strip() if hasattr(self.query_field, 'currentText') else str(self.query_field.text()).strip()
    target_field = self.target_field.currentText().strip() if hasattr(self.target_field, 'currentText') else str(self.target_field.text()).strip()
    replace = bool(self.replace_chk.isChecked())
    provider = _selected_provider(self)
    chain = [provider] + (self._chain_after(provider) if hasattr(self, '_chain_after') else [])
    if not query_field:
        showWarning('Choose a query field.')
        return
    for name in chain:
        where = '' if name == provider else f' ({name} runs if nothing is found; its fields are on its tab.)'
        if name == _PROVIDER_NADESHIKO:
            key_check = str(self.cfg.get('nadeshiko_api_key', '')).strip()
            if not key_check:
                showWarning(_NADE_NO_KEY + where)
                return
        elif name == _PROVIDER_IMMERSIONKIT:
            if not any((_field_or_blank(combo.currentText()) for _n, combo in self._ik_field_combos())):
                showWarning('Choose at least one field to write to.' + where)
                return
        elif not self.subs_sentence_field.currentText().strip():
            showWarning('Choose a sentence field.' + where)
            return
        clash = _write_field_on_query(self, name, query_field)
        if clash:
            showWarning(f'The {clash} field is the same as the Query field ({query_field}). Choose another field, or (none).{where}')
            return
        labels, shared = _shared_field(self, name) if replace else ([], '')
        if shared:
            showWarning(f"The {', '.join(labels[:-1])} and {labels[-1]} fields are the same ({shared}). With Replace, one would overwrite the other. Choose another field, or (none), for one of them.{where}")
            return
    col = self.mw.col
    if getattr(self, 'nids', None) is not None:
        nids = list(self.nids)
    elif self.mode == 'browser' and self.browser is not None:
        nids = get_selected_note_ids(self.browser)
        if not nids:
            showWarning('No notes selected. Please select notes in the Browser and try again.')
            return
    else:
        deck_name = self.deck_combo.currentText() if hasattr(self, 'deck_combo') else ''
        nids = get_deck_note_ids(col, deck_name)
        self.logger.info(f"Searching deck: '{deck_name}' -> found {len(nids)} note ids")
    if not nids:
        showInfo('No notes found to update.')
        return
    if _busy_refuse():
        return
    for name in chain[1:]:
        _remember_run_settings(self, name, query_field, shared=False)
    _remember_run_settings(self, provider, query_field)

    def _dispatch():
        if _busy_refuse():
            return
        _busy_begin(provider, hotkey=False)
        try:
            if len(chain) > 1:
                _run_chain(self, chain, nids, query_field, target_field, replace)
            elif provider == _PROVIDER_SUBS:
                _run_subs_batch(self, nids, query_field, replace)
            elif provider == _PROVIDER_IMMERSIONKIT:
                _run_immersionkit_batch(self, nids, query_field, replace)
            else:
                _run_nadeshiko_batch(self, nids, query_field, target_field, replace)
        finally:
            _busy_end()
    ed = getattr(self.browser, 'editor', None) if self.browser is not None else None
    save_first = getattr(ed, 'call_after_note_saved', None) if ed is not None else None
    if callable(save_first):
        save_first(_dispatch)
    else:
        _dispatch()

def _field_choices(self, provider: str, query_field: str) -> Dict[str, str]:
    if provider == _PROVIDER_SUBS:
        source = self.subs_source_field.currentText().strip()
        block = {'query_field': query_field, 'sentence_field': self.subs_sentence_field.currentText().strip(), 'source_field': '' if source == _NO_FIELD else source, 'image_field': _field_or_blank(self.subs_image_field.currentText())}
        if hasattr(self, 'subs_audio_field'):
            block['audio_field'] = _field_or_blank(self.subs_audio_field.currentText())
    elif provider == _PROVIDER_IMMERSIONKIT:
        block = {'query_field': query_field}
        for name, combo in self._ik_field_combos():
            block[name] = _field_or_blank(combo.currentText())
    else:
        block = {'query_field': query_field, 'image_field': _field_or_blank(self.nade_image_field.currentText()), 'audio_field': _field_or_blank(self.nade_audio_field.currentText()), 'sentence_field': self.nade_sentence_field.currentText().strip(), 'translation_field': _field_or_blank(self.nade_translation_field.currentText())}
    if hasattr(self, 'subs_reading_field'):
        block['reading_field'] = _field_or_blank(self.subs_reading_field.currentText())
    return block

def _remember_run_settings(self, provider: str, query_field: str, fields: bool=True, shared: bool=True) -> None:
    try:
        data = _read_last_settings() or {}
        data['last_provider'] = provider
        fill = _fill_mode(self)
        block = _field_choices(self, provider, query_field)
        if provider == _PROVIDER_SUBS:
            toggles, spins = (BackfillImagesDialog._SUBS_TOGGLES, BackfillImagesDialog._SUBS_SPINS)
            key = 'subs'
        elif provider == _PROVIDER_IMMERSIONKIT:
            toggles, spins = (BackfillImagesDialog._IK_TOGGLES, BackfillImagesDialog._IK_SPINS)
            key = 'immersionkit'
        else:
            toggles, spins = (BackfillImagesDialog._NADE_TOGGLES, [])
            key = 'nadeshiko'
        for name, attr in toggles:
            block[name] = bool(getattr(self, attr).isChecked())
        for name, attr in spins:
            block[name] = int(getattr(self, attr).value())
        if key == 'subs' and hasattr(self, '_subs_context_choice'):
            block['context'] = self._subs_context_choice()
        block['exact'] = self._exact_choice() if hasattr(self, '_exact_choice') else bool(self.exact_chk.isChecked())
        block['if_filled'] = fill
        saved_block = data.get(key) if isinstance(data.get(key), dict) else {}
        held = (getattr(self, '_held_fields', None) or {}).get(provider) or {}
        own_reading = shared or 'reading_field' in held
        if not shared:
            for name in ('exact', 'if_filled', 'reading_field'):
                if name == 'reading_field' and own_reading:
                    block[name] = held[name]
                elif name in saved_block:
                    block[name] = saved_block[name]
                else:
                    block.pop(name, None)
        chain = getattr(self, '_chains', {}).get(provider)
        if chain:
            block['chain_order'] = list(chain['order'])
            block['chain_on'] = self._chain_after(provider)
        if not fields:
            saved = data.get(key) if isinstance(data.get(key), dict) else {}
            kept = {name: value for name, value in saved.items() if name == 'query_field' or name.endswith('_field')}
            block = {name: value for name, value in block.items() if not (name == 'query_field' or name.endswith('_field'))}
            block.update(kept)
        by_type = dict(saved_block.get('note_types')) if isinstance(saved_block.get('note_types'), dict) else {}
        types = [t for t in getattr(self, '_note_types', None) or [] if t]
        if fields and len(types) == 1:
            own = dict(by_type.get(types[0]) or {})
            own.update(((name, value) for name, value in block.items() if _is_field_key(name) and (own_reading or name != 'reading_field')))
            by_type[types[0]] = own
        if by_type:
            block['note_types'] = by_type
        data[key] = block
        _write_last_settings(data)
    except Exception:
        pass

def _remember_fields(self, provider: str, fields: Dict[str, str]) -> None:
    try:
        data = _read_last_settings() or {}
        key = _PROVIDER_BLOCK[provider]
        block = dict(data.get(key)) if isinstance(data.get(key), dict) else {}
        block.update(fields)
        types = [t for t in getattr(self, '_note_types', None) or [] if t]
        if len(types) == 1:
            by_type = dict(block.get('note_types')) if isinstance(block.get('note_types'), dict) else {}
            by_type[types[0]] = dict(by_type.get(types[0]) or {}, **fields)
            block['note_types'] = by_type
        data[key] = block
        _write_last_settings(data)
    except Exception:
        pass

def _hotkey_reading_field(fields: List[str], block: Dict[str, Any], cfg: Dict[str, Any], query_field: str) -> str:
    if block.get('reading_field', None) == '':
        return ''
    return _card_field(fields, [block.get('reading_field'), cfg.get('subs_reading_field')], [], taken=(query_field,))

def _off_the_word(query_field: str, *write_fields: str) -> List[str]:
    taken = {query_field}
    out = []
    for name in write_fields:
        out.append('' if name in taken else name)
        if name:
            taken.add(name)
    return out

def _card_field(names: List[str], chosen, guesses, taken=()) -> str:
    for name in list(chosen) + list(guesses):
        name = str(name or '').strip()
        if name and name in names and (name not in taken):
            return name
    return ''

def _hotkey_options(cfg: Dict[str, Any], block: Dict[str, Any], prefix: str, toggles, spins=()) -> None:
    for key in toggles:
        if isinstance(block.get(key), bool):
            cfg[prefix + key] = block[key]
    for key in spins:
        if isinstance(block.get(key), int) and (not isinstance(block.get(key), bool)):
            cfg[prefix + key] = block[key]

def _hotkey_notes(notes) -> str:
    return ''.join(('\n(%s)' % text for _name, text in notes))

def _hotkey_none(mw_, name: str, then, tried, text: str, notes=(), failed: bool=False) -> None:
    if then is None:
        then = _chain_saved(name)[1]
    tried = tuple(tried) + (name,)
    notes = tuple(notes) + (((name, text),) if failed else ())
    if then:
        _QUICK_ADD[then[0]](mw_, then=list(then[1:]), tried=tried, notes=notes)
        return
    failed_names = {n for n, _t in notes}
    empty = [n for n in tried[:-1] if n not in failed_names]
    if empty:
        text += '\n(Nothing in %s either.)' % ', '.join(empty)
    text += _hotkey_notes(notes[:-1] if failed else notes)
    if failed:
        showWarning(text)
    else:
        _hotkey_none_box(mw_, text, tried[0])

def _hotkey_none_box(mw_, text: str, provider: str) -> None:
    try:
        from aqt.qt import QMessageBox
        box = QMessageBox(mw)
        box.setWindowTitle(MENU_NAME)
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(text)
        settings = box.addButton('Settings', QMessageBox.ButtonRole.ActionRole)
        ok = box.addButton('OK', QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(ok)
        box.setEscapeButton(ok)
        box.exec()
        if box.clickedButton() is not settings:
            return
    except Exception:
        showInfo(text)
        return
    card = getattr(getattr(mw_, 'reviewer', None), 'card', None)
    if getattr(mw_, 'state', '') != 'review' or card is None:
        return
    BackfillImagesDialog(mw=mw_, mode='card', nids=[card.nid], provider=provider).exec()

def _hotkey_refuse(mw_, name: str, then, tried, notes, text: str) -> None:
    if tried:
        _hotkey_none(mw_, name, then, tried, text, notes, failed=True)
    else:
        showWarning(text)

def quick_add_nadeshiko_for_current_card(mw, then=None, tried=(), notes=(), append: bool=False) -> None:
    if _busy_refuse():
        return
    try:
        if getattr(mw, 'state', '') != 'review' or not getattr(getattr(mw, 'reviewer', None), 'card', None):
            showWarning('No active card to update.')
            return
        col = mw.col
        card = mw.reviewer.card
        note = col.get_note(card.nid)
        cfg = _read_config()
        last = _read_last_settings() or {}

        def _field_names(n) -> List[str]:
            try:
                return list(n.keys())
            except Exception:
                return []
        fields = _field_names(note)
        last_nade = last.get('nadeshiko', {}) if isinstance(last.get('nadeshiko'), dict) else {}
        last_nade = _typed_fields(last_nade, [_note_type_id(note)])
        query_field = _card_field(fields, [last_nade.get('query_field')], ['Expression', 'Front'] + fields[:1])

        def media_field(name: str, guesses: List[str]) -> str:
            chosen = str((last_nade.get(name) if name in last_nade else cfg.get('nadeshiko_' + name)) or '').strip()
            if chosen:
                return chosen if chosen in fields else ''
            if name in last_nade:
                return ''
            return next((g for g in guesses if g in fields), '')
        image_field = media_field('image_field', ['Image1', 'Picture', 'Image', 'Images'])
        audio_field = media_field('audio_field', ['Audio1', 'Audio', 'Sound', '音声'])
        sentence_field = _card_field(fields, [last_nade.get('sentence_field'), cfg.get('nadeshiko_sentence_field')], ['Sentence1', 'Sentence', 'Text'], taken=(query_field,))
        translation_field = str((last_nade.get('translation_field') if 'translation_field' in last_nade else cfg.get('nadeshiko_sentence_en_field')) or '').strip()
        if not sentence_field or sentence_field not in fields or sentence_field == query_field:
            _hotkey_refuse(mw, _PROVIDER_NADESHIKO, then, tried, notes, 'Run the batch once, or set the sentence field in Settings.')
            return
        _sentence, image_field, audio_field, translation_field = _off_the_word(query_field, sentence_field, image_field, audio_field, translation_field)
        if not query_field:
            _hotkey_refuse(mw, _PROVIDER_NADESHIKO, then, tried, notes, 'Could not determine fields to update.')
            return
        held = {field_plain(strip_context(line)) for line in split_field_lines(note[sentence_field])} if append and note[sentence_field].strip() else None
        q_text = get_field_value(note, query_field).strip()
        if not card_word(q_text)[0]:
            showInfo(f"Query field '{query_field}' is empty; nothing to do.")
            return
        key = str(cfg.get('nadeshiko_api_key', '')).strip()
        if not key:
            _hotkey_refuse(mw, _PROVIDER_NADESHIKO, then, tried, notes, _NADE_NO_KEY)
            return
        base_url = str(cfg.get('nadeshiko_base_url', 'https://api.nadeshiko.co/v1')).strip() or 'https://api.nadeshiko.co/v1'
        stop = threading.Event()
        client = NadeshikoApiClient(key, base_url=base_url, stop=stop)
        reading_field = _hotkey_reading_field(fields, last_nade, cfg, query_field)
        reading_html = get_field_value(note, reading_field) if reading_field else ''
        if reading_unreadable(reading_html, q_text):
            _hotkey_refuse(mw, _PROVIDER_NADESHIKO, then, tried, notes, _BAD_READING_PRESS)
            return
        query_text, reading = card_word(q_text, reading_html)
        min_len = int(cfg.get('nadeshiko_min_length', 27))
        max_len = int(cfg.get('nadeshiko_max_length', 0)) or None
        lang = 'jp'
        _hotkey_options(cfg, last_nade, 'nadeshiko_', [key for key, _attr in BackfillImagesDialog._NADE_TOGGLES])
        exact = bool(last_nade.get('exact', False))
        nid = card.nid
    except Exception as e:
        showWarning(f'Failed to add Nadeshiko media: {e}')
        return

    def fetch():
        misses: List[str] = []
        segment = _nadeshiko_fetch_segment(client, cfg, query_text, exact, min_len, max_len, lang, misses=misses, held=held, reading=reading)
        if not segment:
            return (None, misses, None, None, '', [])
        urls = segment.get('urls') or {}
        img_url = str(urls.get('imageUrl', '') or '').strip()
        audio_url = str(urls.get('audioUrl', '') or '').strip()
        failed: List[str] = []

        def download(url, kind):
            if not url:
                return None
            try:
                return client.download(url)
            except NadeshikoCancelled:
                raise
            except Exception as exc:
                get_logger().error('Nadeshiko media download failed: %s', exc)
                failed.append(kind)
                return None
        img_bytes = download(img_url, 'image') if image_field else None
        aud_bytes = download(audio_url, 'audio') if audio_field else None
        return (segment, misses, img_bytes, aud_bytes, audio_url, failed)

    def apply(result):
        try:
            segment, misses, img_bytes, aud_bytes, audio_url, failed = result
            if not segment:
                why = _miss_reason(misses)
                _hotkey_none(mw, _PROVIDER_NADESHIKO, then, tried, 'No Nadeshiko sentence with image and audio (Req. Image & Audio is on).' if why == 'no_media' else _NO_READING_PRESS % ('Nadeshiko', reading) if why == 'reading' else 'No new Nadeshiko sentence found.' if held else 'No Nadeshiko results found.', notes)
                return
            if failed and cfg.get('nadeshiko_require_media', False):
                _hotkey_none(mw, _PROVIDER_NADESHIKO, then, tried, "The %s of Nadeshiko's sentence could not be downloaded (Req. Image & Audio is on)." % ' and '.join(failed), notes, failed=True)
                return
            col, note = _hotkey_note(mw, nid)
            if note is None:
                return
            failed = [kind for kind in failed if (image_field if kind == 'image' else audio_field) in note]
            if failed and (not append):
                _hotkey_none(mw, _PROVIDER_NADESHIKO, then, tried, _KEPT_PRESS + "The %s of Nadeshiko's sentence could not be downloaded." % ' and '.join(failed), notes, failed=True)
                return
            lost = ''.join(('\n(The %s could not be downloaded.)' % kind for kind in failed))
            if aud_bytes and audio_field:
                aud_bytes = audio_volume.at_volume(aud_bytes, _volume(cfg))
                if aud_bytes is None and (not append):
                    _hotkey_none(mw, _PROVIDER_NADESHIKO, then, tried, _KEPT_PRESS + _VOLUME_FAILED_PRESS, notes, failed=True)
                    return
                if aud_bytes is None:
                    lost += '\n(%s)' % _VOLUME_FAILED_PRESS

            def put(field: str, value: str, sep: str='<br>') -> None:
                note[field] = note[field] + sep + value if append and note[field] else value
            updated = False
            text = _nade_format_sentence(segment, lang, bold=bool(cfg.get('nadeshiko_bold', True)), furigana=bool(cfg.get('nadeshiko_furigana', False)), query=query_text, tail=bool(cfg.get('nadeshiko_bold_tail', True)))
            if sentence_field and sentence_field in note:
                put(sentence_field, _postprocess_sentence(text))
                updated = True
            translation = _nade_translation(segment, _nade_translation_lang(cfg))
            if translation_field and translation_field != sentence_field and (translation_field in note) and translation:
                put(translation_field, translation)
                updated = True
            media = col.media
            if not img_bytes:
                updated = _clear_missing_media(note, image_field, not append) or updated
            if not aud_bytes:
                updated = _clear_missing_media(note, audio_field, not append) or updated
            if img_bytes and image_field:
                img_tail = 'nade_%s%s' % (nid, _image_extension_from_bytes(img_bytes))
                img_media_name = media.write_data(ensure_media_filename_safe(img_tail), img_bytes)
                if append and image_field in note and note[image_field]:
                    put(image_field, f'<img src="{img_media_name}">', '')
                    updated = True
                elif add_image_to_note(note, image_field, img_media_name, replace=True):
                    updated = True
            if aud_bytes and audio_field:
                aud_tail = audio_volume.named(audio_url.split('/')[-1].split('?')[0] or 'nadeshiko.mp3', _volume(cfg))
                aud_media_name = media.write_data(ensure_media_filename_safe(aud_tail), aud_bytes)
                if append and audio_field in note and note[audio_field]:
                    put(audio_field, f'[sound:{aud_media_name}]', '')
                    updated = True
                elif add_audio_to_note(note, audio_field, aud_media_name, replace=True):
                    updated = True
            if updated:
                _hotkey_save(mw, col, note)
                mw.reset()
                showInfo(('Nadeshiko media (and sentence) appended to current card.' if append else 'Nadeshiko media (and sentence) added to current card.') + lost + _hotkey_notes(notes))
            else:
                showInfo('Nothing was updated.' + lost + _hotkey_notes(notes))
        except Exception as e:
            showWarning(f'Failed to add Nadeshiko media: {e}')
    _hotkey_search('Nadeshiko', fetch, apply, cancel=stop.set, on_error=lambda text: _hotkey_none(mw, _PROVIDER_NADESHIKO, then, tried, text, notes, failed=True))

def quick_add_subs_for_current_card(mw, then=None, tried=(), notes=(), append: bool=False) -> None:
    if _busy_refuse():
        return
    try:
        if getattr(mw, 'state', '') != 'review' or not getattr(getattr(mw, 'reviewer', None), 'card', None):
            showWarning('No active card to update.')
            return
        col = mw.col
        note = col.get_note(mw.reviewer.card.nid)
        cfg = _read_config()
        last = _read_last_settings() or {}
        last_subs = last.get('subs', {}) if isinstance(last.get('subs'), dict) else {}
        last_subs = _typed_fields(last_subs, [_note_type_id(note)])
        _hotkey_options(cfg, last_subs, 'subs_', ('cat_subs', 'cat_epub', 'cat_manga', 'cat_audio', 'cat_custom', 'require_audio', 'iplusone', 'furigana', 'bold', 'strip_names', 'context', 'context_audio', 'strip_book_numbers'), ('multi_count', 'context_before', 'context_after'))
        exact = bool(last_subs.get('exact', False))
        try:
            fields = list(note.keys())
        except Exception:
            fields = []
        query_field = _card_field(fields, [last_subs.get('query_field')], ['Front', 'Expression', 'Word', 'Term'])
        sentence_field = _card_field(fields, [last_subs.get('sentence_field'), cfg.get('subs_sentence_field')], ['Sentence1', 'Sentence', 'Text'], taken=(query_field,))
        source_field = str((last_subs.get('source_field') if 'source_field' in last_subs else cfg.get('subs_source_field')) or '').strip()
        if not sentence_field or sentence_field not in fields or sentence_field == query_field:
            _hotkey_refuse(mw, _PROVIDER_SUBS, then, tried, notes, 'Run the batch once, or set the sentence field in Settings.')
            return
        if not query_field or not sentence_field:
            _hotkey_refuse(mw, _PROVIDER_SUBS, then, tried, notes, 'Could not determine fields to update.')
            return
        held = held_sentences(note[sentence_field]) if append and note[sentence_field].strip() else None
        held_hits: List[Dict[str, Any]] = []
        q_text = get_field_value(note, query_field).strip()
        if not card_word(q_text)[0]:
            showInfo(f"Query field '{query_field}' is empty; nothing to do.")
            return
        reading_field = _hotkey_reading_field(fields, last_subs, cfg, query_field)
        reading_html = get_field_value(note, reading_field) if reading_field else ''
        if not _subs_iplusone(cfg) and reading_unreadable(reading_html, q_text):
            _hotkey_refuse(mw, _PROVIDER_SUBS, then, tried, notes, _BAD_READING_PRESS)
            return
        q_text = reading_query(q_text, reading_html)
        try:
            min_len = int(cfg.get('subs_min_length', 6))
        except Exception:
            min_len = 6
        try:
            max_len = int(cfg.get('subs_max_length', 0)) or None
        except Exception:
            max_len = None
        image_field = str((last_subs.get('image_field') if 'image_field' in last_subs else cfg.get('subs_image_field')) or '').strip()
        audio_field = str((last_subs.get('audio_field') if 'audio_field' in last_subs else cfg.get('subs_audio_field')) or '').strip()
        _sentence, source_field, image_field, audio_field = _off_the_word(query_field, sentence_field, source_field, image_field, audio_field)
        wants_image = bool(image_field and image_field in note)
        wants_audio = bool(audio_field and audio_field in note)
        nid = mw.reviewer.card.nid
        client = _subs_make_client(cfg, get_logger())
        not_iplusone: List[str] = []
        lost_custom: List[str] = []
        lost_audio: List[str] = []
        clips_missed: List[str] = []
        refused: List[str] = []
        unfit: List[str] = []
    except Exception as exc:
        showWarning(f'Failed to add an Aobana sentence: {exc}')
        return

    def fetch():
        try:
            client.ensure_running(autostart=bool(cfg.get('subs_autostart', True)))
            if _subs_iplusone(cfg):
                try:
                    client.iplusone_ready()
                except IPlusOneRefused as exc:
                    refused.append(str(exc))
                    raise
            diagnostics: List[Dict[str, Any]] = []
            try:
                rows = _subs_fetch_rows(client, cfg, q_text, exact, min_len, max_len, count=_subs_multi_count(cfg), held=held, held_hits=held_hits, diagnostics=diagnostics, not_iplusone=not_iplusone, lost_custom=lost_custom, lost_audio=lost_audio)
            except ReadingUnfit:
                unfit.append(q_text.split('＝', 1)[-1])
                return ([], [], False)
            if cfg.get('subs_context', False):
                for row in rows:
                    wrapped = _subs_context_html(client, row, _subs_context_span(cfg, 'subs_context_before', 2), _subs_context_span(cfg, 'subs_context_after', 1), bool(cfg.get('subs_furigana', True)), bool(cfg.get('subs_bold', True)), _subs_strip_names(cfg))
                    if wrapped:
                        row['_with_context'] = wrapped
            if wants_image:
                for row in rows:
                    if _subs_is_manga(row):
                        row['_page_image'] = client.page_image(int(row.get('rowid')))
            _subs_fetch_native_audio(client, rows, get_logger(), bool(cfg.get('subs_context', False)) and bool(cfg.get('subs_context_audio', True)))
            clips_missed.extend((line for line, hit in zip(_CLIP_LINES_PRESS, _clips_missed(client, (0,) * len(_CLIP_LINES), rows)) if hit))
            rows = _subs_with_clip(rows, cfg)
            return (rows, _titles_outside(diagnostics), any((d.get('has_results') for d in diagnostics)))
        finally:
            client.shutdown()

    def apply(result):
        try:
            rows, outside, had_rows = result
            sounds = [] if wants_audio else None
            gone = 'Title%s unavailable in Aobana: %s.' % ('' if len(outside) == 1 else 's', _titles_shown(outside)) if outside else ''
            all_gone = bool(outside) and len(outside) >= len(_limit_titles(cfg.get('subs_folder')))
            text, title = _subs_rendered(rows or [], bool(cfg.get('subs_furigana', True)), bool(cfg.get('subs_bold', True)), mw.col, get_logger(), sounds)
            if not text and held_hits:
                showInfo('No new Aobana sentence: the card has every one found.')
                return
            if not text:
                _hotkey_none(mw, _PROVIDER_SUBS, then, tried, (_NO_READING_PRESS % ('Aobana', unfit[0]) if unfit else _IPLUSONE_PRESS[not_iplusone[0]] if not_iplusone and not_iplusone[0] != 'none' else _CUSTOM_NEEDS_20_PRESS if lost_custom and lost_custom[0] == 'all' else _AUDIO_NEEDS_32_PRESS if lost_audio and lost_audio[0] == 'all' else gone if all_gone else 'No Aobana i+1 sentence found (i+1 only is on).' if _subs_iplusone(cfg) and (not not_iplusone) else ' '.join(['No Aobana sentence with audio found (Req. Audio is on).'] + clips_missed) if cfg.get('subs_require_audio') and had_rows else 'No Aobana results found.') + (' ' + gone if gone and (not all_gone) else ''), notes)
                return
            if not append and any((row.get('_clip_lost') for row in rows)):
                _hotkey_none(mw, _PROVIDER_SUBS, then, tried, _KEPT_PRESS + ' '.join(clips_missed), notes, failed=True)
                return
            col, note = _hotkey_note(mw, nid)
            if note is None:
                return
            updated = False
            if sentence_field in note:
                note[sentence_field] = note[sentence_field] + '<br>' + text if append and note[sentence_field] else text
                updated = True
            if source_field and title and (source_field in note):
                note[source_field] = note[source_field] + '<br>' + title if append and note[source_field] else title
                updated = True
            if wants_audio and sounds:
                updated = _subs_write_sounds(note, audio_field, sounds, replace=not append, append=append) or updated
            elif wants_audio:
                updated = _clear_missing_media(note, audio_field, not append) or updated
            image_note = ''
            manga = [row for row in rows if _subs_is_manga(row)]
            found = [row for row in manga if row.get('_page_image')]
            if wants_image and found:
                updated = _subs_write_page_images(col, note, image_field, [r['_page_image'] for r in found], [r.get('rowid') for r in found], replace=not append, append=append) or updated
            elif wants_image:
                updated = _clear_missing_media(note, image_field, not append) or updated
            if wants_image and len(found) < len(manga):
                image_note = '\n(This manga page has no image.)'
            if _reading_dropped(client):
                image_note += f'\n({_READING_NEEDS_20_PRESS})'
            if lost_custom:
                image_note += f'\n({_CUSTOM_NEEDS_20_PRESS})'
            if lost_audio:
                image_note += f'\n({_AUDIO_NEEDS_32_PRESS})'
            for line in clips_missed:
                image_note += f'\n({line})'
            if gone:
                image_note += f'\n({gone})'
            if updated:
                _hotkey_save(mw, col, note)
                mw.reset()
                showInfo(('Aobana sentence appended to current card.' if append else 'Aobana sentence added to current card.') + image_note + _hotkey_notes(notes))
            else:
                showInfo('Nothing was updated.' + _hotkey_notes(notes))
        except Exception as exc:
            showWarning(f'Failed to add an Aobana sentence: {exc}')

    def failed(text):
        if refused:
            showWarning(text + _hotkey_notes(notes))
        else:
            _hotkey_none(mw, _PROVIDER_SUBS, then, tried, text, notes, failed=True)
    _hotkey_search('Aobana', fetch, apply, poll=client.progress, cancel=client.cancel, on_error=failed)

def quick_append_subs_for_current_card(mw) -> None:
    quick_add_subs_for_current_card(mw, then=[], append=True)

def quick_append_nadeshiko_for_current_card(mw) -> None:
    quick_add_nadeshiko_for_current_card(mw, then=[], append=True)

def quick_append_immersionkit_for_current_card(mw) -> None:
    quick_add_immersionkit_for_current_card(mw, then=[], append=True)

def quick_add_immersionkit_for_current_card(mw, then=None, tried=(), notes=(), append: bool=False) -> None:
    if _busy_refuse():
        return
    try:
        if getattr(mw, 'state', '') != 'review' or not getattr(getattr(mw, 'reviewer', None), 'card', None):
            showWarning('No active card to update.')
            return
        col = mw.col
        note = col.get_note(mw.reviewer.card.nid)
        cfg = _read_config()
        last = _read_last_settings() or {}
        block = last.get('immersionkit', {}) if isinstance(last.get('immersionkit'), dict) else {}
        block = _typed_fields(block, [_note_type_id(note)])
        _hotkey_options(cfg, block, 'immersionkit_', [key for key, _attr in BackfillImagesDialog._IK_TOGGLES], [key for key, _attr in BackfillImagesDialog._IK_SPINS])
        try:
            names = list(note.keys())
        except Exception:
            names = []

        def field(name: str, guesses: List[str]) -> str:
            chosen = str((block.get(name) if name in block else cfg.get('immersionkit_' + name)) or '').strip()
            if chosen:
                return chosen if chosen in names else ''
            if name in block:
                return ''
            return next((g for g in guesses if g in names), '')
        query_field = _card_field(names, [block.get('query_field')], ['Front', 'Expression', 'Word', 'Term'])
        sentence_field = '' if block.get('sentence_field', None) == '' else _card_field(names, [block.get('sentence_field'), cfg.get('immersionkit_sentence_field')], ['Sentence1', 'Sentence', 'Text'], taken=(query_field,))
        image_field = field('image_field', ['Image1', 'Picture', 'Image', 'Images'])
        audio_field = field('audio_field', ['Audio1', 'Audio', 'Sound', '音声'])
        translation_field = field('translation_field', [])
        source_field = field('source_field', [])
        sentence_field, image_field, audio_field, translation_field, source_field = _off_the_word(query_field, sentence_field, image_field, audio_field, translation_field, source_field)
        q_text = get_field_value(note, query_field).strip() if query_field else ''
        if not card_word(q_text)[0]:
            showInfo(f"Query field '{query_field}' is empty; nothing to do." if query_field else 'Could not determine the query field.')
            return
        reading_field = _hotkey_reading_field(names, block, cfg, query_field)
        reading_html = get_field_value(note, reading_field) if reading_field else ''
        if reading_unreadable(reading_html, q_text):
            _hotkey_refuse(mw, _PROVIDER_IMMERSIONKIT, then, tried, notes, _BAD_READING_PRESS)
            return
        q_text, reading = card_word(q_text, reading_html)
        held = {field_plain(strip_context(line)) for line in split_field_lines(note[sentence_field])} if append and sentence_field and note[sentence_field].strip() else None
        nid = mw.reviewer.card.nid
        exact = bool(block.get('exact', False))
        stop = threading.Event()
        client = ImmersionKitClient(sleep=stop.wait)
    except Exception as exc:
        showWarning(f'Failed to add an Immersion Kit sentence: {exc}')
        return

    def fetch():
        misses: List[str] = []
        example = _ik_fetch_example(client, cfg, q_text, exact, held=held, misses=misses, reading=reading)
        if not example or stop.is_set():
            return (None, misses, {})
        context = _ik_context(client, example, cfg) if sentence_field or image_field or audio_field else ([], [])
        got: Dict[str, Any] = {}
        if sentence_field:
            got['sentence'] = _ik_sentence_html(client, example, cfg, context, q_text)
        if source_field and (not stop.is_set()):
            got['source'] = client.title_of(str(example.get('title', '') or ''))
        for kind, target in (('image', image_field), ('sound', audio_field)):
            if target and (not stop.is_set()):
                got[kind] = _ik_media(client, example, context, kind, cfg)
        return (example, misses, got)

    def apply(result):
        try:
            example, misses, got = result
            lost = ''
            if not example:
                why = _miss_reason(misses)
                _hotkey_none(mw, _PROVIDER_IMMERSIONKIT, then, tried, 'No Immersion Kit sentence with an image (Req. Image is on).' if why == 'no_image' else _NO_READING_PRESS % ('Immersion Kit', reading) if why == 'reading' else 'No new Immersion Kit sentence found.' if held else 'No Immersion Kit results found.', notes)
                return
            if cfg.get('immersionkit_require_image', False) and any((item is example and data is None for item, data in got.get('image') or [])):
                _hotkey_none(mw, _PROVIDER_IMMERSIONKIT, then, tried, "The image of Immersion Kit's sentence could not be downloaded (Req. Image is on).", notes, failed=True)
                return
            col, note = _hotkey_note(mw, nid)
            if note is None:
                return
            kept, files = ([], {})
            for kind, target, word in (('image', image_field, 'image'), ('sound', audio_field, 'audio')):
                named = got.get(kind) or [] if target and target in note else []
                came = [(item, ik.media_name(item, kind), data) for item, data in named if data]
                if _ik_lost(example, named, [item for item, _name, _data in came]):
                    kept.append("The %s of Immersion Kit's sentence could not be downloaded." % word)
                if len(came) < len(named):
                    lost += '\n(The %s could not be downloaded.)' % word
                if kind == 'sound':
                    turned = [(item, audio_volume.named(name, _volume(cfg)), audio_volume.at_volume(data, _volume(cfg))) for item, name, data in came]
                    came = [one for one in turned if one[2]]
                    if len(came) < len(turned):
                        lost += '\n(%s)' % _VOLUME_FAILED_PRESS
                        if not kept and _ik_lost(example, named, [item for item, _name, _data in came]):
                            kept.append(_VOLUME_FAILED_PRESS)
                files[kind] = came
            if kept and (not append):
                _hotkey_none(mw, _PROVIDER_IMMERSIONKIT, then, tried, _KEPT_PRESS + ' '.join(kept), notes, failed=True)
                return

            def put(field: str, value: str, sep: str='<br>') -> None:
                note[field] = note[field] + sep + value if append and note[field] else value
            updated = False
            if sentence_field and sentence_field in note:
                put(sentence_field, got.get('sentence', ''))
                updated = True
            translation = str(example.get('translation', '') or '').strip()
            if translation_field and translation_field != sentence_field and (translation_field in note) and translation:
                put(translation_field, translation)
                updated = True
            if source_field and source_field in note and (got.get('source') or not append):
                put(source_field, got.get('source', ''))
                updated = True
            for kind, target, tag in (('image', image_field, '<img src="%s">'), ('sound', audio_field, '[sound:%s]')):
                if not target or target not in note:
                    continue
                names = [col.media.write_data(ensure_media_filename_safe(name), data) for _item, name, data in files[kind]]
                if names:
                    put(target, ''.join((tag % name for name in names)), '')
                    updated = True
                else:
                    updated = _clear_missing_media(note, target, not append) or updated
            if updated:
                _hotkey_save(mw, col, note)
                mw.reset()
                showInfo(('Immersion Kit sentence appended to current card.' if append else 'Immersion Kit sentence added to current card.') + lost + _hotkey_notes(notes))
            else:
                showInfo('Nothing was updated.' + lost + _hotkey_notes(notes))
        except Exception as exc:
            showWarning(f'Failed to add an Immersion Kit sentence: {exc}')
    _hotkey_search('Immersion Kit', fetch, apply, cancel=stop.set, on_error=lambda text: _hotkey_none(mw, _PROVIDER_IMMERSIONKIT, then, tried, text, notes, failed=True))
_QUICK_ADD = {_PROVIDER_NADESHIKO: quick_add_nadeshiko_for_current_card, _PROVIDER_SUBS: quick_add_subs_for_current_card, _PROVIDER_IMMERSIONKIT: quick_add_immersionkit_for_current_card}
