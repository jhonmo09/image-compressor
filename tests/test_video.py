"""Tests for the video pipeline (video.py + compressor.process_video).

The filter-building tests are pure Python. The end-to-end tests generate
tiny synthetic clips and are skipped when ffmpeg isn't installed. Run with:

    python3 -m pytest tests/test_video.py -v
"""
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import compressor as c
import video as v

needs_ffmpeg = pytest.mark.skipif(not v.ffmpeg_available(), reason='ffmpeg not installed')


# ---------------------------------------------------------------------------
# build_filter
# ---------------------------------------------------------------------------

def test_build_filter_no_steps_even_size_needs_no_filter():
    assert v.build_filter([], 1920, 1080) == (None, (1920, 1080))


def test_build_filter_no_steps_odd_size_trims_to_even():
    vf, size = v.build_filter([], 1921, 1081)
    assert vf == 'crop=1920:1080:0:0'
    assert size == (1920, 1080)


def test_build_filter_translates_plan_geometry_steps():
    steps = c.plan_geometry(1920, 1080, crop=c.parse_crop('1:1'), resize=c.parse_resize('500x'))
    vf, size = v.build_filter(steps, 1920, 1080)
    assert vf == 'crop=1080:1080:420:0,scale=500:500:flags=lanczos,setsar=1'
    assert size == (500, 500)


def test_build_filter_odd_result_after_geometry_is_trimmed():
    # 720x1280 cropped to 16:9 -> 720x405, which 4:2:0 can't encode.
    steps = c.plan_geometry(720, 1280, crop=c.parse_crop('16:9'))
    vf, size = v.build_filter(steps, 720, 1280)
    assert vf.endswith('crop=720:404:0:0,setsar=1')
    assert size == (720, 404)


def test_build_filter_rejects_tiny_output():
    with pytest.raises(v.VideoError):
        v.build_filter([('resize', (1, 1))], 100, 100)


# ---------------------------------------------------------------------------
# plan_geometry (shared with the Pillow path)
# ---------------------------------------------------------------------------

def test_plan_geometry_cover_resizes_then_crops():
    steps = c.plan_geometry(1600, 900, resize=c.parse_resize('400x400'), mode='cover')
    assert steps == [('resize', (711, 400)), ('crop', (155, 0, 400, 400))]


def test_plan_geometry_without_specs_is_empty():
    assert c.plan_geometry(800, 600) == []


# ---------------------------------------------------------------------------
# End-to-end with real ffmpeg
# ---------------------------------------------------------------------------

def _make_clip(path, size='320x240', extra=()):
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', f'testsrc2=size={size}:rate=10',
         '-t', '1', '-c:v', 'libx264', '-crf', '18', *extra, str(path)],
        check=True,
    )


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / 'in' / 'clip.mov'
    path.parent.mkdir()
    _make_clip(path)
    return path


@needs_ffmpeg
def test_probe_applies_rotation(tmp_path):
    raw = tmp_path / 'raw.mp4'
    _make_clip(raw)
    rotated = tmp_path / 'rotated.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-display_rotation', '90', '-i', str(raw),
                    '-c', 'copy', str(rotated)], check=True)
    info = v.probe(rotated)
    assert (info['width'], info['height']) == (240, 320)


@needs_ffmpeg
def test_probe_corrupt_file_raises(tmp_path):
    bad = tmp_path / 'bad.mp4'
    bad.write_bytes(b'not a video' * 100)
    with pytest.raises(v.VideoError):
        v.probe(bad)


@needs_ffmpeg
def test_process_video_writes_mp4_and_webm_with_geometry(clip, tmp_path):
    geometry = {'crop': None, 'resize': c.parse_resize('160x'), 'mode': 'fit',
                'gravity': 'center', 'allow_upscale': False}
    out = tmp_path / 'out'
    r = c.process_video(clip, out, in_place=False, crf=30, webm=True, strip_audio=False, geometry=geometry)
    assert 'error' not in r
    assert (r['out_width'], r['out_height']) == (160, 120)
    assert (out / 'clip.mp4').stat().st_size == r['compressed_size']
    assert (out / 'clip.webm').stat().st_size == r['webm_size']
    assert (v.probe(out / 'clip.mp4')['width'], v.probe(out / 'clip.webm')['width']) == (160, 160)
    assert not list(out.glob('tmp*')), 'temp files left behind'


@needs_ffmpeg
def test_process_video_keeps_original_when_reencode_is_bigger(tmp_path):
    src = tmp_path / 'in' / 'flat.mp4'
    src.parent.mkdir()
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:size=320x240:rate=10',
                    '-t', '1', '-c:v', 'libx264', '-crf', '51', str(src)], check=True)
    out = tmp_path / 'out'
    r = c.process_video(src, out, in_place=False, crf=0, webm=False, strip_audio=False)
    assert r['kept_original'] is True
    assert (out / 'flat.mp4').read_bytes() == src.read_bytes()


@needs_ffmpeg
def test_process_video_in_place_keeps_non_mp4_source(clip):
    r = c.process_video(clip, None, in_place=True, crf=30, webm=False, strip_audio=True)
    assert 'error' not in r
    assert clip.exists()
    assert clip.with_suffix('.mp4').exists()
    assert not v.probe(clip.with_suffix('.mp4'))['has_audio']


def test_build_filter_skips_steps_that_change_nothing():
    # 640px wide source, --resize 1000x without upscale: capped to 640x360.
    steps = c.plan_geometry(640, 360, resize=c.parse_resize('1000x'))
    assert v.build_filter(steps, 640, 360) == (None, (640, 360))
