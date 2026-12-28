# Copyright The IETF Trust 2026, All Rights Reserved

import datetime

from django.db.models import Q
from django.utils import timezone

from errata_auth.utils import current_area

from .forms import ErrataSearchForm, ReportedErrataFilterForm, StagedErrataFilterForm
from .models import Erratum, StagedErratum, StagedErratumStatus
from .screening import with_likely_spam


def search_errata(form: ErrataSearchForm):
    if not (form.is_bound and form.is_valid()):
        return Erratum.objects.none()
    errata = Erratum.objects.order_by(
        "status__order", "rfc_number", "erratum_type__order", "pk"
    ).prefetch_related("rfc_metadata__area_assignment", "status", "erratum_type")
    if form.cleaned_data.get("rfc_number") is not None:
        errata = errata.filter(rfc_number=form.cleaned_data["rfc_number"])
    if form.cleaned_data.get("errata_id") is not None:
        errata = errata.filter(pk=form.cleaned_data["errata_id"])
    if form.cleaned_data.get("status") and form.cleaned_data["status"] != "any":
        status = form.cleaned_data["status"]
        if status == "verified_reported":
            errata = errata.filter(status__slug__in=["verified", "reported"])
        else:
            errata = errata.filter(status__slug=status)
    if form.cleaned_data.get("area") and form.cleaned_data["area"] != "any":
        area = form.cleaned_data["area"]
        if current_area(area) == area:
            # Includes the closed areas this area took over.
            errata = errata.filter(rfc_metadata__resolved_area=area)
        else:
            # A closed area finds only the RFCs recorded under it.
            errata = errata.filter(
                Q(rfc_metadata__area_assignment__area=area)
                | Q(
                    rfc_metadata__area_acronym=area,
                    rfc_metadata__area_assignment__isnull=True,
                )
            )
    if (
        form.cleaned_data.get("errata_type")
        and form.cleaned_data["errata_type"] != "any"
    ):
        errata = errata.filter(erratum_type__slug=form.cleaned_data["errata_type"])
    if form.cleaned_data.get("wg_acronym"):
        # Also finds the RFCs of groups this group replaced.
        errata = errata.filter(
            Q(rfc_metadata__group_acronym=form.cleaned_data["wg_acronym"])
            | Q(rfc_metadata__resolved_group_acronym=form.cleaned_data["wg_acronym"])
        )
    if form.cleaned_data.get("submitter_name"):
        errata = errata.filter(
            submitter_name__icontains=form.cleaned_data["submitter_name"]
        )
    if form.cleaned_data.get("stream") and form.cleaned_data["stream"] != "any":
        stream = form.cleaned_data["stream"].lower()
        if stream == "independent":
            stream = "ise"
        errata = errata.filter(rfc_metadata__stream=stream)
    if form.cleaned_data.get("date") != "":
        date_str = form.cleaned_data.get("date")
        if len(date_str) == 4:
            errata = errata.filter(submitted_at__year=date_str)
        elif len(date_str) in [6, 7]:
            year, month = map(int, date_str.split("-"))
            errata = errata.filter(submitted_at__year=year, submitted_at__month=month)
        else:
            year, month, day = map(int, date_str.split("-"))
            errata = errata.filter(
                submitted_at__year=year,
                submitted_at__month=month,
                submitted_at__day=day,
            )
    return errata


def filter_reported_errata(errata, form: ReportedErrataFilterForm):
    """Narrow reported errata to those submitted within the selected window.

    Takes a queryset rather than building one, because the caller's starting
    set depends on which errata the user may classify (see
    ``errata.utils.unverified_errata``).

    An unbound or invalid form leaves the queryset unnarrowed, which matches
    the "all" default.
    """
    if not (form.is_bound and form.is_valid()):
        return errata
    within = form.cleaned_data.get("within")
    if not within or within == "all":
        return errata
    cutoff = timezone.now() - datetime.timedelta(days=int(within))
    return errata.filter(submitted_at__gte=cutoff)


def filter_staged_errata(form: StagedErrataFilterForm):
    """Return submitted StagedErrata narrowed by the filter form.

    An unbound or invalid form yields the unfiltered set of submitted
    staged errata so the view still has something sensible to show.
    """
    staged_errata = StagedErratum.objects.filter(
        entry_status=StagedErratumStatus.SUBMITTED
    ).order_by("submitted_at")
    if not (form.is_bound and form.is_valid()):
        return staged_errata
    if form.cleaned_data.get("rfc_number") is not None:
        staged_errata = staged_errata.filter(rfc_number=form.cleaned_data["rfc_number"])
    if form.cleaned_data.get("submitter"):
        submitter = form.cleaned_data["submitter"]
        staged_errata = staged_errata.filter(
            Q(submitter_name__icontains=submitter)
            | Q(submitter_email__icontains=submitter)
        )
    if form.cleaned_data.get("date_from"):
        staged_errata = staged_errata.filter(
            submitted_at__date__gte=form.cleaned_data["date_from"]
        )
    if form.cleaned_data.get("date_to"):
        staged_errata = staged_errata.filter(
            submitted_at__date__lte=form.cleaned_data["date_to"]
        )
    if form.cleaned_data.get("screened"):
        staged_errata = with_likely_spam(
            staged_errata, form.cleaned_data["screened"] == "likely_spam"
        )
    return staged_errata
