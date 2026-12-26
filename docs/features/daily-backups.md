# Daily backups

Scrob backs up its database once a day on its own and removes old backups. The admin page shows whether it worked.

![The Backup card on the admin page with the time, size and number of the daily backups](images/daily-backups.png)

## What it is good for

In the original you can download a backup by hand, so it is easily forgotten. Here there is always a recent one to go back to
after a bad import or a mistake.

## How to use it

Nothing to do, it is on by default. The first backup is made a few minutes after the start, on a new installation
up to an hour after you create the first account. Later ones follow at about 03:30.

- **Keep more or fewer:** set `BACKUP_RETENTION_DAYS` in your compose file. The default is 7, `0` switches the backups off.
- **Check:** open **Admin**. The **Backup** card under **Database** shows the last backup and the last error.
- **Restore:** copy a file out of the container and upload it under **Restore**. The steps are in the README under
  [Daily backups](../../README.md#daily-backups).

## Limits

- **Same disk as your data.** These backups do not help when the disk fails. Copy them to another machine now and then.
- They need space: about the size of one backup times the number of days, plus one while a new one is
  written. With less than 512 MB left, no backup is made and the admin page shows the error.
- An old backup is removed only after a new one was written and read back. Only files with the name of a daily backup are
  removed; your own files in the folder stay.
- The files contain all stored API keys and tokens. They are never served over the web, but keep your copies private.
- Uploaded avatars, the image cache and your compose file are not included.
- Restoring replaces the data of all users. Backups do not move between this fork and the original, because the
  tables differ: restore a backup from the original there first, then switch to the fork.
- No change to the database.

## Status

Not part of the original Scrob, and not proposed there yet.
