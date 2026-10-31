# Image Compressor

Make your images and videos smaller so web pages load faster, without visibly losing quality.

- **Images** (PNG, JPEG, WebP): each file is compressed in its own format, and you also get a WebP copy, a modern format that is usually even smaller.
- **Videos** (MP4, MOV, WebM, MKV): converted to a compact MP4 that plays everywhere. There is a special mode for website background ("hero") videos.
- **Crop and resize**: optionally cut images and videos to a shape (for example 16:9) or shrink them to a size before compressing.

Everything runs on your own computer. Your files are never uploaded anywhere, and you don't need an account or an API key.

You can use it in two ways:

1. **A web page** that opens in your browser, where you drag and drop files. This is the easiest way, and most people only need this.
2. **The command line**, for people comfortable typing commands, or for processing whole folders in one go.

---

## Contents

- [1. Install (one time only)](#1-install-one-time-only)
- [2. Use the web page](#2-use-the-web-page)
- [3. Use the command line (optional)](#3-use-the-command-line-optional)
- [4. Troubleshooting](#4-troubleshooting)
- [5. Technical reference](#5-technical-reference)

---

## 1. Install (one time only)

You do this once. It takes about 10 minutes. The steps below are for a **Mac**; Windows differences are noted where they matter.

### Step 1: Open the Terminal

The Terminal is an app where you type commands. On a Mac, press `Cmd + Space`, type **Terminal** and press Enter.

> **Windows:** open the Start menu, type **PowerShell** and open it.

Every command in this guide goes into that window: copy it, paste it, and press Enter.

### Step 2: Check that Python is installed

Python is the programming language this tool is written in. Type:

```bash
python3 --version
```

- If you see something like `Python 3.12.4`, you're good. Any version from 3.8 up works.
- If you get an error, download Python from [python.org/downloads](https://www.python.org/downloads/), install it like any other app, close the Terminal, open it again and repeat this step.

> **Windows:** use `py --version` instead. When installing Python, tick **"Add python.exe to PATH"** on the first screen.

### Step 3: Install ffmpeg (only needed for videos)

ffmpeg is a free tool that does the actual video compression. **If you only want to compress images, skip this step.**

On a Mac, the easiest way is with Homebrew, a free installer for tools like this:

1. Check whether you already have Homebrew:
   ```bash
   brew --version
   ```
2. If that gives an error, install Homebrew by following the one-line instructions at [brew.sh](https://brew.sh). It may ask for your Mac password; nothing appears while you type it, which is normal.
3. Install ffmpeg:
   ```bash
   brew install ffmpeg
   ```

> **Windows:** run `winget install ffmpeg`, then close and reopen PowerShell.

### Step 4: Get the project onto your computer

If someone gave you the project as a ZIP file, unzip it somewhere easy to find, such as your Documents folder. If you use Git, clone it instead.

### Step 5: Go into the project folder

Type `cd ` (with a space after it), then **drag the project folder from Finder into the Terminal window**. The folder's location is filled in for you. Press Enter.

```bash
cd /Users/you/Documents/image-compressor
```

> **Tip:** you'll repeat this step every time you open a new Terminal window to use the tool.

### Step 6: Create a private space for the tool and install it

Run these three commands, one at a time:

```bash
python3 -m venv .venv
```
This creates a private folder (`.venv`) where the tool's building blocks are kept, so they don't mix with anything else on your computer.

```bash
source .venv/bin/activate
```
This switches the Terminal into that private space. You'll see `(.venv)` at the start of the line from now on.

```bash
python3 -m pip install -r requirements.txt
```
This downloads and installs what the tool needs. It takes a minute.

> **Windows:** use `py -m venv .venv`, then `.venv\Scripts\activate`, then `py -m pip install -r requirements.txt`.

That's it, the tool is installed.

---

## 2. Use the web page

### Start it

Every time you want to use the tool:

1. Open the Terminal and go into the project folder ([Step 5](#step-5-go-into-the-project-folder)).
2. Switch into the tool's private space:
   ```bash
   source .venv/bin/activate
   ```
3. Start the web page:
   ```bash
   python3 app.py
   ```
4. Open your browser and go to **http://localhost:8080**

Keep the Terminal window open while you use the page. When you're done, go back to the Terminal and press `Ctrl + C` to stop it.

> **Windows:** step 2 is `.venv\Scripts\activate` and step 3 is `py app.py`.

### Compress your files

1. **Drag your files** onto the box at the top of the page, or click it to pick files. You can mix images and videos.
2. **Settings appear below** once you've added files. Image options show up when you added images, video options when you added videos. The defaults are good, so you can skip straight to step 3.
3. Click **Compress**.
4. When it's done, a table shows how much smaller each file got. Download files one by one, or click **Download all as ZIP**.

Videos take longer than images. Each video shows a progress bar while it uploads and while it's being compressed.

**Limits:** up to 50 MB of images at a time, and up to 500 MB per video.

### What the settings mean

**For images**

| Setting | What it does |
|---|---|
| **Image Quality** | Higher means better looking but bigger files. 85 (the default) is a good balance. Affects JPEG and WebP; PNG files never lose quality. |
| **WebP** | Also creates a WebP copy of each image (usually the smallest). Turn it off if you only want the compressed original. |

**For videos**

| Setting | What it does |
|---|---|
| **Video quality** | How small to make the video. See the guide below. |
| **Web hero mode** | One switch for website background videos: makes the video 1920 pixels wide, removes the sound, uses "Very small" with maximum compression and creates a poster image. You can still change any option afterwards. |
| **Max compression (slower)** | Squeezes out a bit more size, but compression takes several times longer. |
| **Generate poster** | Also saves a still image from the video, which websites can show while the video loads. |
| **Also WebM** | Also creates a WebM version, an alternative video format some websites use. Slower. |
| **Remove audio** | Deletes the sound. Useful for background videos that play muted anyway. |

**Which video quality should I pick?**

| Option | Good for |
|---|---|
| High | When quality matters most and file size doesn't |
| **Balanced** (default) | Most videos |
| Small | Videos where a smaller file matters more than perfect detail |
| Very small | Videos on websites, still with good detail |
| Web hero minimum | Background videos on a homepage, where the smallest possible file matters most |

With **Very small** and **Web hero minimum**, watch the result full screen before using it. If you see blocky patches in smooth areas such as skies, shadows or color fades, pick the option one step above.

**Crop & Resize** (applies to both images and videos)

- Type a **width and/or height** to shrink files. Fill in only one to keep the original proportions.
- Pick a **crop shape** (1:1 square, 4:3, 16:9 widescreen, 3:2) to cut every file to that shape.
- To crop one file differently, click the **✎** next to its name. You can drag a box over the picture to choose exactly what to keep.

Files are never made bigger than their original size unless you tick "Allow enlarging past original size".

---

## 3. Use the command line (optional)

The command line does the same things as the web page, and is handy for whole folders. First open the Terminal, go into the project folder and run `source .venv/bin/activate` (see [Start it](#start-it)).

The basic pattern is:

```bash
python3 compressor.py <file or folder> [options]
```

Results go into a folder called `output` inside the project folder. Your original files are left untouched unless you use `--in-place`.

> **Tip:** instead of typing a file's location, type the command and a space, then drag the file or folder from Finder into the Terminal.

### Common tasks

| I want to... | Command |
|---|---|
| Compress one image | `python3 compressor.py photo.jpg` |
| Compress everything in a folder | `python3 compressor.py ~/Desktop/photos` |
| Save the results somewhere else | `python3 compressor.py ~/Desktop/photos --output ~/Desktop/smaller` |
| Get higher quality images | `python3 compressor.py photo.jpg --quality 90` |
| Skip the WebP copies | `python3 compressor.py photo.jpg --no-webp` |
| Make images at most 800 pixels wide | `python3 compressor.py ~/Desktop/photos --resize 800x` |
| Crop to a 16:9 widescreen shape | `python3 compressor.py photo.jpg --crop 16:9` |
| Replace my original files with the smaller ones | `python3 compressor.py ~/Desktop/photos --in-place` |
| Compress a video | `python3 compressor.py clip.mov` |
| Make a website background video | `python3 compressor.py hero.mov --hero` |
| Make it even smaller | `python3 compressor.py hero.mov --hero --video-crf 34` |
| Remove the sound from a video | `python3 compressor.py clip.mov --strip-audio` |

> **Careful with `--in-place`:** it overwrites your original files. Keep a backup if you might need them.

When it finishes, you'll see a table like this:

```
┌─────────────┬────────────────────┬──────────┬────────────┬────────┬─────────┐
│ File        │         Dimensions │ Original │ Compressed │   WebP │ Savings │
├─────────────┼────────────────────┼──────────┼────────────┼────────┼─────────┤
│ banner.png  │ 1600x900 → 800x450 │   1.2 MB │     420 KB │ 310 KB │   75.2% │
│ product.jpg │            800x600 │   800 KB │     310 KB │ 240 KB │   70.0% │
└─────────────┴────────────────────┴──────────┴────────────┴────────┴─────────┘

Total saved: 1.03 MB
```

A `*` next to a size means the file was already as small as it could get, so the original was kept.

To see every option, run `python3 compressor.py --help`, or see the [full list below](#all-command-line-options).

---

## 4. Troubleshooting

**"command not found: python3"**
Python isn't installed, or the Terminal was open while you installed it. Install it ([Step 2](#step-2-check-that-python-is-installed)), then close and reopen the Terminal.

**"No module named flask" or "No module named PIL"**
The Terminal isn't in the tool's private space. Go into the project folder and run `source .venv/bin/activate` (you should see `(.venv)` at the start of the line), then try again. If it still fails, run `python3 -m pip install -r requirements.txt`.

**"ffmpeg is required for video compression"**, or the web page only accepts images
ffmpeg isn't installed. Follow [Step 3](#step-3-install-ffmpeg-only-needed-for-videos), then start the tool again.

**"Address already in use" when starting the web page**
The web page is probably already running in another Terminal window. Find that window and use it, or close it with `Ctrl + C` and start again.

**The browser says it can't connect to localhost:8080**
The tool isn't running. Make sure `python3 app.py` is still running in a Terminal window and hasn't shown an error.

**My video can't be previewed in the crop window**
Some browsers can't play certain video formats (for example some iPhone `.mov` files in Chrome). Resizing and compressing still work; only the visual crop box isn't available. Try Safari, or set a crop shape in the settings instead.

**My computer is running out of space**
Files processed on the web page are also kept in the `web_output` folder inside the project. You can safely delete what's inside it.

---

## 5. Technical reference

### All command-line options

| Option | Default | Description |
|---|---|---|
| `input` | | Image/video file or folder to process |
| `--output` | `./output/` | Folder for the results |
| `--quality` | `85` | JPEG and WebP quality (1–100); PNG is always lossless |
| `--in-place` | off | Overwrite the original files |
| `--no-webp` | off | Don't create WebP copies of images |
| `--workers` | `5` | How many images to process at the same time |
| `--crop` | | `X,Y,W,H` in pixels, or `W:H` for an aspect-ratio crop (for example `16:9`) |
| `--resize` | | `800x600`, `800x` (width only), `x600` (height only), or `50%` |
| `--resize-mode` | `fit` | `fit` (fit inside, keep proportions), `cover` (fill the box, cropping the excess), `exact` (force the size, may stretch) |
| `--crop-gravity` | `center` | Which part to keep when cropping to a shape: `center`, `top`, `bottom`, `left`, `right` |
| `--allow-upscale` | off | Allow `--resize` to make files bigger than the original |
| `--video-crf` | `26` | Video quality, lower is better: 22 high, 26 balanced, 30 small, 32 very small, 34 web hero minimum. Each step changes the size by roughly 14% |
| `--video-preset` | `slow` | `slow`, `slower` or `veryslow`: slower gives slightly smaller MP4s but takes much longer |
| `--poster` | off | Also save `<name>-poster.jpg`, a still frame at 1 second, cropped/resized like the video |
| `--hero` | off | Website background profile: 1920px wide, no audio, CRF 32, `veryslow`, poster. Any option you also type wins over it |
| `--webm` | off | Also create a VP9 WebM version of each video |
| `--strip-audio` | off | Remove the audio track from videos |

`--quality` and `--no-webp` only affect images. The `--crop`/`--resize` options apply to both images and videos; `--hero`'s resize only applies to videos.

### Output files

Given `photo.png` and `clip.mov` with the default output folder:

- `output/photo.png`: the compressed image, same format as the original
- `output/photo.webp`: the WebP copy
- `output/clip.mp4`: the compressed video (always MP4)
- `output/clip.webm` and `output/clip-poster.jpg`: only with `--webm` / `--poster` (or `--hero`)

With `--in-place`, results are written next to the originals instead. Image originals are replaced. A `.mp4` video is replaced too, but other video formats (like `.mov`) get a new `.mp4` next to them and the original is kept.

### How compression works

- **PNG** is re-saved losslessly with maximum compression: the picture is pixel-for-pixel identical.
- **JPEG and WebP** are re-encoded at `--quality`. The WebP copy is made from the original, not from the compressed JPEG, so it never loses quality twice.
- **Videos** are encoded to H.264 MP4 with ffmpeg (WebM uses VP9). Phone videos recorded sideways are handled in their upright orientation, and video dimensions are rounded down to even numbers, which the format requires.
- If re-compressing makes a file bigger (it was already well optimized), the original is kept and marked with `*`.
- Crop always happens before resize. On a batch of differently-sized files, a pixel crop box is clamped to each file's bounds; a shape crop (`W:H`) works on any size and is the better choice for batches.
- Photos with a rotation flag (common from phones) are straightened before cropping, matching what you see in a photo viewer.
- Animated WebP/GIF images are reduced to their first frame, with a warning.
- Savings are measured against the original, using the smallest result (the WebP when one was made).

### When something goes wrong

| Situation | What happens |
|---|---|
| A file can't be found or is damaged | It's skipped with a message; the rest continue |
| A crop box falls completely outside a file | That file is skipped with a message; the rest continue |
| An invalid `--crop`/`--resize` value | The tool stops before processing anything and explains why |
| Videos are included but ffmpeg isn't installed | The tool stops and explains how to install it |
| A video fails to compress | It's skipped with a message; the rest continue |

### Running the tests

For developers. The tests need no internet connection; the video tests are skipped if ffmpeg isn't installed.

```bash
python3 -m pip install pytest
python3 -m pytest tests/ -v
```
