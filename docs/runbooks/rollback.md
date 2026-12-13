# Roll back a bad update

**Use when:** after a new version was put on the server, something that used to work is broken
(errors, wrong answers, the chat screen won't load). Rolling back puts the previous version's
programs back. **Documents, users and conversations are not changed.**

## On the server

1. See which versions are on the server (newest first):

       make prod-versions

2. Go back to the version that ran before the update:

       make prod-rollback

   Or to a specific one from the list: `make prod-rollback VERSION=a1b2c3d`.
   It ends with `Now running version …` once every part is healthy.
3. **Check:** `make prod-ps` shows every line `healthy`; open `https://<your address>` and ask
   "What is the VPN server address?".
4. Tell the developer which version was bad (shown by `make prod-versions`) so it can be fixed.

## If the bad update changed the database

Updates that change the database say so in their notes. Older programs may not understand the
newer database. If the rollback starts but answers fail, put back the backup from **before** the
update (see [restore-backup.md](restore-backup.md)): every update is preceded by
`make prod-backup`, so that backup exists.

## Going forward again

When the fix is ready, build and start the new version as usual:

    make prod-build
    make prod-up
