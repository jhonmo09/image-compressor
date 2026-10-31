"""Tests for the stronger video compression options: quality/preset settings,
the hero profile, poster extraction and their /compress-video fields.

The ffmpeg-backed tests are skipped when ffmpeg isn't installed. Run with:

    python3 -m pytest tests/test_video_options.py -v
"""
import io
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as web
import compressor as c
import video as v

needs_ffmpeg = pytest.mark.skipif(not v.ffmpeg_available(), reason='ffmpeg not installed')


def _make_clip(path, seconds=2, size='320x240', audio=False):
    cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=size={size}:rate=10']
    if audio:
        cmd += ['-f', 'lavfi', '-i', 'sine=frequency=440', '-shortest']
    cmd += ['-t', str(seconds), '-c:v', 'libx264', '-crf', '18', str(path)]
    subprocess.run(cmd, check=True)
    return path


# ---------------------------------------------------------------------------
# resolve_video_settings: explicit > hero > defaults
# ---------------------------------------------------------------------------

def test_defaults_without_hero():
    s = c.resolve_video_settings()
    assert s == {'crf': v.DEFAULT_CRF, 'preset': v.DEFAULT_PRESET, 'geometry': None,
                 'strip_audio': False, 'poster': False}


def test_hero_fills_everything_not_chosen():
    s = c.resolve_video_settings(hero=True)
    assert (s['crf'], s['preset'], s['strip_audio'], s['poster']) == (32, 'veryslow', True, True)
    assert s['geometry']['resize'] == {'type': 'dims', 'w': 1920, 'h': None}
    assert s['geometry']['allow_upscale'] is False


def test_explicit_values_beat_hero():
    s = c.resolve_video_settings(hero=True, crf=34, preset='slow', strip_audio=False, poster=False)
    assert (s['crf'], s['preset'], s['strip_audio'], s['poster']) == (34, 'slow', False, False)


def test_hero_keeps_an_explicit_resize():
    geometry = {'crop': None, 'resize': c.parse_resize('1280x'), 'mode': 'fit',
                'gravity': 'center', 'allow_upscale': False}
    assert c.resolve_video_settings(hero=True, geometry=geometry)['geometry'] is geometry


def test_hero_adds_resize_but_keeps_an_explicit_crop():
    geometry = {'crop': c.parse_crop('16:9'), 'resize': None, 'mode': 'fit',
                'gravity': 'top', 'allow_upscale': False}
    s = c.resolve_video_settings(hero=True, geometry=geometry)
    assert s['geometry']['crop'] == geometry['crop']
    assert s['geometry']['gravity'] == 'top'
    assert s['geometry']['resize']['w'] == 1920


def test_no_hero_leaves_geometry_alone():
    assert c.resolve_video_settings(crf=30)['geometry'] is None


# ---------------------------------------------------------------------------
# extract_poster / process_video
# ---------------------------------------------------------------------------

@needs_ffmpeg
def test_extract_poster_writes_a_jpeg_through_the_filter(tmp_path):
    clip = _make_clip(tmp_path / 'clip.mp4')
    dst = tmp_path / 'poster.jpg'
    v.extract_poster(clip, dst, vf='scale=160:120')
    with Image.open(dst) as img:
        assert img.format == 'JPEG'
        assert img.size == (160, 120)


@needs_ffmpeg
def test_extract_poster_handles_clips_shorter_than_a_second(tmp_path):
    clip = _make_clip(tmp_path / 'short.mp4', seconds=0.5)
    dst = tmp_path / 'poster.jpg'
    v.extract_poster(clip, dst)
    with Image.open(dst) as img:
        assert img.size == (320, 240)


@needs_ffmpeg
def test_process_video_with_poster_and_preset(tmp_path):
    clip = _make_clip(tmp_path / 'in.mp4', audio=True)
    geometry = {'crop': None, 'resize': c.parse_resize('160x'), 'mode': 'fit',
                'gravity': 'center', 'allow_upscale': False}
    out = tmp_path / 'out'
    r = c.process_video(clip, out, in_place=False, crf=34, webm=False, strip_audio=True,
                        geometry=geometry, preset='veryslow', poster=True)
    assert 'error' not in r
    assert (r['crf'], r['preset'], r['audio_removed']) == (34, 'veryslow', True)
    assert (out / 'in-poster.jpg').stat().st_size == r['poster_size']
    with Image.open(out / 'in-poster.jpg') as img:
        assert img.size == (160, 120)
    assert not list(out.glob('tmp*'))


@needs_ffmpeg
def test_silent_source_is_not_reported_as_audio_removed(tmp_path):
    clip = _make_clip(tmp_path / 'silent.mp4')
    r = c.process_video(clip, tmp_path / 'out', in_place=False, crf=30, webm=False,
                        strip_audio=True)
    assert r['audio_removed'] is False


def test_report_shows_crf_and_preset(capsys):
    c.print_report([{
        'file': 'hero.mov', 'kind': 'video', 'width': 2046, 'height': 1080,
        'out_width': 1920, 'out_height': 1012, 'duration': 15.0,
        'original_size': 35_000_000, 'compressed_size': 3_000_000, 'webm_size': None,
        'poster_size': 120_000, 'kept_original': False,
        'crf': 32, 'preset': 'veryslow', 'audio_removed': False,
    }])
    out = capsys.readouterr().out
    assert 'CRF 32, veryslow' in out
    assert 'no audio' not in out
    assert 'hero-poster.jpg' in out


# ---------------------------------------------------------------------------
# /compress-video fields
# ---------------------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(web, 'WORK_DIR', tmp_path / 'web_output')
    web.app.config['TESTING'] = True
    return web.app.test_client()


def _upload(client, data, **fields):
    form = {'video': (io.BytesIO(data), 'clip.mp4'), **fields}
    return client.post('/compress-video', data=form, content_type='multipart/form-data')


def _wait(client, job_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f'/jobs/{job_id}').get_json()
        if job['status'] in ('done', 'error'):
            return job
        time.sleep(0.1)
    pytest.fail('video job did not finish in time')


@needs_ffmpeg
@pytest.mark.parametrize('fields', [
    {'preset': 'ultrafast'},
    {'preset': 'VERYSLOW'},
    {'crf': '52'},
    {'crf': '-1'},
    {'crf': '3.5'},
])
def test_rejects_bad_preset_and_crf(client, fields):
    res = _upload(client, b'data', **fields)
    assert res.status_code == 400
    assert 'error' in res.get_json()


@needs_ffmpeg
def test_hero_job_uses_hero_values_and_ships_poster_in_zip(client, tmp_path):
    clip = _make_clip(tmp_path / 'clip.mp4').read_bytes()
    session = 'cd' * 16
    res = _upload(client, clip, session_id=session, hero='1')
    assert res.status_code == 202
    job = _wait(client, res.get_json()['job_id'])
    assert job['status'] == 'done', job
    r = job['result']
    assert (r['crf'], r['preset'], r['audio_removed']) == (32, 'veryslow', False)
    # 320px source with a 1920px hero target: no upscale.
    assert r['out_dimensions'] == '320x240'
    assert r['download_poster'] == 'clip-poster.jpg'

    res = client.get(f'/download-zip/{session}')
    names = set(zipfile.ZipFile(io.BytesIO(res.data)).namelist())
    res.close()
    assert names == {'clip.mp4', 'clip-poster.jpg'}


@needs_ffmpeg
def test_explicit_fields_override_hero_on_the_web(client, tmp_path):
    clip = _make_clip(tmp_path / 'clip.mp4').read_bytes()
    res = _upload(client, clip, hero='1', crf='26', preset='slow', poster='0')
    job = _wait(client, res.get_json()['job_id'])
    r = job['result']
    assert (r['crf'], r['preset'], r['download_poster']) == (26, 'slow', None)
