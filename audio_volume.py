from __future__ import annotations
from typing import List, Optional
STEPS = (100, 75, 50, 25)
_MP3_STEPS = {75: 2, 50: 4, 25: 8}
_OPUS_GAIN = {75: -640, 50: -1541, 25: -3082}

def step(value) -> int:
    try:
        return min(STEPS, key=lambda one: abs(one - int(value)))
    except (TypeError, ValueError, OverflowError):
        return 100

def named(name: str, percent: int) -> str:
    if step(percent) == 100:
        return name
    stem, dot, ext = name.rpartition('.')
    return '%s.v%d.%s' % (stem, step(percent), ext) if dot and stem else '%s.v%d' % (name, step(percent))

def at_volume(data: Optional[bytes], percent: int) -> Optional[bytes]:
    percent = step(percent)
    if percent == 100 or not data:
        return data
    try:
        return _ogg(data, percent) if data[:4] == b'OggS' else _mp3(data, _MP3_STEPS[percent])
    except (IndexError, ValueError):
        return None
_MP3_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}
_MP3_KBPS = {True: (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320), False: (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)}
_MP3_TAILS = (b'TAG', b'APETAGEX', b'LYRICSBEGIN', b'ID3')

def _mp3_frame(data: bytes, at: int):
    head = data[at:at + 4]
    if len(head) < 4 or head[0] != 255 or head[1] & 230 != 226:
        return None
    version, crc = (head[1] >> 3 & 3, not head[1] & 1)
    kbps, rate = (head[2] >> 4, head[2] >> 2 & 3)
    if version == 1 or kbps in (0, 15) or rate == 3:
        return None
    first = version == 3
    channels = 1 if head[3] >> 6 == 3 else 2
    length = (144000 if first else 72000) * _MP3_KBPS[first][kbps] // _MP3_RATES[version][rate] + (head[2] >> 1 & 1)
    size = (17 if channels == 1 else 32) if first else 9 if channels == 1 else 17
    return (length, at + (6 if crc else 4), size, 2 if first else 1, channels, crc)

def _crc16(data: bytes) -> int:
    crc = 65535
    for byte in data:
        crc ^= byte << 8
        for _bit in range(8):
            crc = (crc << 1 ^ 32773 if crc & 32768 else crc << 1) & 65535
    return crc

def _mp3(data: bytes, steps: int) -> Optional[bytes]:
    out, at, frames = (bytearray(data), 0, 0)
    while data[at:at + 3] == b'ID3' and at + 10 <= len(data):
        size = data[at + 6:at + 10]
        at += 10 + (size[0] << 21 | size[1] << 14 | size[2] << 7 | size[3]) + (10 if data[at + 5] & 16 else 0)
    while True:
        frame = _mp3_frame(data, at)
        if frame is None or frame[1] + frame[2] > len(data):
            break
        length, side, size, granules, channels, crc = frame
        info = int.from_bytes(data[side:side + size], 'big')
        head = (18 if channels == 1 else 20) if granules == 2 else 9 if channels == 1 else 10
        each = 59 if granules == 2 else 63
        for i in range(granules * channels):
            shift = size * 8 - (head + i * each + 29)
            gain = info >> shift & 255
            info -= min(gain, steps) << shift
        out[side:side + size] = info.to_bytes(size, 'big')
        if crc:
            out[at + 4:at + 6] = _crc16(bytes(out[at + 2:at + 4]) + bytes(out[side:side + size])).to_bytes(2, 'big')
        at, frames = (at + length, frames + 1)
    rest = data[at:]
    if not frames or (rest.strip(b'\x00') and (not rest.startswith(_MP3_TAILS)) and (frame is None) and (len(rest) > 3)):
        return None
    return bytes(out)

def _crc_table() -> List[int]:
    table = []
    for byte in range(256):
        crc = byte << 24
        for _bit in range(8):
            crc = (crc << 1 ^ 79764919 if crc & 2147483648 else crc << 1) & 4294967295
        table.append(crc)
    return table
_OGG_CRC = _crc_table()

def _seal(out: bytearray, start: int, end: int) -> None:
    out[start + 22:start + 26] = b'\x00\x00\x00\x00'
    crc = 0
    for byte in out[start:end]:
        crc = crc << 8 & 4294967295 ^ _OGG_CRC[crc >> 24 ^ byte]
    out[start + 22:start + 26] = crc.to_bytes(4, 'little')

def _ogg(data: bytes, percent: int) -> Optional[bytes]:
    out, at, pages = (bytearray(data), 0, [])
    while at < len(data):
        if data[at:at + 4] != b'OggS' or at + 27 > len(data):
            return None
        body = at + 27 + data[at + 26]
        laces = data[at + 27:body]
        end = body + sum(laces)
        if end > len(data):
            return None
        pages.append((at, body, end, data[at + 5], data[at + 14:at + 18], laces))
        at = end
    for i, (start, body, end, flags, _serial, _laces) in enumerate(pages):
        if not flags & 2:
            continue
        if data[body:body + 8] == b'OpusHead':
            gain = int.from_bytes(data[body + 16:body + 18], 'little', signed=True) + _OPUS_GAIN[percent]
            out[body + 16:body + 18] = max(gain, -32768).to_bytes(2, 'little', signed=True)
            _seal(out, start, end)
        elif data[body:body + 7] != b'\x01vorbis' or not _vorbis(data, out, pages[i:], percent):
            return None
    return bytes(out) if pages and pages[0][3] & 2 else None

def _third_packet(data: bytes, pages) -> List[int]:
    serial, packet, where = (pages[0][4], 0, [])
    for _start, at, _end, _flags, own, laces in pages:
        if own != serial:
            continue
        for lace in laces:
            if packet == 2:
                where.extend(range(at, at + lace))
            at += lace
            if lace < 255:
                packet += 1
                if packet == 3:
                    return where
    return []

class _Bits:

    def __init__(self, packet: bytes) -> None:
        self.value, self.size, self.at = (int.from_bytes(packet, 'little'), len(packet) * 8, 0)

    def read(self, count: int) -> int:
        if self.at + count > self.size:
            raise ValueError('the packet ends early')
        got = self.value >> self.at & (1 << count) - 1
        self.at += count
        return got

def _scaled(number: int, percent: int) -> int:
    mantissa, exponent = (number & 2097151, number >> 21 & 1023)
    if percent == 75:
        mantissa, exponent = (mantissa * 3, exponent - 2)
        while mantissa > 2097151:
            mantissa, exponent = ((mantissa + 1) // 2, exponent + 1)
    else:
        exponent -= 1 if percent == 50 else 2
    if mantissa and exponent < 0:
        raise ValueError('too small a number')
    return number & 2147483648 | (exponent << 21 | mantissa if mantissa else 0)

def _values_per_entry(entries: int, dimensions: int) -> int:
    number = 1
    while dimensions and (number + 1) ** dimensions <= entries:
        number += 1
    return number

def _vorbis(data: bytes, out: bytearray, pages, percent: int) -> bool:
    where = _third_packet(data, pages)
    bits = _Bits(bytes((data[at] for at in where)))
    if bits.read(56) != int.from_bytes(b'\x05vorbis', 'little'):
        return False
    changed = bits.value
    for _book in range(bits.read(8) + 1):
        if bits.read(24) != 5653314:
            return False
        dimensions, entries = (bits.read(16), bits.read(24))
        if bits.read(1):
            bits.read(5)
            known = 0
            while known < entries:
                known += bits.read((entries - known).bit_length())
        elif bits.read(1):
            for _entry in range(entries):
                if bits.read(1):
                    bits.read(5)
        else:
            bits.at += entries * 5
        lookup = bits.read(4)
        if not lookup:
            continue
        if lookup > 2:
            return False
        for _number in ('minimum', 'step'):
            at, number = (bits.at, bits.read(32))
            changed ^= (number ^ _scaled(number, percent)) << at
        size = bits.read(4) + 1
        bits.read(1)
        bits.at += size * (_values_per_entry(entries, dimensions) if lookup == 1 else entries * dimensions)
    for _time in range(bits.read(6) + 1):
        bits.read(16)
    bits.read(6)
    if bits.read(16) != 1:
        return False
    for at, byte in zip(where, changed.to_bytes(len(where), 'little')):
        out[at] = byte
    for start, body, end, _flags, serial, _laces in pages:
        if serial == pages[0][4] and body <= where[-1] and (end > where[0]):
            _seal(out, start, end)
    return True
