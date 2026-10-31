# Image Compressor

CLI and web tool that compresses PNG/JPEG/WebP images using the TinyPNG API and converts them to WebP, reporting storage savings. The CLI can also compress videos locally with ffmpeg.

## Installation

```bash
python3 -m venv .venv
source .venv/bin/activate
pip3 install -r requirements.txt
```

Video compression (CLI only) also needs **ffmpeg** on your PATH:

```bash
brew install ffmpeg        # macOS
sudo apt install ffmpeg    # Debian/Ubuntu
```

## Getting a TinyPNG API Key

1. Go to [https://tinypng.com/developers](https://tinypng.com/developers)
2. Enter your email address and click "Get your API key"
3. Check your email and copy the key

The free tier allows **500 compressions per month**.

## API Key Setup

The recommended way is a `.env` file in the project root:

```bash
TINYPNG_API_KEY=your_key_here
```

Both the web UI and CLI read this file automatically. It is listed in `.gitignore` so it is never committed.

The API key is resolved in this priority order:

1. `.env` file
2. `TINYPNG_API_KEY` environment variable
3. `--api-key` CLI argument

---

## Web UI

Start the server and open it in your browser:

```bash
python3 app.py
```

Go to **http://localhost:8080**, drop your images, and click **Compress**. Each processed file has its own download link, and a **Download all as ZIP** button appears in the summary.

**Settings:**
- **WebP quality** — slider from 1 to 100 (default 85)
- **TinyPNG toggle** — turn off to skip API compression and convert locally only
- **WebP toggle** — turn off to skip WebP conversion and keep the compressed original only
- **Crop & Resize** — collapsible panel with a global resize (width/height + fit/cover/exact) and crop-aspect presets applied to every file by default. Click the ✎ on any file chip to open a cropper over that image (drag to reposition, corner/edge handles to resize, aspect presets to lock the ratio) and set its own resize — this overrides the global setting for just that file. "Use global" in the modal drops the override; "Apply to all" promotes the current settings to the global default for every file. Chips show a `global` or `custom` badge.

---

## CLI Usage

### Compress a single image

```bash
python3 compressor.py photo.png
```

### Compress an entire folder

```bash
python3 compressor.py ./images/
```

### Specify a custom output folder

```bash
python3 compressor.py ./images/ --output ./optimized/
```

### Convert to WebP only (no TinyPNG API needed)

```bash
python3 compressor.py ./images/ --webp-only --quality 90
```

### Overwrite original files in-place

```bash
python3 compressor.py ./images/ --in-place
```

### Pass the API key directly

```bash
python3 compressor.py ./images/ --api-key YOUR_KEY
```

### Crop and/or resize before compressing

```bash
# Resize to a max width of 800px, height scaled to keep aspect
python3 compressor.py photo.png --resize 800x --api-key YOUR_KEY

# Center-crop to a 16:9 aspect ratio, then compress
python3 compressor.py photo.png --crop 16:9 --api-key YOUR_KEY

# Exact pixel crop, then resize to exactly cover 400x400 (cropping the excess)
python3 compressor.py photo.png --crop 10,20,800,450 --resize 400x400 --resize-mode cover
```

Crop and resize run locally with Pillow *before* TinyPNG compresses the result, so they work with `--webp-only` too (no API key needed) and reduce the bytes uploaded to the API. See [CLI Arguments](#cli-arguments) below for all the geometry flags.

### Compress videos

Videos (`.mp4`, `.m4v`, `.mov`, `.webm`, `.mkv`) are compressed locally with ffmpeg to H.264 MP4, no API key needed. They can be mixed with images in the same folder.

```bash
# Compress a video to MP4
python3 compressor.py clip.mov

# Max width 1280px, no audio (background/hero videos), plus a VP9 WebM
python3 compressor.py clip.mov --resize 1280x --strip-audio --webm

# Higher quality (lower CRF = better quality, bigger file)
python3 compressor.py ./videos/ --video-crf 22
```

- `--crop`, `--resize` and the other geometry flags work on videos too. Phone videos stored with a rotation flag are measured in their upright orientation, like EXIF on photos.
- Output dimensions are rounded down to even numbers (required by H.264/VP9 4:2:0).
- Videos encode one at a time (ffmpeg already uses every core), in parallel with image uploads.
- If re-encoding an `.mp4`/`.webm` makes it bigger and no crop/resize/audio strip was asked for, the original is kept and marked with `*` in the report.
- With `--in-place`, a `.mp4` source is replaced; any other format (e.g. `.mov`) gets a `.mp4` written next to it and the original is left untouched.
- `--quality`, `--webp-only` and `--no-webp` only affect images.

## CLI Arguments

| Argument | Type | Default | Description |
|----------|------|---------|-------------|
| `input` | positional | — | Image file or folder path |
| `--api-key` | str | `.env` / `$TINYPNG_API_KEY` | TinyPNG API key |
| `--output` | str | `./output/` | Output folder |
| `--quality` | int | `85` | WebP quality (1–100) |
| `--webp-only` | flag | False | Skip TinyPNG, only convert to WebP |
| `--in-place` | flag | False | Overwrite original files |
| `--no-webp` | flag | False | Skip WebP conversion |
| `--workers` | int | `5` | Parallel threads (max 5, per API limit) |
| `--crop` | str | — | `X,Y,W,H` in pixels, or `W:H` for a centered aspect-ratio crop |
| `--resize` | str | — | `800x600`, `800x` (width only), `x600` (height only), or `50%` |
| `--resize-mode` | choice | `fit` | `fit` (contain, keeps aspect), `cover` (fill and crop excess), `exact` (force dimensions, may distort) |
| `--crop-gravity` | choice | `center` | `center`, `top`, `bottom`, `left`, `right` — anchor for aspect-ratio crop and `cover` resize |
| `--allow-upscale` | flag | False | Allow `--resize` to enlarge images past their original size (off by default) |
| `--video-crf` | int | `26` | Video quality as H.264 CRF (0–51, lower is better). WebM uses the VP9 equivalent (+8) |
| `--webm` | flag | False | Also generate a VP9 WebM version of each video (slower to encode) |
| `--strip-audio` | flag | False | Remove the audio track from videos |

**Notes:**
- Crop always runs before resize.
- On a batch of differently-sized images, a pixel `--crop` box is clamped to each image's own bounds (with a warning); an aspect-ratio crop (`W:H`) works uniformly across any size and is usually the better choice for batches.
- A JPEG's EXIF orientation is corrected before crop coordinates are applied, matching what you'd see in a photo viewer or browser.
- Animated WebP/GIF sources are flattened to their first frame, with a console warning.

## Output

After processing, a summary table is printed:

```
Processing 2 image(s)...

  ✓ banner.png
  ✓ product.jpg

┌─────────────┬────────────────────┬──────────┬────────────┬────────┬─────────┐
│ File        │         Dimensions │ Original │ Compressed │   WebP │ Savings │
├─────────────┼────────────────────┼──────────┼────────────┼────────┼─────────┤
│ banner.png  │ 1600x900 → 800x450 │   1.2 MB │     420 KB │ 310 KB │   75.2% │
│ product.jpg │            800x600 │   800 KB │     310 KB │ 240 KB │   70.0% │
└─────────────┴────────────────────┴──────────┴────────────┴────────┴─────────┘

Total saved: 1.03 MB | API compressions remaining: 498/500
```

The "Dimensions" column shows `before → after` only when `--crop`/`--resize` changed the image size.

Videos get their own table with Duration, MP4 and WebM columns instead of Compressed/WebP. "Total saved" covers both tables.

Savings are calculated against the original size using the smallest output (WebP when generated, otherwise compressed) — a resize's byte savings count toward the total too.

**Note on WebP inputs:** if a source file is already `.webp`, TinyPNG's compression *is* the final WebP output — there's no separate Pillow conversion pass, so the "Compressed" and "WebP" columns report the same file/size.

## Output File Naming

Given `photo.png` with `--output ./output/`:

- Compressed: `./output/photo.png`
- WebP: `./output/photo.webp`

With `--in-place`:

- Compressed: `photo.png` (replaces original)
- WebP: `photo.webp` (same directory)

## Error Handling

| Situation | Behavior |
|-----------|----------|
| Invalid API key | Immediate error with clear message |
| API limit reached (500/month) | Warning; switches to WebP-only mode |
| File not found | Skip with notice, continue processing |
| Network error | Retry up to 3 times (1s, 2s, 4s backoff) |
| Corrupted file | Skip with notice, continue processing |
| Invalid `--crop`/`--resize` spec | Immediate error before any processing starts |
| Crop box entirely outside the image | Skip that file with notice, continue processing |
| Videos in the input but ffmpeg not installed | Immediate error with install instructions |
| Corrupt video / ffmpeg encode failure | Skip with notice, continue processing |

## Running Tests

The crop/resize geometry and video pipeline have a pytest suite that needs no API key or network access (the end-to-end video tests are skipped if ffmpeg isn't installed):

```bash
pip3 install pytest
python3 -m pytest tests/ -v
```
