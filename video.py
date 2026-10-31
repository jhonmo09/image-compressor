"""ffmpeg wrapper for local video compression: H.264 MP4 plus optional VP9 WebM.

This module only talks to ffmpeg/ffprobe. The batch pipeline, geometry
planning and reporting live in compressor.py.
"""

import json
import shutil
import tempfile
import subprocess

VIDEO_EXTENSIONS = {'.mp4', '.m4v', '.mov', '.webm', '.mkv'}

DEFAULT_CRF = 26
# x264 presets offered for the MP4: slower ones spend more encode time to
# reach the same quality in fewer bytes. VP9 keeps its own fixed settings.
PRESETS = ('slow', 'slower', 'veryslow')
DEFAULT_PRESET = 'slow'
# VP9's CRF scale (0-63) runs higher than x264's (0-51) for similar visual
# quality: Google's VP9 guidance puts ~31 roughly where x264 sits at 23.
VP9_CRF_OFFSET = 8

_ENCODERS = {
    'mp4': ('libx264', 'aac'),
    'webm': ('libvpx-vp9', 'libopus'),
}


class VideoError(RuntimeError):
    """Raised when ffprobe/ffmpeg fails or a video can't be processed."""
    pass


def _last_line(stderr):
    lines = [l for l in (stderr or '').strip().splitlines() if l.strip()]
    return lines[-1] if lines else ''


def ffmpeg_available():
    return shutil.which('ffmpeg') is not None and shutil.which('ffprobe') is not None


def missing_encoders(formats):
    """Return the encoders needed for `formats` ('mp4'/'webm') this ffmpeg build lacks."""
    proc = subprocess.run(['ffmpeg', '-hide_banner', '-encoders'], capture_output=True, text=True)
    available = {parts[1] for parts in (l.split() for l in proc.stdout.splitlines()) if len(parts) > 1}
    needed = [enc for fmt in formats for enc in _ENCODERS[fmt]]
    return [enc for enc in needed if enc not in available]


def _rotation(stream):
    for side_data in stream.get('side_data_list', []):
        if 'rotation' in side_data:
            return int(round(float(side_data['rotation'])))
    return int(stream.get('tags', {}).get('rotate', 0))


def probe(path):
    """Return {'width', 'height', 'duration', 'has_audio'} for a video file.

    Width/height are the *display* size: ffmpeg auto-rotates phone videos
    stored with a rotation flag before applying filters, so crop/resize
    coordinates are measured against the rotated frame, like EXIF on images.
    """
    cmd = ['ffprobe', '-v', 'error', '-print_format', 'json',
           '-show_streams', '-show_format', str(path)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        # ffprobe prefixes errors with the full input path; the report already names the file.
        message = _last_line(proc.stderr).replace(f'{path}: ', '')
        raise VideoError(message or 'ffprobe failed')

    info = json.loads(proc.stdout or '{}')
    streams = info.get('streams', [])
    stream = next(
        (s for s in streams
         if s.get('codec_type') == 'video' and not s.get('disposition', {}).get('attached_pic')),
        None,
    )
    if stream is None:
        raise VideoError('No video stream found')

    width, height = int(stream['width']), int(stream['height'])
    if _rotation(stream) % 180 == 90:
        width, height = height, width

    duration = float(info.get('format', {}).get('duration') or stream.get('duration') or 0)
    has_audio = any(s.get('codec_type') == 'audio' for s in streams)
    return {'width': width, 'height': height, 'duration': duration, 'has_audio': has_audio}


def build_filter(steps, width, height):
    """Translate compressor.plan_geometry steps into an ffmpeg -vf chain.

    Returns (vf, (out_width, out_height)); vf is None when no filter is
    needed. 4:2:0 output requires even dimensions, so an odd final size is
    trimmed by one pixel.
    """
    filters = []
    w, h = width, height
    for op, args in steps:
        # Skip steps that leave the frame as-is (e.g. a resize capped at the
        # source size), so an effectively untouched video stays untouched.
        if op == 'crop':
            if args == (0, 0, w, h):
                continue
            x, y, w, h = args
            filters.append(f'crop={w}:{h}:{x}:{y}')
        else:
            if args == (w, h):
                continue
            w, h = args
            filters.append(f'scale={w}:{h}:flags=lanczos')

    changed_geometry = bool(filters)
    even_w, even_h = w - w % 2, h - h % 2
    if even_w < 2 or even_h < 2:
        raise VideoError(f'Output size {w}x{h} is too small to encode')
    if (even_w, even_h) != (w, h):
        filters.append(f'crop={even_w}:{even_h}:0:0')
    if changed_geometry:
        # 'exact' resizes change the aspect; force square pixels so players
        # show the stored size instead of stretching it back.
        filters.append('setsar=1')

    return (','.join(filters) or None), (even_w, even_h)


def encode(src, dst, fmt, crf, vf=None, strip_audio=False, on_progress=None, preset=DEFAULT_PRESET):
    """Encode src to dst as 'mp4' (H.264 + AAC) or 'webm' (VP9 + Opus).

    dst's suffix must match fmt, since ffmpeg picks the container from it.
    `preset` is the x264 preset and only applies to 'mp4'. on_progress, if
    given, is called with the seconds of output encoded so far. Raises
    VideoError with ffmpeg's last error line on failure.
    """
    cmd = ['ffmpeg', '-hide_banner', '-nostdin', '-loglevel', 'error', '-y',
           '-progress', 'pipe:1', '-nostats', '-i', str(src), '-map', '0:v:0']
    if not strip_audio:
        cmd += ['-map', '0:a:0?']  # trailing '?': fine if there's no audio
    if vf:
        cmd += ['-vf', vf]

    if fmt == 'mp4':
        cmd += ['-c:v', 'libx264', '-preset', preset, '-crf', str(crf),
                '-pix_fmt', 'yuv420p', '-movflags', '+faststart']
        audio = ['-c:a', 'aac', '-b:a', '128k']
    else:
        cmd += ['-c:v', 'libvpx-vp9', '-crf', str(min(63, crf + VP9_CRF_OFFSET)), '-b:v', '0',
                '-row-mt', '1', '-deadline', 'good', '-cpu-used', '2', '-pix_fmt', 'yuv420p']
        audio = ['-c:a', 'libopus', '-b:a', '96k']

    cmd += ['-an'] if strip_audio else audio
    cmd.append(str(dst))

    _run_ffmpeg(cmd, on_progress)


def extract_poster(src, dst, vf=None, duration=None):
    """Write one frame of src to dst as a JPEG, through the same -vf as the video.

    Uses the frame at 1s, or the first one for clips shorter than that.
    `duration` saves a probe when the caller already knows it.
    """
    if duration is None:
        duration = probe(src)['duration']
    seek = '1' if duration >= 1 else '0'
    cmd = ['ffmpeg', '-hide_banner', '-nostdin', '-loglevel', 'error', '-y',
           '-progress', 'pipe:1', '-nostats', '-ss', seek, '-i', str(src), '-frames:v', '1']
    if vf:
        cmd += ['-vf', vf]
    cmd += ['-q:v', '2', str(dst)]
    _run_ffmpeg(cmd)


def _run_ffmpeg(cmd, on_progress=None):
    # stderr goes to a temp file rather than a pipe so a chatty ffmpeg can't
    # fill the pipe buffer and deadlock while we're reading progress on stdout.
    with tempfile.TemporaryFile(mode='w+') as errors:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errors, text=True)
        for line in proc.stdout:
            key, _, value = line.strip().partition('=')
            # out_time_us is 'N/A' until the first frame is written.
            if on_progress and key == 'out_time_us' and value.isdigit():
                on_progress(int(value) / 1_000_000)
        proc.wait()
        if proc.returncode != 0:
            errors.seek(0)
            raise VideoError(_last_line(errors.read()) or f'ffmpeg exited with code {proc.returncode}')
