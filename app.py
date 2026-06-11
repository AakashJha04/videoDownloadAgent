from __future__ import annotations

import json
import mimetypes
import os
import queue
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlparse
from urllib.request import Request, urlopen

try:
    import yt_dlp
except ImportError:  # The UI shows a helpful message when this is missing.
    yt_dlp = None


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DEFAULT_DOWNLOAD_DIR = BASE_DIR / "downloads"
HOST = "127.0.0.1"
PORT = int(os.environ.get("PORT", "8000"))
SAVETHEVIDEO_BASE_URL = "https://www.savethevideo.com"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)
DIRECT_FILE_EXTENSIONS = {
    ".mp4",
    ".mov",
    ".mkv",
    ".webm",
    ".avi",
    ".m4v",
    ".mp3",
    ".m4a",
    ".wav",
    ".pdf",
    ".zip",
}


@dataclass
class DownloadItem:
    id: str
    url: str
    status: str = "pending"
    progress: float = 0
    message: str = "Waiting"
    filename: str | None = None
    error: str | None = None
    started_at: float | None = None
    finished_at: float | None = None


@dataclass
class DownloadJob:
    id: str
    output_dir: str
    use_savethevideo_fallback: bool = False
    status: str = "pending"
    created_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    items: list[DownloadItem] = field(default_factory=list)


jobs: dict[str, DownloadJob] = {}
jobs_lock = threading.Lock()
work_queue: queue.Queue[str] = queue.Queue()


def parse_urls(raw_urls: Any) -> list[str]:
    if isinstance(raw_urls, list):
        candidates = raw_urls
    else:
        candidates = str(raw_urls or "").splitlines()

    urls: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        url = str(candidate).strip()
        if not url or url.startswith("#"):
            continue
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            continue
        if url not in seen:
            urls.append(url)
            seen.add(url)
    return urls


def safe_output_dir(raw_path: str | None) -> Path:
    if not raw_path:
        return DEFAULT_DOWNLOAD_DIR

    expanded = Path(raw_path).expanduser()
    if not expanded.is_absolute():
        expanded = BASE_DIR / expanded
    return expanded.resolve()


def is_direct_file_url(url: str) -> bool:
    path = unquote(urlparse(url).path)
    return Path(path).suffix.lower() in DIRECT_FILE_EXTENSIONS


def safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^\w.\- ()\[\]]+", "_", name).strip(" .")
    return cleaned or f"download-{uuid.uuid4().hex[:8]}"


def filename_from_response(url: str, headers: Any) -> str:
    disposition = headers.get("Content-Disposition", "")
    match = re.search(r'filename="?([^";]+)"?', disposition)
    if match:
        return safe_filename(match.group(1))

    path_name = unquote(Path(urlparse(url).path).name)
    if path_name:
        return safe_filename(path_name)

    content_type = headers.get("Content-Type", "").split(";")[0].strip()
    extension = mimetypes.guess_extension(content_type) or ".bin"
    return f"download-{uuid.uuid4().hex[:8]}{extension}"


def update_item(job_id: str, item_id: str, **changes: Any) -> None:
    with jobs_lock:
        job = jobs[job_id]
        for item in job.items:
            if item.id == item_id:
                for key, value in changes.items():
                    setattr(item, key, value)
                return


def update_job(job_id: str, **changes: Any) -> None:
    with jobs_lock:
        job = jobs[job_id]
        for key, value in changes.items():
            setattr(job, key, value)


def friendly_error(error: Exception) -> str:
    message = str(error).replace("\x1b[0;31m", "").replace("\x1b[0m", "")
    lowered = message.lower()
    if "timed out" in lowered or "timeout" in lowered:
        return (
            "The video page timed out. Open the URL in Chrome first to confirm it "
            "loads, then try again. Some sites block automated download tools."
        )
    if "nodename nor servname" in lowered or "temporary failure in name resolution" in lowered:
        return "DNS/network lookup failed. Check your internet connection or try again later."
    if "unsupported url" in lowered:
        return "yt-dlp does not support this page. Try a direct video file URL if the site provides one."
    if "forbidden" in lowered or "403" in lowered:
        return "The site refused the download request. It may require login, cookies, or browser access."
    return message


def request_json(
    url: str,
    data: dict[str, Any] | None = None,
    timeout: int = 90,
) -> dict[str, Any]:
    body = json.dumps(data).encode("utf-8") if data is not None else None
    request = Request(
        url,
        data=body,
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Origin": SAVETHEVIDEO_BASE_URL,
            "Referer": f"{SAVETHEVIDEO_BASE_URL}/home",
            "User-Agent": USER_AGENT,
        },
        method="POST" if data is not None else "GET",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        details = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {error.code}: {details}") from error


def savethevideo_task(
    payload: dict[str, Any],
    job_id: str,
    item_id: str,
    timeout: int = 240,
) -> dict[str, Any]:
    response = request_json(f"{SAVETHEVIDEO_BASE_URL}/tasks", payload)
    deadline = time.time() + timeout

    while response.get("state") in {"pending", "progress"} and response.get("href"):
        progress = response.get("progress") or {}
        progress_message = progress.get("status") or response.get("state")
        update_item(job_id, item_id, message=f"SaveTheVideo: {progress_message}")
        if time.time() > deadline:
            raise TimeoutError("SaveTheVideo task timed out")
        time.sleep(1.5)
        response = request_json(urljoin(SAVETHEVIDEO_BASE_URL, response["href"]))

    if response.get("state") == "failed":
        error = response.get("error") or {}
        raise RuntimeError(error.get("message") or "SaveTheVideo failed")

    if response.get("state") == "completed":
        return response

    if response.get("result"):
        return response

    raise RuntimeError("SaveTheVideo did not return a downloadable result")


def is_downloadable_url(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def collect_download_candidates(value: Any) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    if isinstance(value, dict):
        url = value.get("url") or value.get("link")
        protocol = value.get("protocol") or urlparse(str(url or "")).scheme
        if is_downloadable_url(url) and protocol in {"http", "https"}:
            candidates.append(value)
        for key in ("formats", "files", "entries", "result"):
            candidates.extend(collect_download_candidates(value.get(key)))
    elif isinstance(value, list):
        for item in value:
            candidates.extend(collect_download_candidates(item))
    return candidates


def score_candidate(candidate: dict[str, Any]) -> tuple[int, int, int]:
    ext = str(candidate.get("ext") or "").lower()
    height = int(candidate.get("height") or 0)
    filesize = int(candidate.get("filesize") or candidate.get("filesize_approx") or 0)
    preferred_ext = 1 if ext in {"mp4", "m4v", "webm", "mov"} else 0
    has_audio = 0 if candidate.get("acodec") == "none" else 1
    return (preferred_ext + has_audio, height, filesize)


def best_candidate(result: Any) -> dict[str, Any] | None:
    candidates = collect_download_candidates(result)
    if not candidates:
        return None
    return max(candidates, key=score_candidate)


def result_items(result: Any) -> list[dict[str, Any]]:
    if isinstance(result, list):
        return [item for item in result if isinstance(item, dict)]
    if isinstance(result, dict):
        return [result]
    return []


def download_url_to_file(
    job_id: str,
    item: DownloadItem,
    output_dir: Path,
    download_url: str,
    preferred_name: str | None = None,
) -> None:
    request = Request(
        download_url,
        headers={"User-Agent": USER_AGENT},
    )
    with urlopen(request, timeout=30) as response:
        total = int(response.headers.get("Content-Length") or 0)
        filename = safe_filename(preferred_name) if preferred_name else filename_from_response(download_url, response.headers)
        destination = output_dir / filename

        downloaded = 0
        with destination.open("wb") as file:
            while True:
                chunk = response.read(1024 * 256)
                if not chunk:
                    break
                file.write(chunk)
                downloaded += len(chunk)
                if total:
                    update_item(
                        job_id,
                        item.id,
                        progress=min(downloaded / total * 100, 99),
                        message=f"Downloaded {downloaded // 1024 // 1024} MB",
                    )

    update_item(
        job_id,
        item.id,
        status="done",
        progress=100,
        filename=str(destination),
        message="Finished",
        finished_at=time.time(),
    )


def download_direct_file(job_id: str, item: DownloadItem, output_dir: Path) -> None:
    download_url_to_file(job_id, item, output_dir, item.url)


def download_with_ytdlp(job_id: str, item: DownloadItem, output_dir: Path) -> None:
    if yt_dlp is None:
        raise RuntimeError(
            "yt-dlp is not installed. Run: pip install -r requirements.txt"
        )

    def progress_hook(data: dict[str, Any]) -> None:
        status = data.get("status")
        filename = data.get("filename") or data.get("tmpfilename")
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            downloaded = data.get("downloaded_bytes") or 0
            percent = min(downloaded / total * 100, 99) if total else 0
            speed = data.get("speed")
            speed_text = f" at {speed / 1024 / 1024:.1f} MB/s" if speed else ""
            update_item(
                job_id,
                item.id,
                progress=percent,
                filename=filename,
                message=f"Downloading{speed_text}",
            )
        elif status == "finished":
            update_item(
                job_id,
                item.id,
                progress=99,
                filename=filename,
                message="Processing file",
            )

    options = {
        "format": "best[ext=mp4]/best",
        "outtmpl": str(output_dir / "%(title).200B [%(id)s].%(ext)s"),
        "noplaylist": True,
        "restrictfilenames": True,
        "progress_hooks": [progress_hook],
        "http_headers": {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
        "socket_timeout": 90,
        "retries": 3,
        "fragment_retries": 3,
        "quiet": True,
        "no_warnings": True,
    }

    with yt_dlp.YoutubeDL(options) as downloader:
        info = downloader.extract_info(item.url, download=True)
        filename = downloader.prepare_filename(info)

    update_item(
        job_id,
        item.id,
        status="done",
        progress=100,
        filename=filename,
        message="Finished",
        finished_at=time.time(),
    )


def download_with_savethevideo(job_id: str, item: DownloadItem, output_dir: Path) -> None:
    update_item(
        job_id,
        item.id,
        status="running",
        progress=0,
        message="Asking SaveTheVideo for download options",
    )
    info_response = savethevideo_task(
        {"type": "info", "url": item.url},
        job_id,
        item.id,
    )
    result = info_response.get("result")
    candidate = best_candidate(result)
    if candidate:
        title = candidate.get("title")
        ext = candidate.get("ext")
        preferred_name = f"{title}.{ext}" if title and ext else None
        update_item(job_id, item.id, message="SaveTheVideo returned a direct file")
        download_url_to_file(job_id, item, output_dir, candidate.get("url") or candidate.get("link"), preferred_name)
        return

    items = result_items(result)
    if not items:
        raise RuntimeError("SaveTheVideo did not return download options")

    info = items[0]
    formats = info.get("formats") or []
    if not formats:
        raise RuntimeError("SaveTheVideo did not return a downloadable format")

    format_id = max(formats, key=score_candidate).get("format_id")
    if not format_id:
        raise RuntimeError("SaveTheVideo did not return a format id")

    update_item(job_id, item.id, message="Starting SaveTheVideo download task")
    download_response = savethevideo_task(
        {
            "type": "download",
            "url": info.get("webpage_url") or item.url,
            "format": format_id,
        },
        job_id,
        item.id,
    )
    candidate = best_candidate(download_response.get("result"))
    if not candidate:
        raise RuntimeError("SaveTheVideo download task did not return a file link")

    title = info.get("title")
    ext = candidate.get("ext")
    preferred_name = f"{title}.{ext}" if title and ext else None
    download_url_to_file(job_id, item, output_dir, candidate.get("url") or candidate.get("link"), preferred_name)


def process_job(job_id: str) -> None:
    with jobs_lock:
        job = jobs[job_id]
        items = list(job.items)
        output_dir = Path(job.output_dir)
        use_savethevideo_fallback = job.use_savethevideo_fallback

    output_dir.mkdir(parents=True, exist_ok=True)
    update_job(job_id, status="running")

    for item in items:
        update_item(
            job_id,
            item.id,
            status="running",
            progress=0,
            message="Starting",
            started_at=time.time(),
        )
        try:
            if is_direct_file_url(item.url):
                download_direct_file(job_id, item, output_dir)
            else:
                try:
                    download_with_ytdlp(job_id, item, output_dir)
                except Exception:
                    if not use_savethevideo_fallback:
                        raise
                    download_with_savethevideo(job_id, item, output_dir)
        except Exception as error:
            update_item(
                job_id,
                item.id,
                status="error",
                error=friendly_error(error),
                message="Failed",
                finished_at=time.time(),
            )

    with jobs_lock:
        job = jobs[job_id]
        item_statuses = [item.status for item in job.items]
    if item_statuses and all(status == "error" for status in item_statuses):
        final_status = "error"
    elif any(status == "error" for status in item_statuses):
        final_status = "partial"
    else:
        final_status = "done"
    update_job(job_id, status=final_status, finished_at=time.time())


def worker() -> None:
    while True:
        job_id = work_queue.get()
        try:
            process_job(job_id)
        finally:
            work_queue.task_done()


class AppHandler(SimpleHTTPRequestHandler):
    server_version = "VideoDownloadAgent/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/" or self.path.startswith("/?"):
            self.send_static_file(STATIC_DIR / "index.html")
            return

        if self.path.startswith("/static/"):
            relative = self.path.removeprefix("/static/").split("?", 1)[0]
            self.send_static_file(STATIC_DIR / relative)
            return

        if self.path == "/api/health":
            self.send_json(
                {
                    "ok": True,
                    "ytDlpInstalled": yt_dlp is not None,
                    "defaultDownloadDir": str(DEFAULT_DOWNLOAD_DIR),
                }
            )
            return

        match = re.fullmatch(r"/api/jobs/([a-f0-9-]+)", self.path)
        if match:
            job_id = match.group(1)
            with jobs_lock:
                job = jobs.get(job_id)
                payload = asdict(job) if job else None
            if not payload:
                self.send_error(HTTPStatus.NOT_FOUND, "Job not found")
                return
            self.send_json(payload)
            return

        self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_POST(self) -> None:
        if self.path != "/api/jobs":
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            return

        try:
            body = self.read_json()
            urls = parse_urls(body.get("urls"))
            if not urls:
                self.send_error(HTTPStatus.BAD_REQUEST, "Provide at least one valid URL")
                return

            output_dir = safe_output_dir(body.get("outputDir"))
            job_id = str(uuid.uuid4())
            job = DownloadJob(
                id=job_id,
                output_dir=str(output_dir),
                use_savethevideo_fallback=bool(body.get("useSaveTheVideoFallback")),
                items=[
                    DownloadItem(id=str(uuid.uuid4()), url=url)
                    for url in urls
                ],
            )
            with jobs_lock:
                jobs[job_id] = job
            work_queue.put(job_id)
            self.send_json(asdict(job), status=HTTPStatus.CREATED)
        except json.JSONDecodeError:
            self.send_error(HTTPStatus.BAD_REQUEST, "Invalid JSON")

    def read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(length).decode("utf-8")
        return json.loads(raw_body or "{}")

    def send_json(self, payload: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_static_file(self, path: Path) -> None:
        resolved = path.resolve()
        if not str(resolved).startswith(str(STATIC_DIR.resolve())):
            self.send_error(HTTPStatus.FORBIDDEN, "Forbidden")
            return
        if not resolved.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            return

        content_type = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
        data = resolved.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main() -> None:
    DEFAULT_DOWNLOAD_DIR.mkdir(exist_ok=True)
    threading.Thread(target=worker, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), AppHandler)
    print(f"Video Download Agent is running at http://{HOST}:{PORT}")
    print(f"Default download folder: {DEFAULT_DOWNLOAD_DIR}")
    server.serve_forever()


if __name__ == "__main__":
    main()
