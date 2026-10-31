"""Tests for the web video endpoints (/compress-video, /jobs/<id>, ZIP).

Everything runs locally. The tests that encode are skipped when ffmpeg
isn't installed. Run with:

    python3 -m pytest tests/test_app_video.py -v
"""
import io
import json
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as web
import video as v

needs_ffmpeg = pytest.mark.skipif(not v.ffmpeg_available(), reason='ffmpeg not installed')

SESSION = 'ab' * 16


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(web, 'WORK_DIR', tmp_path / 'web_output')
    web.app.config['TESTING'] = True
    return web.app.test_client()


@pytest.fixture
def clip_bytes(tmp_path):
    path = tmp_path / 'clip.mov'
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x240:rate=10',
         '-t', '1', '-c:v', 'libx264', '-crf', '18', str(path)],
        check=True,
    )
    return path.read_bytes()


def _png_bytes():
    buf = io.BytesIO()
    Image.new('RGB', (40, 30), 'red').save(buf, 'PNG')
    return buf.getvalue()


def _upload_video(client, data, name='clip.mov', **fields):
    form = {'video': (io.BytesIO(data), name), **fields}
    return client.post('/compress-video', data=form, content_type='multipart/form-data')


def _wait_for_job(client, job_id, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f'/jobs/{job_id}').get_json()
        if job['status'] in ('done', 'error'):
            return job
        time.sleep(0.1)
    pytest.fail('video job did not finish in time')


@needs_ffmpeg
def test_video_job_end_to_end_shares_session_zip_with_images(client, clip_bytes):
    res = client.post('/compress', data={
        'session_id': SESSION, 'no_webp': '0', 'quality': '80',
        'images': (io.BytesIO(_png_bytes()), 'pic.png'),
    }, content_type='multipart/form-data')
    assert res.status_code == 200
    assert res.get_json()['results'][0]['session_id'] == SESSION

    geometry = json.dumps({'resize': {'w': 160, 'h': None}})
    res = _upload_video(client, clip_bytes, session_id=SESSION, crf='30', webm='1',
                        strip_audio='0', geometry=geometry)
    assert res.status_code == 202
    body = res.get_json()
    assert body['session_id'] == SESSION

    job = _wait_for_job(client, body['job_id'])
    assert job['status'] == 'done', job
    r = job['result']
    assert r['out_dimensions'] == '160x120'
    assert (r['download_compressed'], r['download_webm']) == ('clip.mp4', 'clip.webm')

    dl = client.get(f'/download/{SESSION}/clip.mp4')
    assert dl.status_code == 200 and len(dl.data) == r['compressed_size']
    dl.close()

    res = client.get(f'/download-zip/{SESSION}?no_webp=0')
    names = set(zipfile.ZipFile(io.BytesIO(res.data)).namelist())
    res.close()
    assert names == {'pic.png', 'pic.webp', 'clip.mp4', 'clip.webm'}
    assert not list((web.WORK_DIR / SESSION).glob('.upload_*')), 'upload dir left behind'


@needs_ffmpeg
def test_video_job_reports_per_file_geometry_error(client, clip_bytes):
    geometry = json.dumps({'crop': {'x': 5000, 'y': 5000, 'w': 10, 'h': 10}})
    res = _upload_video(client, clip_bytes, geometry=geometry)
    job = _wait_for_job(client, res.get_json()['job_id'])
    assert job['status'] == 'error'
    assert 'outside' in job['error']


def test_rejects_unsupported_video_format(client):
    res = _upload_video(client, b'data', name='clip.avi')
    assert res.status_code == 400


@pytest.mark.parametrize('fields', [
    {'geometry': '{not json'},
    {'geometry': json.dumps({'resize': '800x', 'mode': 'stretch'})},
    {'crf': '99'},
    {'crf': 'high'},
])
def test_rejects_bad_video_options_before_queueing(client, fields):
    res = _upload_video(client, b'data', **fields)
    assert res.status_code == 400
    assert 'error' in res.get_json()


def test_unknown_job_is_404(client):
    assert client.get(f'/jobs/{"0" * 32}').status_code == 404
    assert client.get('/jobs/not-a-job').status_code == 400


def test_image_endpoint_keeps_its_own_upload_limit(client, monkeypatch):
    monkeypatch.setattr(web, 'MAX_IMAGE_UPLOAD', 100)
    res = client.post('/compress', data={
        'images': (io.BytesIO(_png_bytes()), 'pic.png'),
    }, content_type='multipart/form-data')
    assert res.status_code == 413
    assert 'error' in res.get_json()


def test_invalid_client_session_id_is_replaced(client):
    res = client.post('/compress', data={
        'session_id': '../../etc', 'quality': '80',
        'images': (io.BytesIO(_png_bytes()), 'pic.png'),
    }, content_type='multipart/form-data')
    session_id = res.get_json()['results'][0]['session_id']
    assert web._HEX_ID_RE.match(session_id)
