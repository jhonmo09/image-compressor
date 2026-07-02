#!/usr/bin/env python3
"""Web interface for the image compressor."""

import io
import os
import uuid
import shutil
import zipfile
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

from flask import Flask, render_template, request, jsonify, send_file, abort

import tinify
from compressor import compress_with_tinify, convert_to_webp, get_image_dimensions, format_size, SUPPORTED_EXTENSIONS

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 50 * 1024 * 1024  # 50 MB

WORK_DIR = Path(__file__).parent / 'web_output'


def process_upload(file_storage, session_id, quality, webp_only, no_webp):
    filename = Path(file_storage.filename).name
    suffix = Path(filename).suffix.lower()

    if suffix not in SUPPORTED_EXTENSIONS:
        return {'file': filename, 'error': 'Unsupported format — only PNG and JPEG accepted'}

    session_dir = WORK_DIR / session_id
    session_dir.mkdir(parents=True, exist_ok=True)

    upload_path = session_dir / f'src_{filename}'
    file_storage.save(str(upload_path))
    original_size = upload_path.stat().st_size
    width, height = get_image_dimensions(upload_path)

    compressed_path = session_dir / filename
    webp_path = session_dir / Path(filename).with_suffix('.webp').name

    compressed_size = original_size
    webp_size = None

    if not webp_only:
        try:
            compress_with_tinify(upload_path, compressed_path)
            compressed_size = compressed_path.stat().st_size
        except tinify.AccountError as e:
            upload_path.unlink(missing_ok=True)
            return {'file': filename, 'error': f'API error: {e}'}
        except tinify.ClientError as e:
            upload_path.unlink(missing_ok=True)
            return {'file': filename, 'error': f'File error: {e}'}
        except Exception as e:
            upload_path.unlink(missing_ok=True)
            return {'file': filename, 'error': str(e)}
    else:
        shutil.copy(str(upload_path), str(compressed_path))

    if not no_webp:
        try:
            convert_to_webp(compressed_path, webp_path, quality)
            webp_size = webp_path.stat().st_size
        except Exception as e:
            upload_path.unlink(missing_ok=True)
            return {'file': filename, 'error': f'WebP conversion failed: {e}'}

    upload_path.unlink(missing_ok=True)

    best = webp_size if webp_size is not None else compressed_size
    saving_pct = round((1 - best / original_size) * 100, 1) if original_size > 0 else 0

    return {
        'file': filename,
        'session_id': session_id,
        'width': width,
        'height': height,
        'dimensions': f'{width}x{height}',
        'original_size': original_size,
        'compressed_size': compressed_size,
        'webp_size': webp_size,
        'saving_pct': saving_pct,
        'original_fmt': format_size(original_size),
        'compressed_fmt': format_size(compressed_size),
        'webp_fmt': format_size(webp_size) if webp_size is not None else None,
        'download_compressed': filename,
        'download_webp': Path(filename).with_suffix('.webp').name if webp_size is not None else None,
    }


@app.route('/')
def index():
    return render_template('index.html')


@app.route('/compress', methods=['POST'])
def compress():
    api_key = request.form.get('api_key', '').strip() or os.environ.get('TINYPNG_API_KEY', '')
    webp_only = request.form.get('webp_only') == '1'
    no_webp = request.form.get('no_webp') == '1'
    quality = int(request.form.get('quality', 85))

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

    for f in files:
        result = process_upload(f, session_id, quality, webp_only, no_webp)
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

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(session_dir.iterdir()):
            if not f.is_file():
                continue
            is_webp = f.suffix.lower() == '.webp'
            if webp_only and not is_webp:
                continue
            if no_webp and is_webp:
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
    app.run(debug=True, port=8080)
