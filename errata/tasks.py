# Copyright The IETF Trust 2025-2026, All Rights Reserved

import datetime
import io

import requests
from celery import shared_task
from celery.utils.log import get_task_logger
from django.conf import settings
from django.core.files.storage import storages
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from utils.task_utils import RetryTask

from . import screening
from .models import (
    DirtyBits,
    Erratum,
    MailMessage,
    StagedErratum,
    StagedErratumStatus,
)
from .utils import errata_json, update_rfc_metadata

logger = get_task_logger(__name__)


class EmailTask(RetryTask):
    max_retries = 4 * 24 * 3  # every 15 minutes for 3 days
    # When retries run out, the admins will be emailed. There's a good chance that
    # sending that mail will fail also, but it's what we have for now.


class SendEmailError(Exception):
    pass


@shared_task(base=EmailTask, autoretry_for=(SendEmailError,))
def send_mail_task(message_id):
    message = MailMessage.objects.get(pk=message_id)
    email = message.as_emailmessage()
    try:
        email.send()
    except Exception as err:
        logger.error(
            "Sending with subject '%s' failed: %s",
            message.subject,
            str(err),
        )
        raise SendEmailError from err
    else:
        # Flag that the message was sent in case the task fails before deleting it
        MailMessage.objects.filter(pk=message_id).update(sent=True)
    finally:
        # Always increment this
        MailMessage.objects.filter(pk=message_id).update(attempts=F("attempts") + 1)
    message.delete()


class ScreeningTask(RetryTask):
    max_retries = 4 * 24  # every 15 minutes for a day


@shared_task(base=ScreeningTask, autoretry_for=(screening.CheckUnavailable,))
def screen_staged_erratum_task(staged_erratum_id):
    screening.screen(staged_erratum_id)


@shared_task
def screen_staged_errata_task(limit=50):
    """Queue submitted reports that haven't been checked for spam, oldest first.

    Run this by hand from the admin when screening is first deployed, and to fill
    gaps left by a failure. The limit keeps one run inside Jev's rate limit. Run it
    again for the rest.
    """
    unscreened = list(screening.unscreened_errata()[:limit])
    for staged_erratum in unscreened:
        screening.queue_screening(staged_erratum)
    logger.info(f"Queued {len(unscreened)} staged errata for screening")


@shared_task
def delete_expired_drafts_task():
    """Delete reports that were started long ago and never submitted

    N.B. This task MUST be set up to run periodically.
    Once a day is suggested.
    """
    days = settings.DRAFT_EXPIRY_DAYS
    if days < 1:
        # This would delete drafts that people are still working on.
        logger.error(f"DRAFT_EXPIRY_DAYS is {days}, not deleting any drafts")
        return
    with transaction.atomic():
        # Lock the drafts, so that one being submitted right now isn't deleted.
        expired = list(
            StagedErratum.objects.select_for_update()
            .filter(
                entry_status=StagedErratumStatus.INCOMPLETE,
                created_at__lt=timezone.now() - datetime.timedelta(days=days),
            )
            .values_list("pk", flat=True)
        )
        StagedErratum.objects.filter(pk__in=expired).delete()
    logger.info(f"Deleted {len(expired)} drafts more than {days} days old")


@shared_task
def update_rfc_metadata_task(rfc_numbers=()):
    logger.info(
        f"Starting update_rfc_metadata_task for RFCs: "
        f"{rfc_numbers if rfc_numbers else 'all RFCs'}"
    )
    update_rfc_metadata(rfc_numbers)


@shared_task
def update_errata_json_task():
    """Periodically update errata.json based on `errata_json` DirtyBits

    N.B. This task MUST be set up to run periodically.
    An initial period of 5m is suggested.
    """
    dirty_work = DirtyBits.objects.get(slug=DirtyBits.Slugs.ERRATA_JSON)
    if dirty_work.dirty_time is None:
        logger.error(
            f"DirtyBits `{DirtyBits.Slugs.ERRATA_JSON}` object has unexpected "
            f"dirty_time of None, skipping update"
        )
    elif (
        dirty_work.processed_time is None
        or dirty_work.dirty_time >= dirty_work.processed_time
    ):
        logger.info(
            f"Refreshing errata.json: dirty_time >= processed_time: "
            f"{dirty_work.dirty_time} >= {dirty_work.processed_time}"
        )
        new_processed_time_start = datetime.datetime.now(datetime.UTC)
        if dirty_work.processed_time is None:
            dirty_errata_histories = Erratum.history.all()
        else:
            dirty_errata_histories = Erratum.history.filter(
                history_date__gt=dirty_work.processed_time
            )
        dirty_rfc_numbers = list(
            dirty_errata_histories.values_list("rfc_number", flat=True)
            .distinct()
            .order_by("rfc_number")
        )
        try:
            red_bucket = storages["red_bucket"]
            red_bucket.save("other/errata.json", io.StringIO(errata_json()))
            # Intentionally not using .delay()
            trigger_red_precompute_multiple_task(rfc_number_list=dirty_rfc_numbers)
            DirtyBits.objects.filter(slug=DirtyBits.Slugs.ERRATA_JSON).update(
                processed_time=new_processed_time_start
            )
        except Exception as e:
            # Log the error and swallow it.
            logger.error(f"Attempt to push to red_bucket failed: {e}")
    else:
        pass


@shared_task
def mail_monthly_report_task():
    """Send a monthly report to the stream managers.

    This must be scheduled for the 1st of each month.
    Suggested time is 12:00 UTC.
    """

    # Avoid a circular import
    from errata.mail import build_monthly_report

    moment = datetime.datetime.now(datetime.UTC)
    message = build_monthly_report(moment)
    # We're already in a task.
    send_mail_task(message.id)


# Providing this as a shared task even though it's only currently used directly from
# the update_errata_json_task, to allow it to be run from the admin if needed.
@shared_task
def trigger_red_precompute_multiple_task(rfc_number_list=()):
    url = getattr(settings, "TRIGGER_RED_PRECOMPUTE_MULTIPLE_URL", None)
    if url is not None:
        payload = {
            "rfcs": ",".join([str(n) for n in rfc_number_list]),
        }
        try:
            logger.info(
                f"Triggering red precompute multiple for RFCs {rfc_number_list}"
            )
            response = requests.post(
                url,
                json=payload,
                timeout=settings.DEFAULT_REQUESTS_TIMEOUT,
            )
        except requests.Timeout as e:
            logger.error(f"POST request timed out for {url}: {e}")
            return
        if response.status_code != 200:
            logger.error(
                f"POST request failed for {url}: {response.status_code} {response.text}"
            )
    else:
        logger.error(
            "No URL configured for triggering red precompute multiple, skipping"
        )
