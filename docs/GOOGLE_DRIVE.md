# Google Drive backup and sync (optional)

Off until you connect it with the **Google Drive** button (start-up screen) or **Drive** (explorer toolbar).

## Setup

1. In the [Google Cloud console](https://console.cloud.google.com/) create a project and enable the **Google Drive API**.
2. Configure the consent screen and set the publishing status to **In production**. While it is **Testing**,
   Google expires the sign-in after 7 days.
3. Create an OAuth client of type **Desktop app**.
4. Enter its client ID and secret in CosmicStorage, press **Connect** and sign in in the browser.

Use the same OAuth client and Google account on every computer: with the `drive.file` scope an app only sees the
files its own client created.

On a new computer, connect from the start-up screen: file list, encryption key and Telegram settings are restored.

## Security

The backups are ordinary, **unencrypted** `*.csbackup` files (database, `config.ini` with the bot token,
encryption keys). Anyone who can open one can read every stored file. Do not share the `CosmicStorage` folder.
The Google sign-in itself is kept in `gdrive.json` and is never part of a backup.

## When it syncs

At start-up (before the first screen, can be skipped), every 10 minutes (`"interval_minutes"` in `gdrive.json`),
on **Sync now**, and when the app quits. A change in the database is never applied while an upload, download,
rename or dialog is in progress.

## Versions

Every state of the file list that is synced or exported is a *version* that records the version(s) it was made
from. The file name `CosmicStorage-v000012-<UTC time>-<id>.csbackup` shows the sequence number; the history
inside decides what happens:

| Newest Drive version compared to this computer | Result |
| --- | --- |
| made from ours (upstream) | switch to it |
| an ancestor of ours | upload ours |
| diverged (whatever the numbers say) | merge, upload the result |

Each upload is a new file, so computers uploading at the same moment cannot overwrite each other; the next sync
merges both. The newest 20 are kept, older ones go to the Drive's bin.

## Merge rules

The merge compares both sides with their last common version. The rules are listed at the top of
`src/services/MergeService.py`. In short: a change beats a deletion, the later of two renames/moves wins, folders
of the same name merge, and different files with the same name are both kept (` (2)`). Without a common version
(first connection of a computer that already has files, after a manual import) the result is the union of both.

The database as it was before the last change by sync is kept in `db.sqlite3.before-sync`.

## Limits

* Settings are only copied to a computer that has none; later changes to them are not synced.
* All computers must use the same Telegram bot (file ids only work for the bot that uploaded them). A backup of
  another bot is refused.
* All computers must run a version of the app with the same database schema. After an update that changes the
  schema, sync refuses the old backups; remove them from the Drive folder to start over.
* Quitting waits for the last upload.
