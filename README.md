# Footage Finder

Search a large photo and video library by describing what you remember. It's a rebuild of Project 1 from
[4 Vibecoded Apps That I Use Every Day](https://www.youtube.com/watch?v=MO9frb3jFVw&t=58s).

Your library files are only read, never changed. The index is stored in `~/.local/share/footage-finder`.

## Get started

Run the app on the computer that has your photos.

On Windows, download `FootageFinderSetup.exe` from the latest release and open it. It installs everything and adds
**Footage Finder** to the Start menu. In the app, select **Setup** > **Add folder**. The first time, the app downloads
its models (about 2 GB, plus 2.6 GB if the computer has an NVIDIA card). To build the installer, run the
**Windows installer** workflow on GitHub.

To install from a terminal instead, follow these steps.

1. Install [Python](https://www.python.org/downloads/), copy this folder to the computer without `.venv`, and open a terminal in it.
2. Install the app.

   Windows with an NVIDIA GPU (PowerShell). If the CUDA version has changed, get the current command from
   [pytorch.org](https://pytorch.org/get-started/locally/):

   ```powershell
   py -m venv .venv
   .venv\Scripts\Activate.ps1
   pip install torch torchvision --index-url https://download.pytorch.org/whl/cu126
   pip install -e .
   ```

   Linux without a GPU:

   ```sh
   python3 -m venv .venv && . .venv/bin/activate
   pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
   pip install -e .
   ```

3. Download the models. This is the only command that goes online, and it sends nothing about your photos:

   ```sh
   footage setup
   ```

4. Index a small folder first. To stop, press Ctrl+C. To continue or pick up new files, enter `footage index`:

   ```sh
   footage index "D:\Photos\2023"
   ```

5. Start the app, and then open <http://localhost:8420>:

   ```sh
   footage serve
   ```

## How indexing works

| Step | What it does | Model |
| --- | --- | --- |
| scrub | Glances through each video and keeps a frame when the picture changes, or every 10 seconds | None |
| tag | Tags the picture, transcribes speech, and names sounds | SigLIP 2, Whisper, AST |
| meaning | Turns each frame into a vector, so that words and pictures can be compared | SigLIP 2 |
| story | Describes what happens across a collage of frames | Qwen3-VL through Ollama |
| faces | Groups faces, and rereads the original file when a face is too soft | YuNet, SFace |

Files without GPS get a "maybe" location from the closest item taken the same day or within 12 hours. Up to 3 days away,
the items before and after must be in the same area. You can confirm, reject, or move it.

### Sorting

After indexing, the app sorts pictures into tabs. It reuses the search vectors, so files aren't analyzed again.

| Tab | What's in it |
| --- | --- |
| Vacations | Two or more days of photos more than 80 km from home, split by town. Home is where you take photos on the most days, or the place that you mark in **Setup** |
| Events | Several photos of a birthday, wedding, holiday, concert, or graduation taken close together |
| Landscapes, Pets, Food | Pictures that look like one of these |
| Boring | Groceries, screens, parking, and documents such as receipts and menus, plus most pictures from places that you mark as boring. Favorites and people stay out |

**Cleanup** suggests duplicates, similar shots, blurry or dark photos, and large videos. The app never deletes or moves library files.

iCloud and OneDrive files that are only online are skipped until they're on the computer.

### Turn on the story step

The story step is optional and needs [Ollama](https://ollama.com) on the same computer:

```sh
ollama pull qwen3-vl:4b-instruct
footage index --steps story
```

With 24 GB of video memory, you can use `qwen3-vl:8b-instruct` instead. Settings go in
`.local/share/footage-finder/config.toml` in your home folder. All of them are described in `footage/config.py`.

## Privacy

`offline = true` is the default. In this mode:

- Only this computer can open the app, unless you use `--host` and a password.
- The app doesn't download anything except in `footage setup`. Town names come from a list inside the app
  ([GeoNames](https://www.geonames.org/), CC BY 4.0).
- The map uses built-in country outlines, and the browser is told to refuse connections to other sites.
- Ollama on another computer and Ollama cloud models are refused.
- AI apps can't connect. `allow_mcp = true` changes that. **If the AI app uses a cloud model, such as Claude, the frames
  and details that it looks at leave your computer.**

With `offline = false`, the map loads detailed tiles from OpenStreetMap, which sees the areas that you view.

## Limits

- Camera RAW files aren't indexed.
- Videos that your browser can't play are converted to 720p the first time that you open them.
- Dates that come only from the file system are marked as uncertain, and those files don't get guessed locations.
- If a camera's clock was wrong, correct one photo in **Cleanup > Wrong camera dates**, and the app shifts the rest. Files don't change.
- Places, trips, and events borrowed from other photos need a confidence of at least 50%. The confidence comes from the time gap, similar looks, and shared people. It's an estimate.
