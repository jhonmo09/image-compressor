# Image Compressor

CLI and web tool that compresses PNG/JPEG images using the TinyPNG API and converts them to WebP, reporting storage savings.

## Installation

```bash
python3 -m venv .venv
source .venv/bin/activate
pip3 install -r requirements.txt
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

## Output

After processing, a summary table is printed:

```
Processing 2 image(s)...

  ✓ banner.png
  ✓ product.jpg

┌─────────────┬──────────┬────────────┬──────────┬────────┐
│ Archivo     │ Original │ Comprimido │ WebP     │ Ahorro │
├─────────────┼──────────┼────────────┼──────────┼────────┤
│ banner.png  │  1.2 MB  │    420 KB  │   310 KB │ 75.2%  │
│ product.jpg │  800 KB  │    310 KB  │   240 KB │ 70.0%  │
└─────────────┴──────────┴────────────┴──────────┴────────┘

Total ahorrado: 1.03 MB | Compresiones restantes en API: 498/500
```

Savings are calculated against the original size using the smallest output (WebP when generated, otherwise compressed).

## Output File Naming

Given `foto.png` with `--output ./output/`:

- Compressed: `./output/foto.png`
- WebP: `./output/foto.webp`

With `--in-place`:

- Compressed: `foto.png` (replaces original)
- WebP: `foto.webp` (same directory)

## Error Handling

| Situation | Behavior |
|-----------|----------|
| Invalid API key | Immediate error with clear message |
| API limit reached (500/month) | Warning; switches to WebP-only mode |
| File not found | Skip with notice, continue processing |
| Network error | Retry up to 3 times (1s, 2s, 4s backoff) |
| Corrupted file | Skip with notice, continue processing |
