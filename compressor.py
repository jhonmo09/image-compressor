#!/usr/bin/env python3
"""CLI image compressor using TinyPNG API and WebP conversion."""

import os
import sys
import time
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
    from PIL import Image
except ImportError:
    print("Error: 'Pillow' not installed. Run: pip install tinify pillow")
    sys.exit(1)

SUPPORTED_EXTENSIONS = {'.png', '.jpg', '.jpeg'}
_print_lock = threading.Lock()


def safe_print(*args, **kwargs):
    with _print_lock:
        print(*args, **kwargs)


def format_size(n):
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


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
                  api_limit_event, abort_event):
    if abort_event.is_set():
        return None

    img_path = Path(img_path)
    try:
        original_size = img_path.stat().st_size
        width, height = get_image_dimensions(img_path)
    except OSError as e:
        return {'file': img_path.name, 'error': str(e)}

    if in_place:
        compressed_path = img_path
        webp_path = img_path.with_suffix('.webp')
    else:
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        compressed_path = out / img_path.name
        webp_path = out / img_path.with_suffix('.webp').name

    compressed_size = original_size
    skip_compression = webp_only or api_limit_event.is_set()

    if not skip_compression:
        try:
            compress_with_tinify(img_path, compressed_path)
            compressed_size = compressed_path.stat().st_size
        except tinify.AccountError as e:
            if 'limit' in str(e).lower() or 'too many' in str(e).lower():
                safe_print("  Warning: API compression limit reached — switching to WebP-only mode")
                api_limit_event.set()
            else:
                abort_event.set()
                return {'file': img_path.name, 'error': str(e), 'fatal': True}
        except tinify.ClientError as e:
            return {'file': img_path.name, 'error': str(e)}
        except Exception as e:
            return {'file': img_path.name, 'error': str(e)}

    webp_size = None
    if not no_webp:
        source = img_path if (skip_compression or api_limit_event.is_set()) else compressed_path
        try:
            convert_to_webp(source, webp_path, quality)
            webp_size = webp_path.stat().st_size
        except Exception as e:
            return {'file': img_path.name, 'error': f"WebP conversion failed: {e}"}

    return {
        'file': img_path.name,
        'width': width,
        'height': height,
        'original_size': original_size,
        'compressed_size': compressed_size,
        'webp_size': webp_size,
    }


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
        W_DIM  = max(len('Dimensiones'), max(len(f"{r['width']}x{r['height']}") for r in valid))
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

            dim_str  = f"{r['width']}x{r['height']}"
            webp_str = format_size(webp) if webp is not None else '—'
            pct_str  = f"{pct:.1f}%"
            print(f"{V} {r['file']:<{W_FILE}} {V} {dim_str:>{W_DIM}} {V} {format_size(orig):>{W_ORIG}} {V} "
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
            print(f"Error: '{p.name}' is not a supported format (PNG/JPEG).")
            sys.exit(1)
        return [p]
    images = []
    for f in sorted(p.iterdir()):
        if not f.is_file():
            continue
        if f.suffix.lower() in SUPPORTED_EXTENSIONS:
            images.append(f)
        else:
            print(f"  Skipping '{f.name}' (not PNG/JPEG)")
    if not images:
        print(f"No PNG/JPEG images found in '{path}'.")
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

    args = parser.parse_args()

    if not 1 <= args.quality <= 100:
        parser.error('--quality must be between 1 and 100')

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
