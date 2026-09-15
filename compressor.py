#!/usr/bin/env python3
"""CLI image compressor using TinyPNG API and WebP conversion."""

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


def apply_geometry(img, crop=None, resize=None, mode='fit', gravity='center', allow_upscale=False):
    """Apply crop then resize to a PIL Image, honoring EXIF orientation first.

    `crop` and `resize` are parsed specs from parse_crop/parse_resize (or
    None to skip that step). Returns a new Image. Raises GeometryError if
    the crop box falls entirely outside the image.
    """
    img = ImageOps.exif_transpose(img)

    if crop is not None:
        w, h = img.size
        if crop['type'] == 'aspect':
            box = _crop_box_for_aspect(w, h, crop['ratio'], gravity)
        else:
            box = _clamp_box(crop['x'], crop['y'], crop['w'], crop['h'], w, h)
            if box is None:
                raise GeometryError('Crop box is outside the image bounds')
        x, y, cw, ch = box
        img = img.crop((x, y, x + cw, y + ch))

    if resize is not None:
        src_w, src_h = img.size

        if resize['type'] == 'pct':
            scale = resize['pct'] / 100.0
            target_w = max(1, round(src_w * scale))
            target_h = max(1, round(src_h * scale))
            if not allow_upscale:
                target_w = min(target_w, src_w)
                target_h = min(target_h, src_h)
            img = img.resize((target_w, target_h), Image.LANCZOS)

        else:
            w, h = resize['w'], resize['h']

            if w and not h:
                target_w = w if allow_upscale else min(w, src_w)
                target_h = max(1, round(src_h * (target_w / src_w)))
                img = img.resize((target_w, target_h), Image.LANCZOS)

            elif h and not w:
                target_h = h if allow_upscale else min(h, src_h)
                target_w = max(1, round(src_w * (target_h / src_h)))
                img = img.resize((target_w, target_h), Image.LANCZOS)

            elif mode == 'exact':
                target_w, target_h = w, h
                if not allow_upscale:
                    target_w, target_h = min(w, src_w), min(h, src_h)
                img = img.resize((target_w, target_h), Image.LANCZOS)

            elif mode == 'cover':
                # Scale to fully cover the box, then center-crop the excess.
                # Without upscale, the scale is capped at 1.0 — the result
                # may then be smaller than the requested box on one side.
                scale = max(w / src_w, h / src_h)
                if not allow_upscale:
                    scale = min(scale, 1.0)
                scaled_w = max(1, round(src_w * scale))
                scaled_h = max(1, round(src_h * scale))
                img = img.resize((scaled_w, scaled_h), Image.LANCZOS)
                box = _crop_box_for_aspect(img.width, img.height, w / h, gravity)
                x, y, cw, ch = box
                img = img.crop((x, y, x + cw, y + ch))

            else:  # fit: scale to fit within the box, aspect preserved
                scale = min(w / src_w, h / src_h)
                if not allow_upscale:
                    scale = min(scale, 1.0)
                target_w = max(1, round(src_w * scale))
                target_h = max(1, round(src_h * scale))
                img = img.resize((target_w, target_h), Image.LANCZOS)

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


def print_report(results, api_remaining):
    valid = [r for r in results if r and 'original_size' in r]
    errors = [r for r in results if r and 'error' in r]

    total_orig = 0
    total_saved = 0

    if valid:
        H, V = '─', '│'
        TL, TM, TR = '┌', '┬', '┐'
        ML, MM, MR = '├', '┼', '┤'
        BL, BM, BR = '└', '┴', '┘'

        W_FILE = max(len('Archivo'), max(len(r['file']) for r in valid))
        W_DIM  = max(len('Dimensiones'), max(len(_dim_str(r)) for r in valid))
        W_ORIG = max(len('Original'), max(len(format_size(r['original_size'])) for r in valid))
        W_COMP = max(len('Comprimido'), max(len(format_size(r['compressed_size'])) for r in valid))
        W_WEBP = max(
            len('WebP'),
            max(len(format_size(r['webp_size'])) if r.get('webp_size') else 1 for r in valid),
        )
        W_SAVE = max(len('Ahorro'), len('100.0%'))

        def hline(l, m, r):
            segs = [H * (W_FILE + 2), H * (W_DIM + 2), H * (W_ORIG + 2), H * (W_COMP + 2),
                    H * (W_WEBP + 2), H * (W_SAVE + 2)]
            return l + m.join(segs) + r

        print(hline(TL, TM, TR))
        print(f"{V} {'Archivo':<{W_FILE}} {V} {'Dimensiones':>{W_DIM}} {V} {'Original':>{W_ORIG}} {V} "
              f"{'Comprimido':>{W_COMP}} {V} {'WebP':>{W_WEBP}} {V} {'Ahorro':>{W_SAVE}} {V}")
        print(hline(ML, MM, MR))

        for r in valid:
            orig = r['original_size']
            comp = r['compressed_size']
            webp = r.get('webp_size')
            best = webp if webp is not None else comp
            pct = (1 - best / orig) * 100 if orig > 0 else 0
            total_orig += orig
            total_saved += orig - best

            dims     = _dim_str(r)
            webp_str = format_size(webp) if webp is not None else '—'
            pct_str  = f"{pct:.1f}%"
            print(f"{V} {r['file']:<{W_FILE}} {V} {dims:>{W_DIM}} {V} {format_size(orig):>{W_ORIG}} {V} "
                  f"{format_size(comp):>{W_COMP}} {V} {webp_str:>{W_WEBP}} {V} {pct_str:>{W_SAVE}} {V}")

        print(hline(BL, BM, BR))

    if not valid and not errors:
        print("No images processed.")
        return

    if errors:
        print("\nErrores:")
        for r in errors:
            print(f"  ✗ {r['file']}: {r['error']}")

    saved_mb = total_saved / (1024 * 1024)
    msg = f"\nTotal ahorrado: {saved_mb:.2f} MB"
    if api_remaining is not None:
        msg += f" | Compresiones restantes en API: {api_remaining}/500"
    print(msg)


def collect_images(path):
    p = Path(path)
    if not p.exists():
        print(f"Error: '{path}' not found.")
        sys.exit(1)
    if p.is_file():
        if p.suffix.lower() not in SUPPORTED_EXTENSIONS:
            print(f"Error: '{p.name}' is not a supported format (PNG/JPEG/WebP).")
            sys.exit(1)
        return [p]
    images = []
    for f in sorted(p.iterdir()):
        if not f.is_file():
            continue
        if f.suffix.lower() in SUPPORTED_EXTENSIONS:
            images.append(f)
        else:
            print(f"  Skipping '{f.name}' (not PNG/JPEG/WebP)")
    if not images:
        print(f"No PNG/JPEG/WebP images found in '{path}'.")
        sys.exit(0)
    return images


def main():
    parser = argparse.ArgumentParser(
        description='Compress images via TinyPNG API and convert to WebP.',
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
        ),
    )
    parser.add_argument('input', help='Image file or folder path')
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

    args = parser.parse_args()

    if not 1 <= args.quality <= 100:
        parser.error('--quality must be between 1 and 100')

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

    if not args.webp_only and not api_key:
        print(
            'Error: TinyPNG API key required.\n'
            '  --api-key YOUR_KEY   or   export TINYPNG_API_KEY=YOUR_KEY\n'
            '  Get your free key at: https://tinypng.com/developers'
        )
        sys.exit(1)

    if not args.webp_only:
        tinify.key = api_key
        try:
            tinify.validate()
        except tinify.AccountError as e:
            print(f'Error: Invalid TinyPNG API key — {e}')
            sys.exit(1)
        except (tinify.ServerError, tinify.ConnectionError) as e:
            print(f'Error: Cannot connect to TinyPNG API — {e}')
            sys.exit(1)

    images = collect_images(args.input)
    print(f'Processing {len(images)} image(s)...\n')

    api_limit_event = threading.Event()
    abort_event = threading.Event()
    results = []

    with ThreadPoolExecutor(max_workers=workers) as executor:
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
            else:
                safe_print(f'  ✓ {img.name}')

    api_remaining = None
    if not args.webp_only and tinify.compression_count is not None:
        api_remaining = 500 - tinify.compression_count

    print()
    print_report(results, api_remaining)


if __name__ == '__main__':
    main()
