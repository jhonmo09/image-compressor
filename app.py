#!/usr/bin/env python3
"""Web interface for the image compressor (plus background video jobs)."""

import re
import json
import time
import uuid
import shutil
import tempfile
import threading
import zipfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from flask import Flask, render_template, request, jsonify, send_file, abort

import video
from compressor import (
    get_image_dimensions, format_size, format_duration, parse_crop, parse_resize,
    GeometryError, process_image, process_video, resolve_video_settings,
    RESIZE_MODES, GRAVITIES, SUPPORTED_EXTENSIONS,
)

MAX_IMAGE_UPLOAD = 50 * 1024 * 1024    # whole /compress request
MAX_VIDEO_UPLOAD = 500 * 1024 * 1024   # one /compress-video request

app = Flask(__name__)
# Flask's limit is global, so it's set to the larger video limit and
# /compress enforces the image limit itself.
app.config['MAX_CONTENT_LENGTH'] = MAX_VIDEO_UPLOAD

WORK_DIR = Path(__file__).parent / 'web_output'

MAX_GEOMETRY_JSON_BYTES = 64 * 1024
MAX_OUTPUT_DIMENSION = 10000

_HEX_ID_RE = re.compile(r'^[0-9a-f]{32}$')

# Video jobs live in memory: ffmpeg runs one encode at a time in the
# background while the browser polls /jobs/<id> for progress.
JOB_TTL_SECONDS = 60 * 60
_jobs = {}
_jobs_lock = threading.Lock()
_video_executor = ThreadPoolExecutor(max_workers=1)


def _parse_geometry_entry(raw):
    """Normalize one geometry object (global or per-file) into the dict shape
    compressor.write_geometry_pass expects, or None if raw is empty/falsy.

    `crop` accepts either a CLI-style string ('16:9', '10,20,800,450') or a
    pixel box object {x, y, w, h} — the latter is what a drag-to-crop UI
    naturally produces. `resize` similarly accepts a CLI-style string
    ('800x', '50%') or an object {w, h}. Raises GeometryError on anything
    malformed.
    """
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise GeometryError('Each geometry entry must be an object')

    crop = None
    crop_raw = raw.get('crop')
    if crop_raw is not None:
        if isinstance(crop_raw, str):
            crop = parse_crop(crop_raw)
        elif isinstance(crop_raw, dict):
            try:
                x, y, w, h = (int(crop_raw[k]) for k in ('x', 'y', 'w', 'h'))
            except (KeyError, TypeError, ValueError):
                raise GeometryError('crop object must have integer x, y, w and h')
            if w <= 0 or h <= 0:
                raise GeometryError('crop width and height must be positive')
            crop = {'type': 'box', 'x': x, 'y': y, 'w': w, 'h': h}
        else:
            raise GeometryError('crop must be a string or an {x,y,w,h} object')

    resize = None
    resize_raw = raw.get('resize')
    if resize_raw is not None:
        if isinstance(resize_raw, str):
            resize = parse_resize(resize_raw)
        elif isinstance(resize_raw, dict):
            w, h = resize_raw.get('w'), resize_raw.get('h')
            if w is None and h is None:
                raise GeometryError('resize object must include w and/or h')
            try:
                w = int(w) if w is not None else None
                h = int(h) if h is not None else None
            except (TypeError, ValueError):
                raise GeometryError('resize w/h must be integers')
            if (w is not None and w <= 0) or (h is not None and h <= 0):
                raise GeometryError('resize dimensions must be positive')
            resize = {'type': 'dims', 'w': w, 'h': h}
        else:
            raise GeometryError('resize must be a string or a {w,h} object')

    if crop is None and resize is None:
        return None

    mode = raw.get('mode', 'fit')
    if mode not in RESIZE_MODES:
        raise GeometryError(f"resize mode must be one of {sorted(RESIZE_MODES)}")

    gravity = raw.get('gravity', 'center')
    if gravity not in GRAVITIES:
        raise GeometryError(f"gravity must be one of {sorted(GRAVITIES)}")

    return {
        'crop': crop,
        'resize': resize,
        'mode': mode,
        'gravity': gravity,
        'allow_upscale': bool(raw.get('allow_upscale', False)),
    }


def parse_geometry_payload(raw_json):
    """Parse the '/compress' 'geometry' form field into (global_geom, files_geom).

    `files_geom` is a dict keyed by the 0-based position of the file in the
    'images' upload list (not by filename, since two uploads can share a
    name). Returns (None, {}) if raw_json is empty. Raises GeometryError on
    malformed input.
    """
    if not raw_json:
        return None, {}
    if len(raw_json.encode('utf-8')) > MAX_GEOMETRY_JSON_BYTES:
        raise GeometryError('geometry payload is too large')
    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError as e:
        raise GeometryError(f'geometry is not valid JSON: {e}')
    if not isinstance(payload, dict):
        raise GeometryError('geometry must be a JSON object')

    global_geom = _parse_geometry_entry(payload.get('global'))

    files_raw = payload.get('files') or {}
    if not isinstance(files_raw, dict):
        raise GeometryError("geometry.files must be an object keyed by file index")

    files_geom = {}
    for key, entry in files_raw.items():
        try:
            idx = int(key)
        except (TypeError, ValueError):
            raise GeometryError(f"geometry.files key '{key}' must be a numeric file index")
        files_geom[idx] = _parse_geometry_entry(entry)

    return global_geom, files_geom


def _check_geometry_bounds(geometry, src_w, src_h):
    """Reject a resize target large enough to be a decompression-bomb risk."""
    resize = geometry.get('resize') if geometry else None
    if resize is None:
        return
    if resize['type'] == 'pct':
        estimated = max(src_w, src_h) * resize['pct'] / 100.0
    else:
        estimated = max(
            resize['w'] if resize['w'] is not None else src_w,
            resize['h'] if resize['h'] is not None else src_h,
        )
    if estimated > MAX_OUTPUT_DIMENSION:
        raise GeometryError(f'requested resize would exceed the {MAX_OUTPUT_DIMENSION}px limit')


def process_upload(file_storage, session_id, quality, no_webp, geometry=None):
    filename = Path(file_storage.filename).name
    suffix = Path(filename).suffix.lower()

    if suffix not in SUPPORTED_EXTENSIONS:
        return {'file': filename, 'error': 'Unsupported format, only PNG, JPEG and WebP accepted'}

    session_dir = WORK_DIR / session_id
    # Uploads go in a hidden per-file subfolder so the outputs keep the
    # original name and ZIP/download only ever see outputs.
    upload_dir = session_dir / f'.upload_{uuid.uuid4().hex}'
    upload_dir.mkdir(parents=True)
    upload_path = upload_dir / filename

    try:
        file_storage.save(str(upload_path))
        if geometry:
            try:
                _check_geometry_bounds(geometry, *get_image_dimensions(upload_path))
            except Exception as e:
                return {'file': filename, 'error': f'Crop/resize failed: {e}'}
        r = process_image(upload_path, session_dir, quality, no_webp, in_place=False, geometry=geometry)
    finally:
        shutil.rmtree(str(upload_dir), ignore_errors=True)

    if 'error' in r:
        return {'file': filename, 'error': r['error']}

    width, height = r['width'], r['height']
    out_width, out_height = r['out_width'], r['out_height']
    original_size, compressed_size, webp_size = r['original_size'], r['compressed_size'], r['webp_size']
    best = webp_size if webp_size is not None else compressed_size
    saving_pct = round((1 - best / original_size) * 100, 1) if original_size > 0 else 0

    # For a WebP input, the "compressed" and "WebP" outputs are the same file;
    # only offer one download link to avoid a confusing duplicate button.
    download_webp = None
    if webp_size is not None and suffix != '.webp':
        download_webp = Path(filename).with_suffix('.webp').name

    return {
        'file': filename,
        'session_id': session_id,
        'width': width,
        'height': height,
        'dimensions': f'{width}x{height}',
        'out_width': out_width,
        'out_height': out_height,
        'out_dimensions': f'{out_width}x{out_height}',
        'original_size': original_size,
        'compressed_size': compressed_size,
        'webp_size': webp_size,
        'kept_original': r['kept_original'],
        'saving_pct': saving_pct,
        'original_fmt': format_size(original_size),
        'compressed_fmt': format_size(compressed_size),
        'webp_fmt': format_size(webp_size) if webp_size is not None else None,
        'download_compressed': filename,
        'download_webp': download_webp,
    }


def _session_id_from_form():
    """Use the client's session_id (so images and videos share one ZIP) or mint one."""
    session_id = request.form.get('session_id', '')
    return session_id if _HEX_ID_RE.match(session_id) else uuid.uuid4().hex


def _optional_flag(name):
    """'1' -> True, '0' -> False, absent -> None (not chosen, so a profile may decide)."""
    value = request.form.get(name)
    return None if value is None else value == '1'


def _update_job(job_id, **fields):
    with _jobs_lock:
        _jobs[job_id].update(fields, updated=time.time())


def _prune_jobs():
    cutoff = time.time() - JOB_TTL_SECONDS
    with _jobs_lock:
        for job_id in [j for j, job in _jobs.items()
                       if job['status'] in ('done', 'error') and job['updated'] < cutoff]:
            del _jobs[job_id]


def _video_result(r, session_id):
    best = min(s for s in (r['compressed_size'], r['webm_size']) if s is not None)
    original = r['original_size']
    stem = Path(r['file']).stem
    return {
        'file': r['file'],
        'kind': 'video',
        'session_id': session_id,
        'width': r['width'],
        'height': r['height'],
        'dimensions': f"{r['width']}x{r['height']}",
        'out_width': r['out_width'],
        'out_height': r['out_height'],
        'out_dimensions': f"{r['out_width']}x{r['out_height']}",
        'duration': r['duration'],
        'duration_fmt': format_duration(r['duration']),
        'original_size': original,
        'compressed_size': r['compressed_size'],
        'webm_size': r['webm_size'],
        'kept_original': r['kept_original'],
        'saving_pct': round((1 - best / original) * 100, 1) if original > 0 else 0,
        'original_fmt': format_size(original),
        'compressed_fmt': format_size(r['compressed_size']),
        'webm_fmt': format_size(r['webm_size']) if r['webm_size'] is not None else None,
        'poster_size': r['poster_size'],
        'poster_fmt': format_size(r['poster_size']) if r['poster_size'] is not None else None,
        'crf': r['crf'],
        'preset': r['preset'],
        'audio_removed': r['audio_removed'],
        'download_compressed': f'{stem}.mp4',
        'download_webm': f'{stem}.webm' if r['webm_size'] is not None else None,
        'download_poster': f'{stem}-poster.jpg' if r['poster_size'] is not None else None,
    }


def _run_video_job(job_id, src, session_id, webm, settings):
    _update_job(job_id, status='running')
    try:
        geometry = settings['geometry']
        if geometry:
            info = video.probe(src)
            _check_geometry_bounds(geometry, info['width'], info['height'])
        r = process_video(
            src, WORK_DIR / session_id, in_place=False, crf=settings['crf'], webm=webm,
            strip_audio=settings['strip_audio'], geometry=geometry,
            on_progress=lambda frac, fmt: _update_job(job_id, progress=round(frac, 3), stage=fmt),
            preset=settings['preset'], poster=settings['poster'],
        )
        if 'error' in r:
            _update_job(job_id, status='error', error=r['error'])
        else:
            _update_job(job_id, status='done', progress=1.0, result=_video_result(r, session_id))
    except Exception as e:
        _update_job(job_id, status='error', error=str(e))
    finally:
        shutil.rmtree(str(src.parent), ignore_errors=True)


@app.errorhandler(413)
def too_large(e):
    return jsonify({'error': f'Upload too large (limit {format_size(MAX_VIDEO_UPLOAD)} per video)'}), 413


@app.route('/')
def index():
    return render_template(
        'index.html',
        video_enabled=video.ffmpeg_available(),
        max_video_bytes=MAX_VIDEO_UPLOAD,
    )


@app.route('/compress', methods=['POST'])
def compress():
    if (request.content_length or 0) > MAX_IMAGE_UPLOAD:
        return jsonify({'error': f'Upload too large (limit {format_size(MAX_IMAGE_UPLOAD)} of images per request)'}), 413

    no_webp = request.form.get('no_webp') == '1'
    try:
        quality = int(request.form.get('quality', 85))
    except ValueError:
        return jsonify({'error': 'quality must be an integer'}), 400
    if not 1 <= quality <= 100:
        return jsonify({'error': 'quality must be between 1 and 100'}), 400

    try:
        global_geom, files_geom = parse_geometry_payload(request.form.get('geometry', ''))
    except GeometryError as e:
        return jsonify({'error': str(e)}), 400

    files = request.files.getlist('images')
    files = [f for f in files if f.filename]
    if not files:
        return jsonify({'error': 'No images uploaded'}), 400

    session_id = _session_id_from_form()
    results = []

    for idx, f in enumerate(files):
        # An entry in geometry.files fully replaces the global setting for
        # that file (including an explicit empty override); a file with no
        # entry at all falls back to the global setting.
        geometry = files_geom.get(idx, global_geom)
        result = process_upload(f, session_id, quality, no_webp, geometry=geometry)
        results.append(result)

    return jsonify({'results': results})


@app.route('/compress-video', methods=['POST'])
def compress_video():
    f = request.files.get('video')
    if not f or not f.filename:
        return jsonify({'error': 'No video uploaded'}), 400
    filename = Path(f.filename).name
    if Path(filename).suffix.lower() not in video.VIDEO_EXTENSIONS:
        return jsonify({'error': 'Unsupported format, only MP4, M4V, MOV, WebM and MKV accepted'}), 400

    if not video.ffmpeg_available():
        return jsonify({'error': 'ffmpeg is not installed on the server'}), 503
    webm = request.form.get('webm') == '1'
    missing = video.missing_encoders(['mp4', 'webm'] if webm else ['mp4'])
    if missing:
        return jsonify({'error': f"Server ffmpeg lacks the encoder(s): {', '.join(missing)}"}), 503

    # crf/preset/strip_audio/poster are optional: when absent, the hero
    # profile (if requested) or the defaults fill them in.
    crf = request.form.get('crf') or None
    if crf is not None:
        try:
            crf = int(crf)
        except ValueError:
            return jsonify({'error': 'crf must be an integer'}), 400
        if not 0 <= crf <= 51:
            return jsonify({'error': 'crf must be between 0 and 51'}), 400

    preset = request.form.get('preset') or None
    if preset is not None and preset not in video.PRESETS:
        return jsonify({'error': f"preset must be one of {', '.join(video.PRESETS)}"}), 400

    # One video per request, so `geometry` is that file's single effective
    # entry (same shape as geometry.global on /compress), not the index map.
    raw_geometry = request.form.get('geometry', '')
    try:
        if len(raw_geometry.encode('utf-8')) > MAX_GEOMETRY_JSON_BYTES:
            raise GeometryError('geometry payload is too large')
        geometry = _parse_geometry_entry(json.loads(raw_geometry)) if raw_geometry else None
    except json.JSONDecodeError as e:
        return jsonify({'error': f'geometry is not valid JSON: {e}'}), 400
    except GeometryError as e:
        return jsonify({'error': str(e)}), 400

    _prune_jobs()
    session_id = _session_id_from_form()
    job_id = uuid.uuid4().hex
    # Uploads go in a hidden per-job subfolder so the output can keep the
    # original stem (clip.mov -> clip.mp4) and ZIP/download only see outputs.
    upload_dir = WORK_DIR / session_id / f'.upload_{job_id}'
    upload_dir.mkdir(parents=True)
    src = upload_dir / filename
    f.save(str(src))

    with _jobs_lock:
        _jobs[job_id] = {'status': 'queued', 'progress': 0.0, 'stage': None, 'file': filename,
                         'result': None, 'error': None, 'updated': time.time()}
    settings = resolve_video_settings(
        hero=request.form.get('hero') == '1', crf=crf, preset=preset, geometry=geometry,
        strip_audio=_optional_flag('strip_audio'), poster=_optional_flag('poster'),
    )
    _video_executor.submit(_run_video_job, job_id, src, session_id, webm, settings)

    return jsonify({'job_id': job_id, 'session_id': session_id}), 202


@app.route('/jobs/<job_id>')
def job_status(job_id):
    if not _HEX_ID_RE.match(job_id):
        abort(400)
    with _jobs_lock:
        job = dict(_jobs.get(job_id) or {})
    if not job:
        return jsonify({'error': 'Unknown job'}), 404
    job.pop('updated', None)
    return jsonify(job)


@app.route('/download-zip/<session_id>')
def download_zip(session_id):
    if any(c in session_id for c in ['..', '/', '\\']):
        abort(400)
    session_dir = WORK_DIR / session_id
    if not session_dir.exists():
        abort(404)

    no_webp = request.args.get('no_webp') == '1'

    dir_files = [f for f in sorted(session_dir.iterdir()) if f.is_file()]

    # Spooled to a temp file rather than memory, since videos can be large.
    # send_file closes it when the response is done, and the OS removes it.
    buf = tempfile.TemporaryFile()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for f in dir_files:
            if f.suffix.lower() in video.VIDEO_EXTENSIONS:
                # Already compressed; deflating it again only burns CPU.
                zf.write(f, f.name, compress_type=zipfile.ZIP_STORED)
                continue
            is_webp = f.suffix.lower() == '.webp'
            # A native WebP input has no separate compressed-original sibling —
            # its single .webp file IS the compressed deliverable, so it must
            # always be kept even when the "WebP conversion" toggle was off.
            has_separate_original = is_webp and any(
                g.stem == f.stem and g.suffix.lower() != '.webp' for g in dir_files
            )
            if no_webp and is_webp and has_separate_original:
                continue
            zf.write(f, f.name)
    buf.seek(0)

    return send_file(buf, mimetype='application/zip',
                     as_attachment=True, download_name='compressed_files.zip')


@app.route('/download/<session_id>/<filename>')
def download(session_id, filename):
    if any(c in s for s in [session_id, filename] for c in ['..', '/', '\\']):
        abort(400)
    path = WORK_DIR / session_id / filename
    if not path.exists():
        abort(404)
    return send_file(str(path), as_attachment=True)


if __name__ == '__main__':
    WORK_DIR.mkdir(exist_ok=True)
    # Listen on all interfaces to allow access from the local network
    app.run(debug=True, host='0.0.0.0', port=8080)
