"""Tests for local image compression (compressor.optimize_image / process_image)
and the /compress web route. No API key or network access needed. Run with:

    python3 -m pytest tests/test_images.py -v
"""
import io
import random
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import compressor as c
import app as web


def _noisy(size=(200, 150)):
    # Random pixels so encoders have real work to do and sizes differ.
    rng = random.Random(0)
    img = Image.new('RGB', size)
    img.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256))
                 for _ in range(size[0] * size[1])])
    return img


@pytest.fixture
def jpg(tmp_path):
    path = tmp_path / 'in' / 'photo.jpg'
    path.parent.mkdir()
    _noisy().save(path, 'JPEG', quality=100)
    return path


@pytest.fixture
def png(tmp_path):
    path = tmp_path / 'in' / 'shot.png'
    path.parent.mkdir()
    # compress_level=0 leaves plenty for optimize=True to win back losslessly.
    Image.new('RGB', (300, 200), (10, 120, 200)).save(path, 'PNG', compress_level=0)
    return path


# ---------------------------------------------------------------------------
# optimize_image
# ---------------------------------------------------------------------------

def test_optimize_png_is_lossless_and_smaller(png, tmp_path):
    dst = tmp_path / 'shot.png'
    size, kept = c.optimize_image(png, dst, quality=85)
    assert not kept
    assert size < png.stat().st_size
    with Image.open(png) as a, Image.open(dst) as b:
        assert b.format == 'PNG'
        assert a.tobytes() == b.tobytes()


def test_optimize_jpeg_reencodes_at_quality(jpg, tmp_path):
    dst = tmp_path / 'photo.jpg'
    size, kept = c.optimize_image(jpg, dst, quality=70)
    assert not kept
    assert size < jpg.stat().st_size
    with Image.open(dst) as img:
        assert img.format == 'JPEG'


def test_optimize_keeps_original_when_reencode_is_bigger(tmp_path):
    src = tmp_path / 'tiny.jpg'
    _noisy((64, 64)).save(src, 'JPEG', quality=10)
    dst = tmp_path / 'out.jpg'
    size, kept = c.optimize_image(src, dst, quality=100)
    assert kept
    assert dst.read_bytes() == src.read_bytes()
    assert size == src.stat().st_size


def test_optimize_in_place_leaves_no_temp_files(jpg):
    size, _ = c.optimize_image(jpg, jpg, quality=70)
    assert jpg.stat().st_size == size
    assert [f.name for f in jpg.parent.iterdir()] == ['photo.jpg']


def test_optimize_preserves_icc_and_exif(tmp_path):
    src = tmp_path / 'tagged.jpg'
    exif = Image.Exif()
    exif[0x0112] = 6  # orientation: rotate 90 CW
    _noisy().save(src, 'JPEG', quality=100, icc_profile=b'fake-icc', exif=exif)
    dst = tmp_path / 'out.jpg'
    c.optimize_image(src, dst, quality=70)
    with Image.open(dst) as img:
        assert img.info.get('icc_profile') == b'fake-icc'
        assert img.getexif().get(0x0112) == 6


# ---------------------------------------------------------------------------
# process_image
# ---------------------------------------------------------------------------

def test_process_image_writes_compressed_and_webp(jpg, tmp_path):
    out = tmp_path / 'out'
    r = c.process_image(jpg, out, quality=80, no_webp=False, in_place=False)
    assert 'error' not in r
    assert (out / 'photo.jpg').stat().st_size == r['compressed_size']
    assert (out / 'photo.webp').stat().st_size == r['webp_size']
    assert r['kept_original'] is False


def test_process_image_webp_input_is_single_output(tmp_path):
    src = tmp_path / 'in' / 'pic.webp'
    src.parent.mkdir()
    _noisy().save(src, 'WEBP', quality=100)
    out = tmp_path / 'out'
    r = c.process_image(src, out, quality=70, no_webp=False, in_place=False)
    assert r['webp_size'] == r['compressed_size']
    assert [f.name for f in out.iterdir()] == ['pic.webp']


def test_process_image_no_webp_with_geometry_writes_transformed_file(png, tmp_path):
    geometry = {'crop': None, 'resize': c.parse_resize('150x'), 'mode': 'fit',
                'gravity': 'center', 'allow_upscale': False}
    out = tmp_path / 'out'
    r = c.process_image(png, out, quality=85, no_webp=True, in_place=False, geometry=geometry)
    assert r['webp_size'] is None
    assert [f.name for f in out.iterdir()] == ['shot.png']
    with Image.open(out / 'shot.png') as img:
        assert img.size == (150, 100)


def test_process_image_in_place(jpg):
    original = jpg.read_bytes()
    r = c.process_image(jpg, None, quality=70, no_webp=False, in_place=True)
    assert 'error' not in r
    assert jpg.read_bytes() != original
    assert jpg.with_suffix('.webp').exists()
    assert sorted(f.name for f in jpg.parent.iterdir()) == ['photo.jpg', 'photo.webp']


def test_process_image_corrupt_file_is_an_error(tmp_path):
    bad = tmp_path / 'bad.png'
    bad.write_bytes(b'not an image')
    r = c.process_image(bad, tmp_path / 'out', quality=85, no_webp=False, in_place=False)
    assert 'error' in r


# ---------------------------------------------------------------------------
# /compress web route
# ---------------------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(web, 'WORK_DIR', tmp_path / 'web_output')
    web.app.config['TESTING'] = True
    return web.app.test_client()


def _jpg_bytes():
    buf = io.BytesIO()
    _noisy().save(buf, 'JPEG', quality=100)
    return buf.getvalue()


def test_compress_route_needs_no_api_key(client):
    res = client.post('/compress', data={
        'quality': '75', 'no_webp': '0',
        'images': (io.BytesIO(_jpg_bytes()), 'photo.jpg'),
    }, content_type='multipart/form-data')
    assert res.status_code == 200
    body = res.get_json()
    assert 'api_remaining' not in body
    r = body['results'][0]
    assert r['compressed_size'] < r['original_size']
    assert (r['download_compressed'], r['download_webp']) == ('photo.jpg', 'photo.webp')

    session_dir = web.WORK_DIR / r['session_id']
    assert sorted(f.name for f in session_dir.iterdir()) == ['photo.jpg', 'photo.webp']


@pytest.mark.parametrize('quality', ['0', '101', 'high'])
def test_compress_route_rejects_bad_quality(client, quality):
    res = client.post('/compress', data={
        'quality': quality, 'images': (io.BytesIO(_jpg_bytes()), 'photo.jpg'),
    }, content_type='multipart/form-data')
    assert res.status_code == 400


def test_outputs_get_normal_permissions_and_in_place_keeps_them(jpg, tmp_path):
    out = tmp_path / 'out'
    c.process_image(jpg, out, quality=80, no_webp=False, in_place=False)
    expected = 0o666 & ~c._UMASK
    assert (out / 'photo.jpg').stat().st_mode & 0o777 == expected
    assert (out / 'photo.webp').stat().st_mode & 0o777 == expected

    jpg.chmod(0o640)
    c.process_image(jpg, None, quality=70, no_webp=True, in_place=True)
    assert jpg.stat().st_mode & 0o777 == 0o640
