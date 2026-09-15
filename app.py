#!/usr/bin/env python3
"""Web interface for the image compressor."""

import io
import os
import json
import uuid
import shutil
import zipfile
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

from flask import Flask, render_template, request, jsonify, send_file, abort

import tinify
from compressor import (
    compress_with_tinify, convert_to_webp, get_image_dimensions, format_size,
    write_geometry_pass, parse_crop, parse_resize, GeometryError,
    RESIZE_MODES, GRAVITIES, SUPPORTED_EXTENSIONS,
)

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50 MB

WORK_DIR = Path(__file__).parent / 'web_output'

MAX_GEOMETRY_JSON_BYTES = 64 * 1024
MAX_OUTPUT_DIMENSION = 10000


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


def process_upload(file_storage, session_id, quality, webp_only, no_webp, geometry=None):
    filename = Path(file_storage.filename).name
    suffix = Path(filename).suffix.lower()

    if suffix not in SUPPORTED_EXTENSIONS:
        return {'file': filename, 'error': 'Unsupported format — only PNG, JPEG and WebP accepted'}

    session_dir = WORK_DIR / session_id
    session_dir.mkdir(parents=True, exist_ok=True)

    upload_path = session_dir / f'src_{filename}'
    file_storage.save(str(upload_path))
    original_size = upload_path.stat().st_size
    width, height = get_image_dimensions(upload_path)

    is_webp_input = suffix == '.webp'
    compressed_path = session_dir / filename
    webp_path = compressed_path if is_webp_input else session_dir / Path(filename).with_suffix('.webp').name

    # Crop/resize runs first, locally, into a temp file in the session dir —
    # TinyPNG then compresses the already-transformed image. Using a temp
    # file (rather than writing straight to compressed_path) means a later
    # TinyPNG failure never leaves a half-written file behind.
    out_width, out_height = width, height
    source_path = upload_path
    geometry_tmp = None

    try:
        if geometry:
            try:
                _check_geometry_bounds(geometry, width, height)
                geometry_tmp = session_dir / f'geo_{filename}'
                out_width, out_height = write_geometry_pass(upload_path, geometry_tmp, **geometry)
                source_path = geometry_tmp
            except Exception as e:
                return {'file': filename, 'error': f'Crop/resize failed: {e}'}

        compressed_size = original_size
        webp_size = None

        if not webp_only:
            try:
                compress_with_tinify(source_path, compressed_path)
                compressed_size = compressed_path.stat().st_size
            except tinify.AccountError as e:
                return {'file': filename, 'error': f'API error: {e}'}
            except tinify.ClientError as e:
                return {'file': filename, 'error': f'File error: {e}'}
            except Exception as e:
                return {'file': filename, 'error': str(e)}

            if is_webp_input:
                # TinyPNG already produced an optimized WebP file at compressed_path
                # (== webp_path); re-encoding it with Pillow would only add a second
                # lossy pass, so reuse it as-is instead of writing it again.
                webp_size = compressed_size if not no_webp else None
        else:
            shutil.copy(str(source_path), str(compressed_path))
            compressed_size = compressed_path.stat().st_size

        if not no_webp and (webp_only or not is_webp_input):
            try:
                source = source_path if webp_only else compressed_path
                convert_to_webp(source, webp_path, quality)
                webp_size = webp_path.stat().st_size
                if is_webp_input:
                    compressed_size = webp_size
            except Exception as e:
                return {'file': filename, 'error': f'WebP conversion failed: {e}'}

        best = webp_size if webp_size is not None else compressed_size
        saving_pct = round((1 - best / original_size) * 100, 1) if original_size > 0 else 0

        # For a WebP input, the "compressed" and "WebP" outputs are the same file —
        # only offer one download link to avoid a confusing duplicate button.
        download_webp = None
        if webp_size is not None and not is_webp_input:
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
            'saving_pct': saving_pct,
            'original_fmt': format_size(original_size),
            'compressed_fmt': format_size(compressed_size),
            'webp_fmt': format_size(webp_size) if webp_size is not None else None,
            'download_compressed': filename,
            'download_webp': download_webp,
        }
    finally:
        upload_path.unlink(missing_ok=True)
        if geometry_tmp:
            geometry_tmp.unlink(missing_ok=True)


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/compress', methods=['POST'])
def compress():
    api_key = request.form.get('api_key', '').strip() or os.environ.get('TINYPNG_API_KEY', '')
    webp_only = request.form.get('webp_only') == '1'
    no_webp = request.form.get('no_webp') == '1'
    quality = int(request.form.get('quality', 85))

    try:
        global_geom, files_geom = parse_geometry_payload(request.form.get('geometry', ''))
    except GeometryError as e:
        return jsonify({'error': str(e)}), 400

    if not webp_only and not api_key:
        return jsonify({'error': 'TinyPNG API key is required. Get one at tinypng.com/developers'}), 400

    files = request.files.getlist('images')
    files = [f for f in files if f.filename]
    if not files:
        return jsonify({'error': 'No images uploaded'}), 400

    if not webp_only:
        tinify.key = api_key
        try:
            tinify.validate()
        except tinify.AccountError as e:
            return jsonify({'error': f'Invalid API key — {e}'}), 400
        except Exception as e:
            return jsonify({'error': f'Cannot connect to TinyPNG — {e}'}), 503

    session_id = uuid.uuid4().hex
    results = []

    for idx, f in enumerate(files):
        # An entry in geometry.files fully replaces the global setting for
        # that file (including an explicit empty override); a file with no
        # entry at all falls back to the global setting.
        geometry = files_geom.get(idx, global_geom)
        result = process_upload(f, session_id, quality, webp_only, no_webp, geometry=geometry)
        results.append(result)

    api_remaining = None
    if not webp_only and tinify.compression_count is not None:
        api_remaining = 500 - tinify.compression_count

    return jsonify({'results': results, 'api_remaining': api_remaining})


@app.route('/download-zip/<session_id>')
def download_zip(session_id):
    if any(c in session_id for c in ['..', '/', '\\']):
        abort(400)
    session_dir = WORK_DIR / session_id
    if not session_dir.exists():
        abort(404)

    webp_only = request.args.get('webp_only') == '1'
    no_webp = request.args.get('no_webp') == '1'

    dir_files = [f for f in sorted(session_dir.iterdir()) if f.is_file()]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for f in dir_files:
            is_webp = f.suffix.lower() == '.webp'
            # A native WebP input has no separate compressed-original sibling —
            # its single .webp file IS the compressed deliverable, so it must
            # always be kept even when the "WebP conversion" toggle was off.
            has_separate_original = is_webp and any(
                g.stem == f.stem and g.suffix.lower() != '.webp' for g in dir_files
            )
            if webp_only and not is_webp:
                continue
            if no_webp and is_webp and has_separate_original:
                continue
            zf.write(f, f.name)
    buf.seek(0)

    return send_file(buf, mimetype='application/zip',
                     as_attachment=True, download_name='compressed_images.zip')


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
    # Escuchar en todas las interfaces para permitir acceso desde la red local
    app.run(debug=True, host='0.0.0.0', port=8080)
