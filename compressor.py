#!/usr/bin/env python3
"""CLI image compressor using TinyPNG API and WebP conversion, plus local video compression."""

import os
import re
import sys
import time
import shutil
import tempfile
import threading
import argparse
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

from dotenv import load_dotenv
load_dotenv()

try:
    import tinify
except ImportError:
    print("Error: 'tinify' not installed. Run: pip install tinify pillow")
    sys.exit(1)

try:
    from PIL import Image, ImageOps
except ImportError:
    print("Error: 'Pillow' not installed. Run: pip install tinify pillow")
    sys.exit(1)

import video

SUPPORTED_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp'}
_print_lock = threading.Lock()


class GeometryError(ValueError):
    """Raised for an invalid --crop/--resize spec or degenerate geometry."""
    pass


def safe_print(*args, **kwargs):
    with _print_lock:
        print(*args, **kwargs)


def format_size(n):
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


def format_duration(seconds):
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _dim_str(r):
    before = f"{r['width']}x{r['height']}"
    after = f"{r.get('out_width', r['width'])}x{r.get('out_height', r['height'])}"
    return f"{before} → {after}" if after != before else before


RESIZE_MODES = {'fit', 'cover', 'exact'}
GRAVITIES = {'center', 'top', 'bottom', 'left', 'right'}

_CROP_BOX_RE = re.compile(r'^(\d+),(\d+),(\d+),(\d+)$')
_ASPECT_RE = re.compile(r'^(\d+(?:\.\d+)?):(\d+(?:\.\d+)?)$')
_RESIZE_DIMS_RE = re.compile(r'^(\d+)?x(\d+)?$')
_RESIZE_PCT_RE = re.compile(r'^(\d+(?:\.\d+)?)%$')


def parse_crop(spec):
    """Parse a --crop spec into a dict describing the crop.

    Accepts 'X,Y,W,H' (a pixel box) or 'W:H' (an aspect ratio, cropped with
    the configured gravity). Raises GeometryError on anything else.
    """
    spec = spec.strip()

    m = _CROP_BOX_RE.match(spec)
    if m:
        x, y, w, h = (int(v) for v in m.groups())
        if w <= 0 or h <= 0:
            raise GeometryError(f"Invalid --crop '{spec}': width and height must be positive")
        return {'type': 'box', 'x': x, 'y': y, 'w': w, 'h': h}

    m = _ASPECT_RE.match(spec)
    if m:
        rw, rh = (float(v) for v in m.groups())
        if rw <= 0 or rh <= 0:
            raise GeometryError(f"Invalid --crop '{spec}': aspect values must be positive")
        return {'type': 'aspect', 'ratio': rw / rh}

    raise GeometryError(
        f"Invalid --crop '{spec}': expected 'X,Y,W,H' (pixels) or 'W:H' (aspect ratio)"
    )


def parse_resize(spec):
    """Parse a --resize spec into a dict.

    Accepts 'WxH', 'Wx' (width only, height keeps aspect), 'xH' (height
    only) or 'NN%'. Raises GeometryError on anything else.
    """
    spec = spec.strip()

    m = _RESIZE_PCT_RE.match(spec)
    if m:
        pct = float(m.group(1))
        if pct <= 0:
            raise GeometryError(f"Invalid --resize '{spec}': percentage must be positive")
        return {'type': 'pct', 'pct': pct}

    m = _RESIZE_DIMS_RE.match(spec)
    if m and (m.group(1) or m.group(2)):
        w = int(m.group(1)) if m.group(1) else None
        h = int(m.group(2)) if m.group(2) else None
        if (w is not None and w <= 0) or (h is not None and h <= 0):
            raise GeometryError(f"Invalid --resize '{spec}': dimensions must be positive")
        return {'type': 'dims', 'w': w, 'h': h}

    raise GeometryError(
        f"Invalid --resize '{spec}': expected 'WxH', 'Wx', 'xH' or 'NN%'"
    )


def _crop_box_for_aspect(width, height, ratio, gravity='center'):
    """Compute a gravity-aligned crop box matching the target aspect ratio."""
    current_ratio = width / height
    if current_ratio > ratio:
        new_w = max(1, min(round(height * ratio), width))
        new_h = height
    else:
        new_w = width
        new_h = max(1, min(round(width / ratio), height))

    if gravity == 'left':
        x = 0
    elif gravity == 'right':
        x = width - new_w
    else:
        x = (width - new_w) // 2

    if gravity == 'top':
        y = 0
    elif gravity == 'bottom':
        y = height - new_h
    else:
        y = (height - new_h) // 2

    return x, y, new_w, new_h


def _clamp_box(x, y, w, h, img_w, img_h):
    """Clamp a pixel crop box to image bounds. Returns (x, y, w, h) or None if degenerate."""
    x = max(0, min(x, img_w))
    y = max(0, min(y, img_h))
    w = min(w, img_w - x)
    h = min(h, img_h - y)
    if w <= 0 or h <= 0:
        return None
    return x, y, w, h


def plan_geometry(width, height, crop=None, resize=None, mode='fit', gravity='center', allow_upscale=False):
    """Plan crop then resize for a width x height source, without touching pixels.

    `crop` and `resize` are parsed specs from parse_crop/parse_resize (or
    None to skip that step). Returns a list of ('crop', (x, y, w, h)) and
    ('resize', (w, h)) steps in order, so the same geometry can drive both
    Pillow (images) and ffmpeg filters (videos). Raises GeometryError if the
    crop box falls entirely outside the source.
    """
    steps = []
    w, h = width, height

    def add_crop(box):
        nonlocal w, h
        steps.append(('crop', box))
        w, h = box[2], box[3]

    def add_resize(target_w, target_h):
        nonlocal w, h
        steps.append(('resize', (target_w, target_h)))
        w, h = target_w, target_h

    if crop is not None:
        if crop['type'] == 'aspect':
            box = _crop_box_for_aspect(w, h, crop['ratio'], gravity)
        else:
            box = _clamp_box(crop['x'], crop['y'], crop['w'], crop['h'], w, h)
            if box is None:
                raise GeometryError('Crop box is outside the image bounds')
        add_crop(box)

    if resize is not None:
        src_w, src_h = w, h

        if resize['type'] == 'pct':
            scale = resize['pct'] / 100.0
            target_w = max(1, round(src_w * scale))
            target_h = max(1, round(src_h * scale))
            if not allow_upscale:
                target_w = min(target_w, src_w)
                target_h = min(target_h, src_h)
            add_resize(target_w, target_h)

        else:
            rw, rh = resize['w'], resize['h']

            if rw and not rh:
                target_w = rw if allow_upscale else min(rw, src_w)
                target_h = max(1, round(src_h * (target_w / src_w)))
                add_resize(target_w, target_h)

            elif rh and not rw:
                target_h = rh if allow_upscale else min(rh, src_h)
                target_w = max(1, round(src_w * (target_h / src_h)))
                add_resize(target_w, target_h)

            elif mode == 'exact':
                target_w, target_h = rw, rh
                if not allow_upscale:
                    target_w, target_h = min(rw, src_w), min(rh, src_h)
                add_resize(target_w, target_h)

            elif mode == 'cover':
                # Scale to fully cover the box, then center-crop the excess.
                # Without upscale, the scale is capped at 1.0 — the result
                # may then be smaller than the requested box on one side.
                scale = max(rw / src_w, rh / src_h)
                if not allow_upscale:
                    scale = min(scale, 1.0)
                add_resize(max(1, round(src_w * scale)), max(1, round(src_h * scale)))
                add_crop(_crop_box_for_aspect(w, h, rw / rh, gravity))

            else:  # fit: scale to fit within the box, aspect preserved
                scale = min(rw / src_w, rh / src_h)
                if not allow_upscale:
                    scale = min(scale, 1.0)
                add_resize(max(1, round(src_w * scale)), max(1, round(src_h * scale)))

    return steps


def apply_geometry(img, crop=None, resize=None, mode='fit', gravity='center', allow_upscale=False):
    """Apply crop then resize to a PIL Image, honoring EXIF orientation first.

    `crop` and `resize` are parsed specs from parse_crop/parse_resize (or
    None to skip that step). Returns a new Image. Raises GeometryError if
    the crop box falls entirely outside the image.
    """
    img = ImageOps.exif_transpose(img)

    for op, args in plan_geometry(img.width, img.height, crop=crop, resize=resize, mode=mode,
                                  gravity=gravity, allow_upscale=allow_upscale):
        if op == 'crop':
            x, y, cw, ch = args
            img = img.crop((x, y, x + cw, y + ch))
        else:
            img = img.resize(args, Image.LANCZOS)

    return img


def write_geometry_pass(src, dst, crop=None, resize=None, mode='fit', gravity='center', allow_upscale=False):
    """Apply crop/resize to src and write the result to dst.

    Preserves format, EXIF and ICC profile, and re-encodes as close to
    lossless as the format allows since this is only an intermediate step
    before TinyPNG does the real compression. Returns the output (width,
    height). Raises GeometryError on invalid geometry.
    """
    with Image.open(str(src)) as img:
        fmt = img.format
        icc = img.info.get('icc_profile')
        exif = img.info.get('exif')

        if getattr(img, 'is_animated', False):
            safe_print(f"  Warning: '{Path(src).name}' is animated — only the first frame will be used")

        out = apply_geometry(img, crop=crop, resize=resize, mode=mode,
                             gravity=gravity, allow_upscale=allow_upscale)

        if fmt == 'JPEG' and out.mode == 'CMYK':
            # Adobe-style CMYK JPEGs are the one case a JPEG source can
            # come back in a mode JPEG can't re-save as-is after cropping.
            out = out.convert('RGB')

        save_kwargs = {}
        if icc:
            save_kwargs['icc_profile'] = icc
        if exif:
            save_kwargs['exif'] = exif
        if fmt == 'JPEG':
            save_kwargs.update(quality=95, subsampling=0)
        elif fmt == 'WEBP':
            save_kwargs.update(quality=100)

        out.save(str(dst), format=fmt, **save_kwargs)
        return out.size


def compress_with_tinify(src, dst, retries=3):
    for attempt in range(retries):
        try:
            tinify.from_file(str(src)).to_file(str(dst))
            return
        except (tinify.AccountError, tinify.ClientError):
            raise
        except (tinify.ServerError, tinify.ConnectionError):
            if attempt < retries - 1:
                delay = 2 ** attempt
                safe_print(f"  Network error, retrying {Path(src).name} in {delay}s...")
                time.sleep(delay)
            else:
                raise


def get_image_dimensions(path):
    with Image.open(str(path)) as img:
        # exif_transpose corrects for EXIF orientation (e.g. a phone photo
        # taken in portrait but stored landscape+rotation-flag), so the
        # dimensions match what crop coordinates from a browser preview
        # are measured against.
        img = ImageOps.exif_transpose(img)
        return img.size  # (width, height)


def convert_to_webp(src, dst, quality):
    with Image.open(str(src)) as img:
        if img.mode == 'P':
            img = img.convert('RGBA')
        exif = img.info.get('exif')
        save_kwargs = {'quality': quality}
        if exif:
            save_kwargs['exif'] = exif
        img.save(str(dst), 'WebP', **save_kwargs)


def process_image(img_path, output_dir, quality, webp_only, no_webp, in_place,
                  api_limit_event, abort_event, geometry=None):
    if abort_event.is_set():
        return None

    img_path = Path(img_path)
    try:
        original_size = img_path.stat().st_size
        width, height = get_image_dimensions(img_path)
    except OSError as e:
        return {'file': img_path.name, 'error': str(e)}

    is_webp_input = img_path.suffix.lower() == '.webp'

    if in_place:
        compressed_path = img_path
        webp_path = img_path if is_webp_input else img_path.with_suffix('.webp')
    else:
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        compressed_path = out / img_path.name
        webp_path = compressed_path if is_webp_input else out / img_path.with_suffix('.webp').name

    # Crop/resize runs first, locally, into a temp file — TinyPNG then
    # compresses the already-transformed image. Using a temp file (rather
    # than writing straight to compressed_path) keeps --in-place safe: if
    # TinyPNG fails afterwards, the original file is untouched.
    out_width, out_height = width, height
    source_path = img_path
    geometry_tmp = None

    if geometry:
        try:
            fd, tmp_name = tempfile.mkstemp(suffix=img_path.suffix, dir=str(compressed_path.parent))
            os.close(fd)
            geometry_tmp = Path(tmp_name)
            out_width, out_height = write_geometry_pass(img_path, geometry_tmp, **geometry)
            source_path = geometry_tmp
        except Exception as e:
            if geometry_tmp:
                geometry_tmp.unlink(missing_ok=True)
            return {'file': img_path.name, 'error': f'Crop/resize failed: {e}'}

    try:
        compressed_size = original_size
        skip_compression = webp_only or api_limit_event.is_set()

        if not skip_compression:
            try:
                compress_with_tinify(source_path, compressed_path)
                compressed_size = compressed_path.stat().st_size
            except tinify.AccountError as e:
                if 'limit' in str(e).lower() or 'too many' in str(e).lower():
                    safe_print("  Warning: API compression limit reached — switching to WebP-only mode")
                    api_limit_event.set()
                    skip_compression = True
                else:
                    abort_event.set()
                    return {'file': img_path.name, 'error': str(e), 'fatal': True}
            except tinify.ClientError as e:
                return {'file': img_path.name, 'error': str(e)}
            except Exception as e:
                return {'file': img_path.name, 'error': str(e)}

        if skip_compression and geometry and no_webp:
            # webp-only (or API-limited) + no-webp + geometry: crop/resize
            # is the only requested operation, so the transformed image
            # itself is the deliverable and must actually be written out.
            shutil.copy(str(source_path), str(compressed_path))
            compressed_size = compressed_path.stat().st_size

        webp_size = None
        if not no_webp:
            if is_webp_input and not skip_compression:
                # TinyPNG already produced an optimized WebP file at compressed_path
                # (== webp_path); re-encoding it with Pillow would only add a second
                # lossy pass, so reuse it as-is instead of writing it again.
                webp_size = compressed_size
            else:
                source = source_path if skip_compression else compressed_path
                try:
                    convert_to_webp(source, webp_path, quality)
                    webp_size = webp_path.stat().st_size
                    if is_webp_input:
                        compressed_size = webp_size
                except Exception as e:
                    return {'file': img_path.name, 'error': f"WebP conversion failed: {e}"}

        return {
            'file': img_path.name,
            'width': width,
            'height': height,
            'out_width': out_width,
            'out_height': out_height,
            'original_size': original_size,
            'compressed_size': compressed_size,
            'webp_size': webp_size,
        }
    finally:
        if geometry_tmp:
            geometry_tmp.unlink(missing_ok=True)


def _temp_beside(path):
    fd, tmp_name = tempfile.mkstemp(suffix=path.suffix, dir=str(path.parent))
    os.close(fd)
    return Path(tmp_name)


def process_video(video_path, output_dir, in_place, crf, webm, strip_audio,
                  abort_event, geometry=None):
    """Compress a video locally with ffmpeg to MP4 (and optionally WebM).

    The output is always .mp4/.webm, so with --in-place a .mov source gets
    a .mp4 next to it and the original is left alone. Both encodes go to
    temp files first and only replace their destinations once they succeed.
    """
    if abort_event.is_set():
        return None

    video_path = Path(video_path)
    try:
        original_size = video_path.stat().st_size
        info = video.probe(video_path)
    except (OSError, video.VideoError) as e:
        return {'file': video_path.name, 'error': str(e)}

    width, height = info['width'], info['height']
    try:
        steps = plan_geometry(width, height, **geometry) if geometry else []
        vf, (out_width, out_height) = video.build_filter(steps, width, height)
    except (GeometryError, video.VideoError) as e:
        return {'file': video_path.name, 'error': f'Crop/resize failed: {e}'}

    out_dir = video_path.parent if in_place else Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    targets = [('mp4', out_dir / video_path.with_suffix('.mp4').name)]
    if webm:
        targets.append(('webm', out_dir / video_path.with_suffix('.webm').name))

    # Re-encoding an already well-compressed file can make it bigger. When
    # nothing else was asked of it (no geometry, audio kept), keep the
    # original bytes for the output that shares its format.
    untouched = vf is None and not (strip_audio and info['has_audio'])
    src_fmt = {'.mp4': 'mp4', '.m4v': 'mp4', '.webm': 'webm'}.get(video_path.suffix.lower())

    safe_print(f"  … encoding {video_path.name} ({format_duration(info['duration'])})")
    started = time.monotonic()
    temps = {}
    sizes = {}
    kept_original = False
    try:
        for fmt, dst in targets:
            temps[fmt] = _temp_beside(dst)
            video.encode(video_path, temps[fmt], fmt, crf, vf=vf, strip_audio=strip_audio)
            sizes[fmt] = temps[fmt].stat().st_size
            if untouched and fmt == src_fmt and sizes[fmt] >= original_size:
                shutil.copy(str(video_path), str(temps[fmt]))
                sizes[fmt] = original_size
                kept_original = True

        for fmt, dst in targets:
            os.replace(str(temps.pop(fmt)), str(dst))
    except (OSError, video.VideoError) as e:
        return {'file': video_path.name, 'error': f'Video encode failed: {e}'}
    finally:
        for tmp in temps.values():
            tmp.unlink(missing_ok=True)

    return {
        'file': video_path.name,
        'kind': 'video',
        'width': width,
        'height': height,
        'out_width': out_width,
        'out_height': out_height,
        'duration': info['duration'],
        'original_size': original_size,
        'compressed_size': sizes['mp4'],
        'webm_size': sizes.get('webm'),
        'kept_original': kept_original,
        'elapsed': time.monotonic() - started,
    }


def _print_table(headers, rows):
    """Print a box-drawn table; the first column is left-aligned, the rest right-aligned."""
    H, V = '─', '│'
    widths = [max(len(h), max(len(row[i]) for row in rows)) for i, h in enumerate(headers)]

    def hline(l, m, r):
        return l + m.join(H * (w + 2) for w in widths) + r

    def line(cells):
        padded = [f"{c:<{widths[0]}}" if i == 0 else f"{c:>{widths[i]}}" for i, c in enumerate(cells)]
        return f"{V} " + f" {V} ".join(padded) + f" {V}"

    print(hline('┌', '┬', '┐'))
    print(line(headers))
    print(hline('├', '┼', '┤'))
    for row in rows:
        print(line(row))
    print(hline('└', '┴', '┘'))


def print_report(results, api_remaining):
    valid = [r for r in results if r and 'original_size' in r]
    errors = [r for r in results if r and 'error' in r]
    images = [r for r in valid if r.get('kind') != 'video']
    videos = [r for r in valid if r.get('kind') == 'video']

    total_saved = 0

    def savings(r, outputs):
        nonlocal total_saved
        orig = r['original_size']
        best = min(o for o in outputs if o is not None)
        total_saved += orig - best
        pct = (1 - best / orig) * 100 if orig > 0 else 0
        return f"{pct:.1f}%"

    if images:
        rows = []
        for r in images:
            webp = r.get('webp_size')
            # Smallest output is WebP when generated, otherwise the compressed file.
            best = webp if webp is not None else r['compressed_size']
            rows.append([
                r['file'], _dim_str(r), format_size(r['original_size']),
                format_size(r['compressed_size']),
                format_size(webp) if webp is not None else '—',
                savings(r, [best]),
            ])
        _print_table(['File', 'Dimensions', 'Original', 'Compressed', 'WebP', 'Savings'], rows)

    if videos:
        if images:
            print()
        rows = []
        for r in videos:
            webm = r.get('webm_size')
            mp4_str = format_size(r['compressed_size']) + ('*' if r.get('kept_original') else '')
            rows.append([
                r['file'], _dim_str(r), format_duration(r['duration']),
                format_size(r['original_size']), mp4_str,
                format_size(webm) if webm is not None else '—',
                savings(r, [r['compressed_size'], webm]),
            ])
        _print_table(['File', 'Dimensions', 'Duration', 'Original', 'MP4', 'WebM', 'Savings'], rows)
        if any(r.get('kept_original') for r in videos):
            print("* already well-compressed: re-encoding made it bigger, so the original was kept")

    if not valid and not errors:
        print("No files processed.")
        return

    if errors:
        print("\nErrors:")
        for r in errors:
            print(f"  ✗ {r['file']}: {r['error']}")

    saved_mb = total_saved / (1024 * 1024)
    msg = f"\nTotal saved: {saved_mb:.2f} MB"
    if api_remaining is not None:
        msg += f" | API compressions remaining: {api_remaining}/500"
    print(msg)


def collect_files(path):
    """Return (images, videos) found at path, a single file or a folder."""
    p = Path(path)
    if not p.exists():
        print(f"Error: '{path}' not found.")
        sys.exit(1)
    if p.is_file():
        suffix = p.suffix.lower()
        if suffix in SUPPORTED_EXTENSIONS:
            return [p], []
        if suffix in video.VIDEO_EXTENSIONS:
            return [], [p]
        print(f"Error: '{p.name}' is not a supported format (PNG/JPEG/WebP or MP4/MOV/WebM/MKV).")
        sys.exit(1)
    images, videos = [], []
    for f in sorted(p.iterdir()):
        if not f.is_file():
            continue
        suffix = f.suffix.lower()
        if suffix in SUPPORTED_EXTENSIONS:
            images.append(f)
        elif suffix in video.VIDEO_EXTENSIONS:
            videos.append(f)
        else:
            print(f"  Skipping '{f.name}' (not a supported image or video)")
    if not images and not videos:
        print(f"No images or videos found in '{path}'.")
        sys.exit(0)
    return images, videos


def main():
    parser = argparse.ArgumentParser(
        description='Compress images via TinyPNG API and convert to WebP; compress videos locally with ffmpeg.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            'Examples:\n'
            '  python compressor.py photo.png --api-key YOUR_KEY\n'
            '  python compressor.py ./images/ --api-key YOUR_KEY\n'
            '  python compressor.py ./images/ --api-key YOUR_KEY --output ./optimized/\n'
            '  python compressor.py ./images/ --webp-only --quality 90\n'
            '  python compressor.py ./images/ --api-key YOUR_KEY --in-place\n'
            '  python compressor.py photo.png --resize 800x --api-key YOUR_KEY\n'
            '  python compressor.py photo.png --crop 16:9 --resize-mode cover\n'
            '  python compressor.py clip.mov --resize 1280x --strip-audio --webm\n'
        ),
    )
    parser.add_argument('input', help='Image/video file or folder path')
    parser.add_argument('--api-key', help='TinyPNG API key (or set TINYPNG_API_KEY env var)')
    parser.add_argument('--output', default='./output/', help='Output folder (default: ./output/)')
    parser.add_argument('--quality', type=int, default=85, help='WebP quality 1-100 (default: 85)')
    parser.add_argument('--webp-only', action='store_true', help='Skip TinyPNG, only convert to WebP')
    parser.add_argument('--in-place', action='store_true', help='Overwrite original files')
    parser.add_argument('--no-webp', action='store_true', help='Skip WebP conversion')
    parser.add_argument('--workers', type=int, default=5, help='Parallel threads, max 5 (default: 5)')
    parser.add_argument('--crop', help="Crop box 'X,Y,W,H' (pixels) or 'W:H' (aspect ratio, centered)")
    parser.add_argument('--resize', help="Resize target: 'WxH', 'Wx', 'xH' or 'NN%%'")
    parser.add_argument('--resize-mode', choices=sorted(RESIZE_MODES), default='fit',
                        help='How to fit width+height resize targets (default: fit)')
    parser.add_argument('--crop-gravity', choices=sorted(GRAVITIES), default='center',
                        help='Anchor for aspect-ratio crop and cover resize (default: center)')
    parser.add_argument('--allow-upscale', action='store_true',
                        help='Allow --resize to enlarge images past their original size')
    parser.add_argument('--video-crf', type=int, default=video.DEFAULT_CRF,
                        help=f'Video quality as H.264 CRF 0-51, lower is better (default: {video.DEFAULT_CRF})')
    parser.add_argument('--webm', action='store_true',
                        help='Also generate a VP9 WebM version of each video (slower)')
    parser.add_argument('--strip-audio', action='store_true',
                        help='Remove the audio track from videos')

    args = parser.parse_args()

    if not 1 <= args.quality <= 100:
        parser.error('--quality must be between 1 and 100')
    if not 0 <= args.video_crf <= 51:
        parser.error('--video-crf must be between 0 and 51')

    geometry = None
    if args.crop or args.resize:
        try:
            crop = parse_crop(args.crop) if args.crop else None
            resize = parse_resize(args.resize) if args.resize else None
        except GeometryError as e:
            parser.error(str(e))
        geometry = {
            'crop': crop,
            'resize': resize,
            'mode': args.resize_mode,
            'gravity': args.crop_gravity,
            'allow_upscale': args.allow_upscale,
        }

    workers = max(1, min(args.workers, 5))
    api_key = args.api_key or os.environ.get('TINYPNG_API_KEY')

    images, videos = collect_files(args.input)
    use_api = bool(images) and not args.webp_only

    if videos:
        if not video.ffmpeg_available():
            print(
                'Error: ffmpeg is required for video compression.\n'
                '  macOS: brew install ffmpeg   |   https://ffmpeg.org/download.html'
            )
            sys.exit(1)
        missing = video.missing_encoders(['mp4', 'webm'] if args.webm else ['mp4'])
        if missing:
            print(f"Error: this ffmpeg build lacks the encoder(s): {', '.join(missing)}")
            sys.exit(1)

    if use_api and not api_key:
        print(
            'Error: TinyPNG API key required.\n'
            '  --api-key YOUR_KEY   or   export TINYPNG_API_KEY=YOUR_KEY\n'
            '  Get your free key at: https://tinypng.com/developers'
        )
        sys.exit(1)

    if use_api:
        tinify.key = api_key
        try:
            tinify.validate()
        except tinify.AccountError as e:
            print(f'Error: Invalid TinyPNG API key — {e}')
            sys.exit(1)
        except (tinify.ServerError, tinify.ConnectionError) as e:
            print(f'Error: Cannot connect to TinyPNG API — {e}')
            sys.exit(1)

    counts = [f'{len(images)} image(s)'] if images else []
    if videos:
        counts.append(f'{len(videos)} video(s)')
    print(f"Processing {' and '.join(counts)}...\n")

    api_limit_event = threading.Event()
    abort_event = threading.Event()
    results = []

    # ffmpeg already uses every core, so videos encode one at a time in their
    # own pool, alongside the (network-bound) image uploads.
    with ThreadPoolExecutor(max_workers=workers) as executor, \
            ThreadPoolExecutor(max_workers=1) as video_executor:
        futures = {
            executor.submit(
                process_image,
                img,
                args.output,
                args.quality,
                args.webp_only,
                args.no_webp,
                args.in_place,
                api_limit_event,
                abort_event,
                geometry=geometry,
            ): img
            for img in images
        }
        futures.update({
            video_executor.submit(
                process_video,
                vid,
                args.output,
                args.in_place,
                args.video_crf,
                args.webm,
                args.strip_audio,
                abort_event,
                geometry=geometry,
            ): vid
            for vid in videos
        })

        for future in as_completed(futures):
            img = futures[future]
            try:
                result = future.result()
            except Exception as e:
                result = {'file': img.name, 'error': str(e)}

            if result is None:
                continue

            results.append(result)

            if result.get('fatal'):
                safe_print(f'\nFatal error — {result["error"]}')
                abort_event.set()
                break

            if result.get('error'):
                safe_print(f'  ✗ {img.name}: {result["error"]}')
            elif 'elapsed' in result:
                safe_print(f'  ✓ {img.name} ({result["elapsed"]:.0f}s)')
            else:
                safe_print(f'  ✓ {img.name}')

    api_remaining = None
    if use_api and tinify.compression_count is not None:
        api_remaining = 500 - tinify.compression_count

    print()
    print_report(results, api_remaining)


if __name__ == '__main__':
    main()
