# Copyright The IETF Trust 2026, All Rights Reserved
"""Check submitted errata reports for spam, and record what the RPC decides.

The checks only sort reports for the RPC. Nothing is accepted or deleted by them,
and submitting never waits for them: a check that can't be made is shown as not
checked.
"""

import datetime
import hashlib
import json
import logging
import re
import urllib.error
from collections import Counter

import requests
from django.conf import settings
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.db.models.functions import TruncMonth
from django.utils import timezone
from django.utils.crypto import salted_hmac

from . import jev
from .models import (
    Screening,
    ScreeningDecision,
    ScreeningResults,
    StagedErratum,
    StagedErratumStatus,
)

logger = logging.getLogger(__name__)

Quote = ScreeningResults.Quote

# How many words in a row have to match for the original text to be partly quoted.
RUN_LENGTH = 8

# Links to these, or to anything under them, say nothing about a report.
USUAL_SITES = (
    "rfc-editor.org",
    "ietf.org",
    "irtf.org",
    "iana.org",
    "w3.org",
    "example.com",
    "example.net",
    "example.org",
    "example",
)

# Page breaks in the text version of older RFCs, which split quotable text.
PAGE_FOOTER = re.compile(r"^.*\[Page \d+\]\s*$", re.MULTILINE)
PAGE_HEADER = re.compile(r"^RFC \d+ .*\d{4}\s*$", re.MULTILINE)


class CheckUnavailable(Exception):
    """A check couldn't be made, but is worth trying again."""


def words(text):
    return re.findall(r"\w+", text.lower())


def fetch_rfc_text(rfc_number):
    """Return the RFC's text, or None if it has no text version."""
    base = settings.RFC_EDITOR_BASE.rstrip("/")
    try:
        response = requests.get(
            f"{base}/rfc/rfc{rfc_number}.txt",
            timeout=settings.DEFAULT_REQUESTS_TIMEOUT,
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
    except requests.RequestException as exc:
        raise CheckUnavailable(f"could not fetch the text of RFC {rfc_number}") from exc
    text = response.content.decode("utf-8", errors="replace")
    return PAGE_HEADER.sub("", PAGE_FOOTER.sub("", text.replace("\f", "\n")))


def find_quote(orig_text, rfc_text):
    """Return how much of orig_text is in rfc_text, comparing only the words."""
    quoted = words(orig_text)
    if not quoted:
        return Quote.EMPTY
    if rfc_text is None:
        return Quote.NO_RFC_TEXT
    rfc_words = words(rfc_text)
    if f" {' '.join(quoted)} " in f" {' '.join(rfc_words)} ":
        return Quote.EXACT
    if len(quoted) < RUN_LENGTH:
        found = set(quoted) <= set(rfc_words)
    else:

        def runs(a):
            return {
                tuple(a[i : i + RUN_LENGTH]) for i in range(len(a) - RUN_LENGTH + 1)
            }

        found = not runs(quoted).isdisjoint(runs(rfc_words))
    return Quote.PARTLY if found else Quote.NOT_FOUND


def find_outside_links(*texts):
    """Return the hosts linked to that aren't among the USUAL_SITES."""
    hosts = {
        host.lower().rstrip(".")
        for text in texts
        for host in re.findall(r"https?://([\w.-]+)", text)
    }
    return sorted(
        host[:255]
        for host in hosts
        if not any(host == site or host.endswith(f".{site}") for site in USUAL_SITES)
    )


def ask_jev(staged_erratum):
    """Return (answers, error, retry). Exactly one of answers and error is set.

    Nothing from the report or from Jev's reply is put in the error.
    """
    state = jev.build_state(
        staged_erratum.rfc_number,
        staged_erratum.rfc_metadata.title,
        staged_erratum.section,
        staged_erratum.orig_text,
        staged_erratum.corrected_text,
        staged_erratum.notes,
    )
    try:
        return jev.ask(state, settings.JEV_API_KEY), "", False
    except urllib.error.HTTPError as exc:
        # Jev's own words for "try again" are 429 and 529. Anything else below 500,
        # such as a bad key, would fail the same way every time.
        return None, f"Jev answered HTTP {exc.code}", exc.code == 429 or exc.code >= 500
    except ValueError:
        return None, "Jev gave an answer that could not be read", False
    except OSError:  # URLError and TimeoutError are both OSErrors
        return None, "Jev could not be reached", True


def hash_report(staged_erratum):
    """Identify the parts of a report that the checks depend on."""
    parts = [
        staged_erratum.rfc_number,
        staged_erratum.section,
        staged_erratum.orig_text,
        staged_erratum.corrected_text,
        staged_erratum.notes,
    ]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _start(staged_erratum_id):
    """Return the report and its Screening, or None if there's nothing to screen.

    Makes the checks that need no other service, and clears the results of the
    others if the report has been edited since.
    """
    with transaction.atomic():
        # Locked so that it can't be deleted before its Screening is created.
        staged = (
            StagedErratum.objects.select_for_update(of=("self",))
            .select_related("rfc_metadata")
            .filter(pk=staged_erratum_id, entry_status=StagedErratumStatus.SUBMITTED)
            .first()
        )
        if staged is None:
            return None
        report_hash = hash_report(staged)
        screening = Screening.objects.filter(staged_erratum=staged).first()
        if screening is None or screening.report_hash != report_hash:
            texts = (staged.orig_text, staged.corrected_text, staged.notes)
            submitted_at = staged.submitted_at or staged.created_at
            time_taken = submitted_at - staged.created_at
            screening, _ = Screening.objects.update_or_create(
                staged_erratum=staged,
                defaults={
                    "report_hash": report_hash,
                    "word_count": sum(len(words(text)) for text in texts),
                    "outside_links": find_outside_links(*texts),
                    "seconds_on_form": max(0, int(time_taken.total_seconds())),
                    "quote": "",
                    "jev_answers": {},
                    "classifier": "",
                    "jev_error": "",
                },
            )
    return staged, screening


def screen(staged_erratum_id):
    """Make the checks on a submitted report that haven't been made yet.

    Each result is saved as it comes, so one service being down doesn't hold up
    the others. Raises CheckUnavailable at the end if any is worth retrying.
    """
    started = _start(staged_erratum_id)
    if started is None:
        return
    staged, screening = started
    unavailable = []

    def store(**results):
        # Does nothing if the RPC has since dealt with the report or edited it.
        Screening.objects.filter(
            pk=screening.pk, report_hash=screening.report_hash
        ).update(updated_at=datetime.datetime.now(datetime.UTC), **results)

    if not screening.quote:
        try:
            store(quote=find_quote(staged.orig_text, fetch_rfc_text(staged.rfc_number)))
        except CheckUnavailable as exc:
            unavailable.append(str(exc))

    if settings.JEV_API_KEY and screening.classifier != jev.CLASSIFIER:
        answers, error, retry = ask_jev(staged)
        if answers is not None:
            store(jev_answers=answers, classifier=jev.CLASSIFIER, jev_error="")
        else:
            store(jev_error=error)
            if retry:
                unavailable.append(error)
            else:
                logger.error(f"Could not screen {staged_erratum_id}: {error}")

    if unavailable:
        raise CheckUnavailable("; ".join(unavailable))


def queue_screening(staged_erratum):
    """Screen a report in the background, once the current transaction commits."""
    from .tasks import screen_staged_erratum_task

    def enqueue():
        try:
            screen_staged_erratum_task.delay(str(staged_erratum.pk))
        except Exception:
            # The report is saved. screen_staged_errata_task finds what was missed.
            logger.warning(
                f"Could not queue {staged_erratum.pk} for screening", exc_info=True
            )

    transaction.on_commit(enqueue)


def unscreened_errata():
    """Submitted reports missing the RFC comparison or Jev's answers."""
    done = Screening.objects.filter(staged_erratum=OuterRef("pk")).exclude(quote="")
    if settings.JEV_API_KEY:
        done = done.filter(classifier=jev.CLASSIFIER)
    return StagedErratum.objects.filter(
        ~Exists(done), entry_status=StagedErratumStatus.SUBMITTED
    ).order_by("submitted_at")


def with_likely_spam(staged_errata, likely_spam):
    """Narrow staged errata to those that are, or aren't, likely spam.

    A report that hasn't been screened isn't likely spam.
    """
    flagged = Exists(
        Screening.objects.filter(
            Screening.likely_spam_q(), staged_erratum=OuterRef("pk")
        )
    )
    return staged_errata.filter(flagged if likely_spam else ~flagged)


def record_decision(staged_erratum, decision, user):
    """Keep what the RPC decided about a report that is about to be deleted."""
    if staged_erratum.entry_status != StagedErratumStatus.SUBMITTED:
        return None  # a draft was never put to the RPC
    screening = Screening.objects.filter(staged_erratum=staged_erratum).first()
    results = {}
    if screening is not None:
        results = {
            field.name: getattr(screening, field.name)
            for field in ScreeningResults._meta.get_fields()
        }
        results["likely_spam"] = screening.likely_spam
    email = staged_erratum.submitter_email.strip().lower()
    return ScreeningDecision.objects.create(
        decision=decision,
        decided_by=user,
        decided_by_name=user.name,
        rfc_number=staged_erratum.rfc_number,
        submitted_at=staged_erratum.submitted_at or staged_erratum.created_at,
        email_domain=email.rpartition("@")[2],
        # Keyed, so the address can't be found by hashing likely ones.
        email_hash=(
            salted_hmac("errata.screening.email", email, algorithm="sha256").hexdigest()
            if email
            else ""
        ),
        country=staged_erratum.submitter_country,
        **results,
    )


def replace_acceptance(erratum, decision, user):
    """Record a new decision about an accepted report whose erratum is being deleted.

    Does nothing if the report was accepted before decisions were recorded.
    """
    accepted = _current_decisions().filter(
        decision=ScreeningDecision.Decision.ACCEPTED,
        rfc_number=erratum.rfc_number,
        submitted_at=erratum.submitted_at,
    )
    new = accepted.first()
    if new is None:
        return None
    # Saved as a new row, with the rest as it was when the report was accepted.
    new.pk = None
    new._state.adding = True
    new.decision = decision
    new.decided_at = timezone.now()
    new.decided_by = user
    new.decided_by_name = user.name
    new.save()
    return new


def _current_decisions():
    """Leave out acceptances that were replaced when the erratum was deleted."""
    replacements = ScreeningDecision.objects.filter(
        rfc_number=OuterRef("rfc_number"),
        submitted_at=OuterRef("submitted_at"),
        email_hash=OuterRef("email_hash"),
        pk__gt=OuterRef("pk"),
    )
    return ScreeningDecision.objects.exclude(
        Exists(replacements), decision=ScreeningDecision.Decision.ACCEPTED
    )


def monthly_statistics():
    """Return counts of reports by the month they were submitted, latest first."""
    Decision = ScreeningDecision.Decision
    months = {
        row["month"]: row
        for row in _current_decisions()
        .annotate(month=TruncMonth("submitted_at"))
        .order_by()
        .values("month")
        .annotate(
            decided=Count("pk"),
            **{
                decision.value: Count("pk", filter=Q(decision=decision))
                for decision in Decision
            },
            spam_flagged=Count(
                "pk", filter=Q(decision=Decision.SPAM, likely_spam=True)
            ),
            spam_missed=Count(
                "pk", filter=Q(decision=Decision.SPAM, likely_spam=False)
            ),
            accepted_flagged=Count(
                "pk", filter=Q(decision=Decision.ACCEPTED, likely_spam=True)
            ),
        )
    }
    waiting = (
        StagedErratum.objects.filter(entry_status=StagedErratumStatus.SUBMITTED)
        .annotate(month=TruncMonth("submitted_at"))
        .order_by()
        .values("month")
        .annotate(waiting=Count("pk"))
    )
    for row in waiting:
        months.setdefault(row["month"], {"month": row["month"]}).update(row)
    for row in months.values():
        row["submitted"] = row.get("decided", 0) + row.get("waiting", 0)
    return [months[month] for month in sorted(months, reverse=True)]


def spam_summary(since=None, top=10):
    """Return where reports deleted as spam appeared to come from."""
    spam = ScreeningDecision.objects.filter(decision=ScreeningDecision.Decision.SPAM)
    if since is not None:
        spam = spam.filter(submitted_at__gte=since)

    def most_common(field):
        return list(
            spam.exclude(**{field: ""})
            .order_by()
            .values_list(field)
            .annotate(count=Count("pk"))
            .order_by("-count", field)[:top]
        )

    senders = (
        spam.exclude(email_hash="")
        .order_by()
        .values("email_hash")
        .annotate(count=Count("pk"))
    )
    links = Counter(
        host for hosts in spam.values_list("outside_links", flat=True) for host in hosts
    )
    return {
        "total": spam.count(),
        "senders": senders.count(),
        "repeat_senders": senders.filter(count__gt=1).count(),
        "domains": most_common("email_domain"),
        "countries": most_common("country"),
        "rfcs": list(
            spam.order_by()
            .values_list("rfc_number")
            .annotate(count=Count("pk"))
            .order_by("-count", "rfc_number")[:top]
        ),
        "links": links.most_common(top),
    }
