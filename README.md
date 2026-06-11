# Video Download Agent

A small local web app for downloading a list of video URLs to your computer.

This does not need GenAI. The app is a normal web UI plus a downloader worker. It uses:

- Python's built-in web server for the app
- `yt-dlp` for supported public video pages
- Python direct file downloading for direct video/file links

Only download videos you own, have permission to download, or are allowed to download under the site's terms.

## 1. Create a virtual environment

```bash
python3 -m venv .venv
source .venv/bin/activate
```

## 2. Install dependencies

```bash
pip install -r requirements.txt
```

## 3. Start the app

```bash
python app.py
```

Open this URL in your browser:

```text
http://127.0.0.1:8000
```

## How To Use

1. Paste one video URL per line.
2. Keep the save folder as the default `downloads` folder, or enter another folder path.
3. Optional: enable **Use SaveTheVideo fallback** if `yt-dlp` cannot download a site but SaveTheVideo works in your browser.
4. Click **Start Download**.
5. Watch the status panel until all videos finish.

## Notes

- If `yt-dlp` cannot download a URL, the website may block downloads, require login, use DRM, or not be supported.
- This app does not bypass DRM, paywalls, login-only content, or private content.
- If a URL times out, open it in your browser first. If it does not load there either, try again later or from another network. If it loads in your browser but not in the app, the site is probably blocking automated tools.
- SaveTheVideo fallback sends each video URL to `savethevideo.com`, then downloads the file link it returns. Use it only for videos you are allowed to download.
- For the most reliable downloads, keep `yt-dlp` updated:

```bash
pip install --upgrade yt-dlp
```
