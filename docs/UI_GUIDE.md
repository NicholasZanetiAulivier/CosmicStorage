# UI guide

> **AI-generated documentation.** Written by Claude (Anthropic's AI assistant) on 2026-12-10 from reading the
> source code; not reviewed line by line by a human and not verified by running the app. The code is the final
> authority. See [README.md](README.md) for the full notice.

The UI is PySide6 (Qt for Python). Screens are designed in **Qt Designer** (`res/ui/*.ui`) and wired up in Python.

## How a screen is built

```python
form = loadUiFile(toResPath("ui/explorer.ui"))       # QUiLoader -> QWidget
ExplorerWidget(form, self.signal)                    # plain Python object wrapping it
self.upButton = self.page.upButton                   # children are found by Designer objectName
```

* **Look-up is by `objectName`.** Renaming a widget in Designer breaks the Python code that does `self.page.<name>`.
  Keep these names when editing `.ui` files.
* `loadUiFile(source, width=800, height=600, parent=None)` **locks the window size** with `setFixedSize` unless you pass
  `width=None`. The start-up form is loaded as 400x360 and then re-fitted by `StartUpWidget._fitWindow()` to
  480 x (height the layout needs). The explorer uses the 800x600 default, so it is **not resizable**. The progress dialogs pass
  `None, None` and keep the size from the `.ui` file.
* Screens never reference each other. They call the `sendSignal` callback they were given (`Application.signal`) with a
  member of `core.signals.Signals`. To add a transition: add a `Signals` member, handle it in the `match` in
  `Application.signal()`.

### Required `objectName`s

| Form | Names the code relies on |
|---|---|
| `startUp.ui` (`StartUpWidget`) | `botToken`, `chatId`, `startButton`, `title`, `apiGroup` (checkable group box), `apiId`, `apiHash`, `showHashButton`, `getApiButton`, `howToButton`, `apiStatus` |
| `explorer.ui` (`ExplorerWidget`) | `backButton` ("Start Up"), `upButton`, `refreshButton`, `plusButton`, `newFolderButton`, `downloadButton`, `pathEdit`, `searchEdit`, `table` |
| `uploadProgress.ui` / `downloadProgress.ui` | `statusLabel`, `overallLabel`, `overallProgressBar`, `currentFileLabel`, `fileProgressBar`, `fileDetailLabel`, `successLabel`, `failedLabel`, `noteLabel`, `cancelButton`, `retryButton`, `failedList`; the download form also has `cleanButton` |

`apiStatus` is styled through a dynamic property: `StartUpWidget.setStatus(state, text)` sets `state` to `neutral`, `ok`, `warn`
or `error`, and the `.ui` stylesheet colours it. It re-polishes the widget after changing the property.

## Screen 1: `StartUpWidget`

Collects bot token, chat id and, optionally, API ID/Hash. The **Local Bot API server** group box is the `LOCAL_MODE`
switch (ticked = local). Helpers tidy pasted input: `cleanApiHash` extracts a 32-hex run and lower-cases it,
`cleanApiId` strips labels; `validateApiCredentials` returns `(state, message)` and only `ok` may be saved. Enter in any field
acts as Start. On Start it writes `API_ID`/`API_HASH` (only when local mode is ticked; unticking keeps the saved values),
`LOCAL_MODE`, `CHAT_ID`, `BOT_TOKEN`, then sends `START_UP_SUCCESS`. The token and chat id are **not validated here**; a
bad token surfaces later as the explorer failing to connect (see [ARCHITECTURE.md](ARCHITECTURE.md#startup-sequence)).

## Busy window: `widgets/BusyDialog.py`

Anything that could freeze the window for more than a moment goes through `runBusy(function, message, parent)`. It runs
`function` on a pool thread, keeps the event loop (and so the animated progress bar) alive, and shows a modal
"please wait" dialog if the call lasts longer than 0.3 s (so quick calls do not flash a window). It returns or raises
exactly like a normal call. Inside `function`: `setBusyMessage(text)` changes the text, `busyCancelEvent()` is the event the
Cancel button sets (`cancellable=True`). The function must not touch widgets or the GUI thread's `ExplorerWidget.db`
(use `ExplorerWidget._inWorker`).

Used for: connecting at start (starting the local Bot API server, first-time download, Telegram check; Cancel), stopping
the server (Start Up button, import), search, move / copy / delete (and reading what a delete removes), export / import
and the quit sequence (Drive sync, database backup, server stop). Not needed for uploads and downloads, which have their
own progress dialogs.

## Screen 2: `ExplorerWidget`

### State

| Attribute | Meaning |
|---|---|
| `currentParent` | Node id of the folder being shown (`1` = root). |
| `busy` | A transfer is running or its dialog is still open, or a `runBusy()` call is waiting (see below). Gates almost every action. |
| `connected` | Telegram answered in `show()`; controls the quit-time backup. |
| `clipboard` | `(isCut, [(node_id, created_at)])`: the app's own clipboard. `created_at` guards against SQLite reusing a deleted node's id. |
| `renamingId`, `renameNewName` | In-place rename in progress. Many actions are ignored meanwhile. |
| `sortColumn`, `sortDescending` | Current sort (see below). |
| `dragStart`, `dragRow`, `pressedRows`, `dropRow` | Row drag & drop bookkeeping. |

`loadFileList(selectId=None)` is the single place that fills the table. It shows **search results** if the search box has
text, otherwise the children of `currentParent`. Each cell stores the node id in `Qt.UserRole`; rows are mapped back to nodes via
`_nodeIdAt(row)`. Columns: Name, Size, Type, Date Added, and Location (hidden unless searching). The Type column shows
`Folder`, the mime type, or `File`.

### Shortcuts and actions

| Action | How | Notes |
|---|---|---|
| Open folder / download file | Double-click, Enter | `openNode` |
| Up one folder | Up button, **Alt+Up**, context menu | disabled at the root |
| Go to a path | Type in the path box, Enter | `resolvePath`; Esc restores the current path; a file path or missing path shows a message |
| Search | Type in the search box, Enter (or Refresh) | regex over names in the whole tree, case-insensitive; opening a folder clears it |
| New folder | Button, **Ctrl+Shift+N**, context menu | validated by `checkName` |
| Rename | **F2**, context menu | in-place edit; Enter saves, Esc cancels |
| Cut / Copy / Paste | **Ctrl+X / C / V**, context menu | paste goes to the current folder, or "Paste into folder" for a right-clicked folder |
| Delete | **Del**, context menu | confirmation dialog lists what goes; index only |
| Download | toolbar arrow, context menu, double-click/Enter on a file | |
| Upload | `+` button, drag files/folders in from the OS, context menu "Upload files..." | goes into the folder being viewed |
| Sort | click a column header; click again to reverse | |

Cut/Copy/Paste/Delete are `QShortcut`s on the *page*, so text boxes still get their own Ctrl+X/C/V and Del.

### Sorting

Done in Python by `sortRows()` before the table is filled, **not** by Qt's table sorting (which would re-sort while rows are
being filled or renamed). Folders stay above files in both directions (except in search results), ties fall back to the
name, and names use a natural key so `file2` sorts before `file10`. The selection and scroll position survive a re-sort. The
header's default `sectionPressed`/`sectionEntered` handlers are disconnected because they would select the whole column.

### Drag & drop: two different features share the table

* **Files from the OS: upload.** `EventFilter` is installed on the page *and* the table viewport; it accepts any drag with URLs and
  calls `onFilesUpload`. The table itself must not accept drops (`setAcceptDrops(False)`), only its viewport does, or the events
  would be swallowed.
* **Rows inside the table: move.** Qt's built-in item drag is switched off (`NoDragDrop`) because a "move" would clear the source
  cells. `viewportEvent` (installed through `CallbackFilter`) tracks the mouse, starts a `QDrag` carrying the selected node ids as
  JSON in the custom mime type `application/x-cosmicstorage-nodes` (`RowDragMime`), highlights the folder row under the cursor, and on
  drop calls `moveInto` which uses `DatabaseManager.moveNodes`. Dropping anywhere except on a folder row does nothing. After a
  move or copy, one message summarises renames and blocked items.

### Rename

`startRename` makes the Name cell of one row editable; `onItemChanged` records the typed text, `onEditorClosed`/`finishRename` apply it
with `DatabaseManager.renameNode` after `checkName`. Only the `nodes.name` changes.

### Busy handling

`_setBusy(True)` disables `+`, Start Up and New folder buttons and the download button; context-menu entries are disabled via
`add(..., enabled)` and several handlers return early on `self.busy`. It is cleared in `onTransferDialogClosed`, i.e. only when the
**user closes the dialog**, so the results stay visible until acknowledged.

## Progress dialogs

`UploadProgressDialog` is a `QObject` that wraps the loaded `QDialog` (so worker signals, emitted on a pool thread, are delivered to
its `@Slot` methods on the GUI thread). `DownloadProgressDialog` subclasses it, swapping `UI_FILE` and adding the clean-temp-files
button. Both rely on the worker signals having the **same names and signatures** (`scanned`, `fileStarted`, `fileProgress`,
`fileWaiting`, `fileDone`, `committing`, `finished`); keep them aligned if you change either worker.

* While running, `_CloseGuard` turns Esc and the window close button into a cancel request.
* After `finished` the dialog stays open with a summary and the button becomes **Close**; if anything failed it grows a list of
  failures and a **Retry failed (n)** button which emits `retryRequested`.
* The upload dialog also emits `uploadFinished(result)`, which the explorer uses to refresh the table.

## Working with `.ui` files

* Edit with `pyside6-designer res/ui/<name>.ui`. Build layout in Designer; behaviour belongs in Python.
* Keep `objectName`s (table above). Adding a new widget: give it a name, then look it up in the matching wrapper class.
* Icons: `res/icons/{plus,reload,up}.png`; folder/file/new-folder/download icons come from `QStyle` standard pixmaps so they
  follow the OS theme. The app icon is `res/icon.png`.
* `Application.loader` and `widgets.utils.loader` are both `QUiLoader` instances; `loadUiFile` uses the one in `utils`.

## Export / Import

Toolbar buttons in the explorer, plus **Import backup...** on the start-up screen. Dialogs are in
`widgets/BackupDialogs.py`. An import sends `Signals.BACKUP_IMPORTED`: the explorer reloads from the root and the
start-up screen is shown with the imported settings, so Start reconnects with them.
