# Errata Website

This is a simple Django re-implementation of the current errata system.
It is not intended to add features beyond these two:
* Verifiers will log in via datatracker credentials
* The RPC will vet all newly filed errata (and handle spam) before verifiers are asked to look

## Development

Have a datatracker development instance running at `http://localhost:8000` (it will serve as the OIDC provider)
```
dev ➜ /workspace (minimal) $ ./manage.py test

dev ➜ /workspace (minimal) $ ./manage.py runserver 8808
```
and browse to `http://localhost:8808`

### Spam screening

Submitted reports are checked for spam by a celery task (see `errata/screening.py`), and the ones that look like
spam are listed apart from the rest for the RPC. One of the checks asks Jev (TypeSafe AI), a hosted classifier. It is
sent only what the site would show publicly if the report were accepted, and never the submitter's name or email address.

* `ERRATA_JEV_API_KEY` - the Jev API key. Unset means nothing is sent to Jev, and the other checks still run.

`errata.tasks.screen_staged_errata_task` queues submitted reports that haven't been checked, 50 at a time unless given
another `limit`. Run it by hand when screening is first deployed, and to fill any gap left by a failure. In the admin, add
it as a periodic task that isn't enabled, then use the "Run selected tasks" action on it.

The thresholds, and what they were chosen on, are in `errata/jev.py` and in the `Screening` model. Measure again on real
reports before changing the pinned model or the wording of a question.

### Unsubmitted reports

`errata.tasks.delete_expired_drafts_task` deletes reports that were started but never submitted. In the admin, add it as a
periodic task that runs once a day.

* `ERRATA_DRAFT_EXPIRY_DAYS` - how many days after a report was started to delete it. The default is 30, and the least
  is 1.

### Blob storage

Dev uses [SeaweedFS](https://github.com/seaweedfs/seaweedfs) as an S3-compatible stand-in for production's R2.
The S3 API is at `http://blobstore:9000` inside the compose network (credentials in `docker/seaweedfs/s3.json`),
and the filer UI is at `http://localhost:9002` (buckets live under `/buckets`). The `blobstore-init` service
creates the buckets on startup.

If you previously ran the MinIO-based environment, its data volume (`<project>_blob_data`) is no longer used and
can be removed with `docker volume rm`.
