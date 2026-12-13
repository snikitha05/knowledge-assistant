# Restore from a backup

**Use when:** documents, users or conversations were deleted or damaged by mistake, or a
database broke. A restore puts **everything** back as it was at the time of the backup: changes
made after that backup are lost.

## What is backed up

Every night at 02:30 (UTC) the `backup` service saves, in one folder per night:
the database (documents, users, conversations, feedback), the search index (Qdrant), and the
original uploaded files, plus a list of checksums and counts. Backups are kept for **7 days**.
The job queue and caches (Redis) are not backed up: they refill by themselves.

## On the server

1. See which backups exist (newest last):

       docker compose -f docker-compose.prod.yml exec backup python -m scripts.backup --list

2. **First prove the backup is good** (doesn't change anything):

       make prod-restore-check BACKUP=20261213_023000

   It should end with `Restore OK`.
3. Put it back (people can't use the assistant for a minute or two):

       make prod-restore BACKUP=20261213_023000

   This stops the chat screen, API and worker, restores, checks every count against the
   backup, and starts everything again. It ends with `Restore OK`.
4. **Check:** open `https://<your address>`, log in, and look for the documents and
   conversations that were missing.

To take a backup by hand (e.g. before a big change): `make prod-backup`.

## On this Mac

    make backups                      # list them
    make restore-check BACKUP=latest  # prove the newest one works (changes nothing)
    make restore BACKUP=<folder>      # stop `make run` first; then start it again

## Keep a copy somewhere else

Backups live on the same server as the data. Once a week, copy the newest folder off the
server, for example from your own computer:

    docker compose -f docker-compose.prod.yml cp backup:/backups/<folder> ./<folder>   (on the server)
    scp -r <user>@<server>:<project folder>/<folder> .                                 (on your computer)
