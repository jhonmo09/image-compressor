# Image Compressor — TinyPNG API + WebP Converter

## Goal

Python CLI and web tool that compresses PNG, JPEG and WebP images using the TinyPNG API and converts them to WebP, reporting the space savings obtained. The CLI also compresses videos locally with ffmpeg (phase 1: CLI only, web UI not yet).

---

## Stack

- Python 3.8+
- `tinify` (official TinyPNG API client)
- `Pillow` (WebP conversion)
- `flask` (web interface)
- `python-dotenv` (loads `.env` for API key)
- `argparse` (CLI)
- `pathlib` (path handling)
- `concurrent.futures` (parallel processing)
- `ffmpeg` / `ffprobe` (system binaries, video compression only; called via `subprocess`)

Install dependencies:

```bash
pip3 install -r requirements.txt
```

---

## Project structure

```
image-compressor/
├── CLAUDE.md
├── README.md
├── requirements.txt
├── .env                 # API key (not committed)
├── .gitignore
├── compressor.py        # CLI script (image + video pipeline, report)
├── video.py             # ffmpeg/ffprobe wrapper (probe, filter chain, encode)
├── app.py               # Flask web server
├── templates/
│   └── index.html       # web UI (drag-and-drop interface)
├── output/              # default CLI output folder (created automatically)
└── web_output/          # web UI output folder (created automatically)
```

---

## API key

The key is resolved in this priority order:

1. `.env` file (`TINYPNG_API_KEY=...`)
2. `TINYPNG_API_KEY` environment variable
3. `--api-key` CLI argument

Both `compressor.py` and `app.py` call `load_dotenv()` at startup so the `.env` file is always picked up. If no key is found and TinyPNG compression is required, a clear error is shown with a link to https://tinypng.com/developers.

---

## Required features

### 1. Compression with TinyPNG

- Use the `tinify` library with the API key resolved above
- Support PNG, JPEG and WebP as input formats
- Keep the original format of the compressed file (PNG → PNG, JPEG → JPEG, WebP → WebP)

### 2. WebP conversion

- After compressing, convert the result to WebP using Pillow (local, no API)
- WebP quality must be configurable (default: 85)
- Save both the compressed original file and the WebP
- If the input is already WebP, TinyPNG's compressed output *is* the WebP deliverable — skip the redundant Pillow re-encode pass (it would only add a second lossy pass) and report the same file/size for both "compressed" and "WebP"

### 3. Batch processing

- Accept one or more individual images or entire folders as input
- Process in parallel with `ThreadPoolExecutor` (max 5 workers, API limit)
- Skip files that are not PNG, JPEG or WebP with a console warning

### 4. Crop and resize (optional, local)

- Available in both the CLI (`--crop` / `--resize`) and the web UI (crop/resize settings + per-file cropper)
- Runs locally with Pillow, **before** TinyPNG compression — so it also works in `--webp-only` mode with no API key, and reduces the bytes uploaded to the API
- Crop always runs before resize
- Crop accepts either a pixel box (`X,Y,W,H`) or an aspect ratio (`W:H`, cropped centered or with a configurable gravity: `center`/`top`/`bottom`/`left`/`right`)
- Resize accepts `WxH`, `Wx` (width only, height keeps aspect), `xH` (height only) or a percentage (`NN%`), with three modes:
  - `fit` (default): contain within the box, aspect preserved
  - `cover`: fill the box exactly, cropping the excess
  - `exact`: force the exact dimensions, may distort aspect
- Upscaling past the original size is blocked by default (`--allow-upscale` to override)
- A pixel crop box is clamped to each image's own bounds on a batch of differently-sized images, with a warning; an aspect-ratio crop applies uniformly and is the better choice for batches
- EXIF orientation is corrected before crop coordinates are applied (`get_image_dimensions` and the crop step both use the corrected size), matching what a photo viewer or browser shows
- Animated WebP/GIF sources are flattened to their first frame, with a console warning
- An invalid crop/resize spec is a `GeometryError`: CLI argument parsing fails fast before any processing starts; a per-image geometry failure (e.g. a crop box entirely outside the image) skips that file with a warning and the batch continues
- The crop/resize pass writes to a temp file, never straight to the destination — so `--in-place` stays safe if TinyPNG fails afterwards

### 4b. Video compression (CLI only, local)

- Inputs: `.mp4`, `.m4v`, `.mov`, `.webm`, `.mkv`, mixed freely with images in the same folder
- Runs locally with ffmpeg, no TinyPNG involved, so no API key is needed when the input only has videos
- Output: H.264 MP4 (`libx264 -preset slow`, CRF `--video-crf`, default 26, `yuv420p`, `+faststart`, AAC 128k); with `--webm` also VP9 WebM (CRF = `--video-crf` + 8, Opus 96k)
- `--strip-audio` drops the audio track
- Geometry reuses `plan_geometry()` (shared with the Pillow path) translated to ffmpeg `crop`/`scale` filters by `video.build_filter()`; dimensions are measured after rotation metadata is applied, and the final size is rounded down to even numbers for 4:2:0
- Videos run in their own single-worker pool (ffmpeg already uses all cores), concurrently with the image pool
- If an `.mp4`/`.webm` source re-encodes bigger and nothing else was requested (no geometry, no audio actually stripped), the original bytes are kept for that output and flagged with `*` in the report
- Encodes go to temp files and only replace their destination on success. With `--in-place`, a `.mp4` source is replaced; other formats get a `.mp4` beside them and the original is never deleted
- `--quality`, `--webp-only` and `--no-webp` only affect images
- If any video is in the input and ffmpeg/ffprobe (or a required encoder) is missing, fail fast before processing

### 5. Results report

At the end, print a summary table with:

- File name
- Dimensions (before → after, only shown when `--crop`/`--resize` changed the size)
- Original size
- Compressed size
- WebP size
- % savings (vs original)

Expected output example:

```
┌─────────────┬────────────────────┬──────────┬────────────┬────────┬─────────┐
│ File        │         Dimensions │ Original │ Compressed │   WebP │ Savings │
├─────────────┼────────────────────┼──────────┼────────────┼────────┼─────────┤
│ banner.png  │ 1600x900 → 800x450 │   1.2 MB │     420 KB │ 310 KB │   75.2% │
│ product.jpg │            800x600 │   800 KB │     310 KB │ 240 KB │   70.0% │
└─────────────┴────────────────────┴──────────┴────────────┴────────┴─────────┘
Total saved: 1.03 MB | API compressions remaining: 487/500
```

Videos are printed in a second table with `File | Dimensions | Duration | Original | MP4 | WebM | Savings`; savings use the smallest output. "Total saved" covers both tables.

### 6. CLI interface

```bash
# Compress a single image
python3 compressor.py image.png

# Compress an entire folder
python3 compressor.py ./images/

# Specify output folder
python3 compressor.py ./images/ --output ./optimized/

# WebP-only mode (skip TinyPNG compression, no API key needed)
python3 compressor.py ./images/ --webp-only --quality 90

# Replace original files in-place
python3 compressor.py ./images/ --in-place

# Pass the API key directly (overrides .env)
python3 compressor.py ./images/ --api-key YOUR_API_KEY

# Resize to a max width of 800px, height scaled to keep aspect
python3 compressor.py ./images/ --resize 800x --api-key YOUR_API_KEY

# Center-crop to 16:9, then resize to exactly cover 400x400 (cropping the excess)
python3 compressor.py photo.png --crop 16:9 --resize 400x400 --resize-mode cover
```

### CLI arguments

| Argument           | Type                 | Default                       | Description                                                                     |
| ------------------ | -------------------- | ----------------------------- | -------------------------------------------------------------------------------- |
| `input`             | positional (nargs=+) | —                             | One or more paths to images or folders (can be mixed)                          |
| `--api-key`         | str                  | `.env` / `$TINYPNG_API_KEY`   | TinyPNG API key (overrides .env)                                                |
| `--output`          | str                  | `./output/`                   | Output folder                                                                   |
| `--quality`         | int                  | `85`                          | WebP quality (1–100)                                                            |
| `--webp-only`       | flag                 | False                         | Skip TinyPNG compression, only convert to WebP                                 |
| `--in-place`        | flag                 | False                         | Overwrite original files                                                        |
| `--no-webp`         | flag                 | False                         | Do not generate WebP version                                                    |
| `--workers`         | int                  | `5`                           | Parallel threads (max 5 due to API limit)                                      |
| `--crop`            | str                  | —                             | `X,Y,W,H` in pixels, or `W:H` for a centered/gravity-aligned aspect-ratio crop  |
| `--resize`          | str                  | —                             | `800x600`, `800x` (width only), `x600` (height only), or `50%`                 |
| `--resize-mode`     | choice               | `fit`                         | `fit` (contain), `cover` (fill + crop excess), `exact` (force dims, may distort) |
| `--crop-gravity`    | choice               | `center`                      | `center` / `top` / `bottom` / `left` / `right`                                 |
| `--allow-upscale`   | flag                 | False                         | Allow `--resize` to enlarge past the original size (blocked by default)        |
| `--video-crf`       | int                  | `26`                          | Video quality as H.264 CRF (0–51, lower is better); VP9 uses CRF + 8           |
| `--webm`            | flag                 | False                         | Also generate a VP9 WebM version of each video                                 |
| `--strip-audio`     | flag                 | False                         | Remove the audio track from videos                                             |

---

## Error handling

| Situation                     | Behavior                                                 |
| ----------------------------- | -------------------------------------------------------- |
| Invalid API key               | Immediate error with clear message                       |
| 500 compression limit reached | Warning and pause compression; continue with WebP only   |
| Input file not found          | Skip with console warning, continue with remaining files |
| Network error                 | Retry 3 times with exponential backoff (1s, 2s, 4s)      |
| Corrupt file                  | Skip with warning, continue                              |
| Invalid `--crop`/`--resize` spec | Immediate error before any processing starts (CLI) or `400` response (web) |
| Crop box entirely outside the image | Skip that file with a warning, continue with remaining files |
| Videos in input but ffmpeg missing | Immediate error with install instructions |
| Corrupt video / ffmpeg failure | Skip with warning, continue |

---

## Output file naming

Given `photo.png` with output in `./output/`:

- Compressed: `./output/photo.png`
- WebP: `./output/photo.webp`

With `--in-place`:

- Compressed: `photo.png` (replaces the original)
- WebP: `photo.webp` (same directory)

---

## Web interface (`app.py`)

A Flask web server that exposes the same compression features via a browser UI.

- **Drag-and-drop** upload for PNG, JPEG and WebP files
- **TinyPNG toggle** — on by default; turn off to skip API compression
- **WebP toggle** — on by default; turn off to skip WebP conversion
- **WebP quality** slider (1–100, default 85)
- **Crop & Resize** (collapsible settings panel):
  - Global resize (width/height, `fit`/`cover`/`exact`) and crop-aspect presets (Free/1:1/4:3/16:9/3:2) apply to every uploaded file by default
  - Each file chip has a ✎ button opening a per-file modal with a draggable/resizable crop box over a live preview (8 handles; only the 4 corners stay active while an aspect preset is locked, to keep the ratio exact), plus its own resize fields — this overrides the global setting for that file only
  - The modal's "Use global" clears a file's override; "Apply to all" promotes the current crop/resize to the global setting for every file (a freeform crop box only carries over if it matches one of the aspect presets — global crop can't be a pixel box since files can differ in size)
  - Chips show a `global` or `custom` badge so it's clear which files have their own override
- Results table with per-file savings, before/after dimensions, and individual download links (compressed + WebP)
- **Download all as ZIP** button in the summary row
- Files stored in `web_output/<session-id>/` per request; API key loaded from `.env`

### Running the web server

```bash
python3 app.py
# open http://localhost:8080
```

### Web routes

| Route | Method | Description |
|-------|--------|-------------|
| `/` | GET | Serves the web UI |
| `/compress` | POST | Accepts uploaded images + options; returns JSON results |
| `/download/<session_id>/<filename>` | GET | Serves a single processed file for download |
| `/download-zip/<session_id>` | GET | Streams a ZIP of all files from that session |

### `/compress` request format

`multipart/form-data` with fields:

| Field | Type | Description |
|-------|------|-------------|
| `images` | file(s) | One or more PNG/JPEG/WebP files |
| `quality` | int | WebP quality 1–100 |
| `webp_only` | `"1"` / `"0"` | Skip TinyPNG compression |
| `no_webp` | `"1"` / `"0"` | Skip WebP conversion |
| `geometry` | JSON string (optional) | Crop/resize settings — see below |

**`geometry` field** (optional; omit or send an empty string for no crop/resize):

```json
{
  "global": {
    "crop": "16:9",
    "resize": "800x",
    "mode": "fit",
    "gravity": "center",
    "allow_upscale": false
  },
  "files": {
    "1": { "crop": { "x": 10, "y": 20, "w": 800, "h": 450 }, "resize": { "w": 400, "h": 400 }, "mode": "cover" }
  }
}
```

- `global` applies to every uploaded file that has no entry of its own.
- `files` is keyed by the file's 0-based position in the `images` list (not by filename, since two uploads can share a name). An entry there **fully replaces** `global` for that file — fields aren't merged field-by-field. An explicit `null`/empty entry means "no crop/resize for this file", overriding `global`.
- `crop` accepts the same strings as the CLI's `--crop` (`"X,Y,W,H"` or `"W:H"`) or a pixel-box object `{x, y, w, h}` — the latter is what a drag-to-crop UI naturally produces.
- `resize` accepts the same strings as the CLI's `--resize` (`"800x600"`, `"800x"`, `"x600"`, `"50%"`) or an object `{w, h}`.
- `mode` (`fit`/`cover`/`exact`, default `fit`), `gravity` (`center`/`top`/`bottom`/`left`/`right`, default `center`) and `allow_upscale` (default `false`) mirror the CLI flags.
- A malformed `geometry` field (bad JSON, unknown mode, non-integer crop box, a resize target over 10000px, etc.) fails the whole request with a `400` before any file is processed. A per-file geometry failure (e.g. a crop box entirely outside that image) only fails that file's entry in `results`; the rest of the batch still processes.

### `/compress` response format

```json
{
  "results": [
    {
      "file": "photo.png",
      "session_id": "abc123",
      "width": 1600,
      "height": 900,
      "dimensions": "1600x900",
      "out_width": 800,
      "out_height": 450,
      "out_dimensions": "800x450",
      "original_size": 1258291,
      "compressed_size": 429916,
      "webp_size": 316800,
      "saving_pct": 74.8,
      "original_fmt": "1.2 MB",
      "compressed_fmt": "420.0 KB",
      "webp_fmt": "309.4 KB",
      "download_compressed": "photo.png",
      "download_webp": "photo.webp"
    }
  ],
  "api_remaining": 487
}
```

`out_width`/`out_height`/`out_dimensions` equal `width`/`height`/`dimensions` when no crop/resize was requested (or it didn't change the size).

On error: `{ "error": "message" }` with an appropriate HTTP status code.
