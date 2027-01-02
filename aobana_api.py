from __future__ import annotations
import os
import random
import re
from html.parser import HTMLParser
import socket
import subprocess
import threading
import time
import unicodedata
import urllib.parse as urllib_parse
from typing import Any, Callable, Dict, List, Optional, Tuple, Union
import requests
from .audio_volume import at_volume
from .discovery import DEFAULT_PYTHON, DiscoveryError, resolve
DEFAULT_BASE_URL = 'http://127.0.0.1:5010'
_STARTUP_TIMEOUT_S = 90.0
_STARTUP_POLL_S = 0.05
_PORT_CHECK_S = 0.1
_PROBE_TIMEOUT_S = 2.0
_SPARE_PORTS = tuple((port for port in range(5011, 5040) if port != 5020))

def own_port_url(url: str) -> bool:
    parsed = urllib_parse.urlsplit(str(url or '').strip())
    try:
        port = parsed.port
    except ValueError:
        return False
    return parsed.scheme == 'http' and parsed.hostname == '127.0.0.1' and (parsed.path in ('', '/')) and (port == 5010 or port in _SPARE_PORTS)

def _port_open(host: str, port: int, timeout: float) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        return sock.connect_ex((host, port)) == 0
    except Exception:
        return False
    finally:
        try:
            sock.close()
        except Exception:
            pass

def _port_bindable(host: str, port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name != 'nt':
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()
_SEARCH_TIMEOUT_S = 120.0
_LONG_SEARCH_TIMEOUT_S = 3600.0
_CLIENT_TOKEN = 'reibun-%d' % os.getpid()
_PROGRESS_TIMEOUT_S = 5.0
_CREATE_NEW_CONSOLE = 16
_CREATE_NO_WINDOW = 134217728
_SW_SHOWMINNOACTIVE = 7

class AobanaError(Exception):
    pass
BUSY_MESSAGE = 'Aobana is indexing your library. Try again when it has finished.'
TITLES_GONE = 'Folder or title unavailable in Aobana: '
TITLE_MEDIA = {'subs': 'Subtitles', 'epub': 'Books', 'manga': 'Manga', 'audio': 'Audiobooks', 'custom': 'Custom'}

def title_label(title: str) -> str:
    media, parted, name = title.partition('::')
    return '%s (%s)' % (name, TITLE_MEDIA[media]) if parted and media in TITLE_MEDIA else title
NO_KNOWN_WORDS_MESSAGE = 'i+1 only needs your known words in Aobana, and it has none yet. In Aobana, import them under Settings → Data → Known words, or untick i+1 only.'
IPLUSONE_NEEDS_20 = 'i+1 only needs Aobana 2.0 or later.'
IPLUSONE_UNKNOWN = 'Could not tell whether Aobana can pick i+1 sentences: it did not respond in time, or its response could not be read. Try again.'
NO_ANSWER_MESSAGE = 'Aobana did not respond in time. Try again.'

class IPlusOneRefused(AobanaError):
    pass

class NoKnownWords(IPlusOneRefused):
    pass

class AobanaBusy(AobanaError):
    pass

class AobanaNoAnswer(AobanaError):
    pass

class ReadingUnfit(Exception):
    pass

def _raise_if_busy(resp):
    if resp.status_code != 503:
        return
    try:
        busy = bool(resp.json().get('busy'))
    except Exception:
        busy = False
    if busy:
        raise AobanaBusy(BUSY_MESSAGE)

class SearchResults(list):

    def __init__(self, rows, outside_media=None, global_total=None, learn=None) -> None:
        super().__init__(rows)
        self.outside_media = outside_media if isinstance(outside_media, list) else []
        self.global_total = global_total
        self.learn = learn if isinstance(learn, dict) else None
_ADJACENT_BOLD_RE = re.compile('</b><b>', re.IGNORECASE)
_CLASSED_BOLD_RE = re.compile('<b\\s[^>]*>', re.IGNORECASE)
_RUBY_CLASS_RE = re.compile('<ruby[^>]*>', re.IGNORECASE)
_RT_RE = re.compile('<rt\\b[^>]*>(.*?)</rt\\s*>', re.IGNORECASE | re.DOTALL)
_RUBY_CLOSE_RE = re.compile('</ruby>', re.IGNORECASE)
_ANY_TAG_RE = re.compile('<[^>]+>')
_SOUND_TAG_RE = re.compile('\\[sound:[^\\]]*\\]')

def render_sentence(display_line: str, furigana: bool=True, bold: bool=True) -> str:
    text = unwrap_aobana_spans(display_line)
    if bold:
        text = _card_highlights(text, True)
        text = _ADJACENT_BOLD_RE.sub('', text)
    else:
        text = _card_highlights(text, False)
    if furigana:
        return _RUBY_CLASS_RE.sub('<ruby>', text).strip()
    text = _RT_RE.sub('', text)
    text = _RUBY_CLASS_RE.sub('', text)
    text = _RUBY_CLOSE_RE.sub('', text)
    return _anki_inert(text).strip()
_SPEAKER_TAG_RE = re.compile('(（[^（）]*）)')
_CUE_JOIN = '、'
_CUE_JOIN_BEFORE_3_5 = '・'

def _is_tag(part: str) -> bool:
    return part.startswith('（') and part.endswith('）')

def strip_speaker_tags(display_line: str):
    return _strip_speaker_tags(str(display_line or ''))

def _strip_speaker_tags(display_line: str):
    text = str(display_line or '')
    parts = [p for p in _SPEAKER_TAG_RE.split(text) if p]
    if not any((_is_tag(p) for p in parts)):
        return (text, True)
    if all((_is_tag(p) or not p.strip() for p in parts)):
        return (_CUE_JOIN.join((p[1:-1].strip() for p in parts if _is_tag(p))), True)
    segments = []
    current = ''
    has_content = False
    for i, part in enumerate(parts):
        if not _is_tag(part):
            current += part
            has_content = has_content or bool(part.strip())
            continue
        rest = parts[i + 1] if i + 1 < len(parts) else ''
        if rest and (not _is_tag(rest)) and rest.strip():
            if has_content:
                segments.append(current.strip())
                current, has_content = ('', False)
        else:
            current += part
    if current.strip():
        segments.append(current.strip())
    if len(segments) == 1:
        return (segments[0], True)
    return (''.join(('「%s」' % seg for seg in segments)), True)
_BN_D = '[0-9０-９]'
_BN_SPACE = ' \u3000\t'
_BN_CLASSES = (re.compile('^[\\(（]\\s*%s{1,3}\\s*[\\)）]' % _BN_D), re.compile('^[〔［\\[【]\\s*%s{1,3}\\s*[〕］\\]】]' % _BN_D), re.compile('^[①-⑳㉑-㉟㊱-㊿]'), re.compile('^(?:[＊\\*※]\\s*%s{1,4}|[\\(（]注\\s*%s{1,3}\\s*[\\)）]|注\\s*%s{1,3}(?!%s))' % (_BN_D, _BN_D, _BN_D, _BN_D)), re.compile('^[\\(（][一二三四五六七八九十百〇]{1,4}[\\)）]'))
_BN_STRIP = (re.compile('^(?:\\(\\s*{d}\\s*\\)|（\\s*{d}\\s*）|\\[\\s*{d}\\s*\\]|［\\s*{d}\\s*］|〔\\s*{d}\\s*〕|【\\s*{d}\\s*】)'.format(d=_BN_D + '{1,3}')), re.compile('^(?:\\([一二三四五六七八九十百〇]{1,4}\\)|（[一二三四五六七八九十百〇]{1,4}）)'), re.compile('^[①-⑳㉑-㉟㊱-㊿]'), re.compile('^(?:\\(注\\s*{d}\\s*\\)|（注\\s*{d}\\s*）)'.format(d=_BN_D + '{1,3}')), re.compile('^(?:注|[＊*※])\\s*[0-9０-９]{1,4}(?![0-9０-９])[ \\t\u3000]+'))
_BN_DIVIDER = re.compile('^[\\s＊*※†‡⁂⁑□■◻◼▪▫○●▲▼◆◇★☆―—─━\\-…・＝=~～〜]+$')
_BN_ARROW = re.compile('^[↩\\s]+$')
_BN_NUMBER = re.compile('^[0-9０-９]+$')
_BN_QUIZ = re.compile('^(?:正解|解答|回答|答え|Correct\\s+[Aa]nswer|Answer)\\s*[:：]', re.I)
_BN_DEPEND = re.compile('^(?:の|は|が|を|に|で|と|も|へ|や|か|より|から|まで|だけ|について|および|及び|または|又は|なら|では|とは)')
_BN_JAPANESE = re.compile('[ぁ-ゖァ-ヺ一-鿿㐀-䶿]')
_BN_END = re.compile('[。！？!?][」』）)\\]］】]*$')
_BN_HARD_KEEP = re.compile('^[0-9０-９]|^(?:対|年|月|日|万|億|兆|％|%|倍|人|つ|番|号|位)')
_BN_BLANK = re.compile('[（(［\\[]\\s*[）)］\\]]|【\\s*[0-9０-９]+\\s*】')
_BN_STRUCTURE = re.compile('(?:参照|同前|同上|頁|ページ|序の段|破の.*段|急の段)')
_BN_MORE = (re.compile('(?:\\({d}\\)|（{d}）|\\[{d}\\]|［{d}］|〔{d}〕|【{d}】)'.format(d=_BN_D + '{1,3}')), re.compile('[（(][一二三四五六七八九十百〇]{1,4}[）)]'), re.compile('[①-⑳㉑-㉟㊱-㊿]'))

def book_note_number(text: str):
    s = str(text or '').strip()
    lead = s.lstrip(_BN_SPACE)
    got = next((m for rx in _BN_CLASSES for m in [rx.match(lead)] if m), None)
    if got is not None:
        rest = lead[got.end():].lstrip(_BN_SPACE)
        if not rest or _BN_NUMBER.match(rest) or _BN_QUIZ.match(rest):
            return ('drop', 0)
    if _BN_DIVIDER.match(s) or _BN_ARROW.match(s):
        return ('drop', 0)
    m = next((m for rx in _BN_STRIP for m in [rx.match(s)] if m), None)
    if m is None:
        return ('keep', 0)
    rest = s[m.end():].lstrip(_BN_SPACE)
    if not rest or _BN_DEPEND.match(rest) or _BN_HARD_KEEP.match(rest):
        return ('keep', 0)
    if not _BN_END.search(rest) or not _BN_JAPANESE.search(rest):
        return ('keep', 0)
    if rest[0] in '、，,・／/〜～－-＝=+＋×÷:：' or _BN_BLANK.search(rest):
        return ('keep', 0)
    if any((rx.search(rest) for rx in _BN_MORE)) or _BN_STRUCTURE.search(rest):
        return ('keep', 0)
    return ('strip', len(s) - len(rest))

def strip_book_number(display_line: str):
    html = str(display_line or '')
    plain = field_plain(html)
    kind, n = book_note_number(plain)
    if kind == 'drop':
        return (html, False)
    if kind == 'keep':
        return (html, True)
    prefix = plain.strip()[:n]
    body = html.strip()
    if not body.startswith(prefix):
        return (html, True)
    return (body[len(prefix):], True)
_ANKI_SYNTAX_RE = re.compile('\\{(?=\\{)|\\[(?=sound:)')
_ANKI_INERT_CHARREFS = {'123': '{', 'x7b': '{', '91': '[', 'x5b': '['}

def _anki_inert(html: str) -> str:
    return _ANKI_SYNTAX_RE.sub(lambda m: f'<span>{m.group(0)}</span>', html)

class _CardHTML(HTMLParser):

    def __init__(self, highlights=None):
        super().__init__(convert_charrefs=False)
        self.highlights = highlights
        self.parts = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        classes = values.get('class', '').split()
        opening, closing = (self.get_starttag_text(), f'</{tag}>')
        if tag == 'span':
            if 'hl-tail' in classes or 'hl-tail-p' in classes:
                if self.highlights is not None:
                    opening, closing = ('<b>', '</b>') if self.highlights and 'hl-tail' in classes else ('', '')
            elif values.get('style') and (not any((c.startswith('custom-') for c in classes))):
                pass
            else:
                opening, closing = ('', '')
        elif tag == 'b' and self.highlights is not None:
            opening, closing = ('<b>', '</b>') if self.highlights else ('', '')
        self.parts.append(opening)
        if tag not in ('br', 'hr', 'img', 'wbr', 'input', 'meta', 'link'):
            self.stack.append((tag, closing))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in ('br', 'hr', 'img', 'wbr', 'input', 'meta', 'link'):
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1][0] == tag:
            self.parts.append(self.stack.pop()[1])

    def handle_data(self, data):
        self.parts.append(data)

    def handle_entityref(self, name):
        self.parts.append(f'&{name};')

    def handle_charref(self, name):
        self.parts.append(_ANKI_INERT_CHARREFS.get(name.lower()) or f'&#{name};')

def unwrap_aobana_spans(html: str) -> str:
    parser = _CardHTML()
    parser.feed(str(html or ''))
    parser.close()
    return _anki_inert(''.join(parser.parts))

def _card_highlights(html, bold):
    parser = _CardHTML(bold)
    parser.feed(html)
    parser.close()
    return _anki_inert(''.join(parser.parts))

def plain_text(display_line: str) -> str:
    return _ANY_TAG_RE.sub('', str(display_line or '')).strip()

class NativeClip(bytes):
    name = None
    volume = 100
    source = None
_CLIP_BYTES = 16 * 1024 * 1024

def _silent_opus(data: bytes) -> bool:
    at = skip = last = 0
    opus = False
    while data[at:at + 4] == b'OggS' and at + 27 <= len(data):
        body = at + 27 + data[at + 26]
        if data[body:body + 8] == b'OpusHead':
            opus, skip = (True, int.from_bytes(data[body + 10:body + 12], 'little'))
        last = max(last, int.from_bytes(data[at + 6:at + 14], 'little', signed=True))
        at = body + sum(data[at + 27:body])
    return opus and at >= len(data) and (last <= skip)

def book_clip_name(row) -> str:
    import hashlib
    import json
    span = (row.get('audio') or [{}])[0] if isinstance(row.get('audio'), list) else {}
    span = span if isinstance(span, dict) else {}
    line = [str(row.get('file') or ''), span.get('start'), span.get('end')]
    return 'aobana_book_' + hashlib.sha256(json.dumps(line, ensure_ascii=False).encode('utf-8')).hexdigest()[:24] + '.ogg'

class AobanaClient:

    def __init__(self, base_url: str=DEFAULT_BASE_URL, project_dir: str='', python_exe: str=DEFAULT_PYTHON, window: str='hidden', logger: Any=None, on_move: Optional[Callable[[str], None]]=None) -> None:
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip('/')
        self._may_move = own_port_url(self.base_url)
        self._on_move = on_move
        self.project_dir = str(project_dir or '').strip()
        self.python_exe = str(python_exe or DEFAULT_PYTHON).strip() or DEFAULT_PYTHON
        self.started_from = ''
        self.window = window if window in ('visible', 'minimized', 'hidden') else 'hidden'
        self.logger = logger
        self._proc: Optional[subprocess.Popen] = None
        self._owns_server = False
        self._request_lock = threading.Lock()
        self.context_missing_reason = ''
        self.context_rows: List[Dict[str, Any]] = []
        self.volume = 100
        self.volume_failed = 0
        self.cuts_failed = 0
        self.no_ffmpeg = 0
        self.clips_gone = 0
        self.clips_lost = 0
        self._outside: Dict[tuple, List[str]] = {}
        self._searching: Optional[Dict[str, Any]] = None
        self._capabilities: Optional[Dict[str, Any]] = None
        self._capabilities_failed = False
        self.reading_dropped = 0
        self.reading_unfit = 0
        self._cancelled = threading.Event()

    @property
    def owns_server(self) -> bool:
        return self._owns_server

    def probe(self, timeout: float=_PROBE_TIMEOUT_S) -> bool:
        try:
            resp = requests.get(self.base_url + '/api/episodes', timeout=timeout)
            return resp.status_code == 200
        except Exception:
            return False

    def port_is_open(self, timeout: float=0.5) -> bool:
        return _port_open(*self._address(), timeout)

    def _address(self) -> Tuple[str, int]:
        parsed = urllib_parse.urlsplit(self.base_url)
        return (parsed.hostname or '127.0.0.1', parsed.port or (443 if parsed.scheme == 'https' else 80))

    def _move_to_spare_port(self, why: str) -> None:
        host, port = self._address()
        self._may_move = False
        for spare in _SPARE_PORTS:
            if _port_bindable(host, spare) and (not _port_open(host, spare, _PORT_CHECK_S)):
                self._log('info', 'Port %d %s, so Aobana starts on port %d from now on' % (port, why, spare))
                self.base_url = 'http://%s:%d' % (host, spare)
                if self._on_move is not None:
                    try:
                        self._on_move(self.base_url)
                    except Exception as exc:
                        self._log('error', 'Could not keep port %d: %s' % (spare, exc))
                return
        raise AobanaError('Port %d %s, and ports %d to %d are taken too.\nClose a program that uses one of them and try again.' % (port, why, _SPARE_PORTS[0], _SPARE_PORTS[-1]))

    def ensure_running(self, autostart: bool=True, tick: Optional[Callable[[], None]]=None) -> bool:
        self._check_cancelled()
        port_open = self.port_is_open(timeout=_PORT_CHECK_S)
        if port_open and self.probe():
            return True
        if not autostart:
            raise AobanaError('Aobana is not running at %s, and auto-start is off.\nStart it yourself, or turn on "Start Aobana automatically" in Settings.' % self.base_url)
        try:
            install = resolve(self.project_dir, self.python_exe)
        except DiscoveryError as exc:
            raise AobanaError(str(exc))
        if port_open and self._may_move:
            self._move_to_spare_port('is taken by another program')
        elif port_open:
            raise AobanaError('Something is already listening on %s but is not responding as Aobana.\nClose it, or start Aobana yourself, and try again.' % self.base_url)
        self._launch(install)
        if self._wait_for_start(tick):
            return True
        if self._may_move and (not _port_bindable(*self._address())):
            self._move_to_spare_port('cannot be used on this computer')
            self._launch(install)
            if self._wait_for_start(tick):
                return True
        raise AobanaError('Aobana exited while starting up. Run it by hand to see why.')

    def _wait_for_start(self, tick: Optional[Callable[[], None]]) -> bool:
        deadline = time.time() + _STARTUP_TIMEOUT_S
        while time.time() < deadline:
            if self._cancelled.is_set():
                self.shutdown()
                self._check_cancelled()
            proc = self._proc
            if proc is not None and proc.poll() is not None:
                self._owns_server = False
                self._proc = None
                return False
            if self.port_is_open(timeout=_PORT_CHECK_S) and self.probe(timeout=1.0):
                return True
            if tick:
                try:
                    tick()
                except Exception:
                    pass
            self._cancelled.wait(_STARTUP_POLL_S)
        self.shutdown()
        raise AobanaError('Aobana did not respond within %d seconds of starting.' % int(_STARTUP_TIMEOUT_S))

    def _check_cancelled(self) -> None:
        if self._cancelled.is_set():
            raise AobanaError('Canceled.')

    @staticmethod
    def server_argv(python: str) -> List[str]:
        return [python, '-m', 'aobana.server.app']

    def _launch(self, install) -> None:
        parsed = urllib_parse.urlsplit(self.base_url)
        env = dict(os.environ, AOBANA_DEBUG='0', AOBANA_CLIENT='reibun')
        for key in ('PYTHONHOME', 'PYTHONPATH', 'PYTHONSTARTUP', 'PYTHONSAFEPATH', 'VIRTUAL_ENV'):
            env.pop(key, None)
        if parsed.port:
            env['AOBANA_PORT'] = str(parsed.port)
        argv = self.server_argv(install.python)
        kwargs: Dict[str, Any] = {'cwd': install.program_dir, 'env': env}
        if os.name == 'nt':
            if self.window == 'hidden':
                kwargs['creationflags'] = _CREATE_NO_WINDOW
            else:
                kwargs['creationflags'] = _CREATE_NEW_CONSOLE
                if self.window == 'minimized':
                    si = subprocess.STARTUPINFO()
                    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                    si.wShowWindow = _SW_SHOWMINNOACTIVE
                    kwargs['startupinfo'] = si
        else:
            kwargs['start_new_session'] = True
        try:
            self._proc = subprocess.Popen(argv, **kwargs)
        except Exception as exc:
            raise AobanaError("Could not start Aobana with '%s':\n%s" % (install.python, exc))
        self._owns_server = True
        self.started_from = install.program_dir
        self._log('info', 'Started Aobana on port %s (pid %s) from %s (%s), with %s' % (self._address()[1], self._proc.pid, install.program_dir, install.where, install.python))

    def shutdown(self) -> None:
        proc, self._proc = (self._proc, None)
        owned, self._owns_server = (self._owns_server, False)
        if proc is None or not owned:
            return
        if proc.poll() is not None:
            return
        try:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], creationflags=_CREATE_NO_WINDOW, capture_output=True)
            else:
                try:
                    os.killpg(os.getpgid(proc.pid), 15)
                except Exception:
                    proc.terminate()
        except Exception as exc:
            self._log('error', 'Failed to stop Aobana (pid %s): %s' % (proc.pid, exc))
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        self._log('info', 'Stopped Aobana (pid %s)' % proc.pid)

    def _log(self, level: str, message: str) -> None:
        if self.logger is None:
            return
        try:
            getattr(self.logger, level)(message)
        except Exception:
            pass

    def search(self, query: str, *, exact: bool=False, media: str='all', limit: int=100, sort: str='recommended', folder: Union[str, List[str]]='', learn: str='') -> SearchResults:
        if '＝' in query and (not self.reading_search()):
            if not self.capabilities_known:
                raise AobanaNoAnswer(NO_ANSWER_MESSAGE)
            query = query.split('＝', 1)[0]
            self.reading_dropped += 1
        params = {'q': query, 'limit': max(1, int(limit)), 'sort': sort, 'media': media, 'client': _CLIENT_TOKEN}
        if exact:
            params['exact'] = 'on'
        if folder:
            params['folder'] = folder
        if learn:
            params['learn'] = learn
        if sort == 'random':
            params['seed'] = random.randrange(1, 2 ** 31)
        self._check_cancelled()
        with self._request_lock:
            self._check_cancelled()
            self._searching = params
            try:
                resp = requests.get(self.base_url + '/api/search', params=params, timeout=_LONG_SEARCH_TIMEOUT_S)
            except requests.Timeout:
                raise AobanaError('Aobana did not finish this search within an hour.')
            except requests.ConnectionError:
                raise AobanaError('Aobana stopped responding during the search.')
            except Exception as exc:
                raise AobanaError('Aobana request failed: %s' % exc)
            finally:
                self._searching = None
        if resp.status_code == 499:
            raise AobanaError('Aobana canceled the query — something else is searching from this machine at the same time.')
        _raise_if_busy(resp)
        if resp.status_code == 409 and learn:
            raise NoKnownWords(NO_KNOWN_WORDS_MESSAGE)
        if resp.status_code != 200:
            raise AobanaError('Aobana returned HTTP %s' % resp.status_code)
        try:
            payload = resp.json()
        except Exception:
            payload = None
        if not isinstance(payload, dict):
            raise AobanaError('Aobana returned a response that was not JSON.')
        if payload.get('aborted'):
            raise AobanaError('Aobana canceled the query.')
        if '＝' in query and isinstance(payload.get('reading_dropped'), list) and payload['reading_dropped']:
            self.reading_unfit += 1
            raise ReadingUnfit(query)
        results = payload.get('results')
        if isinstance(results, list):
            results = [row for row in results if isinstance(row, dict)]
            for row in results:
                if isinstance(row.get('display_line'), str):
                    row['display_line'] = unwrap_aobana_spans(_CLASSED_BOLD_RE.sub('<b>', row['display_line']))
                elif 'display_line' in row:
                    row['display_line'] = ''
        return SearchResults(results if isinstance(results, list) else [], payload.get('outside_media'), payload.get('global_total'), payload.get('learn') if learn else None)

    @property
    def capabilities_known(self) -> bool:
        return self._capabilities is not None

    def media_kinds(self) -> List[str]:
        kinds = self._capability().get('media')
        if isinstance(kinds, list):
            return [str(kind) for kind in kinds]
        return ['subs', 'epub', 'manga']

    def reading_search(self) -> bool:
        version = str(self._capability().get('version') or '')
        try:
            return tuple((int(p) for p in version.split('.')[:2])) >= (2, 0)
        except ValueError:
            return False

    def iplusone_ready(self) -> None:
        if not isinstance(self._capability().get('known_words'), dict):
            raise IPlusOneRefused(IPLUSONE_UNKNOWN if self._capabilities_failed else IPLUSONE_NEEDS_20)
        try:
            resp = requests.get(self.base_url + '/api/known-words', timeout=_PROGRESS_TIMEOUT_S)
        except Exception:
            raise IPlusOneRefused(IPLUSONE_UNKNOWN)
        try:
            _raise_if_busy(resp)
        except AobanaBusy:
            raise IPlusOneRefused(BUSY_MESSAGE)
        try:
            available = resp.status_code == 200 and resp.json().get('available') is True
        except Exception:
            available = False
        if not available:
            raise NoKnownWords(NO_KNOWN_WORDS_MESSAGE)

    def _capability(self) -> Dict[str, Any]:
        if self._capabilities is None:
            try:
                resp = requests.get(self.base_url + '/api/capabilities', timeout=_PROGRESS_TIMEOUT_S)
                data = resp.json() if resp.status_code == 200 else None
            except Exception:
                data = None
            if not isinstance(data, dict):
                self._capabilities_failed = True
                return {}
            self._capabilities, self._capabilities_failed = (data, False)
        return self._capabilities

    def cancel(self) -> None:
        self._cancelled.set()
        if self._owns_server:
            self.shutdown()
            return
        try:
            requests.post(self.base_url + '/api/search/cancel', params={'client': _CLIENT_TOKEN}, headers={'X-Aobana': '1'}, json={}, timeout=_PROGRESS_TIMEOUT_S)
        except Exception as exc:
            self._log('error', 'Could not cancel the Aobana search: %s' % exc)

    def progress(self) -> Optional[float]:
        params = self._searching
        if not params:
            return None
        try:
            resp = requests.get(self.base_url + '/api/search/progress', params=params, timeout=_PROGRESS_TIMEOUT_S)
            data = resp.json()
        except Exception:
            return None
        if not isinstance(data, dict) or not data.get('running'):
            return None
        try:
            return max(0.0, float(data.get('remaining')))
        except (TypeError, ValueError):
            return None

    def titles(self) -> List[str]:
        with self._request_lock:
            try:
                resp = requests.get(self.base_url + '/api/search', params={'q': '', 'limit': 1, 'media': 'all'}, timeout=_SEARCH_TIMEOUT_S)
            except Exception as exc:
                raise AobanaError("Could not get Aobana's titles: %s" % exc)
            _raise_if_busy(resp)
            try:
                resp.raise_for_status()
                payload = resp.json()
            except Exception as exc:
                raise AobanaError("Could not get Aobana's titles: %s" % exc)
        names = payload.get('all_folders') if isinstance(payload, dict) else None
        return [str(name) for name in names or [] if name]

    def titles_outside(self, titles: List[str], media: str) -> List[str]:
        key = (tuple(titles), media)
        if key not in self._outside:
            with self._request_lock:
                try:
                    resp = requests.get(self.base_url + '/api/search', params={'q': '', 'limit': 1, 'media': media, 'folder': list(titles)}, timeout=_SEARCH_TIMEOUT_S)
                    names = resp.json().get('outside_media') if resp.status_code == 200 else None
                except Exception:
                    names = None
            self._outside[key] = [str(name) for name in names] if isinstance(names, list) else []
        return self._outside[key]

    def _library_get(self, path: str) -> Dict[str, Any]:
        with self._request_lock:
            try:
                resp = requests.get(self.base_url + path, timeout=_SEARCH_TIMEOUT_S)
                _raise_if_busy(resp)
                resp.raise_for_status()
                data = resp.json()
                if not isinstance(data, dict):
                    raise ValueError('not an object')
                return data
            except AobanaError:
                raise
            except Exception as exc:
                raise AobanaError("Could not check Aobana's library: %s" % exc)

    def empty_search_reason(self, diagnostics: List[Dict[str, Any]], selected_media: List[str], iplusone: bool=False, titles: int=0) -> str:
        state = self._library_get('/api/library/outdated')
        if state.get('has_database') is False:
            return 'Aobana has no database. Index the library in Aobana.'
        settings = self._library_get('/api/library/settings')
        media = settings.get('media') or {}
        names = {'subs': 'Subtitles', 'books': 'Books', 'manga': 'Manga', 'audio': 'Audiobooks', 'custom': 'Custom'}
        disabled = [names[kind] for kind in selected_media if media.get(kind) is False]
        outside = list(dict.fromkeys((str(name) for d in diagnostics for name in d.get('outside_media', []))))
        messages = []
        if disabled:
            messages.append('Turned off in Aobana: ' + ', '.join(disabled) + '.')
        if outside:
            messages.append(TITLES_GONE + ', '.join(map(title_label, outside)) + '.')
        if messages and (disabled or len(outside) >= titles):
            return '\n'.join(messages)
        if state.get('has_database') is not True or not all((kind in media for kind in selected_media)):
            messages.append('Aobana returned no results; its library status could not be confirmed.')
        elif iplusone:
            messages.append('No i+1 sentence in the selected Aobana corpora.')
        else:
            messages.append('No matches in the selected Aobana corpora.')
        return '\n'.join(messages)

    def context(self, row: Dict[str, Any], before: int, after: int) -> Optional[tuple]:
        params = {'rowid': int(row.get('rowid')), 'file': str(row.get('file') or ''), 'q': '', 'media': str(row.get('media_type') or ''), 'before': max(0, int(before)), 'after': max(0, int(after))}
        with self._request_lock:
            try:
                resp = requests.get(self.base_url + '/api/context', params=params, timeout=_SEARCH_TIMEOUT_S)
            except Exception as exc:
                raise AobanaError('Aobana context request failed: %s' % exc)
        _raise_if_busy(resp)
        if resp.status_code != 200:
            raise AobanaError('Aobana context returned HTTP %s' % resp.status_code)
        try:
            payload = resp.json()
        except Exception:
            payload = None
        if not isinstance(payload, dict):
            raise AobanaError('Aobana context returned a response that was not JSON.')
        lines, match = (payload.get('lines'), payload.get('match'))
        self.context_missing_reason = ''
        rows = payload.get('rows')
        self.context_rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
        if not isinstance(lines, list):
            self.context_missing_reason = 'old_server'
            return None
        lines = [unwrap_aobana_spans(line) if isinstance(line, str) else line for line in lines]
        if not isinstance(match, int) or not 0 <= match < len(lines):
            self.context_missing_reason = 'outside_window'
            return None
        text = payload.get('text')
        return (lines, match, text if isinstance(text, str) else None)

    def page_image(self, rowid: int) -> Optional[bytes]:
        with self._request_lock:
            try:
                resp = requests.get('%s/manga/page/%d' % (self.base_url, int(rowid)), timeout=_SEARCH_TIMEOUT_S)
            except Exception as exc:
                raise AobanaError('Aobana page image request failed: %s' % exc)
        if resp.status_code == 404:
            return None
        _raise_if_busy(resp)
        if resp.status_code != 200:
            raise AobanaError('Aobana page image returned HTTP %s' % resp.status_code)
        if not str(resp.headers.get('Content-Type', '')).startswith('image/'):
            return None
        return resp.content or None

    def native_audio(self, row):
        if not row.get('audio'):
            return None
        said = self.cuts_failed + self.clips_gone
        try:
            with self._request_lock:
                if row.get('media_type') == 'audio':
                    return self._clip('/api/audiobook/clip/aobana-book-%d.ogg' % int(row.get('rowid')), book_clip_name(row), book=True)
        except AobanaBusy:
            raise
        except Exception as error:
            self.clips_lost += self.cuts_failed + self.clips_gone == said
            if self.logger:
                self.logger.error('Aobana native audio missing for row %s: %s' % (row.get('rowid'), error))
        return None

    def _clip(self, url, name, book=False):
        with requests.get(self.base_url + url, timeout=_SEARCH_TIMEOUT_S, stream=True, allow_redirects=False) as result:
            if result.status_code == 503:
                try:
                    busy = result.json().get('busy') is True
                except Exception:
                    busy = False
                if busy:
                    raise AobanaBusy(BUSY_MESSAGE)
            if name and result.status_code in (502, 503):
                self.cuts_failed += 1
                self.no_ffmpeg += result.status_code == 503
            if book and result.status_code == 404:
                self.clips_gone += 1
            result.raise_for_status()
            if result.status_code != 200 or result.headers.get('Content-Type', '').split(';')[0] != 'audio/ogg':
                self.clips_lost += 1
                return None
            chunks, size = ([], 0)
            for chunk in result.iter_content(65536):
                size += len(chunk)
                if size > _CLIP_BYTES:
                    self.clips_lost += 1
                    return None
                chunks.append(chunk)
            content = b''.join(chunks)
            if not content.startswith(b'OggS'):
                self.clips_lost += 1
                return None
            if _silent_opus(content):
                self.cuts_failed += bool(name)
                return None
            quieter = at_volume(content, self.volume)
            if quieter is None:
                self.volume_failed += 1
                return None
            clip = NativeClip(quieter)
            clip.name, clip.volume, clip.source = (name, self.volume, content)
            return clip

    def locate(self, pieces: List[str], media: str='') -> List[Dict[str, Any]]:
        params = {'text': list(pieces)}
        if media:
            params['media'] = media
        with self._request_lock:
            try:
                resp = requests.get(self.base_url + '/api/locate', params=params, timeout=_SEARCH_TIMEOUT_S)
            except Exception as exc:
                raise AobanaError('Aobana locate request failed: %s' % exc)
        if resp.status_code == 404:
            raise AobanaError('This Aobana is too old for Add context (needs /api/locate). Restart it.')
        _raise_if_busy(resp)
        if resp.status_code != 200:
            raise AobanaError('Aobana locate returned HTTP %s' % resp.status_code)
        try:
            rows = resp.json().get('rows')
        except Exception:
            raise AobanaError('Aobana locate returned a response that was not JSON.')
        return rows if isinstance(rows, list) else []
CONTEXT_JOINER = '\u3000'
CONTEXT_OWN_GAP = tuple('。、，．！？：；」』）】〕］｝》〉〙〗')
CONTEXT_CLASS = 'subs-context'
SENTENCE_CLASS = 'subs-sentence'
_CONTEXT_OPEN_RE = re.compile('<span class="%s">' % CONTEXT_CLASS)
_SENTENCE_ATTRS_RE = re.compile('<span\\b[^>]*\\bclass="[^"]*\\b%s\\b[^"]*"[^>]*>' % SENTENCE_CLASS, re.IGNORECASE)
_DATA_MEDIA_RE = re.compile('\\bdata-media="([^"]+)"', re.IGNORECASE)
_DATA_ROWID_RE = re.compile('\\bdata-rowid="(\\d+)"', re.IGNORECASE)
_DATA_FILE_RE = re.compile('\\bdata-file="([^"]*)"', re.IGNORECASE)
_SPAN_TOKEN_RE = re.compile('<span\\b[^>]*>|</span\\s*>', re.IGNORECASE)
_READING_RE = re.compile('<(rt|rp)\\b[^>]*>.*?</\\1\\s*>', re.IGNORECASE | re.DOTALL)
_BR_RE = re.compile('<br\\s*/?>', re.IGNORECASE)

def tag_sentence(sentence_html: str, rowid: int, media_type: str='subs') -> str:
    if not sentence_html:
        return ''
    if _SENTENCE_ATTRS_RE.search(sentence_html):
        return sentence_html
    return '<span class="%s" data-media="%s" data-rowid="%s">%s</span>' % (SENTENCE_CLASS, media_type or 'subs', int(rowid), sentence_html)

def untag_sentence(sentence_html: str) -> str:
    s = str(sentence_html or '')
    m = _SENTENCE_ATTRS_RE.search(s)
    if not m:
        return s
    depth = 1
    for t in _SPAN_TOKEN_RE.finditer(s, m.end()):
        depth += -1 if t.group(0).startswith('</') else 1
        if depth == 0:
            return s[:m.start()] + s[m.end():t.start()] + s[t.end():]
    return s[:m.start()] + s[m.end():]

def extract_sentence_id(sentence_html: str):
    import html as html_mod
    m = _SENTENCE_ATTRS_RE.search(sentence_html)
    if not m:
        return None
    tag_str = m.group(0)
    m_rowid = _DATA_ROWID_RE.search(tag_str)
    if not m_rowid:
        return None
    rowid = int(m_rowid.group(1))
    m_media = _DATA_MEDIA_RE.search(tag_str)
    media = m_media.group(1) if m_media else 'subs'
    m_file = _DATA_FILE_RE.search(tag_str)
    file = html_mod.unescape(m_file.group(1)) if m_file else ''
    return {'rowid': rowid, 'media_type': media, 'file': file}

def context_wrap(sentence_html: str, lines: List[str], match: int, furigana: bool=True, strip_names: bool=False, media: str='subs') -> str:
    before, after = ([], [])
    for i, html in enumerate(lines or []):
        if i == match:
            continue
        text = _MARK_RE.sub('', str(html or ''))
        if strip_names:
            text = strip_speaker_tags(text)[0]
        text = render_sentence(text, furigana=furigana, bold=False)
        if text:
            (before if i < match else after).append(text)
    joiner = '' if media in ('epub', 'audio') else CONTEXT_JOINER
    out = ''
    if before:
        out += '<span class="%s">%s%s</span>' % (CONTEXT_CLASS, _join_lines(before, joiner), _gap(before[-1], joiner))
    out += sentence_html
    if after:
        out += '<span class="%s">%s%s</span>' % (CONTEXT_CLASS, _gap(sentence_html, joiner), _join_lines(after, joiner))
    return out

def _gap(line: str, joiner: str) -> str:
    return '' if field_plain(line).endswith(CONTEXT_OWN_GAP) else joiner

def _join_lines(lines: List[str], joiner: str) -> str:
    return ''.join((line + (_gap(line, joiner) if i < len(lines) - 1 else '') for i, line in enumerate(lines)))

def strip_context(field_line: str) -> str:
    s = str(field_line or '')
    out, at = ([], 0)
    for m in _CONTEXT_OPEN_RE.finditer(s):
        if m.start() < at:
            continue
        out.append(s[at:m.start()])
        depth, at = (1, len(s))
        for t in _SPAN_TOKEN_RE.finditer(s, m.end()):
            depth += -1 if t.group(0).startswith('</') else 1
            if depth == 0:
                at = t.end()
                break
    out.append(s[at:])
    return ''.join(out)

def context_windows(field_line: str) -> List[str]:
    s = str(field_line or '')
    out, at = ([], 0)
    for m in _CONTEXT_OPEN_RE.finditer(s):
        if m.start() < at:
            continue
        depth, at, end = (1, len(s), len(s))
        for t in _SPAN_TOKEN_RE.finditer(s, m.end()):
            depth += -1 if t.group(0).startswith('</') else 1
            if depth == 0:
                end, at = (t.start(), t.end())
                break
        out.append(s[m.end():end])
    return out
_MEDIA_TAG_RE = re.compile('<(?:img|audio|video|svg|object|iframe|embed|input)\\b|\\[sound:', re.IGNORECASE)

def is_blank(html: str) -> bool:
    return not field_plain(html) and (not _MEDIA_TAG_RE.search(str(html or '')))

def _bare(html: str) -> str:
    return _WS_RE.sub('', unicodedata.normalize('NFKC', field_plain(html)))

def only_context(window: str, lines: List[str]) -> bool:
    if _MEDIA_TAG_RE.search(window):
        return False
    text = _bare(window)
    if not text:
        return True
    forms = []
    for line in lines:
        whole = _bare(line)
        forms.append({whole, _bare(strip_speaker_tags(str(line or ''))[0]), re.sub('^\\([^()]*\\)', '', whole)})
    for start in range(len(forms)):
        ends = {0}
        for form in forms[start:]:
            ends = {at + len(one) for at in ends for one in form if text.startswith(one, at)}
            if len(text) in ends:
                return True
            if not ends:
                break
    return False

def split_sounds(field_line: str) -> tuple:
    line = str(field_line or '')
    return (_SOUND_TAG_RE.sub('', line), ''.join(_SOUND_TAG_RE.findall(line)))

def split_field_lines(value: str) -> List[str]:
    return _BR_RE.split(str(value or ''))

def field_plain(html: str) -> str:
    import html as html_mod
    text = _SOUND_TAG_RE.sub('', str(html or ''))
    text = _READING_RE.sub('', text)
    text = _ANY_TAG_RE.sub('', text)
    return html_mod.unescape(text).replace('\xa0', ' ').strip()
_KANJI_CHARS = '\\u4E00-\\u9FFF\\u3400-\\u4DBF\\uF900-\\uFAFF\\U00020000-\\U0003347F\\U0002F800-\\U0002FA1F\\u3005\\U0001B000-\\U0001B16F〆ヵヶ'
_WORD_KANJI_RE = re.compile('[%s]' % _KANJI_CHARS)
_READING_SPLIT_RE = re.compile('[、,，/;；\\s]+')
_WAVE_DASHES = '〜～'
_HIRAGANA_RE = re.compile('[ぁ-ゖー]+')
_READING_NOTE_RE = re.compile('\\([^()]*\\)|［[^［］]*］')
_ANKI_FURIGANA_RE = re.compile(' ?([^ \\[\\]]+)\\[([^\\[\\]]*)\\]')
_RUBY_TAG_RE = re.compile('<ruby\\b[^>]*>(.*?)</ruby\\s*>', re.IGNORECASE | re.DOTALL)
_RP_RE = re.compile('<rp\\b[^>]*>.*?</rp\\s*>', re.IGNORECASE | re.DOTALL)

def _hira(text: str) -> str:
    return ''.join((chr(ord(c) - 96) if 'ァ' <= c <= 'ヶ' else c for c in text or ''))

def _ruby_as_brackets(html: str) -> str:

    def one(m: 're.Match[str]') -> str:
        inner = _RP_RE.sub('', m.group(1))
        reading = ''.join((_ANY_TAG_RE.sub('', r) for r in _RT_RE.findall(inner)))
        base = _ANY_TAG_RE.sub('', _RT_RE.sub('', inner))
        return f' {base}[{reading}]' if base and reading else base
    return _RUBY_TAG_RE.sub(one, str(html or ''))

def _furigana_reading(text: str) -> str:

    def one(m: 're.Match[str]') -> str:
        base, reading = (m.group(1), m.group(2).split(';')[0])
        if reading.strip().isdigit():
            return base
        lead = _LEADING_KANA_RE.match(base).group(0)
        if lead and (not _hira(reading).startswith(_hira(lead))):
            return lead + reading
        return reading
    return _ANKI_FURIGANA_RE.sub(one, text)
_LEADING_KANA_RE = re.compile('[ぁ-ゖァ-ヺー]*')

def _first_reading(html: str) -> str:
    text = _READING_BREAK_RE.sub('、', _ruby_as_brackets(html))
    text = _READING_NOTE_RE.sub('、', _furigana_reading(field_plain(text)))
    text = _NASAL_RE.sub(lambda m: chr(ord(m.group(1)) + 1), text).replace('゚', '')
    for part in _READING_SPLIT_RE.split(text):
        reading = _hira(part.strip(_WAVE_DASHES))
        if reading and _HIRAGANA_RE.fullmatch(reading):
            return reading
    return ''
_READING_BREAK_RE = re.compile('<br\\s*/?>|</li\\s*>|</?(?:div|p)\\b[^>]*>', re.IGNORECASE)
_NASAL_RE = re.compile('([かきくけこカキクケコ])゚')

def reading_unreadable(reading_html: str, word_html: Optional[str]=None) -> bool:
    if word_html is not None and (not _takes_reading(_word_parts(word_html)[0])):
        return False
    return bool(field_plain(reading_html)) and (not _first_reading(reading_html))

def word_text(html: str) -> str:
    return _WS_RE.sub(' ', field_plain(_READING_BREAK_RE.sub(' ', _ruby_as_brackets(html))))

def card_word(word_html: str, reading_html: str='') -> Tuple[str, str]:
    word, own = _word_parts(word_html)
    if not _takes_reading(word):
        return (word, '')
    return (word, _first_reading(reading_html) or own)

def _word_parts(word_html: str) -> Tuple[str, str]:
    text = word_text(word_html)
    if not _ANKI_FURIGANA_RE.search(text):
        return (text, '')
    return (_ANKI_FURIGANA_RE.sub('\\1', text).strip(), _first_reading(text))

def _takes_reading(word: str) -> bool:
    return bool(word) and '＝' not in word and ('=' not in word) and bool(_WORD_KANJI_RE.search(word)) and (not _WS_RE.search(word))

def reading_query(word: str, reading_html: str) -> str:
    text = word_text(word or '')
    if not text or '＝' in text or '=' in text:
        return text
    plain, reading = card_word(word or '', reading_html)
    return f'{plain}＝{reading}' if reading else plain

def kanji_runs(word: str, reading: str) -> Optional[List[Tuple[int, int, str]]]:
    pieces = re.findall('[%s]+|[^%s]+' % (_KANJI_CHARS, _KANJI_CHARS), word or '')
    if not any((_WORD_KANJI_RE.match(p) for p in pieces)):
        return None
    pattern = ''.join(('(.+?)' if _WORD_KANJI_RE.match(p) else re.escape(_hira(p)) for p in pieces))
    m = re.fullmatch(pattern, _hira(reading or ''))
    if not m:
        return None
    runs, pos, group = ([], 0, 1)
    for p in pieces:
        if _WORD_KANJI_RE.match(p):
            runs.append((pos, pos + len(p), m.group(group)))
            group += 1
        pos += len(p)
    return runs

def reads_as(text: str, spans: Dict[int, Tuple[int, str]], word: str, reading: str) -> bool:
    runs = kanji_runs(word, reading)
    if not runs or not spans:
        return False
    start, end = (runs[0][0], runs[-1][1])
    core = word[start:end]
    want, pos = ('', start)
    for s, e, r in runs:
        want += _hira(word[pos:s]) + r
        pos = e
    covered = [(s, e) for s, (e, _r) in spans.items()]
    pos = text.find(core)
    while pos >= 0:
        stop = pos + len(core)
        if end == len(word) and pos in spans and (spans[pos][0] > stop):
            if _hira(spans[pos][1]).startswith(want):
                return True
        elif not any((s < pos < e for s, e in covered)):
            got, i, ok = ('', pos, True)
            while i < stop:
                if i in spans:
                    e, r = spans[i]
                    if e > stop:
                        ok = False
                        break
                    got += _hira(r)
                    i = e
                elif _WORD_KANJI_RE.match(text[i]):
                    ok = False
                    break
                else:
                    got += _hira(text[i])
                    i += 1
            if ok and got == want:
                return True
        pos = text.find(core, pos + 1)
    return False
_LOCATE_SPLIT_RE = re.compile('[（）「」、・\\s]')
_WS_RE = re.compile('\\s+')
_PAREN_FOLD = str.maketrans('()', '（）')

def _stripped_forms(clean: str) -> set:
    s = strip_speaker_tags(clean)[0]
    forms = {_WS_RE.sub('', s)}
    parts = [p for p in _SPEAKER_TAG_RE.split(clean) if p]
    if parts and all((_is_tag(p) or not p.strip() for p in parts)):
        forms.add(_WS_RE.sub('', _CUE_JOIN_BEFORE_3_5.join((p[1:-1].strip() for p in parts if _is_tag(p)))))
    kind, n = book_note_number(clean)
    if kind == 'strip':
        forms.add(_WS_RE.sub('', str(clean).strip()[n:]))
    return forms

def _match_kind(want: str, clean_text: str) -> int:
    want = str(want or '').translate(_PAREN_FOLD)
    clean = str(clean_text or '').split('\u2029', 1)[0].translate(_PAREN_FOLD)
    if _WS_RE.sub('', clean) == want:
        return 2
    return 1 if want in _stripped_forms(clean) else 0

def _card_text(sentence_html: str) -> str:
    return field_plain(strip_context(untag_sentence(sentence_html)))

def sentence_key(sentence_html: str) -> str:
    return _WS_RE.sub('', _card_text(sentence_html))

def held_sentences(field_value: str):
    keys, texts = (set(), set())
    for line in split_field_lines(field_value):
        ident = extract_sentence_id(line)
        if ident:
            keys.add((ident['media_type'], ident['rowid']))
        text = sentence_key(line)
        if text:
            texts.add(text)
    return (keys, texts)

def locate_sentence(client: 'AobanaClient', sentence_html: str, title_hint: str='', custom: bool=False, audio: bool=False, voiced_only: bool=False, quick: bool=False):
    target = _card_text(sentence_html)
    if not target:
        return (None, False)
    pieces = [p.strip() for p in _LOCATE_SPLIT_RE.split(target) if p.strip()]
    if not pieces:
        return (None, False)
    want = _WS_RE.sub('', target)

    def matching(rows, media=None):
        exact, stripped = ([], [])
        for row in rows:
            kind = _match_kind(want, row.get('clean_text')) if media in (None, row.get('media_type')) else 0
            if kind == 2:
                exact.append(row)
            elif kind == 1:
                stripped.append(row)
        return exact or stripped

    def ask(media=''):
        if quick and _absent(client, target, pieces, media or 'subs,epub,manga'):
            return []
        return client.locate(pieces, media=media) if media else client.locate(pieces)
    hits = matching(ask('audio'), 'audio') if audio else []
    if not hits and (not voiced_only):
        hits = matching(ask())
    if not hits and custom:
        hits = _locate_custom(client, target, quick)
    if not hits:
        return (None, False)
    hint = field_plain(title_hint)
    if hint:
        for row in hits:
            if field_plain(str(row.get('title') or '')) == hint:
                return (row, False)
    return (hits[0], len(hits) > 1)
_ABSENT_ROWS = 200
_ABSENT_NOT_ASKED = re.compile('[＝<>{}&%]|[A-Za-z]\\s+[A-Za-z]')

def _absent(client: 'AobanaClient', target: str, pieces: List[str], media: str) -> bool:
    want = _WS_RE.sub('', target)
    if len(want) < 5 or _ABSENT_NOT_ASKED.search(target):
        return False
    for query, exact in dict.fromkeys(((q, e) for q in (target, *sorted(pieces, key=len, reverse=True)[:2]) for e in (True, False))):
        rows = client.search(query, exact=exact, media=media, limit=_ABSENT_ROWS)
        total = getattr(rows, 'global_total', None)
        if isinstance(total, bool) or not isinstance(total, int):
            return False
        if any((_match_kind(want, field_plain(row.get('display_line') or '')) for row in rows)):
            return False
        if total > len(rows):
            return False
    return True

def _locate_custom(client: 'AobanaClient', target: str, quick: bool=False) -> List[Dict[str, Any]]:
    pieces = [p.strip() for p in _LOCATE_SPLIT_RE.split(target.strip()) if p.strip()]
    if not pieces:
        return []
    if quick and _absent(client, target, pieces, 'custom'):
        return []
    want = _WS_RE.sub('', target)
    return [row for row in client.locate(pieces, media='custom') if row.get('media_type') == 'custom' and _match_kind(want, row.get('clean_text'))]

def sentence_window(client: 'AobanaClient', sentence_html: str, title_hint: str, before: int, after: int, quick: bool=False):
    tagged = extract_sentence_id(sentence_html)
    if tagged is not None:
        row = {'rowid': tagged['rowid'], 'media_type': tagged['media_type'], 'file': ''}
        try:
            got = client.context(row, before, after)
        except AobanaError:
            got = None
        if got is not None:
            text = got[2]
            want = _WS_RE.sub('', _card_text(sentence_html))
            if text is None or (want and _match_kind(want, text)):
                return (row, False, got)
    row, amb = locate_sentence(client, sentence_html, title_hint, custom=tagged is not None and tagged['media_type'] == 'custom', audio=tagged is not None and tagged['media_type'] == 'audio', quick=quick)
    if row is None:
        return (None, False, None)
    return (row, amb, client.context(row, before, after))
_MARK_RE = re.compile('</?mark\\s*>', re.IGNORECASE)
