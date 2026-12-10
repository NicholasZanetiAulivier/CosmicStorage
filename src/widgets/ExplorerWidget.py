"""Screen 2 (res/ui/explorer.ui): the file explorer.

OVERVIEW
  ExplorerWidget  wraps the loaded QWidget (a plain Python object, not a QWidget subclass).
                  Child widgets are found by Designer objectName: upButton, refreshButton,
                  newFolderButton, plusButton, pathEdit, searchEdit, table.
  EventFilter     makes the page (and the table) accept files dragged in from the OS file manager.
  CallbackFilter  event filter that hands events to a method (used for the table's own row drag & drop).
  UploadWorker    QRunnable that uploads files to Telegram on a pool thread.
  WorkerSignals   Qt signal holder so the worker can report progress to the GUI thread.
  UploadResult    what the worker reports when it ends (stored / failed / discarded / cancelled / error).
  (widgets/UploadProgressDialog.py shows the progress and owns the Cancel button.)

UPLOAD FLOW  ("+" button or drag & drop)
  onFilesUpload(paths) -> ignored while an upload is running (self.uploading); otherwise the progress
    dialog opens (modal) and UploadWorker(paths, currentParent) starts on self.threadPool
    for each file: stream one part (<= ~2 GB local, 20 MB cloud) -> TelegramManager.sendDocumentPart -> collect FilePart
                   (progress signals feed the dialog's two bars; Cancel aborts the stream)
    after ALL files are on Telegram: DatabaseManager.addFiles() stores the whole batch in ONE transaction.
    If the user cancels, nothing is written, not even the files that were already uploaded.
    when the worker ends it emits `finished` -> the dialog shows the summary -> loadFileList() refreshes the table;
    when the user closes the dialog, uploading is allowed again

NAVIGATION
  Rows show a folder or file icon (and "Folder" in the Type column). Double-click (or Enter on) a folder opens it;
  the "up" button / Alt+Up goes to the parent and is disabled at the root. The path box above the table always shows
  the folder being viewed ('/Photos/2024'). Opening a folder clears the search box.
  Uploads (+ button, drag & drop) always go into the folder being viewed; the progress dialog names it.

PATH BOX: it is editable. Type a path and press Enter to jump there: '/Photos/2024' (absolute), 'Photos' (relative to the
  folder being viewed), '..' (up); '/' and '\\' both work and names are case-insensitive. A path that does not exist, or that
  points at a file, shows a message and the box returns to the current path. Escape also restores it.

MOVE (drag & drop inside the table): drag one or more selected rows onto a FOLDER row to move them there. The folder
  under the cursor is highlighted; dropping anywhere else does nothing. Rules (DatabaseManager.moveNodes):
    * a file whose name already exists in the destination gets ' (2)', ' (3)' ... like an upload;
    * a folder is never renamed: if the destination already has something with that name that folder is blocked;
    * a folder cannot be moved into itself or one of its own subfolders (blocked);
    * an item already inside the destination is left alone.
  Items are judged one by one: the allowed ones move, the blocked ones stay, and one message lists what was not moved and why.
  Qt's built-in item drag is switched off (NoDragDrop; it would clear the source cells on a "move"); the drag is started
  here with a QDrag carrying the node ids as JSON in the custom mime type RowDragMime. Files dragged in from the OS
  still upload (EventFilter), also when dropped on the table.

RENAME: select a row, then F2 or right-click -> "Rename" edits the Name cell in place (Enter saves, Esc or clicking away
  with no change cancels). The same name rules as for new folders apply; a clash with another entry in that folder
  (case-insensitive) is refused with a message. Only the name changes: contents and Telegram parts are untouched.

NEW FOLDER  (current folder): the toolbar button, Ctrl+Shift+N, or right-click in the table -> "New folder".
  Names are checked (not empty, no / or \\, not '.'/'..', not already used in that folder, case-insensitive).

STATE: self.currentParent is the id of the directory being shown (DatabaseManager.ROOT_ID = '/').
The toolbar's "Start Up" button (backButton) sends Signals.GO_TO_START_UP; Application then shows the
start-up screen again. It is disabled while an upload runs.

On quit (Application.aboutToQuit) backupDatabase() uploads db.sqlite3 to the chat, if Telegram was connected.

Delete / download are not wired to the UI yet (the database
layer already supports them: createDirectory, getPath, getParts, ...).
"""
from PySide6.QtWidgets import (QWidget, QLineEdit, QPushButton, QLabel, QFileDialog, QTableWidgetItem, QTableWidget, QAbstractItemView,
                               QInputDialog, QMessageBox, QMenu, QStyle, QApplication)
import sqlite3
from PySide6.QtCore import Qt, Slot, QRunnable, QThreadPool, QObject, QEvent, Signal, QTimer
from PySide6.QtGui import QIcon, QDragEnterEvent, QDragMoveEvent, QDragLeaveEvent, QDropEvent, QKeySequence, QShortcut, QDrag, QBrush
from PySide6.QtCore import QMimeData, QPoint
import json
from core.signals import Signals
from core.logger import getLogger
from core.config import localModeEnabled
from widgets.utils import toResPath, formatSize, formatTimestamp
from functools import partial
from services.DatabaseService import DatabaseManager, FilePart, MoveBlocked
from services.TelegramManager import TelegramManager
from services.BotApiServer import BotApiServer, BotApiError
from widgets.UploadProgressDialog import UploadProgressDialog
from time import sleep, perf_counter
from math import ceil
from dataclasses import dataclass
import threading

from pathlib import Path
import mimetypes

log = getLogger("explorer")
uploadLog = getLogger("upload")     #separate topic so upload progress is easy to spot in the terminal

class EventFilter(QObject):
    """Accepts drag & drop of files from outside the app onto the page.

    Installed on the page widget (QUiLoader forms cannot be subclassed, so an event filter is used).
    Any drag carrying URLs is accepted; on drop the local file paths are passed to `onFiles`.
    The table must NOT accept drops itself (see ExplorerWidget.__init__), or it swallows the events.
    """

    def __init__(self, onFiles, parent=None):
        super().__init__(parent)
        self.onFiles = onFiles      #callback(list[str])

    def eventFilter(self, obj, event: QEvent):
        t = event.type()
        if t in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
            if event.mimeData().hasUrls():
                event.acceptProposedAction()
                return True
        elif t == QEvent.Type.Drop:
            event : QDropEvent = event
            md = event.mimeData()
            if md.hasUrls():
                files = [u.toLocalFile() for u in md.urls() if u.isLocalFile()]
                log.info("Drag & drop received: %d item(s)", len(files))
                event.acceptProposedAction()
                self.onFiles(files)
                return True
        return False


class CallbackFilter(QObject):
    """Event filter that calls `callback(obj, event) -> bool` (True = event handled and consumed)."""

    def __init__(self, callback, parent=None):
        super().__init__(parent)
        self.callback = callback

    def eventFilter(self, obj, event: QEvent):
        return self.callback(obj, event)


RowDragMime = "application/x-pystore-nodes"     #JSON list of node ids being dragged inside the explorer table


class UploadCancelled(Exception):
    """Raised inside the upload stream when the user pressed Cancel (not an OSError on purpose,
    so `requests`/urllib3 let it through instead of wrapping it)."""


@dataclass
class UploadResult:
    """Final outcome of one UploadWorker run."""
    stored: int = 0             #files written to the database
    failed: int = 0             #files that could not be uploaded (errors, folders, ...)
    discarded: int = 0          #files fully uploaded but dropped because the batch was cancelled
    cancelled: bool = False
    error: str | None = None    #set when the database write failed or the worker crashed


class WorkerSignals(QObject):
    """QRunnable is not a QObject, so the worker's Qt signals live on this helper object.

    Sizes are `object` (Python int) on purpose: Qt's int is 32 bit and files can be larger than 2 GB.
    """
    fileStarted : Signal = Signal(int, int, str, object)    #number (1-based), total files, name, size in bytes
    fileProgress : Signal = Signal(object, object)          #bytes of this file that Telegram/the network really took, size of this file
    fileWaiting : Signal = Signal(object, object, int, int) #local mode: a part is with the Bot API server (confirmed bytes, size, part, partCount)
    fileDone : Signal = Signal(int, bool)                   #number, uploaded OK?
    committing : Signal = Signal()                          #all files are on Telegram, writing to the database now
    finished : Signal = Signal(object)                      #UploadResult; always emitted exactly once


class UploadWorker(QRunnable):
    """Uploads files to Telegram and registers them in the database. Runs on a QThreadPool thread.

    Parts are <= TelegramManager.maxPartSize bytes: ~2 GB with the local Bot API server, 20 MB in cloud mode.
    Folders are skipped (not supported yet) and counted as failed. If one file fails the error is
    logged and the remaining files are still attempted.

    The database is only touched AFTER every file is on Telegram, in one transaction. So cancel()
    (callable from the GUI thread) leaves no trace in the database. Parts that were already sent
    stay on Telegram as unreferenced messages, same as for a failed upload.
    Always emits signals.finished(UploadResult) at the end, even on failure.
    """

    PROGRESS_INTERVAL = 0.05    #seconds: progress signals are throttled, the stream reads in ~8 KB blocks

    def __init__(self, files: list[str], parentId: int):
        super().__init__()
        self.files = files          #absolute local paths
        self.parentId = parentId    #id of the destination directory in `nodes`
        self.signals = WorkerSignals()
        self._cancel = threading.Event()
        self._lastEmit = 0.0
        self._tg: TelegramManager | None = None     #the connection owner of this run (for cancel)

    def cancel(self):
        """Ask the worker to stop as soon as possible (thread-safe). Also breaks a request that is
        waiting for the Bot API server, so cancelling does not have to wait for Telegram."""
        self._cancel.set()
        tg = self._tg
        if tg is not None:
            tg.abort()

    @Slot()
    def run(self):
        started = perf_counter()
        result = UploadResult()
        try:
            #Own connections: sqlite3 connections cannot be shared between threads
            db : DatabaseManager = DatabaseManager()
            tg : TelegramManager = TelegramManager()
            self._process(db, tg, result)
        except Exception as e:
            uploadLog.exception("Upload aborted by an unexpected error")
            result.stored, result.discarded = 0, 0
            result.failed = len(self.files)
            result.error = f"unexpected error ({type(e).__name__})"
        finally:
            db = tg = None
            uploadLog.info("Upload finished in %.1fs: %d stored, %d failed, %d discarded%s", perf_counter() - started,
                           result.stored, result.failed, result.discarded, " (cancelled)" if result.cancelled else "")
            self.signals.finished.emit(result)

    def _process(self, db: DatabaseManager, tg: TelegramManager, result: UploadResult):
        self._tg = tg
        destination = db.getPath(self.parentId)
        uploadLog.info("Upload started: %d item(s) -> %s", len(self.files), destination)

        pending: list[tuple[str, str | None, list[FilePart]]] = []     #(name, mime, parts) of files that are on Telegram
        for number, file in enumerate(self.files, 1):
            if self._cancel.is_set():
                break
            path = Path(file)
            if not path.is_file():
                uploadLog.warning("[%d/%d] Skipped %s: not a regular file (folders are not supported yet)", number, len(self.files), path.name)
                result.failed += 1
                self.signals.fileDone.emit(number, False)
                continue
            try:
                parts = self._uploadOne(tg, path, number)
            except Exception as e:
                if self._cancel.is_set():       #includes UploadCancelled and errors caused by the aborted stream
                    break
                #Parts already sent stay on Telegram but nothing is written to the database
                uploadLog.exception("[%d/%d] Upload FAILED for %s", number, len(self.files), path.name)
                result.failed += 1
                self.signals.fileDone.emit(number, False)
                continue
            pending.append((path.name, mimetypes.guess_type(path.name)[0], parts))
            self.signals.fileDone.emit(number, True)

        if self._cancel.is_set():
            result.cancelled = True
            result.discarded = len(pending)
            uploadLog.info("Upload cancelled: %d uploaded file(s) discarded, nothing written to the database", len(pending))
            return

        if pending:
            self.signals.committing.emit()
            try:
                ids = db.addFiles(self.parentId, pending)
                result.stored = len(ids)
                uploadLog.info("Stored %d file(s) in %s", len(ids), destination)
            except Exception as e:
                uploadLog.exception("Writing the uploaded files to the database FAILED")
                result.failed += len(pending)
                result.error = f"could not save to the database ({type(e).__name__})"

    def _report(self, sent: int, total: int, force: bool = False):
        now = perf_counter()
        if force or now - self._lastEmit >= self.PROGRESS_INTERVAL:
            self._lastEmit = now
            self.signals.fileProgress.emit(sent, total)

    def _uploadOne(self, tg: TelegramManager, path: Path, number: int) -> list[FilePart]:
        """Upload one file part by part and return its parts. The caller registers them in the database.

        Raises UploadCancelled (from inside the stream) if cancel() was called.
        """
        total = path.stat().st_size
        partSize = tg.maxPartSize
        partCount = ceil(total / partSize)
        label = f"[{number}/{len(self.files)}] {path.name}"
        uploadLog.info("%s: %s in %d part(s)", label, formatSize(total), partCount)
        if total == 0:
            uploadLog.warning("%s: file is empty, it will be registered without any parts", label)
        self.signals.fileStarted.emit(number, len(self.files), path.name, total)
        self._report(0, total, force=True)

        #Honest progress: with the LOCAL Bot API server the bytes reach it over 127.0.0.1 in a blink,
        #and the real (slow) upload to Telegram is invisible until the server answers. So in local mode
        #only parts Telegram has CONFIRMED count, and the dialog is told that it is waiting (fileWaiting).
        #In cloud mode the bytes go straight to Telegram, so bytes sent are real progress.
        local = tg.isLocal
        sentBefore = 0      #bytes of the parts that are confirmed
        sentInPart = 0
        partBytes = 0

        def onBytes(n: int):
            nonlocal sentInPart
            if self._cancel.is_set():
                raise UploadCancelled()
            if local:
                return
            sentInPart = min(sentInPart + n, partBytes)     #the request body is slightly larger than the part (multipart framing)
            self._report(sentBefore + sentInPart, total)

        parts: list[FilePart] = []
        with open(path, 'rb') as currFile:
            order = 1
            remaining = total
            while remaining > 0:
                if self._cancel.is_set():
                    raise UploadCancelled()
                size = min(partSize, remaining)     #streamed from disk, never held in memory
                partStarted = perf_counter()
                sentInPart = 0
                partBytes = size
                if local:
                    self.signals.fileWaiting.emit(sentBefore, total, order, partCount)
                uploadLog.info("%s: uploading part %d/%d (%s)...", label, order, partCount, formatSize(size))
                res = tg.sendDocumentPart(currFile, size, path.name, onBytes)
                if res == None:
                    raise RuntimeError(f"Telegram rejected part {order}/{partCount} (see the error above)")
                result = res["result"]
                doc = result["document"]
                parts.append(FilePart(order, doc["file_id"], doc["file_unique_id"], result.get("message_id"), size))
                elapsed = max(perf_counter() - partStarted, 1e-6)
                uploadLog.info("%s: part %d/%d uploaded in %.1fs (%s/s)", label, order, partCount, elapsed, formatSize(int(size / elapsed)))
                remaining -= size
                sentBefore += size
                order += 1
                self._report(sentBefore, total, force=True)     #this part is confirmed by Telegram
        self._report(total, total, force=True)
        return parts


class ExplorerWidget:
    """Controller for the explorer screen. See the module docstring for the big picture."""

    #Shared by the GUI thread (class level: created once when this module is imported).
    #Upload workers do NOT use these; they create their own instances.
    db: DatabaseManager = DatabaseManager()
    tg: TelegramManager = TelegramManager()
    
    def __init__(self, explorerPage: QWidget, sendSignal):
        self.sendSignal = sendSignal    #callback: Application.signal

        self.page: QWidget = explorerPage
        self.page.setWindowTitle("Files Explorer")

        #Toolbar widgets (objectNames defined in res/ui/explorer.ui)
        self.backButton: QPushButton = self.page.backButton
        self.backButton.clicked.connect(self.handleBack)

        self.upButton: QPushButton = self.page.upButton
        self.upButton.setIcon(QIcon(toResPath("icons/up.png")))
        self.upButton.pressed.connect(self.handleGoUp)
        
        self.refreshButton: QPushButton = self.page.refreshButton
        self.refreshButton.setIcon(QIcon(toResPath("icons/reload.png")))
        self.refreshButton.pressed.connect(self.handleRefresh)

        self.plusButton: QPushButton = self.page.plusButton
        self.plusButton.setIcon(QIcon(toResPath("icons/plus.png")))
        self.plusButton.pressed.connect(self.handlePlus)

        #Standard Qt icons (follow the OS theme) mark folders and files in the table and on the new-folder button
        style = QApplication.style()
        self.folderIcon = style.standardIcon(QStyle.StandardPixmap.SP_DirIcon)
        self.fileIcon = style.standardIcon(QStyle.StandardPixmap.SP_FileIcon)
        self.newFolderButton: QPushButton = self.page.newFolderButton
        self.newFolderButton.setIcon(style.standardIcon(QStyle.StandardPixmap.SP_FileDialogNewFolder))
        self.newFolderButton.clicked.connect(self.handleNewFolder)

        self.pathEdit: QLineEdit = self.page.pathEdit
        self.searchEdit: QLineEdit = self.page.searchEdit
        self.threadPool = QThreadPool()     #runs UploadWorker instances

        self.pathEdit.returnPressed.connect(self.handlePathEntered)    #the path box is editable: Enter navigates
        self.pathEdit.setToolTip("Type a folder path and press Enter to go there (e.g. /Photos/2024, or .. for up). Esc restores the current path.")
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self.pathEdit, activated=self.restorePath).setContext(Qt.ShortcutContext.WidgetShortcut)
        self.searchEdit.returnPressed.connect(self.handleRefresh)       #Enter in the search box runs the search

        self.table : QTableWidget = self.page.table
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)    #double-click opens, it must not edit
        self.table.cellDoubleClicked.connect(self.handleOpenRow)
        #In-place rename. Rows are not editable until F2/"Rename" makes the Name cell of ONE row editable (see startRename).
        self.renamingId: int | None = None      #node id being renamed, None = not renaming
        self.renameNewName: str | None = None  #text the user typed (set by onItemChanged)
        self.table.itemChanged.connect(self.onItemChanged)
        self.table.itemDelegate().closeEditor.connect(self.onEditorClosed)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.showContextMenu)
        #Keyboard shortcuts (the QShortcut objects are children of the page, so they live as long as it does)
        QShortcut(QKeySequence("Ctrl+Shift+N"), self.page, activated=self.handleNewFolder)
        QShortcut(QKeySequence("Alt+Up"), self.page, activated=self.handleGoUp)
        renameShortcut = QShortcut(QKeySequence(Qt.Key.Key_F2), self.table, activated=self.startRename)
        renameShortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            shortcut = QShortcut(QKeySequence(key), self.table, activated=self.handleOpenSelected)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)

        self.currentParent = DatabaseManager.ROOT_ID    #directory currently shown
        self.connected = False                          #True once Telegram answered in show()

        #Upload progress dialog (res/ui/uploadProgress.ui). `uploading` is True from the moment an
        #upload starts until the user closes the dialog: no new upload may start in between.
        self.uploading = False
        self.uploadDialog = UploadProgressDialog(self.page)
        self.uploadDialog.uploadFinished.connect(self.onUploadFinished)
        self.uploadDialog.closed.connect(self.onUploadDialogClosed)

        #Row drag & drop (move): see viewportEvent(). Qt's own item drag is off; the viewport accepts drops
        #and its event filters decide: OS file URLs -> upload (EventFilter), our own rows -> move (viewportEvent).
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)    #Ctrl/Shift-click several rows to move them together
        self.table.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
        self.table.setAcceptDrops(False)
        self.table.viewport().setAcceptDrops(True)
        self.dragStart: QPoint | None = None    #where the left button went down (viewport coordinates) while it may become a drag
        self.dragRow = -1                       #the row that was pressed
        self.dropRow = -1                       #folder row currently highlighted as the drop target
        self.rowDragFilter = CallbackFilter(self.viewportEvent, self.page)     #keep a reference
        self.table.viewport().installEventFilter(self.rowDragFilter)
        #(old comment, still true for the page:) the table must not accept drops itself (it would reject file URLs
        #and block the event from reaching the page), so the page gets the drops via an event filter.
        self.page.setAcceptDrops(True)
        self.eventFilter = EventFilter(self.onFilesUpload, self.page)   #keep a reference or it is garbage collected
        self.page.installEventFilter(self.eventFilter)
        self.table.viewport().installEventFilter(self.eventFilter)      #files dropped on the table upload too

        self.loadFileList()

    def backupDatabase(self):
        """On shutdown (Application.aboutToQuit, before the local Bot API server stops) the database
        file, the index of everything stored, is uploaded to Telegram as a backup."""
        if not self.connected:
            return
        log.info("Uploading a backup of the database to Telegram...")
        try:
            with open(DatabaseManager.dbPath(), 'rb') as currFile:
                ok = self.tg.sendDocument(currFile, "db.sqlite3") != None
        except Exception as e:
            log.error("Database backup failed (%s)", type(e).__name__)
            ok = False
        log.info("Database backup %s", "uploaded" if ok else "FAILED (see the error above)")

    def onFilesUpload(self, fileNames):
        """Start uploading local files (list of paths) into the directory currently shown.

        Ignored while another upload (or its progress dialog) is still open.
        """
        if not fileNames:
            return
        if self.uploading:
            log.warning("Ignored %d dropped/selected item(s): an upload is already in progress", len(fileNames))
            return
        destination = ExplorerWidget.db.getPath(self.currentParent)
        log.info("Queued %d item(s) for upload into %s", len(fileNames), destination)
        self.uploading = True
        self.plusButton.setEnabled(False)
        self.backButton.setEnabled(False)
        self.newFolderButton.setEnabled(False)
        self.worker = UploadWorker(files=fileNames, parentId = self.currentParent)
        self.uploadDialog.begin(self.worker, len(fileNames), destination)     #connects to the worker's signals and opens the dialog
        self.threadPool.start(self.worker)

    def onUploadFinished(self, result: UploadResult):
        """The worker ended (done, failed or cancelled): show what is now in the database."""
        self.loadFileList()

    def onUploadDialogClosed(self):
        """The user closed the progress dialog: uploads are allowed again."""
        self.uploading = False
        self.plusButton.setEnabled(True)
        self.backButton.setEnabled(True)
        self.newFolderButton.setEnabled(True)

    @Slot()
    def loadFileList(self, selectId: int | None = None):
        """(Re)fill the table: search results if the search box has text, else the current directory.

        Each cell stores the node id in Qt.UserRole so the database row can be found from a table row
        (open a folder, ...). Folders get a folder icon, files a file icon. `selectId` selects that node's row afterwards.
        """
        self.dropRow = -1
        search = self.searchEdit.text().strip()
        searching = len(search) > 0
        if searching:
            rows = ExplorerWidget.db.search(search)
            log.debug("Search '%s': %d hit(s)", search, len(rows))
        else:
            rows = ExplorerWidget.db.listChildren(self.currentParent)
            log.debug("Listing directory id %d: %d entrie(s)", self.currentParent, len(rows))

        self.pathEdit.setText(ExplorerWidget.db.getPath(self.currentParent))
        self.upButton.setEnabled(self.currentParent != DatabaseManager.ROOT_ID)     #nothing above the root

        headers = ["Name", "Size", "Type", "Date Added", "Location"]
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setRowCount(len(rows))
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setColumnHidden(4, not searching)   #Location only matters for search results
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)

        for i, row in enumerate(rows):
            isDir = bool(row["is_directory"])
            flag = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled     #drag & drop is handled by viewportEvent, not by item flags

            cells = [
                row["name"],
                "" if isDir else formatSize(row["size_bytes"]),
                "Folder" if isDir else (row["mime_type"] or "File"),
                formatTimestamp(row["created_at"]),
                row.get("location", ""),
            ]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setFlags(flag)
                item.setData(Qt.ItemDataRole.UserRole, row["id"])   #node id, for rename/open later
                if col == 0:
                    item.setIcon(self.folderIcon if isDir else self.fileIcon)
                self.table.setItem(i, col, item)
            if selectId is not None and row["id"] == selectId:
                self.table.selectRow(i)
                self.table.scrollToItem(self.table.item(i, 0))

        self.table.resizeColumnsToContents()
        self.table.resizeRowsToContents()

    def show(self):
        """Called by Application after the start-up screen. Blocks (up to ~10 s) until Telegram answers."""
        ExplorerWidget.tg.refreshIdentity()     #pick up credentials just entered on the start-up screen
        if BotApiServer.isConfigured():
            log.info("Starting the local Bot API server (2 GB mode)...")
            try:
                BotApiServer.start()
            except BotApiError as e:
                log.error("Local Bot API server unavailable: %s", e)
                raise
        elif not localModeEnabled():
            log.info("Cloud mode (local mode unticked on the start-up screen): using the hosted Bot API, 20 MB parts")
        else:
            log.warning("Local mode is on but no API ID/Hash is saved: using the hosted Bot API, 20 MB parts")
        mode = "Local mode: parts up to 2 GB" if BotApiServer.isConfigured() else "Cloud mode: 20 MB parts"
        self.page.setWindowTitle(f"Files Explorer - {mode}")
        log.info("Connecting to Telegram...")
        attempts = 100
        while not ExplorerWidget.tg.getAuth():
            if attempts <= 0:
                log.error("Telegram Bot API could not be reached after repeated attempts")
                raise RuntimeError("Telegram Bot API was unable to be accessed")
            sleep(0.1)
            attempts -= 1
        # self.loadFileList()
        log.info("Telegram bot connected")
        self.connected = True
        self.page.show()

    def close(self):
        self.connected = False      #no database backup on quit while this screen is away (the Bot API server may be stopped)
        self.page.setVisible(False)

    @Slot()
    def handleBack(self):
        """'Start Up' button: back to the settings screen."""
        if self.uploading:
            return
        self.sendSignal(Signals.GO_TO_START_UP)

    def navigateTo(self, directoryId: int, selectId: int | None = None):
        """Show another directory (clears the search box, which would otherwise keep showing its results)."""
        self.currentParent = directoryId
        self.searchEdit.clear()
        log.info("Now in %s", ExplorerWidget.db.getPath(directoryId))
        self.loadFileList(selectId)

    @Slot()
    def handleGoUp(self):
        """Up button / Alt+Up: go to the parent directory. Does nothing in the root. The folder just left stays selected."""
        if self.currentParent == DatabaseManager.ROOT_ID:
            return
        node = ExplorerWidget.db.getNode(self.currentParent)
        parent = node["parent_id"] if node and node["parent_id"] is not None else DatabaseManager.ROOT_ID
        self.navigateTo(parent, selectId=self.currentParent)

    @Slot()
    def restorePath(self):
        """Put the path of the folder being viewed back into the path box (discards what was typed)."""
        self.pathEdit.setText(ExplorerWidget.db.getPath(self.currentParent))

    @Slot()
    def handlePathEntered(self):
        """Enter in the path box: go to the typed folder. On any problem the box shows the current path again."""
        typed = self.pathEdit.text().strip()
        if self.uploading or not typed:
            self.restorePath()
            return
        db = ExplorerWidget.db
        nodeId = db.resolvePath(typed, self.currentParent)
        node = db.getNode(nodeId) if nodeId is not None else None
        if node is None:
            problem = f"The folder '{typed}' does not exist."
        elif not node["is_directory"]:
            problem = f"'{typed}' is a file, not a folder."
        else:
            problem = None
        if problem:
            log.warning("Path box: %s", problem)
            QMessageBox.warning(self.page, "Go to folder", problem)
            self.restorePath()
            return
        self.navigateTo(nodeId)     #also rewrites the box with the canonical path (the stored letter case)
        self.table.setFocus()

    def _nodeIdAt(self, row: int) -> int | None:
        item = self.table.item(row, 0)
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def openNode(self, nodeId: int | None):
        """Open a directory; files do nothing yet (download is not wired to the UI)."""
        if nodeId is None or self.uploading:
            return
        node = ExplorerWidget.db.getNode(nodeId)
        if node and node["is_directory"]:
            self.navigateTo(nodeId)

    @Slot(int, int)
    def handleOpenRow(self, row: int, _column: int):
        """Double-click on a row."""
        self.openNode(self._nodeIdAt(row))

    @Slot()
    def handleOpenSelected(self):
        """Enter key on the table."""
        row = self.table.currentRow()
        if row >= 0:
            self.openNode(self._nodeIdAt(row))

    # ---- drag & drop: move rows into a folder ----------------------------------------------------

    def viewportEvent(self, obj, event: QEvent) -> bool:
        """Event filter of the table's viewport. Starts a drag from the rows and handles drops of our own rows.
        Everything else (and OS file drags, handled by EventFilter) is left alone. All positions are VIEWPORT coordinates."""
        t = event.type()
        if t == QEvent.Type.MouseButtonPress:
            pos = event.position().toPoint()
            item = self.table.itemAt(pos)
            ok = event.button() == Qt.MouseButton.LeftButton and item is not None
            self.dragStart, self.dragRow = (pos, item.row()) if ok else (None, -1)
            return False                    #the table still does its normal selection
        if t == QEvent.Type.MouseButtonRelease:
            self.dragStart = None
            return False
        if t == QEvent.Type.MouseMove:
            if self.dragStart is not None and event.buttons() & Qt.MouseButton.LeftButton and \
                    (event.position().toPoint() - self.dragStart).manhattanLength() >= QApplication.startDragDistance():
                self.dragStart = None
                self.startRowDrag()
                return True
            return False
        if t in (QEvent.Type.DragEnter, QEvent.Type.DragMove) and event.mimeData().hasFormat(RowDragMime):
            event.setDropAction(Qt.DropAction.MoveAction)
            if t == QEvent.Type.DragEnter:
                #ALWAYS accept the enter: Qt only sends DragMove/Drop to a widget that accepted the enter. The drag starts on the
                #grabbed row (not a valid target); refusing there made it necessary to leave the table and come back.
                #Whether the spot under the cursor is a valid target is decided on every DragMove.
                event.accept()
            ids = self._decodeDragIds(event.mimeData())
            target = self._dropTarget(event.position().toPoint(), ids)
            self._highlightDropRow(self.table.rowAt(event.position().toPoint().y()) if target is not None else -1)
            if t == QEvent.Type.DragMove:
                event.accept() if target is not None else event.ignore()
            return True
        if t == QEvent.Type.DragLeave:
            self._highlightDropRow(-1)
            return False
        if t == QEvent.Type.Drop and event.mimeData().hasFormat(RowDragMime):
            ids = self._decodeDragIds(event.mimeData())
            target = self._dropTarget(event.position().toPoint(), ids)
            self._highlightDropRow(-1)
            if target is None:
                event.ignore()
                return True
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
            #Not now: the table is rebuilt (and message boxes may open) after the move, which must not happen
            #inside the drop event of the drag that is still finishing.
            QTimer.singleShot(0, partial(self.moveInto, ids, target))
            return True
        return False

    @staticmethod
    def _decodeDragIds(mime: QMimeData) -> list[int]:
        try:
            return [int(i) for i in json.loads(bytes(mime.data(RowDragMime)).decode("utf-8"))]
        except (ValueError, TypeError):
            return []

    def _dropTarget(self, pos: QPoint, draggedIds: list[int]) -> int | None:
        """Node id of the folder row under `pos` if the dragged rows may be dropped on it, else None."""
        row = self.table.rowAt(pos.y())
        nodeId = self._nodeIdAt(row) if row >= 0 else None
        if nodeId is None or nodeId in draggedIds or not draggedIds or self.uploading:
            return None
        node = ExplorerWidget.db.getNode(nodeId)
        return nodeId if node and node["is_directory"] else None

    def _highlightDropRow(self, row: int):
        """Tint the folder row that would receive the drop (-1 = none). Rebuilding the table also clears it."""
        if row == self.dropRow:
            return
        tint = QBrush(self.table.palette().highlight().color().lighter(150))
        for r, brush in ((self.dropRow, None), (row, tint)):
            for col in range(self.table.columnCount()):
                item = self.table.item(r, col) if r >= 0 else None
                if item is not None:
                    item.setData(Qt.ItemDataRole.BackgroundRole, brush)
        self.dropRow = row

    def startRowDrag(self):
        """The mouse moved far enough with the button down on a row: drag the selected rows (or just the pressed one)."""
        if self.uploading or self.renamingId is not None:
            return
        rows = sorted({i.row() for i in self.table.selectedItems()})
        if self.dragRow not in rows:
            rows = [self.dragRow]
        ids = [i for i in (self._nodeIdAt(r) for r in rows) if i is not None]
        if not ids:
            return
        mime = QMimeData()
        mime.setData(RowDragMime, json.dumps(ids).encode("utf-8"))
        drag = QDrag(self.table)
        drag.setMimeData(mime)
        first = self.table.item(rows[0], 0)
        if first is not None:
            drag.setPixmap(first.icon().pixmap(32, 32))
        log.debug("Dragging %d item(s)", len(ids))
        drag.exec(Qt.DropAction.MoveAction)
        self._highlightDropRow(-1)

    def moveInto(self, nodeIds: list[int], targetId: int):
        """Move the dragged nodes into the folder `targetId` (see DatabaseManager.moveNodes for the rules).
        Allowed items move even if others are blocked; a message appears only when something was renamed or not moved."""
        if self.uploading:
            return
        try:
            result = ExplorerWidget.db.moveNodes(nodeIds, targetId)
        except MoveBlocked as e:
            log.warning("Move blocked: %s", e)
            QMessageBox.warning(self.page, "Move", str(e))
            return
        except Exception as e:
            log.exception("Move failed")
            QMessageBox.warning(self.page, "Move", f"Could not move the items ({type(e).__name__}).")
            return
        self.loadFileList()
        if not result.renamed and not result.blocked:
            return
        where = ExplorerWidget.db.getPath(targetId)
        parts = []
        if result.moved:
            parts.append(f"Moved {result.moved} item(s) to {where}.")
        if result.renamed:
            parts.append("Renamed because the name was already used there:\n" + "\n".join(f"  {old}  ->  {new}" for old, new in result.renamed))
        if result.blocked:
            parts.append("Not moved:\n" + "\n".join(f"  {name}: {reason}" for name, reason in result.blocked))
        for line in result.blocked:
            log.warning("Move blocked: %s: %s", *line)
        box = QMessageBox.warning if result.blocked else QMessageBox.information
        box(self.page, "Move", "\n\n".join(parts))

    @staticmethod
    def checkName(parentId: int, name: str, excludeId: int | None = None) -> str | None:
        """Why `name` cannot be used in directory `parentId` (a sentence for the user), or None if it is fine.
        `excludeId` is the node being renamed, so it does not clash with itself."""
        if not name:
            return "The name cannot be empty."
        if "/" in name or "\\" in name:
            return "The name cannot contain / or \\."
        if name in (".", ".."):
            return "That name is not allowed."
        if ExplorerWidget.db.nameExists(parentId, name, excludeId):
            return f"A file or folder named '{name}' already exists here."
        return None

    @Slot()
    def startRename(self):
        """F2 / context menu: edit the name of the selected row in place."""
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        if item is None or self.uploading or self.renamingId is not None:
            return
        self.renamingId = item.data(Qt.ItemDataRole.UserRole)
        self.renameNewName = None
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        self.table.setCurrentItem(item)
        self.table.editItem(item)
        editor = QApplication.focusWidget()
        if isinstance(editor, QLineEdit) and self.table.isAncestorOf(editor):       #like Explorer: select the name without its extension
            node = ExplorerWidget.db.getNode(self.renamingId)
            stem = item.text() if node and node["is_directory"] else Path(item.text()).stem
            editor.setSelection(0, len(stem) or len(item.text()))

    @Slot(QTableWidgetItem)
    def onItemChanged(self, item: QTableWidgetItem):
        """The editor committed a new text. Only remembered here; onEditorClosed applies it (the table must not be rebuilt
        while its editor is still being closed)."""
        if self.renamingId is not None and item.column() == 0 and item.data(Qt.ItemDataRole.UserRole) == self.renamingId:
            self.renameNewName = item.text()

    def onEditorClosed(self, *_):
        QTimer.singleShot(0, self.finishRename)

    @Slot()
    def finishRename(self):
        """The editor is gone: save the new name if it changed and is valid, then redraw the table (which also
        restores the old text when the rename was cancelled or refused)."""
        nodeId, typed = self.renamingId, self.renameNewName
        if nodeId is None:
            return
        newName = (typed or "").strip()
        self.renamingId = self.renameNewName = None
        node = ExplorerWidget.db.getNode(nodeId)
        if node and newName and newName != node["name"]:
            problem = self.checkName(node["parent_id"], newName, excludeId=nodeId)
            if problem is None:
                try:
                    ExplorerWidget.db.renameNode(nodeId, newName)
                except (sqlite3.Error, ValueError) as e:
                    log.exception("Could not rename node %d", nodeId)
                    problem = f"Could not rename ({type(e).__name__})."
            if problem is not None:
                log.warning("Rename rejected: %s", problem)
                QMessageBox.warning(self.page, "Rename", problem)
        elif node and typed is not None and not newName:
            QMessageBox.warning(self.page, "Rename", "The name cannot be empty.")
        self.loadFileList(selectId=nodeId)

    @Slot()
    def handleNewFolder(self):
        """Ask for a name and create a folder inside the directory being viewed (button, Ctrl+Shift+N, context menu)."""
        if self.uploading:
            return
        here = ExplorerWidget.db.getPath(self.currentParent)
        name, ok = QInputDialog.getText(self.page, "New folder", f"Create a folder in {here}:", text="New folder")
        if not ok:
            return
        name = name.strip()
        problem = self.checkName(self.currentParent, name)
        if problem is None:
            try:
                newId = ExplorerWidget.db.createDirectory(self.currentParent, name)
            except Exception as e:
                log.exception("Could not create folder '%s'", name)
                problem = f"Could not create the folder ({type(e).__name__})."
        if problem is not None:
            log.warning("New folder rejected: %s", problem)
            QMessageBox.warning(self.page, "New folder", problem)
            return
        self.searchEdit.clear()
        self.loadFileList(selectId=newId)

    @Slot(object)
    def showContextMenu(self, pos):
        """Right-click in the table: Open (on a folder), Rename (on a row), Up, New folder, Upload files."""
        #For a scroll area (QTableWidget) `pos` is relative to the VIEWPORT, which starts below the header row.
        #Mapping it through the table itself would shift it down by the header height and pick the row above.
        globalPos = self.table.viewport().mapToGlobal(pos)
        item = self.table.itemAt(pos)
        menu = QMenu(self.table)
        if item is not None:
            self.table.selectRow(item.row())        #the menu acts on the row that was right-clicked
            self.table.setCurrentCell(item.row(), 0)
            nodeId = item.data(Qt.ItemDataRole.UserRole)
            node = ExplorerWidget.db.getNode(nodeId)
            if node and node["is_directory"]:
                menu.addAction("Open", lambda: self.openNode(nodeId))
            rename = menu.addAction("Rename", self.startRename)
            rename.setShortcut(QKeySequence(Qt.Key.Key_F2))
            rename.setEnabled(not self.uploading)
            menu.addSeparator()
        up = menu.addAction("Up one folder", self.handleGoUp)
        up.setEnabled(self.currentParent != DatabaseManager.ROOT_ID)
        newFolder = menu.addAction("New folder", self.handleNewFolder)
        newFolder.setShortcut(QKeySequence("Ctrl+Shift+N"))
        upload = menu.addAction("Upload files...", self.handlePlus)
        newFolder.setEnabled(not self.uploading)
        upload.setEnabled(not self.uploading)
        menu.exec(globalPos)

    @Slot()
    def handleRefresh(self):
        self.loadFileList()

    @Slot()
    def handlePlus(self):
        """'+' button: pick files with a dialog and upload them."""

        #Start file dialog
        dialog = QFileDialog(self.page)
        dialog.setFileMode(QFileDialog.FileMode.ExistingFiles)
        dialog.setViewMode(QFileDialog.ViewMode.List)
        fileNames: list[str] = None

        if dialog.exec():
            fileNames = dialog.selectedFiles()

        self.onFilesUpload(fileNames=fileNames)
