"""Tests for the crop/resize geometry pipeline (compressor.py).

These cover only the local Pillow-based geometry code — no TinyPNG API key
or network access needed. Run with:

    python3 -m pytest tests/test_geometry.py -v
"""
import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import compressor as c


# ---------------------------------------------------------------------------
# parse_crop / parse_resize
# ---------------------------------------------------------------------------

def test_parse_crop_box():
    assert c.parse_crop('10,20,800,450') == {'type': 'box', 'x': 10, 'y': 20, 'w': 800, 'h': 450}


def test_parse_crop_aspect():
    result = c.parse_crop('16:9')
    assert result['type'] == 'aspect'
    assert result['ratio'] == pytest.approx(16 / 9)


def test_parse_crop_aspect_float():
    result = c.parse_crop('1.5:1')
    assert result['type'] == 'aspect'
    assert result['ratio'] == pytest.approx(1.5)


@pytest.mark.parametrize('spec', ['bad', '', '10,20,800', '10,20,0,50', '0:9', '-1:2', '10,20,-5,50'])
def test_parse_crop_invalid(spec):
    with pytest.raises(c.GeometryError):
        c.parse_crop(spec)


def test_parse_resize_dims():
    assert c.parse_resize('800x600') == {'type': 'dims', 'w': 800, 'h': 600}


def test_parse_resize_width_only():
    assert c.parse_resize('800x') == {'type': 'dims', 'w': 800, 'h': None}


def test_parse_resize_height_only():
    assert c.parse_resize('x600') == {'type': 'dims', 'w': None, 'h': 600}


def test_parse_resize_percent():
    result = c.parse_resize('50%')
    assert result == {'type': 'pct', 'pct': 50.0}


@pytest.mark.parametrize('spec', ['x', '', 'bad', '0%', '-10%', '0x0', '800x-1'])
def test_parse_resize_invalid(spec):
    with pytest.raises(c.GeometryError):
        c.parse_resize(spec)


# ---------------------------------------------------------------------------
# apply_geometry: resize modes
# ---------------------------------------------------------------------------

@pytest.fixture
def landscape():
    # 1200x800, aspect 3:2
    return Image.new('RGB', (1200, 800), (200, 50, 50))


def test_resize_fit_preserves_aspect(landscape):
    out = c.apply_geometry(landscape, resize=c.parse_resize('800x800'))
    assert out.size == (800, 533)  # fits within box, aspect kept


def test_resize_cover_fills_exact_box(landscape):
    out = c.apply_geometry(landscape, resize=c.parse_resize('400x400'), mode='cover')
    assert out.size == (400, 400)


def test_resize_exact_may_distort(landscape):
    out = c.apply_geometry(landscape, resize=c.parse_resize('300x900'), mode='exact', allow_upscale=True)
    assert out.size == (300, 900)


def test_resize_width_only_keeps_aspect(landscape):
    out = c.apply_geometry(landscape, resize=c.parse_resize('600x'))
    assert out.size == (600, 400)


def test_resize_height_only_keeps_aspect(landscape):
    out = c.apply_geometry(landscape, resize=c.parse_resize('400x'))
    assert out.size == (400, 267)


def test_resize_percent(landscape):
    out = c.apply_geometry(landscape, resize=c.parse_resize('50%'))
    assert out.size == (600, 400)


def test_resize_blocks_upscale_by_default(landscape):
    out = c.apply_geometry(landscape, resize=c.parse_resize('3000x2000'))
    assert out.size == (1200, 800)  # capped at original size


def test_resize_allow_upscale(landscape):
    out = c.apply_geometry(landscape, resize=c.parse_resize('2400x1600'), allow_upscale=True)
    assert out.size == (2400, 1600)


# ---------------------------------------------------------------------------
# apply_geometry: crop
# ---------------------------------------------------------------------------

def test_crop_pixel_box(landscape):
    out = c.apply_geometry(landscape, crop=c.parse_crop('10,20,100,50'))
    assert out.size == (100, 50)


def test_crop_aspect_centered(landscape):
    out = c.apply_geometry(landscape, crop=c.parse_crop('1:1'))
    assert out.size == (800, 800)


@pytest.mark.parametrize('gravity,expected_left', [
    ('center', (1200 - 800) // 2),
    ('left', 0),
    ('right', 1200 - 800),
])
def test_crop_aspect_gravity_horizontal(landscape, gravity, expected_left):
    x, y, w, h = c._crop_box_for_aspect(1200, 800, 1.0, gravity)
    assert (x, w) == (expected_left, 800)


@pytest.mark.parametrize('gravity,expected_top', [
    ('center', (800 - 600) // 2),
    ('top', 0),
    ('bottom', 800 - 600),
])
def test_crop_aspect_gravity_vertical(gravity, expected_top):
    # a taller box than the source width allows, forcing a vertical crop
    x, y, w, h = c._crop_box_for_aspect(600, 800, 1.0, gravity)
    assert (y, h) == (expected_top, 600)


def test_crop_box_outside_bounds_raises(landscape):
    with pytest.raises(c.GeometryError):
        c.apply_geometry(landscape, crop=c.parse_crop('5000,5000,10,10'))


def test_crop_box_clamped_to_bounds(landscape):
    # box starts inside but extends past the edge — should clamp, not raise
    out = c.apply_geometry(landscape, crop=c.parse_crop('1100,700,500,500'))
    assert out.size == (100, 100)


def test_crop_then_resize_order(landscape):
    out = c.apply_geometry(landscape, crop=c.parse_crop('1:1'), resize=c.parse_resize('200x200'))
    assert out.size == (200, 200)


# ---------------------------------------------------------------------------
# EXIF orientation
# ---------------------------------------------------------------------------

@pytest.fixture
def rotated_jpg(tmp_path):
    # Stored physically as 800x1200 (portrait) with orientation=6, meaning
    # a viewer must rotate it to display as 1200x800 (landscape).
    img = Image.new('RGB', (800, 1200), (50, 200, 50))
    exif = Image.Exif()
    exif[274] = 6  # Orientation tag
    path = tmp_path / 'rotated.jpg'
    img.save(path, exif=exif, quality=90)
    return path


def test_get_image_dimensions_corrects_orientation(rotated_jpg):
    assert c.get_image_dimensions(rotated_jpg) == (1200, 800)


def test_crop_coordinates_apply_after_orientation_correction(rotated_jpg):
    with Image.open(rotated_jpg) as img:
        # Coordinates are measured in the corrected (1200x800) space, as a
        # browser preview would show it — not the raw stored 800x1200 file.
        out = c.apply_geometry(img, crop=c.parse_crop('0,0,100,50'))
    assert out.size == (100, 50)


def test_write_geometry_pass_corrects_orientation(rotated_jpg, tmp_path):
    dst = tmp_path / 'out.jpg'
    w, h = c.write_geometry_pass(rotated_jpg, dst, resize=c.parse_resize('600x'))
    assert (w, h) == (600, 400)
    with Image.open(dst) as out:
        assert out.size == (600, 400)


# ---------------------------------------------------------------------------
# write_geometry_pass: format preservation
# ---------------------------------------------------------------------------

def test_write_geometry_pass_preserves_png_format(tmp_path):
    src = tmp_path / 'src.png'
    Image.new('RGBA', (500, 500), (0, 0, 255, 128)).save(src)
    dst = tmp_path / 'out.png'
    w, h = c.write_geometry_pass(src, dst, crop=c.parse_crop('1:1'))
    assert (w, h) == (500, 500)
    with Image.open(dst) as out:
        assert out.format == 'PNG'


def test_write_geometry_pass_preserves_webp_format(tmp_path):
    src = tmp_path / 'src.webp'
    Image.new('RGB', (600, 400), (10, 20, 30)).save(src, quality=90)
    dst = tmp_path / 'out.webp'
    w, h = c.write_geometry_pass(src, dst, resize=c.parse_resize('300x200'), mode='cover')
    assert (w, h) == (300, 200)
    with Image.open(dst) as out:
        assert out.format == 'WEBP'


def test_write_geometry_pass_converts_cmyk_jpeg_to_rgb(tmp_path):
    # Adobe-style CMYK JPEGs are the one case a JPEG source can come back
    # in a mode JPEG can't re-save as-is after cropping.
    src = tmp_path / 'src.jpg'
    Image.new('CMYK', (200, 200), (0, 0, 0, 0)).save(src, format='JPEG')
    dst = tmp_path / 'out.jpg'
    c.write_geometry_pass(src, dst, resize=c.parse_resize('100x100'), mode='exact')
    with Image.open(dst) as out:
        assert out.format == 'JPEG'
        assert out.mode == 'RGB'
