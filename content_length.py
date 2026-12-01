"""Content duration estimates, stored in minutes; absent estimates stay unknown."""

import json
import math
import re


def duration_minutes(value):
    """Parse seconds, HH:MM:SS / MM:SS, or an ISO 8601 day/time duration."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        text = str(value).strip()
        if text.startswith('P'):
            match = re.fullmatch(r'P(?:(\d+(?:\.\d+)?)D)?(?:T(?:(\d+(?:\.\d+)?)H)?(?:(\d+(?:\.\d+)?)M)?(?:(\d+(?:\.\d+)?)S)?)?', text)
            if not match or not any(match.groups()):
                return None
            days, hours, minutes, seconds = (float(n or 0) for n in match.groups())
            seconds += days * 86400 + hours * 3600 + minutes * 60
        elif ':' in text:
            parts = text.split(':')
            if len(parts) not in (2, 3):
                return None
            seconds = 0
            for part in parts:
                seconds = seconds * 60 + float(part)
        else:
            seconds = float(text)
        return seconds / 60 if math.isfinite(seconds) and seconds > 0 else None
    except (ValueError, TypeError, OverflowError):
        return None


def reading_minutes(text):
    words = len(re.findall(r'\b\w+\b', text))
    return max(1, words / 200) if words else None


def page_minutes(parser, video=False):
    for key in ('duration', 'lengthseconds', 'video:duration', 'og:video:duration'):
        duration = duration_minutes(parser.meta.get(key))
        if duration is not None:
            return duration

    def durations(obj):
        if isinstance(obj, dict):
            if 'duration' in obj:
                yield obj['duration']
            for value in obj.values():
                yield from durations(value)
        elif isinstance(obj, list):
            for value in obj:
                yield from durations(value)

    for block in parser.json_ld:
        try:
            for value in durations(json.loads(block)):
                duration = duration_minutes(value)
                if duration is not None:
                    return duration
        except (ValueError, TypeError):
            pass
    if not video and not parser.video:
        return reading_minutes(' '.join(parser.text))
    return None


def youtube_minutes(html):
    """YouTube exposes runtime in player data even without duration meta tags."""
    match = re.search(r'"lengthSeconds"\s*:\s*"?(\d+)', html)
    if not match:
        match = re.search(r'"approxDurationMs"\s*:\s*"?(\d+)', html)
        return duration_minutes(float(match[1]) / 1000) if match else None
    return duration_minutes(match[1])


# MPEG audio bitrates in kbit/s by (MPEG-1?, layer), and sample rates by version
_BITRATES = {
    (True, 1): (32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (True, 2): (32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (True, 3): (32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (False, 1): (32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (False, 2): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (False, 3): (8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}
_SAMPLE_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def mp3_minutes(head, total_bytes):
    """An MP3 file's length from its first bytes and its size: the frame count in its Xing, Info or VBRI
    header where it has one, or else its size at its first frame's bitrate. None if head has no frame."""
    start = 0
    if head[:3] == b'ID3' and len(head) >= 10:
        start = 10 + (head[6] << 21 | head[7] << 14 | head[8] << 7 | head[9]) + (10 if head[5] & 0x10 else 0)
    for i in range(start, len(head) - 4):
        if head[i] != 0xFF or head[i + 1] & 0xE0 != 0xE0:
            continue
        version, layer = head[i + 1] >> 3 & 3, 4 - (head[i + 1] >> 1 & 3)
        bitrate_index, rate_index = head[i + 2] >> 4, head[i + 2] >> 2 & 3
        if version == 1 or layer == 4 or bitrate_index in (0, 15) or rate_index == 3:
            continue  # not a frame header, or a free-format one
        mpeg1, mono = version == 3, head[i + 3] >> 6 == 3
        bitrate = _BITRATES[mpeg1, layer][bitrate_index - 1] * 1000
        sample_rate = _SAMPLE_RATES[version][rate_index]
        samples = 384 if layer == 1 else 1152 if layer == 2 or mpeg1 else 576
        side_info = (17 if mono else 32) if mpeg1 else (9 if mono else 17)
        xing = i + 4 + side_info
        frames = None
        if head[xing:xing + 4] in (b'Xing', b'Info') and head[xing + 7] & 1:
            frames = int.from_bytes(head[xing + 8:xing + 12], 'big')
        elif head[i + 36:i + 40] == b'VBRI':
            frames = int.from_bytes(head[i + 50:i + 54], 'big')
        seconds = frames * samples / sample_rate if frames else (total_bytes - i) * 8 / bitrate
        return duration_minutes(seconds)
    return None
