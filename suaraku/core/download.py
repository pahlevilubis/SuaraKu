"""Download video/audio dari YouTube & ribuan situs lain memakai yt-dlp.

- yt-dlp.exe resmi (sudah membawa skrip pemecah tantangan YouTube / EJS) ikut terpasang
  di folder <app>\\downloader, lalu disalin ke %LOCALAPPDATA%\\SuaraKu\\bin supaya bisa
  diperbarui sendiri (yt-dlp -U) tanpa hak admin.
- deno.exe (runtime JavaScript yang dibutuhkan yt-dlp untuk YouTube) ikut terpasang juga.
- FFmpeg SuaraKu dipakai untuk menggabung video+audio dan mengubah ke MP3.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from . import tools

EXE = ".exe" if tools.IS_WINDOWS else ""

KINDS = {
    # key: (label, audio?)
    "mp3": ("Audio MP3", True),
    "m4a": ("Audio M4A (lebih cepat, kualitas asli)", True),
    "v1080": ("Video MP4 1080p (H.264, paling kompatibel)", False),
    "v720": ("Video MP4 720p (pas untuk WA / LinkedIn)", False),
    "v480": ("Video MP4 480p (hemat kuota)", False),
    "vbest": ("Video kualitas tertinggi (bisa 4K, file besar)", False),
}


class DownloadError(RuntimeError):
    pass


class DownloadCancelled(RuntimeError):
    pass


# ---------------------------------------------------------------- lokasi program

def _bundled_dir() -> Path:
    return tools.app_dir() / "downloader"


def user_bin_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    d = Path(base) / "SuaraKu" / "bin"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _version_of(exe: str) -> str:
    try:
        r = tools.run([exe, "--version"], timeout=60)
        return r.stdout.strip().splitlines()[0] if r.returncode == 0 and r.stdout.strip() else ""
    except Exception:
        return ""


_path_lock = threading.Lock()
_cached_path: str | None = None


def ytdlp_path() -> str:
    """Path yt-dlp yang dipakai (salinan milik user, bisa di-update)."""
    global _cached_path
    override = os.environ.get("SUARAKU_YTDLP")
    if override and Path(override).exists():
        return override
    with _path_lock:
        if _cached_path and Path(_cached_path).exists():
            return _cached_path
        bundled = _bundled_dir() / f"yt-dlp{EXE}"
        user = user_bin_dir() / f"yt-dlp{EXE}"
        if bundled.exists():
            if not user.exists() or _version_of(str(bundled)) > _version_of(str(user)):
                try:
                    shutil.copy2(bundled, user)
                except OSError:
                    _cached_path = str(bundled)
                    return _cached_path
        if user.exists():
            _cached_path = str(user)
            return _cached_path
        found = shutil.which("yt-dlp")
        if found:
            _cached_path = found
            return found
    raise DownloadError("Mesin download (yt-dlp) tidak ditemukan. Coba install ulang SuaraKu.")


def deno_path() -> str | None:
    override = os.environ.get("SUARAKU_DENO")
    if override and Path(override).exists():
        return override
    cand = _bundled_dir() / f"deno{EXE}"
    if cand.exists():
        return str(cand)
    return shutil.which("deno")


def version() -> str:
    return _version_of(ytdlp_path())


def _env() -> dict:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def base_args() -> list[str]:
    args = [ytdlp_path(), "--ignore-config", "--color", "never", "--no-warnings",
            "--ffmpeg-location", str(Path(tools.ffmpeg_path()).parent)]
    deno = deno_path()
    if deno:
        args += ["--js-runtimes", f"deno:{deno}"]
    return args


def _run_json(extra: list[str], timeout: float = 120) -> dict:
    res = subprocess.run(
        [*base_args(), "-J", "--flat-playlist", *extra],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=tools.NO_WINDOW, env=_env(), timeout=timeout, stdin=subprocess.DEVNULL,
    )
    if res.returncode != 0 or not res.stdout.strip():
        raise DownloadError(friendly_error(res.stderr or res.stdout))
    try:
        return json.loads(res.stdout)
    except ValueError as exc:
        raise DownloadError("Info video tidak bisa dibaca.") from exc


# ---------------------------------------------------------------- info & cari

@dataclass
class Entry:
    url: str
    title: str = ""
    channel: str = ""
    duration: float = 0.0
    thumbnail: str = ""
    id: str = ""


@dataclass
class Info:
    url: str
    title: str = ""
    channel: str = ""
    duration: float = 0.0
    thumbnail: str = ""
    site: str = ""
    is_playlist: bool = False
    is_live: bool = False
    entries: list[Entry] = field(default_factory=list)
    playlist_title: str = ""
    is_mix: bool = False        # Mix/radio otomatis YouTube (list=RD…): berulang & hampir tak berujung
    video_id: str = ""          # link menunjuk satu lagu di dalam playlist/Mix


def url_ids(url: str) -> tuple[str, str]:
    """(id video, id playlist) dari link YouTube. Kosong kalau tidak ada."""
    from urllib.parse import parse_qs, urlparse
    try:
        u = urlparse(url.strip())
    except ValueError:
        return "", ""
    q = parse_qs(u.query)
    vid = (q.get("v") or [""])[0]
    host = (u.hostname or "").lower()
    if not vid and host.endswith("youtu.be"):
        vid = u.path.strip("/").split("/")[0]
    if not vid and "/shorts/" in u.path:
        vid = u.path.split("/shorts/", 1)[1].split("/")[0]
    return vid, (q.get("list") or [""])[0]


def is_mix_id(list_id: str) -> bool:
    """Mix YouTube diawali 'RD' (kecuali RDCLAK… = album YouTube Music yang isinya tetap)."""
    return bool(list_id) and list_id.startswith("RD") and not list_id.startswith("RDCLAK")


def _thumb(d: dict) -> str:
    """Pilih gambar sampul ukuran sedang, utamakan JPG/PNG (WebP belum tentu bisa ditampilkan)."""
    thumbs = [t for t in (d.get("thumbnails") or []) if t.get("url")]
    jpg = [t for t in thumbs if re.search(r"\.(jpe?g|png)(\?|$)", t["url"], re.I)]
    pool = jpg or thumbs
    if pool:
        pool.sort(key=lambda t: ((t.get("width") or 0) * (t.get("height") or 0), t.get("preference") or 0))
        mid = [t for t in pool if 200 <= (t.get("width") or 0) <= 700]
        return str((mid or pool)[-1]["url"])
    return str(d.get("thumbnail") or "")


def fetch_bytes(url: str, limit: int = 5_000_000, timeout: float = 20) -> bytes:
    import ssl
    import urllib.request
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except Exception:
        ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 SuaraKu"})
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.read(limit)


def _entry(d: dict) -> Entry:
    url = d.get("webpage_url") or d.get("url") or ""
    if url and not url.startswith("http") and d.get("ie_key") == "Youtube":
        url = f"https://www.youtube.com/watch?v={url}"
    return Entry(url=url, title=d.get("title") or "", channel=d.get("channel") or d.get("uploader") or "",
                 duration=float(d.get("duration") or 0), thumbnail=_thumb(d), id=str(d.get("id") or ""))


def fetch_info(url: str) -> Info:
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        raise DownloadError("Itu bukan link. Tempel link yang diawali https://")
    d = _run_json([url])
    info = Info(url=url, title=d.get("title") or "", site=d.get("extractor_key") or "",
                channel=d.get("channel") or d.get("uploader") or "",
                duration=float(d.get("duration") or 0), thumbnail=_thumb(d),
                is_live=bool(d.get("is_live")))
    if d.get("_type") == "playlist":
        info.is_playlist = True
        info.entries = [_entry(e) for e in (d.get("entries") or []) if e]
        info.playlist_title = info.title
        vid, list_id = url_ids(url)
        info.is_mix = is_mix_id(str(d.get("id") or list_id))
        if vid:
            # Link satu lagu yang kebetulan dibuka dari playlist/Mix: tampilkan lagunya.
            info.video_id = vid
            hit = next((e for e in info.entries if e.id == vid), None)
            if hit:
                info.title, info.channel = hit.title or info.title, hit.channel or info.channel
                info.duration, info.thumbnail = hit.duration, hit.thumbnail or info.thumbnail
        if not info.thumbnail and info.entries:
            info.thumbnail = info.entries[0].thumbnail
    return info


def search(query: str, n: int = 12) -> list[Entry]:
    query = query.strip()
    if not query:
        return []
    d = _run_json([f"ytsearch{int(n)}:{query}"])
    return [_entry(e) for e in (d.get("entries") or []) if e]


# ---------------------------------------------------------------- download

@dataclass
class Request:
    url: str
    kind: str = "mp3"
    folder: str = ""
    mp3_quality: int = 320
    start: float | None = None
    end: float | None = None
    playlist: bool = False
    embed: bool = True
    title: str = ""            # untuk tampilan antrean
    max_items: int = 0         # batasi jumlah lagu dari playlist/Mix (0 = semua)
    mix: bool = False          # Mix: nama file tanpa nomor urut (nomor Mix tidak bermakna)
    archive: str = ""          # file catatan ID yang sudah diunduh → lagu dobel dilewati


def _fmt_sec(s: float) -> str:
    s = max(0.0, s)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{sec:06.3f}"


PROGRESS_TAG = "[SK]"
STAGE_TAG = "[SKPP]"
FILE_TAG = "[SKFILE]"


def build_args(r: Request) -> list[str]:
    if r.kind not in KINDS:
        raise DownloadError(f"Jenis download tidak dikenal: {r.kind}")
    folder = Path(r.folder or ".")
    name = "%(title).120B [%(id)s].%(ext)s"
    if not r.playlist:
        out = folder / name
    elif r.mix:
        out = folder / "%(playlist_title).80B" / name
    else:
        out = folder / "%(playlist_title).80B" / f"%(playlist_index)03d - {name}"
    args = [*base_args(), "--newline", "--progress", "--no-mtime", "--windows-filenames",
            "--progress-template",
            f"download:{PROGRESS_TAG} %(progress.downloaded_bytes)s %(progress.total_bytes)s "
            f"%(progress.total_bytes_estimate)s %(progress.speed)s %(progress.eta)s",
            "--progress-template", f"postprocess:{STAGE_TAG} %(progress.postprocessor)s",
            "--print", f"after_move:{FILE_TAG}%(filepath)s",
            "-o", str(out),
            "--yes-playlist" if r.playlist else "--no-playlist"]
    if r.playlist:
        if r.archive:
            args += ["--download-archive", r.archive]
        if r.max_items and r.max_items > 0:
            args += ["--playlist-items", f"1:{int(r.max_items)}"]
    audio = KINDS[r.kind][1]
    if r.kind == "mp3":
        args += ["-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", f"{r.mp3_quality}K"]
    elif r.kind == "m4a":
        args += ["-f", "ba[ext=m4a]/ba/b", "-x", "--audio-format", "m4a"]
    else:
        args += ["-f", "bv*+ba/b", "--merge-output-format", "mp4"]
        height = {"v1080": 1080, "v720": 720, "v480": 480}.get(r.kind)
        if height:
            args += ["-S", f"res:{height},vcodec:h264,acodec:m4a"]
    if r.start is not None or r.end is not None:
        a = r.start or 0.0
        b = _fmt_sec(r.end) if r.end else "inf"
        args += ["--download-sections", f"*{_fmt_sec(a)}-{b}"]
        if not audio:
            args += ["--force-keyframes-at-cuts"]
    if r.embed:
        # JPG: bisa disisipkan ke MP3, M4A & MP4 (WebP sering gagal dan tertinggal sebagai file)
        args += ["--embed-metadata", "--embed-thumbnail", "--convert-thumbnails", "jpg"]
    args.append(r.url)
    return args


_ERRORS = [
    (r"sign in to confirm|not a bot", "YouTube meminta verifikasi “bukan robot” untuk koneksi ini. "
     "Coba lagi nanti, ganti jaringan (mis. tethering HP), atau klik Perbarui mesin download."),
    (r"requested format is not available", "Format yang dipilih tidak tersedia untuk video ini. "
     "Coba pilihan lain (mis. Video 720p atau Audio MP3)."),
    (r"private video", "Video ini privat, tidak bisa diunduh."),
    (r"age[- ]restricted|confirm your age|inappropriate for some users", "Video ini dibatasi umur dan "
     "butuh login, jadi tidak bisa diunduh dari sini."),
    (r"members[- ]only|join this channel", "Video ini khusus member channel."),
    (r"video unavailable|has been removed|not available", "Video tidak tersedia (dihapus, diblokir di "
     "negaramu, atau link salah)."),
    (r"unsupported url", "Situs/link ini tidak didukung."),
    (r"http error 403|forbidden", "Ditolak server (403). Biasanya cukup klik Perbarui mesin download, "
     "lalu coba lagi."),
    (r"http error 429|too many requests", "Terlalu banyak permintaan. Tunggu beberapa menit."),
    (r"getaddrinfo|name or service|timed out|connection|network is unreachable",
     "Tidak bisa terhubung. Pastikan laptop tersambung ke internet."),
    (r"live event|is live|premieres in", "Siaran live/premiere belum bisa diunduh sampai selesai."),
    (r"no space left|errno 28", "Ruang disk penuh."),
]


def friendly_error(text: str) -> str:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    errs = [ln for ln in lines if ln.startswith("ERROR")] or lines[-3:]
    raw = "\n".join(errs[-3:]) or "yt-dlp berhenti tanpa pesan."
    low = raw.lower()
    for pat, msg in _ERRORS:
        if re.search(pat, low):
            return f"{msg}\n\nDetail: {raw}"
    return f"Download gagal.\n\nDetail: {raw}"


@dataclass
class Progress:
    fraction: float = 0.0       # 0..1, -1 kalau ukuran tidak diketahui
    downloaded: int = 0
    speed: float = 0.0          # byte/detik
    eta: int = -1
    phase: int = 1              # naik saat file berikutnya mulai (video lalu audio, playlist)
    stage: str = "download"     # download / proses


def _num(s: str) -> float | None:
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def parse_progress(line: str, prev: Progress | None = None) -> Progress | None:
    if not line.startswith(PROGRESS_TAG):
        return None
    parts = line[len(PROGRESS_TAG):].split()
    if len(parts) < 5:
        return None
    done, total, est, speed, eta = (_num(p) for p in parts[:5])
    total = total or est
    p = Progress(phase=prev.phase if prev else 1)
    p.downloaded = int(done or 0)
    p.fraction = min(1.0, (done or 0) / total) if total else -1.0
    p.speed = speed or 0.0
    p.eta = int(eta) if eta is not None else -1
    if prev and prev.fraction >= 0 and p.fraction >= 0 and p.fraction + 0.3 < prev.fraction:
        p.phase = prev.phase + 1
    return p


class Downloader:
    """Menjalankan satu yt-dlp. Bisa dibatalkan dari thread lain."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._cancel = threading.Event()
        self.skipped = 0          # jumlah lagu yang gagal/dilewati (mis. tidak tersedia)

    def cancel(self) -> None:
        self._cancel.set()
        p = self._proc
        if p and p.poll() is None:
            try:
                if tools.IS_WINDOWS:
                    # matikan juga ffmpeg/deno yang dijalankan yt-dlp
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                                   capture_output=True, creationflags=tools.NO_WINDOW)
                else:
                    p.terminate()
            except OSError:
                pass

    def run(self, r: Request, on_progress: Callable[[Progress], None] | None = None,
            on_stage: Callable[[str], None] | None = None,
            on_file: Callable[[str], None] | None = None) -> list[str]:
        if self._cancel.is_set():
            raise DownloadCancelled()
        folder = Path(r.folder)
        folder.mkdir(parents=True, exist_ok=True)
        before = _scan(folder)
        archive = None
        if r.playlist and not r.archive:
            import tempfile
            fd, archive = tempfile.mkstemp(prefix="SuaraKu-arsip-", suffix=".txt")
            os.close(fd)
            r = replace(r, archive=archive)
        files: list[str] = []
        self.skipped = 0
        try:
            files = self._run(r, on_progress, on_stage, on_file)
            return files
        finally:
            _remove_junk(folder, before, files)
            if archive:
                try:
                    os.remove(archive)
                except OSError:
                    pass

    def _run(self, r: Request, on_progress, on_stage, on_file) -> list[str]:
        self._proc = subprocess.Popen(
            build_args(r), stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", creationflags=tools.NO_WINDOW, env=_env(),
        )
        err: list[str] = []

        def read_err() -> None:
            assert self._proc and self._proc.stderr
            for ln in self._proc.stderr:
                ln = ln.rstrip()
                if ln.startswith(STAGE_TAG):   # progres pemrosesan ditulis yt-dlp ke stderr
                    name = ln[len(STAGE_TAG):].strip()
                    if on_stage and name and name != "MoveFiles":
                        on_stage(name)
                    continue
                if ln.startswith("ERROR"):
                    self.skipped += 1
                err.append(ln)
                del err[:-60]

        t = threading.Thread(target=read_err, daemon=True)
        t.start()
        files: list[str] = []
        prev: Progress | None = None
        assert self._proc.stdout
        for line in self._proc.stdout:
            line = line.rstrip("\r\n")
            if line.startswith(FILE_TAG):
                f = line[len(FILE_TAG):].strip()
                files.append(f)
                prev = None
                if on_file:
                    on_file(f)
                continue
            if line.startswith(STAGE_TAG):
                if on_stage:
                    on_stage(line[len(STAGE_TAG):].strip() or "proses")
                continue
            p = parse_progress(line, prev)
            if p:
                prev = p
                if on_progress:
                    on_progress(p)
        code = self._proc.wait()
        t.join(timeout=3)
        if self._cancel.is_set():
            raise DownloadCancelled()
        files = list(dict.fromkeys(f for f in files if f and os.path.exists(f)))
        if code != 0 and not files:
            raise DownloadError(friendly_error("\n".join(err)))
        if not files:
            raise DownloadError("Download selesai tapi file hasilnya tidak ditemukan.\n\n"
                                + "\n".join(err[-3:]))
        return files


# ---------------------------------------------------------------- kebersihan folder

MEDIA_EXT = {".mp3", ".m4a", ".mp4", ".webm", ".mkv", ".opus", ".ogg", ".wav", ".flac", ".aac", ".mov"}
IMAGE_EXT = {".webp", ".jpg", ".jpeg", ".png"}
TEMP_EXT = {".part", ".ytdl", ".temp", ".tmp"}
_ID_RE = re.compile(r"\[([A-Za-z0-9_-]{6,20})\]$")


def _scan(folder: Path, depth: int = 2) -> set[str]:
    out: set[str] = set()
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return out
    for e in entries:
        try:
            if e.is_file():
                out.add(e.path)
            elif depth > 1 and e.is_dir():
                out |= _scan(Path(e.path), depth - 1)
        except OSError:
            continue
    return out


def _is_temp(path: str) -> bool:
    low = os.path.basename(path).lower()
    return (Path(low).suffix in TEMP_EXT or ".part-frag" in low or ".temp." in low
            or low.endswith(".part.webp") or low.endswith(".part.jpg"))


def _remove_junk(folder: Path, before: set[str], keep: list[str]) -> None:
    """Hapus sisa cover/potongan sementara yang MUNCUL selama download ini saja."""
    keep_set = set(keep)
    for f in _scan(folder) - before:
        if f in keep_set:
            continue
        if Path(f).suffix.lower() in IMAGE_EXT or _is_temp(f):
            try:
                os.remove(f)
            except OSError:
                pass


@dataclass
class Clutter:
    path: str
    reason: str          # "duplikat" / "sisa cover" / "sisa unduhan"
    size: int = 0
    keep: str = ""       # untuk duplikat: file yang dipertahankan


def find_clutter(folder: str, depth: int = 2) -> list[Clutter]:
    """Cari file yang aman dibuang di folder download SuaraKu:
    - lagu/video yang sama (ID sama di nama file, format sama) lebih dari sekali → sisakan satu
    - gambar cover yang tertinggal di samping lagunya (… [ID].webp/.jpg)
    - potongan unduhan yang tidak selesai (.part, .ytdl)
    """
    files = sorted(_scan(Path(folder), depth))
    out: list[Clutter] = []
    groups: dict[tuple[str, str, str], list[str]] = {}
    for f in files:
        p = Path(f)
        ext = p.suffix.lower()
        if _is_temp(f):
            out.append(Clutter(f, "sisa unduhan", _size(f)))
            continue
        m = _ID_RE.search(p.stem)
        if ext in MEDIA_EXT:
            if m:
                groups.setdefault((str(p.parent), m.group(1), ext), []).append(f)
    for f in files:
        p = Path(f)
        if p.suffix.lower() in IMAGE_EXT and _ID_RE.search(p.stem):
            out.append(Clutter(f, "sisa cover", _size(f)))
    for (_dir, _vid, _ext), paths in groups.items():
        if len(paths) < 2:
            continue
        # pertahankan yang paling besar (paling lengkap), lalu yang nomornya paling kecil
        best = sorted(paths, key=lambda x: (-_size(x), os.path.basename(x)))[0]
        for f in paths:
            if f != best:
                out.append(Clutter(f, "duplikat", _size(f), keep=best))
    return out


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def update() -> str:
    """Perbarui yt-dlp milik user. Kembalikan pesan untuk ditampilkan."""
    exe = ytdlp_path()
    before = _version_of(exe)
    res = tools.run([exe, "-U"], timeout=300)
    after = _version_of(exe)
    out = (res.stdout + "\n" + res.stderr).strip()
    if after and after != before:
        return f"Mesin download diperbarui: {before} → {after}"
    if "up to date" in out.lower() or "up-to-date" in out.lower():
        return f"Mesin download sudah versi terbaru ({after or before})."
    raise DownloadError("Gagal memperbarui mesin download.\n\n" + out[-600:])
