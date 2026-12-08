"""Menu Download: ambil video/audio dari YouTube, TikTok, Instagram, Facebook, X, SoundCloud, dll."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QFile, Qt, QThread, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from ..core import download, tools
from . import common
from .common import FuncThread, card, hint, page_header, row

ROLE_URL = int(Qt.ItemDataRole.UserRole)
ROLE_ENTRY = ROLE_URL + 1


def _size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _dur(sec: float) -> str:
    return tools.fmt_time(sec) if sec else ""


def move_to_trash(paths: list[str]) -> tuple[int, list[str]]:
    """Pindahkan ke Recycle Bin (masih bisa dikembalikan). Kembalikan (jumlah berhasil, gagal)."""
    ok, bad = 0, []
    for p in paths:
        try:
            res = QFile.moveToTrash(p)
            moved = res[0] if isinstance(res, tuple) else bool(res)
        except Exception:
            moved = False
        if moved:
            ok += 1
        else:
            bad.append(p)
    return ok, bad


class TidyDialog(QDialog):
    """Pratinjau file yang akan dipindah ke Recycle Bin."""

    def __init__(self, folder: str, items: list, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Rapikan folder")
        self.resize(760, 520)
        lay = QVBoxLayout(self)
        dup = [c for c in items if c.reason == "duplikat"]
        cover = [c for c in items if c.reason == "sisa cover"]
        temp = [c for c in items if c.reason == "sisa unduhan"]
        total = sum(c.size for c in items)
        parts = []
        if dup:
            parts.append(f"{len(dup)} lagu/video dobel")
        if cover:
            parts.append(f"{len(cover)} gambar cover sisa")
        if temp:
            parts.append(f"{len(temp)} potongan unduhan yang tidak selesai")
        head = QLabel(f"Di <b>{folder}</b> ditemukan {', '.join(parts)} — total {_size(total)}.<br>"
                      "Semua dipindah ke <b>Recycle Bin</b>, jadi masih bisa dikembalikan. "
                      "Untuk yang dobel, satu file tetap disimpan.")
        head.setWordWrap(True)
        lay.addWidget(head)
        lst = QListWidget()
        lst.setObjectName("Files")
        for c in items:
            extra = f"   (yang disimpan: {Path(c.keep).name})" if c.keep else ""
            lst.addItem(f"[{c.reason}]  {Path(c.path).name}{extra}")
        lay.addWidget(lst, 1)
        bb = QDialogButtonBox()
        go = bb.addButton("Pindahkan ke Recycle Bin", QDialogButtonBox.ButtonRole.AcceptRole)
        go.setObjectName("Primary")
        bb.addButton("Batal", QDialogButtonBox.ButtonRole.RejectRole)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


class DownloadThread(QThread):
    progress = Signal(object)    # download.Progress
    stage = Signal(str)
    file_done = Signal(str)
    done = Signal(list)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, req: download.Request, parent=None):
        super().__init__(parent)
        self.req = req
        self.dl = download.Downloader()

    def run(self) -> None:
        try:
            self.done.emit(self.dl.run(self.req, self.progress.emit, self.stage.emit,
                                       self.file_done.emit))
        except download.DownloadCancelled:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))

    def cancel(self) -> None:
        self.dl.cancel()


class DownloadPage(QWidget):
    to_cut = Signal(str)
    to_effect = Signal(str)
    to_merge_video = Signal(str)
    to_merge_music = Signal(str)
    to_transcribe = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.info: download.Info | None = None
        self.queue: list[tuple[download.Request, QListWidgetItem]] = []
        self.thread: DownloadThread | None = None
        self.current_item: QListWidgetItem | None = None
        self.last_files: list[str] = []
        self._busy_info = False
        self._version_loaded = False

        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 24)
        lay.setSpacing(14)
        lay.addWidget(page_header(
            "Download",
            "Ambil video atau lagu dari YouTube, TikTok, Instagram, Facebook, X, SoundCloud, dan "
            "ribuan situs lain — jadi MP3 atau MP4 — lalu langsung edit di SuaraKu."))

        # 1. link / cari
        c1, l1 = card("1. Tempel link atau cari")
        self.url = QLineEdit()
        self.url.setPlaceholderText("Tempel link video/lagu di sini (https://…)")
        self.url.returnPressed.connect(self._check)
        paste = QPushButton("Tempel")
        paste.clicked.connect(self._paste)
        self.check_btn = QPushButton("Cek")
        self.check_btn.setObjectName("Primary")
        self.check_btn.clicked.connect(self._check)
        l1.addLayout(row(self.url, paste, self.check_btn))
        self.query = QLineEdit()
        self.query.setPlaceholderText("…atau cari di YouTube, mis. “musik latar santai tanpa hak cipta”")
        self.query.returnPressed.connect(self._search)
        self.search_btn = QPushButton("Cari")
        self.search_btn.clicked.connect(self._search)
        l1.addLayout(row(self.query, self.search_btn))
        self.results = QListWidget()
        self.results.setObjectName("Files")
        self.results.setMinimumHeight(220)
        self.results.itemClicked.connect(self._pick_result)
        self.results.itemDoubleClicked.connect(lambda _it: self._add())
        self.results.hide()
        l1.addWidget(self.results)
        self.l1_status = QLabel("")
        self.l1_status.setObjectName("Hint")
        self.l1_status.setWordWrap(True)
        l1.addWidget(self.l1_status)
        lay.addWidget(c1)

        # 2. info
        c2, l2 = card("2. Video")
        self.thumb = QLabel()
        self.thumb.setFixedSize(240, 135)
        self.thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb.setStyleSheet("background:#0e0f12; border-radius:8px; color:#6c727c;")
        self.thumb.setText("—")
        self.title = QLabel("Belum ada video. Tempel link lalu klik Cek, atau cari dulu.")
        self.title.setObjectName("CardTitle")
        self.title.setWordWrap(True)
        self.meta = QLabel("")
        self.meta.setObjectName("Info")
        self.meta.setWordWrap(True)
        self.playlist = QCheckBox("Download semua video di playlist")
        self.playlist.hide()
        self.limit = QComboBox()
        for n, label in [(10, "10 lagu pertama"), (25, "25 lagu pertama"), (50, "50 lagu pertama"),
                         (100, "100 lagu pertama"), (0, "Semua")]:
            self.limit.addItem(label, n)
        self.limit.hide()
        self.pl_note = QLabel("")
        self.pl_note.setObjectName("Hint")
        self.pl_note.setWordWrap(True)
        self.pl_note.hide()
        self.playlist.toggled.connect(self._pl_toggled)
        text_col = QVBoxLayout()
        text_col.addWidget(self.title)
        text_col.addWidget(self.meta)
        text_col.addLayout(row(self.playlist, self.limit, None))
        text_col.addWidget(self.pl_note)
        text_col.addStretch(1)
        l2.addLayout(row(self.thumb, text_col))
        lay.addWidget(c2)

        # 3. format
        c3, l3 = card("3. Mau jadi apa?")
        self.kind = QComboBox()
        for key, (label, _audio) in download.KINDS.items():
            self.kind.addItem(label, key)
        self.quality = QComboBox()
        for q in (320, 256, 192, 128):
            self.quality.addItem(f"{q} kbps", q)
        self.q_lbl = QLabel("Kualitas")
        self.kind.currentIndexChanged.connect(self._kind_changed)
        l3.addLayout(row(QLabel("Format"), self.kind, self.q_lbl, self.quality, None))
        self.start = QLineEdit()
        self.start.setPlaceholderText("dari awal")
        self.end = QLineEdit()
        self.end.setPlaceholderText("sampai habis")
        for w in (self.start, self.end):
            w.setMaximumWidth(130)
        l3.addLayout(row(QLabel("Ambil bagian saja (opsional):  mulai"), self.start, QLabel("selesai"),
                         self.end, None))
        self.embed = QCheckBox("Sisipkan judul, nama channel && cover ke file")
        self.embed.setChecked(True)
        l3.addWidget(self.embed)
        self.folder_lbl = QLabel("")
        self.folder_lbl.setObjectName("Info")
        change = QPushButton("Ganti folder…")
        change.clicked.connect(self._change_folder)
        l3.addLayout(row(QLabel("Simpan di"), self.folder_lbl, None, change))
        self.add_btn = QPushButton("⬇  Download")
        self.add_btn.setObjectName("Primary")
        self.add_btn.setMinimumHeight(44)
        self.add_btn.clicked.connect(self._add)
        l3.addLayout(row(self.add_btn, None))
        lay.addWidget(c3)

        # 4. antrean
        c4, l4 = card("4. Antrean & hasil")
        self.qlist = QListWidget()
        self.qlist.setObjectName("Files")
        self.qlist.setMinimumHeight(110)
        l4.addWidget(self.qlist)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.hide()
        self.status = QLabel("")
        self.status.setObjectName("Hint")
        self.status.setWordWrap(True)
        self.cancel_btn = QPushButton("Batal")
        self.cancel_btn.hide()
        self.cancel_btn.clicked.connect(self._cancel)
        l4.addWidget(self.bar)
        l4.addLayout(row(self.status, None, self.cancel_btn))
        self.b_tidy = QPushButton("🧹 Rapikan folder…")
        self.b_tidy.setToolTip("Cari lagu dobel & file sisa (cover .webp, unduhan setengah jadi), "
                               "lalu pindahkan ke Recycle Bin.")
        self.b_tidy.clicked.connect(self._tidy)
        self.b_open = QPushButton("Buka folder")
        self.b_open.clicked.connect(lambda: common.show_in_folder(self.last_files[-1] if self.last_files else ""))
        self.b_cut = QPushButton("Potong →")
        self.b_cut.clicked.connect(lambda: self._send(self.to_cut))
        self.b_fx = QPushButton("Efek Suara →")
        self.b_fx.clicked.connect(lambda: self._send(self.to_effect))
        self.b_merge = QPushButton("Gabung Video →")
        self.b_merge.clicked.connect(self._to_merge)
        self.b_text = QPushButton("Suara → Teks →")
        self.b_text.clicked.connect(lambda: self._send(self.to_transcribe))
        self.actions = [self.b_open, self.b_cut, self.b_fx, self.b_merge, self.b_text]
        for b in self.actions:
            b.setEnabled(False)
        l4.addLayout(row(self.b_open, self.b_tidy, None, self.b_cut, self.b_fx, self.b_merge,
                         self.b_text))
        lay.addWidget(c4)

        # mesin
        c5, l5 = card("Mesin download")
        self.ver_lbl = QLabel("…")
        self.ver_lbl.setObjectName("Info")
        self.upd_btn = QPushButton("Perbarui mesin download")
        self.upd_btn.setToolTip("YouTube sering berubah. Kalau download mulai gagal, klik ini dulu.")
        self.upd_btn.clicked.connect(self._update)
        l5.addLayout(row(self.ver_lbl, None, self.upd_btn))
        l5.addWidget(hint(
            "Untuk dipakai sendiri. Download hanya video milikmu sendiri, yang bebas hak cipta "
            "(Creative Commons / “no copyright”), atau yang kamu punya izin. Lagu atau video orang "
            "lain jangan diunggah ulang ke LinkedIn/WA — bisa dihapus atau kena klaim hak cipta. "
            "Video privat, khusus member, dan yang dibatasi umur tidak bisa diunduh."))
        lay.addWidget(c5)
        lay.addStretch(1)

        self.folder = str(common.settings().value("dl_folder", "") or "") or common.work_dir("Download")
        self.folder_lbl.setText(self.folder)
        common.bind_setting(self.kind, "dl_kind", "mp3")
        common.bind_setting(self.quality, "dl_quality", 320)
        common.bind_setting(self.embed, "dl_embed", True)
        self._kind_changed()

    # ------------------------------------------------------------ tampilan
    def showEvent(self, e):  # noqa: N802
        super().showEvent(e)
        if not self._version_loaded:
            self._version_loaded = True
            self._load_version()
        clip = (QApplication.clipboard().text() or "").strip()
        if not self.url.text().strip() and clip.lower().startswith(("http://", "https://")) \
                and "\n" not in clip and len(clip) < 500:
            self.url.setText(clip)
            self.l1_status.setText("Link dari clipboard sudah ditempel — klik Cek.")

    def _load_version(self) -> None:
        t = FuncThread(download.version, parent=self)
        t.done.connect(lambda v: self.ver_lbl.setText(
            f"yt-dlp {v or '?'} · Deno {'ada' if download.deno_path() else 'tidak ada (YouTube bisa terbatas)'}"))
        t.failed.connect(lambda m: self.ver_lbl.setText(m))
        t.finished.connect(t.deleteLater)
        t.start()

    def _kind_changed(self, *_a) -> None:
        mp3 = self.kind.currentData() == "mp3"
        self.quality.setVisible(mp3)
        self.q_lbl.setVisible(mp3)

    def _change_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Simpan download di", self.folder)
        if d:
            self.folder = d
            self.folder_lbl.setText(d)
            common.settings().setValue("dl_folder", d)

    def _paste(self) -> None:
        self.url.setText((QApplication.clipboard().text() or "").strip())
        self._check()

    # ------------------------------------------------------------ info & cari
    def _run_bg(self, fn, *args, on_done, label: str, button: QPushButton) -> None:
        if self._busy_info:
            return
        self._busy_info = True
        button.setEnabled(False)
        self.l1_status.setText(label)
        t = FuncThread(fn, *args, parent=self)
        t.done.connect(on_done)
        t.failed.connect(lambda m: (self.l1_status.setText("Gagal."), common.error_box(self, m, "Download")))

        def fin() -> None:
            self._busy_info = False
            button.setEnabled(True)
            t.deleteLater()

        t.finished.connect(fin)
        t.start()

    def _check(self) -> None:
        url = self.url.text().strip()
        if not url:
            self.url.setFocus()
            return
        self._run_bg(download.fetch_info, url, on_done=self._show_info,
                     label="Membaca info video…", button=self.check_btn)

    def _show_info(self, info: download.Info) -> None:
        self.info = info
        self.l1_status.setText("")
        self.title.setText(info.title or info.url)
        bits = [b for b in (info.channel, _dur(info.duration), info.site) if b]
        if info.is_live:
            bits.append("LIVE (belum bisa diunduh)")
        self.meta.setText(" · ".join(bits))
        pl = info.is_playlist
        self.playlist.setVisible(pl)
        self.pl_note.setVisible(pl)
        if pl:
            n = len(info.entries)
            what = "Mix" if info.is_mix else "playlist"
            name = f"“{info.playlist_title}”" if info.playlist_title else "ini"
            if info.video_id:
                # Link satu lagu yang dibuka dari playlist/Mix → default: lagu itu saja.
                self.playlist.setText(f"Download juga lagu lain di {what} ini")
                checked = False
                note = (f"Lagu ini dibuka dari {what} {name} ({n} lagu). Yang diunduh cuma lagu ini, "
                        "kecuali kamu centang di atas.")
            else:
                self.playlist.setText(f"Download isi {what} ini ({n} lagu)")
                checked = not info.is_mix
                note = f"{what.capitalize()} {name}."
            if info.is_mix:
                note += (" Mix adalah radio otomatis YouTube, bukan playlist: isinya bisa ratusan dan "
                         "lagunya berulang. Kalau dicentang, lagu yang sama tetap diunduh sekali saja.")
            self.limit.setCurrentIndex(max(0, self.limit.findData(25 if info.is_mix else 0)))
            self.pl_note.setText(note)
            self.playlist.setChecked(checked)
        self._pl_toggled(self.playlist.isChecked())
        self._load_thumb(info.thumbnail)

    def _pl_toggled(self, on: bool) -> None:
        self.limit.setVisible(bool(on) and self.playlist.isVisible())

    def _load_thumb(self, url: str) -> None:
        self.thumb.setPixmap(QPixmap())
        self.thumb.setText("—")
        if not url:
            return
        t = FuncThread(download.fetch_bytes, url, parent=self)

        def show(data: bytes, expected=url) -> None:
            if not self.info or self.info.thumbnail != expected:
                return
            pm = QPixmap()
            if pm.loadFromData(data):
                self.thumb.setPixmap(pm.scaled(self.thumb.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation))

        t.done.connect(show)
        t.finished.connect(t.deleteLater)
        t.start()

    def _search(self) -> None:
        q = self.query.text().strip()
        if not q:
            self.query.setFocus()
            return
        self._run_bg(download.search, q, 12, on_done=self._show_results,
                     label="Mencari di YouTube…", button=self.search_btn)

    def _show_results(self, entries: list) -> None:
        self.results.clear()
        for e in entries:
            meta = " · ".join(b for b in (e.channel, _dur(e.duration)) if b)
            it = QListWidgetItem(f"{e.title}\n{meta}")
            it.setData(ROLE_URL, e.url)
            it.setData(ROLE_ENTRY, e)
            self.results.addItem(it)
        self.results.setVisible(bool(entries))
        self.l1_status.setText(f"{len(entries)} hasil. Klik untuk pilih, klik dua kali untuk langsung "
                               "download." if entries else "Tidak ada hasil.")

    def _pick_result(self, it: QListWidgetItem) -> None:
        e: download.Entry = it.data(ROLE_ENTRY)
        self.url.setText(e.url)
        self._show_info(download.Info(url=e.url, title=e.title, channel=e.channel,
                                      duration=e.duration, thumbnail=e.thumbnail, site="YouTube"))

    # ------------------------------------------------------------ antrean
    def _add(self) -> None:
        url = self.url.text().strip()
        if not url:
            common.error_box(self, "Tempel link atau pilih hasil pencarian dulu.")
            return
        if self.info and self.info.url == url and self.info.is_live:
            common.error_box(self, "Siaran live belum bisa diunduh sampai selesai.")
            return
        try:
            start = tools.parse_time(self.start.text())
            end = tools.parse_time(self.end.text())
        except ValueError as exc:
            common.error_box(self, str(exc))
            return
        if start is not None and end is not None and end <= start:
            common.error_box(self, "Waktu selesai harus lebih besar dari waktu mulai.")
            return
        same = bool(self.info and self.info.url == url)
        title = self.info.title if same and self.info.title else url
        playlist = bool(same and self.info.is_playlist and self.playlist.isChecked())
        max_items = int(self.limit.currentData() or 0) if playlist else 0
        if playlist:
            count = min(max_items, len(self.info.entries)) if max_items else len(self.info.entries)
            title = f"{self.info.playlist_title or title} ({count} lagu)"
        req = download.Request(url=url, kind=self.kind.currentData(), folder=self.folder,
                               mp3_quality=self.quality.currentData(), start=start, end=end,
                               playlist=playlist, embed=self.embed.isChecked(), title=title,
                               max_items=max_items, mix=bool(same and self.info.is_mix))
        label = download.KINDS[req.kind][0].split(" (")[0]
        it = QListWidgetItem(f"⏳ Menunggu · {title} · {label}")
        self.qlist.addItem(it)
        self.queue.append((req, it))
        self.start.clear()
        self.end.clear()
        self._next()

    def _next(self) -> None:
        if self.thread is not None or not self.queue:
            return
        req, it = self.queue.pop(0)
        self.current_item = it
        self._req = req
        it.setText(it.text().replace("⏳ Menunggu", "⬇ Mengunduh"))
        self.bar.setValue(0)
        self.bar.setRange(0, 1000)
        self.bar.show()
        self.cancel_btn.show()
        self.status.setObjectName("Hint")
        self.status.setText(f"Mengunduh: {req.title}")
        self._count = 0
        t = DownloadThread(req, self)
        t.progress.connect(self._progress)
        t.stage.connect(self._stage)
        t.file_done.connect(self._file_done)
        t.done.connect(self._done)
        t.failed.connect(self._failed)
        t.cancelled.connect(self._cancelled)
        t.finished.connect(self._finished)
        self.thread = t
        t.start()

    def _progress(self, p: download.Progress) -> None:
        if p.fraction < 0:
            self.bar.setRange(0, 0)   # ukuran tidak diketahui → animasi
            pct = ""
        else:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(p.fraction * 1000))
            pct = f"{int(p.fraction * 100)}%"
        bits = [pct, _size(p.downloaded)]
        if p.speed:
            bits.append(f"{_size(p.speed)}/dtk")
        if p.eta >= 0:
            bits.append(f"sisa {tools.fmt_time(p.eta)}")
        if p.phase > 1 and not self._req.playlist:
            bits.append(f"file ke-{p.phase}")
        head = f"lagu ke-{self._count + 1}" if self._req.playlist else self._req.title
        self.status.setText(f"Mengunduh {head} — " + " · ".join(b for b in bits if b))

    def _file_done(self, path: str) -> None:
        self._count += 1
        if self._req.playlist and self.current_item:
            base = self.current_item.text().split("  ·  [", 1)[0]
            self.current_item.setText(f"{base}  ·  [{self._count} selesai]")

    def _stage(self, name: str) -> None:
        self.bar.setRange(0, 0)
        names = {"ExtractAudio": "mengubah ke audio", "Merger": "menggabung video & suara",
                 "EmbedThumbnail": "menyisipkan cover", "Metadata": "menyisipkan judul",
                 "FFmpegExtractAudio": "mengubah ke audio", "FFmpegMerger": "menggabung video & suara",
                 "FFmpegMetadata": "menyisipkan judul"}
        self.status.setText(f"Memproses ({names.get(name, name)})…")

    def _done(self, files: list) -> None:
        self.last_files = files
        skipped = self.thread.dl.skipped if self.thread else 0
        if self.current_item:
            name = Path(files[-1]).name if len(files) == 1 else f"{len(files)} file"
            self.current_item.setText(f"✓ Selesai · {name}")
        self.status.setObjectName("Ok")
        msg = f"Selesai: {Path(files[-1]).name}" + (f" (+{len(files) - 1} lainnya)"
                                                    if len(files) > 1 else "")
        if skipped:
            msg += f" · {skipped} dilewati (tidak tersedia / dibatasi)"
        self.status.setText(msg)
        self._repolish(self.status)
        for b in self.actions:
            b.setEnabled(True)
        video = files[-1].lower().endswith((".mp4", ".mkv", ".webm"))
        self.b_merge.setText("Gabung Video: jadikan video →" if video else
                             "Gabung Video: jadikan musik latar →")

    def _failed(self, msg: str) -> None:
        if self.current_item:
            self.current_item.setText(self.current_item.text().replace("⬇ Mengunduh", "✕ Gagal"))
        self.status.setObjectName("Err")
        self.status.setText("Gagal. " + msg.splitlines()[0])
        self._repolish(self.status)
        common.error_box(self, msg, "Download")

    def _cancelled(self) -> None:
        if self.current_item:
            self.current_item.setText(self.current_item.text().replace("⬇ Mengunduh", "■ Dibatalkan"))
        self.status.setText("Dibatalkan.")

    def _finished(self) -> None:
        t, self.thread = self.thread, None
        self.current_item = None
        self.bar.hide()
        self.cancel_btn.hide()
        if t:
            t.deleteLater()
        self._next()

    def _cancel(self) -> None:
        if self.thread:
            self.thread.cancel()

    @staticmethod
    def _repolish(w: QWidget) -> None:
        w.style().unpolish(w)
        w.style().polish(w)

    # ------------------------------------------------------------ lanjut edit
    def _send(self, signal) -> None:
        if self.last_files:
            signal.emit(self.last_files[-1])

    def _to_merge(self) -> None:
        if not self.last_files:
            return
        f = self.last_files[-1]
        if f.lower().endswith((".mp4", ".mkv", ".webm")):
            self.to_merge_video.emit(f)
        else:
            self.to_merge_music.emit(f)

    # ------------------------------------------------------------ rapikan folder
    def _tidy(self) -> None:
        if self.thread is not None:
            common.error_box(self, "Tunggu download yang sedang berjalan selesai (atau Batal) dulu.")
            return
        folder = QFileDialog.getExistingDirectory(self, "Pilih folder yang mau dirapikan", self.folder)
        if not folder:
            return
        self.b_tidy.setEnabled(False)
        self.status.setText("Memeriksa folder…")
        t = FuncThread(download.find_clutter, folder, parent=self)
        t.done.connect(lambda items, f=folder: self._tidy_found(f, items))
        t.failed.connect(lambda m: common.error_box(self, m))
        t.finished.connect(lambda: (self.b_tidy.setEnabled(True), t.deleteLater()))
        t.start()

    def _tidy_found(self, folder: str, items: list) -> None:
        self.status.setText("")
        if not items:
            QMessageBox.information(self, "Rapikan folder", "Folder ini sudah rapi — tidak ada lagu "
                                    "dobel atau file sisa.")
            return
        if TidyDialog(folder, items, self).exec() != QDialog.DialogCode.Accepted:
            return
        ok, bad = move_to_trash([c.path for c in items])
        msg = f"{ok} file dipindah ke Recycle Bin."
        if bad:
            msg += f"\n{len(bad)} file tidak bisa dipindah (mungkin sedang dibuka):\n" + \
                   "\n".join(Path(b).name for b in bad[:8])
        QMessageBox.information(self, "Rapikan folder", msg)

    def _update(self) -> None:
        if self.thread is not None:
            common.error_box(self, "Tunggu download yang sedang berjalan selesai dulu.")
            return
        self.upd_btn.setEnabled(False)
        self.ver_lbl.setText("Memperbarui mesin download…")
        t = FuncThread(download.update, parent=self)
        t.done.connect(lambda msg: self.ver_lbl.setText(msg))
        t.failed.connect(lambda m: (self._load_version(), common.error_box(self, m, "Download")))
        t.finished.connect(lambda: (self.upd_btn.setEnabled(True), t.deleteLater()))
        t.start()

    def shutdown(self) -> None:
        self.queue.clear()
        if self.thread:
            self.thread.cancel()
            self.thread.wait(5000)
