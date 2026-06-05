# Image Compressor — TinyPNG API + WebP Converter

## Goal

Python CLI and web tool that compresses PNG and JPEG images using the TinyPNG API and converts them to WebP, reporting the space savings obtained.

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
├── compressor.py        # CLI script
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
- Support PNG and JPEG as input formats
- Keep the original format of the compressed file (PNG → PNG, JPEG → JPEG)

### 2. WebP conversion

- After compressing, convert the result to WebP using Pillow (local, no API)
- WebP quality must be configurable (default: 85)
- Save both the compressed original file and the WebP

### 3. Batch processing

- Accept one or more individual images or entire folders as input
- Process in parallel with `ThreadPoolExecutor` (max 5 workers, API limit)
- Skip files that are not PNG or JPEG with a console warning

### 4. Results report

At the end, print a summary table with:

- File name
- Original size
- Compressed size
- WebP size
- % savings (vs original)

Expected output example:

```
┌─────────────────────┬──────────┬────────────┬──────────┬─────────┐
│ Archivo             │ Original │ Comprimido │ WebP     │ Ahorro  │
├─────────────────────┼──────────┼────────────┼──────────┼─────────┤
│ banner.png          │ 1.2 MB   │ 420 KB     │ 310 KB   │  75.2%  │
│ product.jpg         │ 800 KB   │ 310 KB     │ 240 KB   │  70.0%  │
└─────────────────────┴──────────┴────────────┴──────────┴─────────┘
Total ahorrado: 1.03 MB | Compresiones restantes en API: 487/500
```

### 5. CLI interface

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
```

### CLI arguments

| Argument      | Type                 | Default                       | Description                                           |
| ------------- | -------------------- | ----------------------------- | ----------------------------------------------------- |
| `input`       | positional (nargs=+) | —                             | One or more paths to images or folders (can be mixed) |
| `--api-key`   | str                  | `.env` / `$TINYPNG_API_KEY`   | TinyPNG API key (overrides .env)                      |
| `--output`    | str                  | `./output/`                   | Output folder                                         |
| `--quality`   | int                  | `85`                          | WebP quality (1–100)                                  |
| `--webp-only` | flag                 | False                         | Skip TinyPNG compression, only convert to WebP        |
| `--in-place`  | flag                 | False                         | Overwrite original files                              |
| `--no-webp`   | flag                 | False                         | Do not generate WebP version                          |
| `--workers`   | int                  | `5`                           | Parallel threads (max 5 due to API limit)             |

---

## Error handling

| Situation                     | Behavior                                                 |
| ----------------------------- | -------------------------------------------------------- |
| Invalid API key               | Immediate error with clear message                       |
| 500 compression limit reached | Warning and pause compression; continue with WebP only   |
| Input file not found          | Skip with console warning, continue with remaining files |
| Network error                 | Retry 3 times with exponential backoff (1s, 2s, 4s)      |
| Corrupt file                  | Skip with warning, continue                              |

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

- **Drag-and-drop** upload for PNG and JPEG files
- **TinyPNG toggle** — on by default; turn off to skip API compression
- **WebP toggle** — on by default; turn off to skip WebP conversion
- **WebP quality** slider (1–100, default 85)
- Results table with per-file savings and individual download links (compressed + WebP)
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
| `images` | file(s) | One or more PNG/JPEG files |
| `quality` | int | WebP quality 1–100 |
| `webp_only` | `"1"` / `"0"` | Skip TinyPNG compression |
| `no_webp` | `"1"` / `"0"` | Skip WebP conversion |

### `/compress` response format

```json
{
  "results": [
    {
      "file": "photo.png",
      "session_id": "abc123",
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

On error: `{ "error": "message" }` with an appropriate HTTP status code.
