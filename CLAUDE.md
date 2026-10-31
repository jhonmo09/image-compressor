# Image Compressor: local image compression, WebP conversion and video compression

## Goal

Python CLI and web tool that compresses PNG, JPEG and WebP images with Pillow and converts them to WebP, reporting the space savings obtained. The CLI and web UI also compress videos with ffmpeg. Everything runs locally: no API key, account or network access.

---

## Stack

- Python 3.8+
- `Pillow` (image compression, WebP conversion, crop/resize)
- `flask` (web interface)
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

## Required features

### 1. Image compression (local, Pillow)

- Support PNG, JPEG and WebP as input formats
- Keep the original format of the compressed file (PNG → PNG, JPEG → JPEG, WebP → WebP), via `optimize_image()`:
  - PNG: lossless, re-saved with `optimize=True` (zlib level 9); pixels are unchanged
  - JPEG: re-encoded at `--quality` with `optimize=True, progressive=True`
  - WebP: re-encoded at `--quality`
- ICC profile and EXIF are preserved
- If the re-encode comes out no smaller than its source (an already well-optimized file), the source bytes are kept instead and the file is flagged with `*` in the report (`kept_original`)
- Writes through a temp file, so `--in-place` never leaves a half-written original

### 2. WebP conversion

- Convert to WebP with Pillow from the (cropped/resized) source, not from the compressed file, so a JPEG never goes through two lossy passes
- Quality is configurable with `--quality` (default: 85), shared with JPEG compression
- Save both the compressed original file and the WebP
- If the input is already WebP, the compressed output *is* the WebP deliverable: skip the redundant second encode and report the same file/size for both "compressed" and "WebP"

### 3. Batch processing

- Accept one or more individual images or entire folders as input
- Process in parallel with `ThreadPoolExecutor` (`--workers`, default 5)
- Skip files that are not PNG, JPEG or WebP with a console warning

### 4. Crop and resize (optional, local)

- Available in both the CLI (`--crop` / `--resize`) and the web UI (crop/resize settings + per-file cropper)
- Runs with Pillow **before** compression, so compression and WebP conversion work from the transformed image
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
- The crop/resize pass writes to a temp file, never straight to the destination, so `--in-place` stays safe if a later step fails

### 4b. Video compression (local, CLI + web)

- Inputs: `.mp4`, `.m4v`, `.mov`, `.webm`, `.mkv`, mixed freely with images in the same folder
- Output: H.264 MP4 (`libx264`, preset `--video-preset`, default `slow`; CRF `--video-crf`, default 26; `yuv420p`, `+faststart`, AAC 128k); with `--webm` also VP9 WebM (CRF = `--video-crf` + 8, Opus 96k; the preset never applies to VP9)
- Quality options (same values in the CLI help and the web select):

  | Label | CRF | Use |
  |---|---|---|
  | High | 22 | Best quality, big files |
  | Balanced (default) | 26 | Default behavior |
  | Small | 30 | |
  | Very small | 32 | Web with good detail |
  | Web hero minimum | 34 | Hero backgrounds; may lose detail in gradients and shadows |

- `--video-preset` (`slow` default, `slower`, `veryslow`): slower presets reach the same quality in fewer bytes but encode several times slower
- `--strip-audio` drops the audio track; the report only says "no audio" when the source actually had audio
- `--poster` writes `<name>-poster.jpg` next to the MP4: the frame at 1s (or the first frame for clips under 1s), through the same crop/resize filter as the video (`video.extract_poster()`)
- `--hero` is a web hero profile: resize to `1920x` (fit, no upscale), no audio, CRF 32, preset `veryslow` and a poster. Precedence is explicit flags > `--hero` > defaults, resolved in one place, `compressor.resolve_video_settings()`, which both the CLI and `app.py` call. A user resize is kept as-is; a user crop without a resize keeps the crop and gets the 1920px resize added. The hero resize only applies to videos, never to images in the same batch
- Geometry reuses `plan_geometry()` (shared with the Pillow path) translated to ffmpeg `crop`/`scale` filters by `video.build_filter()`; dimensions are measured after rotation metadata is applied, and the final size is rounded down to even numbers for 4:2:0
- Videos run in their own single-worker pool (ffmpeg already uses all cores), concurrently with the image pool
- If an `.mp4`/`.webm` source re-encodes bigger and nothing else was requested (no geometry that actually changes the frame, no audio actually stripped), the original bytes are kept for that output and flagged with `*` in the report
- Encodes go to temp files and only replace their destination on success. With `--in-place`, a `.mp4` source is replaced; other formats get a `.mp4` beside them and the original is never deleted
- `--quality` and `--no-webp` only affect images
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
Total saved: 1.03 MB
```

A `*` after the Compressed size means the original was kept because re-encoding made it bigger.

Videos are printed in a second table with `File | Dimensions | Duration | Encode | Original | MP4 | WebM | Savings`, where Encode shows the CRF and preset used (plus "no audio" when audio was removed) so runs can be compared; savings use the smallest output. Generated posters are listed under the table. "Total saved" covers both tables.

### 6. CLI interface

```bash
# Compress a single image
python3 compressor.py image.png

# Compress an entire folder
python3 compressor.py ./images/

# Specify output folder
python3 compressor.py ./images/ --output ./optimized/

# Higher JPEG/WebP quality
python3 compressor.py ./images/ --quality 90

# Replace original files in-place
python3 compressor.py ./images/ --in-place

# Resize to a max width of 800px, height scaled to keep aspect
python3 compressor.py ./images/ --resize 800x

# Center-crop to 16:9, then resize to exactly cover 400x400 (cropping the excess)
python3 compressor.py photo.png --crop 16:9 --resize 400x400 --resize-mode cover
```

### CLI arguments

| Argument           | Type                 | Default                       | Description                                                                     |
| ------------------ | -------------------- | ----------------------------- | -------------------------------------------------------------------------------- |
| `input`             | positional (nargs=+) | —                             | One or more paths to images or folders (can be mixed)                          |
| `--output`          | str                  | `./output/`                   | Output folder                                                                   |
| `--quality`         | int                  | `85`                          | JPEG and WebP quality (1–100); PNG is always lossless                           |
| `--in-place`        | flag                 | False                         | Overwrite original files                                                        |
| `--no-webp`         | flag                 | False                         | Do not generate WebP version                                                    |
| `--workers`         | int                  | `5`                           | Parallel threads for images                                                    |
| `--crop`            | str                  | —                             | `X,Y,W,H` in pixels, or `W:H` for a centered/gravity-aligned aspect-ratio crop  |
| `--resize`          | str                  | —                             | `800x600`, `800x` (width only), `x600` (height only), or `50%`                 |
| `--resize-mode`     | choice               | `fit`                         | `fit` (contain), `cover` (fill + crop excess), `exact` (force dims, may distort) |
| `--crop-gravity`    | choice               | `center`                      | `center` / `top` / `bottom` / `left` / `right`                                 |
| `--allow-upscale`   | flag                 | False                         | Allow `--resize` to enlarge past the original size (blocked by default)        |
| `--video-crf`       | int                  | `26`                          | Video quality as H.264 CRF (0–51, lower is better): 22/26/30/32/34, see 4b; VP9 uses CRF + 8 |
| `--video-preset`    | choice               | `slow`                        | x264 preset for the MP4: `slow` / `slower` / `veryslow`                          |
| `--poster`          | flag                 | False                         | Also save `<name>-poster.jpg` for each video                                    |
| `--hero`            | flag                 | False                         | Web hero profile (1920px wide, no audio, CRF 32, `veryslow`, poster); explicit flags win |
| `--webm`            | flag                 | False                         | Also generate a VP9 WebM version of each video                                 |
| `--strip-audio`     | flag                 | False                         | Remove the audio track from videos                                             |

---

## Error handling

| Situation                     | Behavior                                                 |
| ----------------------------- | -------------------------------------------------------- |
| Input file not found          | Skip with console warning, continue with remaining files |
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

- **Drag-and-drop** upload for PNG, JPEG and WebP files, plus MP4/M4V/MOV/WebM/MKV videos when ffmpeg is installed on the server (otherwise the page is image-only)
- **Settings card** sits below the upload card and only appears once files are added; its image section (quality, WebP toggle) shows only when the list has images, its video section only when it has videos, and Crop & Resize whenever there are files
- **WebP toggle**: on by default; turn off to skip WebP conversion
- **Image quality** slider (1–100, default 85), for JPEG and WebP; PNG is always lossless
- **Crop & Resize** (collapsible settings panel):
  - Global resize (width/height, `fit`/`cover`/`exact`) and crop-aspect presets (Free/1:1/4:3/16:9/3:2) apply to every uploaded file by default
  - Each file chip has a ✎ button opening a per-file modal with a draggable/resizable crop box over a live preview (8 handles; only the 4 corners stay active while an aspect preset is locked, to keep the ratio exact), plus its own resize fields — this overrides the global setting for that file only
  - The modal's "Use global" clears a file's override; "Apply to all" promotes the current crop/resize to the global setting for every file (a freeform crop box only carries over if it matches one of the aspect presets — global crop can't be a pixel box since files can differ in size)
  - Chips show a `global` or `custom` badge so it's clear which files have their own override
- **Video settings** (only shown when a video is in the list):
  - "Web hero mode" switch: presets the controls below to the hero values (Very small, max compression, remove audio, poster) for every control the user hasn't changed by hand, and turning it off puts those back to their defaults. It also sends `hero=1`, so the server adds the 1920px resize to videos without a resize of their own
  - Quality select with the five options from 4b (CRF shown in each label); the two lowest show "Check the result full screen; if you see blocks in gradients, go up one option."
  - "Max compression (slower)" toggle: sends `preset=veryslow` and warns that encoding takes several times longer. Off by default
  - "Generate poster", "Also WebM" (off by default) and "Remove audio" toggles
  - Videos are cropped over their first frame in the same per-file modal
- Results: an image table with per-file savings, before/after dimensions, download links (compressed + WebP) and an "original kept" note when re-encoding didn't help, and a separate video table (Size, Duration, Original, MP4, WebM, Saved, Download) whose rows show upload/encode progress until each job finishes; finished rows show the CRF/preset under the file name and a Poster download when one was made
- **Download all as ZIP** button in the summary row, shown once every image and video is done; videos are stored uncompressed in the ZIP since they already are
- Images go to `/compress` in one request; each video is uploaded on its own (XHR, for upload progress) to `/compress-video`, which queues a background ffmpeg job (one encode at a time), and the page polls `/jobs/<job_id>` every second. The browser generates one session id per run and sends it to both, so images and videos land in the same `web_output/<session-id>/` and the same ZIP
- Upload limits: 50 MB per `/compress` request (images), 500 MB per video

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
| `/compress-video` | POST | Accepts one video + options; queues a background encode and returns `202 {job_id, session_id}` |
| `/jobs/<job_id>` | GET | Status of a video job: `{status, progress, stage, file, result, error}` |
| `/download/<session_id>/<filename>` | GET | Serves a single processed file for download |
| `/download-zip/<session_id>` | GET | Streams a ZIP of all files from that session |

### `/compress` request format

`multipart/form-data` with fields:

| Field | Type | Description |
|-------|------|-------------|
| `images` | file(s) | One or more PNG/JPEG/WebP files |
| `session_id` | 32 lowercase hex chars (optional) | Reuse a session so a run's images and videos share one folder/ZIP; anything else is ignored and a new id is generated |
| `quality` | int | JPEG/WebP quality 1–100 (default 85); out of range or non-integer is a `400` |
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
      "kept_original": false,
      "saving_pct": 74.8,
      "original_fmt": "1.2 MB",
      "compressed_fmt": "420.0 KB",
      "webp_fmt": "309.4 KB",
      "download_compressed": "photo.png",
      "download_webp": "photo.webp"
    }
  ]
}
```

`out_width`/`out_height`/`out_dimensions` equal `width`/`height`/`dimensions` when no crop/resize was requested (or it didn't change the size).

On error: `{ "error": "message" }` with an appropriate HTTP status code.

### `/compress-video` request format

`multipart/form-data` with fields:

| Field | Type | Description |
|-------|------|-------------|
| `video` | file | One MP4/M4V/MOV/WebM/MKV file (max 500 MB) |
| `session_id` | 32 hex chars (optional) | Same as on `/compress` |
| `crf` | int (optional) | H.264 CRF 0–51 (VP9 uses CRF + 8) |
| `preset` | string (optional) | x264 preset: `slow`, `slower` or `veryslow`; anything else is a `400` |
| `hero` | `"1"` / `"0"` (optional) | Apply the hero profile to whatever crf/preset/strip_audio/poster/resize isn't sent |
| `webm` | `"1"` / `"0"` | Also produce a VP9 WebM |
| `strip_audio` | `"1"` / `"0"` (optional) | Drop the audio track |
| `poster` | `"1"` / `"0"` (optional) | Also produce `<name>-poster.jpg` |
| `geometry` | JSON string (optional) | That one file's effective crop/resize entry: the same shape as `geometry.global` on `/compress` (not the `{global, files}` map) |

Optional fields left out are "not chosen": the hero profile fills them when `hero=1`, otherwise the defaults (CRF 26, `slow`, audio kept, no poster) do. A bad `crf` or `preset`, unsupported format or malformed `geometry` returns `400` before anything is queued; missing ffmpeg/encoders returns `503`. A per-file failure (corrupt video, crop box outside the frame) shows up as the job's `error`.

### `/jobs/<job_id>` response

```json
{ "status": "running", "progress": 0.42, "stage": "mp4", "file": "clip.mov", "result": null, "error": null }
```

- `status`: `queued` → `running` → `done` | `error`
- `progress`: 0–1 across all outputs (MP4, then WebM if requested); `stage` is the format being encoded
- `result` (when `done`): like an image result, plus `kind: "video"`, `duration`, `duration_fmt`, `webm_size`/`webm_fmt`, `download_webm`, `poster_size`/`poster_fmt`, `download_poster`, `crf`, `preset`, `audio_removed` and `kept_original`; `download_compressed` is the `.mp4`. Posters are included in the session ZIP
- Jobs live in memory; finished jobs are pruned after an hour, and a server restart forgets them
