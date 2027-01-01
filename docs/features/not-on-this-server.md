# Not on this server

After a push to Plex, Jellyfin, Emby or Silo, titles the server does not have are no longer counted as failed. They are listed
in a quiet grey note, and only real failures stay in the yellow warning.

![A finished push: one real failure in the yellow warning, three titles in the grey note](images/not-on-this-server.png)

## What it is good for

If you have watched or rated more than your server holds, every full push used to report hundreds of failures. A real one,
for example a rating the server rejected, was easy to miss among them.

## How to use it

1. Open **Connections** and start a push to your media server.
2. The result line shows three numbers, for example *1 ok, 1 failed, 3 not on this server*.
3. Click the yellow warning to see what really failed, or the grey note to see what the server does not have. Ratings
   give the exact reason, watched titles a general one.

There is nothing to switch on.

## Limits

- Movies and episodes without an ID to look them up by are in the grey note too, because the server cannot be searched for
  them.
- Ratings for a whole show are never pushed. They are listed in the grey note as well, even if the server has the show.
- If the search for a title fails, it counts as failed, not as missing. If Jellyfin, Emby or Silo does not answer at the
  start, the whole push fails.
- Season ratings that cannot be matched to a season in Plex still count as failed.
- Results of pushes made before the update keep their old numbers. No change to the database.

## Status

Not part of the original Scrob, and not proposed there yet.
