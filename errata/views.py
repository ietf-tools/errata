# Copyright The IETF Trust 2025-2026, All Rights Reserved

import datetime
import json
import logging
import re
import urllib.parse

from django.db import transaction
from django.db.models import Count
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET

from errata.utils_api import requires_api_token
from errata_auth.utils import role_required

from .deletion import delete_erratum, get_deletion
from .forms import (
    REPORTED_WITHIN_CHOICES,
    AreaAssignmentForm,
    ChooseRfcForm,
    ConfirmExistingErrataReadForm,
    DeleteErratumForm,
    DuplicateReportForm,
    EditErratumForm,
    EditStagedErratumForm,
    ErrataSearchForm,
    GroupReplacementForm,
    ReclassifyErratumForm,
    ReportedErrataFilterForm,
    RfcNumberListForm,
    StagedErrataFilterForm,
)
from .mail import (
    send_duplicate_report_notification,
    send_erratum_classified_notification,
    send_erratum_deleted_notification,
    send_new_erratum_notification,
)
from .models import (
    AreaAssignment,
    Erratum,
    ErratumType,
    GroupReplacement,
    RfcMetadata,
    ScreeningDecision,
    StagedErratum,
    StagedErratumStatus,
    Status,
)
from .routing import preview_area_assignment, preview_group_replacement
from .screening import (
    monthly_statistics,
    queue_screening,
    record_decision,
    spam_summary,
    with_likely_spam,
)
from .search import filter_reported_errata, filter_staged_errata, search_errata
from .tasks import update_rfc_metadata_task
from .utils import can_classify, unverified_errata, with_rfc_has_verified

logger = logging.getLogger(__name__)


def user_info(request):
    return render(request, "errata/user_info.html")


@require_GET
def search(request):
    params = request.GET.copy()
    if params and not params.get("presentation"):
        # Links from other sites leave this out. Set it, so that the form shows the
        # presentation that is used.
        params["presentation"] = "records"
    form = ErrataSearchForm(params)
    if form.is_bound and form.is_valid() and request.GET != {}:
        errata = search_errata(form)
        if form.cleaned_data.get("presentation") == "table":
            template = "errata/list.html"
        else:
            template = "errata/list_detail.html"
            # The record view links to inline errata when an RFC has any
            # verified erratum; annotate to avoid a per-row query.
            errata = with_rfc_has_verified(errata)
        search_ran = True
    else:
        errata = Erratum.objects.none()
        template = "errata/list.html"
        search_ran = False
    return render(
        request, template, dict(errata=errata, form=form, search_ran=search_ran)
    )


@require_GET
def detail(request, pk):
    erratum = (
        with_rfc_has_verified(
            Erratum.objects.prefetch_related(
                "rfc_metadata__area_assignment", "status", "erratum_type"
            )
        )
        .filter(pk=pk)
        .first()
    )
    if erratum is None:
        deletion = get_deletion(pk)
        if deletion is None:
            raise Http404
        return render(
            request, "errata/deleted.html", dict(deletion=deletion), status=410
        )
    return render(request, "errata/detail.html", dict(erratum=erratum))


def new_entry_instructions(request):
    if request.method == "POST":
        form = ChooseRfcForm(request.POST)
        if form.is_valid():
            rfc_number = form.cleaned_data["rfc_number"]
            return redirect("errata_new_review_existing", rfc_number=rfc_number)
    else:
        form = ChooseRfcForm()
    return render(request, "errata/entry_instructions.html", dict(form=form))


def new_review_existing(request, rfc_number: int):
    if not RfcMetadata.objects.filter(rfc_number=rfc_number).exists():
        return render(
            request,
            "errata/review_existing.html",
            dict(
                error_message=(
                    f"RFC{rfc_number} has not been published. (Recently published "
                    "RFCs may not yet be provisioned in the errata system.)"
                ),
            ),
        )
    search_form = ErrataSearchForm(dict(rfc_number=rfc_number))
    errata = search_errata(search_form)
    if request.method == "POST":
        confirm_form = ConfirmExistingErrataReadForm(request.POST)
        if confirm_form.is_valid():
            staged_erratum = StagedErratum.objects.create(
                rfc_number=rfc_number, rfc_metadata_id=rfc_number
            )
            return redirect("errata_new_edit", staged_erratum_id=staged_erratum.id)
    else:
        confirm_form = ConfirmExistingErrataReadForm()
    return render(
        request,
        "errata/review_existing.html",
        dict(errata=errata, rfc_number=rfc_number, form=confirm_form, search_ran=True),
    )


def new_edit(request, staged_erratum_id):
    staged_erratum = get_object_or_404(
        StagedErratum, id=staged_erratum_id, entry_status=StagedErratumStatus.INCOMPLETE
    )

    if request.method == "POST":
        form = EditStagedErratumForm(
            rfc_number=staged_erratum.rfc_number, data=request.POST
        )
        if form.is_valid():
            staged_erratum.submitter_name = form.cleaned_data["submitter_name"]
            staged_erratum.submitter_email = form.cleaned_data["submitter_email"]
            if staged_erratum.rfc_number >= 8650:  # Start of the v3 RFCs
                staged_erratum.formats = form.cleaned_data["formats"]
            else:
                staged_erratum.formats = [
                    "TXT",
                ]
            staged_erratum.section = form.cleaned_data["section"]
            staged_erratum.orig_text = form.cleaned_data["orig_text"]
            staged_erratum.corrected_text = form.cleaned_data["corrected_text"]
            staged_erratum.notes = form.cleaned_data["notes"]
            staged_erratum.save()
            return redirect("errata_new_preview", staged_erratum_id=staged_erratum.id)
    else:
        form = EditStagedErratumForm(
            rfc_number=staged_erratum.rfc_number,
            initial=dict(
                submitter_name=staged_erratum.submitter_name,
                submitter_email=staged_erratum.submitter_email,
                formats=staged_erratum.formats,
                section=staged_erratum.section,
                orig_text=staged_erratum.orig_text,
                corrected_text=staged_erratum.corrected_text,
                notes=staged_erratum.notes,
            ),
        )
    return render(
        request,
        "errata/new_edit.html",
        dict(staged_erratum=staged_erratum, form=form),
    )


def _submitter_country(request):
    """Return the two-character code Cloudflare gives for the submitter's country.

    Blank if there isn't one, as when Cloudflare can't tell or isn't in front.
    """
    country = request.headers.get("CF-IPCountry", "").upper()
    if country == "XX" or not re.fullmatch(r"[A-Z0-9]{2}", country):
        return ""
    return country


def new_preview(request, staged_erratum_id):
    staged_erratum = get_object_or_404(StagedErratum, id=staged_erratum_id)
    if staged_erratum.entry_status == StagedErratumStatus.SUBMITTED:
        return render(
            request,
            "errata/new_submission_success.html",
            dict(
                rfc_number=staged_erratum.rfc_number,
                staged_erratum_id=staged_erratum.id,
            ),
        )
    today = datetime.date.today()
    if request.method == "POST":
        if "return_to_edit" in request.POST:
            return redirect("errata_new_edit", staged_erratum_id=staged_erratum.id)
        elif "submit_for_screening" in request.POST:
            staged_erratum.entry_status = StagedErratumStatus.SUBMITTED
            staged_erratum.submitted_at = datetime.datetime.now(datetime.UTC)
            staged_erratum.submitter_country = _submitter_country(request)
            staged_erratum.save()
            queue_screening(staged_erratum)
            return render(
                request,
                "errata/new_submission_success.html",
                dict(
                    rfc_number=staged_erratum.rfc_number,
                    staged_erratum_id=staged_erratum.id,
                ),
            )
    return render(
        request,
        "errata/new_preview.html",
        dict(erratum=staged_erratum, today=today),
    )


def _staged_queue_url(likely_spam):
    return reverse("errata_likely_spam_list" if likely_spam else "errata_staged_list")


@role_required("rpc")
def staged_list(request, likely_spam=False):
    """Show the submitted reports that are, or aren't, likely spam."""
    if request.method == "POST":
        uuid = request.POST.get("uuid")
        action = request.POST.get("action")
        staged_erratum = get_object_or_404(StagedErratum, id=uuid)
        if action == "delete":
            return redirect(
                "errata_staged_confirm_delete", staged_erratum_id=staged_erratum.id
            )
        elif action == "edit":
            return redirect(
                "errata_staged_rpc_edit", staged_erratum_id=staged_erratum.id
            )
        elif action in ("post_editorial", "post_technical"):
            return redirect(
                "errata_staged_rpc_add_to_unverified",
                staged_erratum_id=staged_erratum.id,
                erratum_type=action[5:],
            )
        else:
            pass
    submitted = StagedErratum.objects.filter(entry_status=StagedErratumStatus.SUBMITTED)
    staged_errata = with_rfc_has_verified(
        with_likely_spam(submitted, likely_spam)
        .select_related("rfc_metadata__area_assignment", "screening")
        .order_by("submitted_at")
    )
    return render(
        request,
        "errata/staged_list.html",
        dict(
            staged_errata=staged_errata,
            likely_spam=likely_spam,
            other_count=with_likely_spam(submitted, not likely_spam).count(),
        ),
    )


def _delete_reason(request):
    """Return the reason given for a deletion, or None if it isn't a known one.

    A page opened before reasons were added sends none. Its button said "Delete
    (Spam)".
    """
    reason = request.POST.get("reason", ScreeningDecision.Decision.SPAM)
    return reason if reason in ScreeningDecision.DELETE_REASONS else None


@role_required("rpc")
def staged_bulk_delete(request):
    """Filter submitted staged errata and delete them in bulk.

    Either the explicitly checked errata (``selected``) are deleted, or, when
    ``select_all_matching`` is set, every staged erratum matching the current
    filter is deleted. The filter is carried in the POST body so it survives
    the round trip and can be re-derived for "select all matching".
    """
    if request.method == "POST":
        reason = _delete_reason(request)
        # The "select_all_matching" branch is currently unreachable from the UI:
        # with no pagination the template's single "Select all" checks every row,
        # so the "selected" list already covers the whole filtered set. It is kept
        # here for when pagination is added -- see the TODO in
        # templates/errata/staged_bulk_delete.html for re-adding the checkbox.
        if request.POST.get("select_all_matching"):
            staged_errata = filter_staged_errata(StagedErrataFilterForm(request.POST))
        else:
            selected_ids = request.POST.getlist("selected")
            staged_errata = StagedErratum.objects.filter(
                id__in=selected_ids, entry_status=StagedErratumStatus.SUBMITTED
            )
        deleted_ids = []
        if reason is not None:
            with transaction.atomic():
                # Locked so that each report's decision is recorded only once.
                for staged_erratum in staged_errata.select_for_update():
                    record_decision(staged_erratum, reason, request.user)
                    deleted_ids.append(staged_erratum.pk)
                StagedErratum.objects.filter(pk__in=deleted_ids).delete()
        if deleted_ids:
            logger.info(
                f"Bulk deleted {len(deleted_ids)} staged errata as {reason}: "
                f"{', '.join(str(pk) for pk in deleted_ids)}"
            )
        # Reconstruct the GET URL with the incoming querystring. Sanitize the
        # querystring against StagedErrataFilterForm to prevent arbitrary fields
        # being injected. This does not interact with the `selected` or
        # `select_all_matching` parameters, which are only used on the POST.
        url = reverse("errata_staged_bulk_delete")
        raw_qs = request.POST.get("querystring", "")
        if raw_qs:
            # n.b. this will need attention if we use multi-valued params in the form
            flat = {k: v[0] for k, v in urllib.parse.parse_qs(raw_qs).items() if v}
            qs_form = StagedErrataFilterForm(flat)
            if qs_form.is_valid():
                # Add querystring if valid, else fall back to empty
                safe_params = {k: v for k, v in qs_form.cleaned_data.items() if v}
                if safe_params:
                    url = f"{url}?{urllib.parse.urlencode(safe_params)}"
        return redirect(url)
    filter_form = StagedErrataFilterForm(request.GET or None)
    staged_errata = filter_staged_errata(filter_form).select_related("screening")
    return render(
        request,
        "errata/staged_bulk_delete.html",
        dict(
            staged_errata=staged_errata,
            filter_form=filter_form,
            delete_reasons=ScreeningDecision.DELETE_REASONS,
        ),
    )


@role_required("rpc")
def staged_confirm_delete(request, staged_erratum_id):
    staged_erratum = get_object_or_404(StagedErratum, id=staged_erratum_id)
    duplicate_form = DuplicateReportForm(rfc_number=staged_erratum.rfc_number)
    if request.method == "POST":
        action = request.POST.get("action")
        reason = _delete_reason(request)
        is_duplicate = reason == ScreeningDecision.Decision.DUPLICATE
        if is_duplicate:
            duplicate_form = DuplicateReportForm(
                request.POST, rfc_number=staged_erratum.rfc_number
            )
        if (
            action == "delete"
            and reason is not None
            and (not is_duplicate or duplicate_form.is_valid())
        ):
            with transaction.atomic():
                staged_erratum = get_object_or_404(
                    StagedErratum.objects.select_for_update(), id=staged_erratum_id
                )
                likely_spam = staged_erratum.likely_spam
                record_decision(staged_erratum, reason, request.user)
                staged_erratum.delete()
            logger.info(f"Deleted staged erratum {staged_erratum_id} as {reason}")
            if is_duplicate:
                send_duplicate_report_notification(
                    staged_erratum,
                    duplicate_form.cleaned_data["duplicate_of"],
                    request.user,
                )
            return redirect(_staged_queue_url(likely_spam))
        else:
            pass
    return render(
        request,
        "errata/staged_erratum_confirm_delete.html",
        dict(
            erratum=staged_erratum,
            delete_reasons=ScreeningDecision.DELETE_REASONS,
            duplicate_form=duplicate_form,
            queue_url=_staged_queue_url(staged_erratum.likely_spam),
        ),
    )


@role_required("rpc")
def staged_rpc_edit(request, staged_erratum_id):
    staged_erratum = get_object_or_404(StagedErratum, id=staged_erratum_id)
    if request.method == "POST":
        form = EditStagedErratumForm(
            rfc_number=staged_erratum.rfc_number, data=request.POST
        )
        if form.is_valid():
            staged_erratum.submitter_name = form.cleaned_data["submitter_name"]
            staged_erratum.submitter_email = form.cleaned_data["submitter_email"]
            if staged_erratum.rfc_number >= 8650:  # Start of the v3 RFCs
                staged_erratum.formats = form.cleaned_data["formats"]
            else:
                staged_erratum.formats = [
                    "TXT",
                ]
            staged_erratum.section = form.cleaned_data["section"]
            staged_erratum.orig_text = form.cleaned_data["orig_text"]
            staged_erratum.corrected_text = form.cleaned_data["corrected_text"]
            staged_erratum.notes = form.cleaned_data["notes"]
            staged_erratum.save()
            queue_screening(staged_erratum)
            return redirect("errata_staged_list")
    else:
        form = EditStagedErratumForm(
            rfc_number=staged_erratum.rfc_number,
            initial=dict(
                submitter_name=staged_erratum.submitter_name,
                submitter_email=staged_erratum.submitter_email,
                formats=staged_erratum.formats,
                section=staged_erratum.section,
                orig_text=staged_erratum.orig_text,
                corrected_text=staged_erratum.corrected_text,
                notes=staged_erratum.notes,
            ),
        )
    return render(
        request,
        "errata/staged_erratum_rpc_edit.html",
        dict(erratum=staged_erratum, form=form),
    )


@role_required("rpc")
def staged_rpc_add_to_unverified(request, staged_erratum_id, erratum_type):
    staged_erratum = get_object_or_404(StagedErratum, id=staged_erratum_id)
    erratum_type = get_object_or_404(ErratumType, slug=erratum_type)
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action == "confirm":
            reported = Status.objects.get(slug="reported")
            with transaction.atomic():
                staged_erratum = get_object_or_404(
                    StagedErratum.objects.select_for_update(), id=staged_erratum_id
                )
                likely_spam = staged_erratum.likely_spam
                erratum = Erratum.objects.create(
                    rfc_number=staged_erratum.rfc_number,
                    rfc_metadata_id=staged_erratum.rfc_number,
                    status=reported,
                    erratum_type=erratum_type,
                    section=staged_erratum.section,
                    orig_text=staged_erratum.orig_text,
                    corrected_text=staged_erratum.corrected_text,
                    submitter_name=staged_erratum.submitter_name,
                    submitter_email=staged_erratum.submitter_email,
                    notes=staged_erratum.notes,
                    submitted_at=staged_erratum.submitted_at,
                    # created_at gets default of now
                    # updated_at is an AutoDateTimeField
                    formats=staged_erratum.formats,
                )
                record_decision(
                    staged_erratum, ScreeningDecision.Decision.ACCEPTED, request.user
                )
                staged_erratum.delete()
            logger.info(
                f"Promoted staged erratum {staged_erratum_id} to Erratum {erratum.pk}"
            )
            send_new_erratum_notification(erratum, request.user)
            return redirect(_staged_queue_url(likely_spam))
        else:
            pass
    return render(
        request,
        "errata/staged_add_to_unverified.html",
        dict(erratum=staged_erratum, erratum_type=erratum_type),
    )


@role_required("rpc")
def rpc_screening_statistics(request):
    since = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=90)
    return render(
        request,
        "errata/rpc_screening_statistics.html",
        dict(
            months=monthly_statistics(),
            summaries=[
                ("Last 90 days", spam_summary(since)),
                ("Since records began", spam_summary()),
            ],
        ),
    )


# Show the table-of-contents navigation once the combined list gets long
# enough that scrolling to a section is tedious.
REPORTED_LIST_TOC_THRESHOLD = 10


def _within_filter(request):
    """Return the (form, value) pair for the reported list's date filter.

    The value is the validated ``within`` query parameter, or "all" when it is
    absent or unrecognized.
    """
    form = ReportedErrataFilterForm(request.GET or None)
    within = "all"
    if form.is_bound and form.is_valid():
        within = form.cleaned_data.get("within") or "all"
    return form, within


def _with_within(url, within):
    """Append the reported list's date filter to ``url``, if one is in effect.

    Carrying the filter in the URL is what keeps it alive across the classify
    round trip: the classify page links back with it, and its redirects rebuild
    it, so a reader who narrowed to "last 7 days" returns to that same view.
    """
    if not within or within == "all":
        return url
    return f"{url}?{urllib.parse.urlencode({'within': within})}"


@role_required("rpc", "verifier")
def reported_list(request):
    # An unrecognized "within" value leaves the form invalid, which the filter
    # treats as "all" -- a bad URL shows everything rather than an error.
    filter_form, selected_within = _within_filter(request)
    all_reported = unverified_errata(request.user)
    reported = with_rfc_has_verified(
        filter_reported_errata(all_reported, filter_form)
        .select_related("rfc_metadata__area_assignment")
        .order_by("rfc_number")
    )
    sections = [
        {
            "title": "Reported Technical",
            "anchor": "reported-technical",
            "errata": reported.filter(erratum_type__slug="technical"),
        },
        {
            "title": "Reported Editorial",
            "anchor": "reported-editorial",
            "errata": reported.filter(erratum_type__slug="editorial"),
        },
    ]
    total = reported.count()
    # Unnarrowed, the two counts are the same query; only pay for it when filtering.
    total_unfiltered = total if selected_within == "all" else all_reported.count()
    return render(
        request,
        "errata/reported_list.html",
        dict(
            sections=sections,
            total=total,
            total_unfiltered=total_unfiltered,
            hidden_count=total_unfiltered - total,
            within_choices=REPORTED_WITHIN_CHOICES,
            selected_within=selected_within,
            # Suffix for links out to the classify page, so the filter survives.
            within_query=_with_within("", selected_within),
            show_toc=total > REPORTED_LIST_TOC_THRESHOLD,
        ),
    )


@role_required("rpc", "verifier")
def reported_classify(request, erratum_id: int):
    # TODO: Consider not filtering to "reported" and showing
    # a simple "this erratum has already been classified" instead
    # of a 400 if the status isn't reported.
    erratum = get_object_or_404(
        with_rfc_has_verified(Erratum.objects.all()),
        id=erratum_id,
        status_id="reported",
    )
    # Make sure this user can manipulate this erratum
    if not can_classify(request.user, erratum_id):
        raise Http404
    # The list's date filter rides along in the query string. The form posts to
    # the current URL, so it is still here on POST and can be put back on both
    # redirect targets.
    _, within = _within_filter(request)
    list_url = _with_within(reverse("errata_reported_list"), within)
    if request.method == "POST":
        form = EditErratumForm(data=request.POST, instance=erratum)
        if form.is_valid():
            action = request.POST.get("action", "")
            if action == "save":
                form.save()
                return redirect(
                    _with_within(
                        reverse(
                            "errata_reported_classify",
                            kwargs={"erratum_id": erratum.id},
                        ),
                        within,
                    )
                )
            elif action.startswith("mark_") and action[5:] in (
                "verified",
                "rejected",
                "held_for_doc_update",
            ):
                erratum = form.save(commit=False)
                erratum.status_id = action[5:]
                erratum.verifier_name = request.user.name
                erratum.verifier_email = request.user.email
                erratum.verified_at = datetime.datetime.now(datetime.UTC)
                erratum.save()
                send_erratum_classified_notification(erratum, request.user)
                return redirect(list_url)
            else:
                pass
    else:
        form = EditErratumForm(instance=erratum)
    return render(
        request, "errata/reported_classify.html", dict(form=form, list_url=list_url)
    )


@role_required("rpc")
def rpc_reclassify(request, erratum_id: int):
    # Let the RPC edit and reclassify an erratum that has already been
    # classified (i.e. is no longer in the "reported" state). Newly reported
    # errata go through reported_classify instead.
    erratum = get_object_or_404(
        with_rfc_has_verified(Erratum.objects.exclude(status_id="reported")),
        id=erratum_id,
    )
    if request.method == "POST":
        action = request.POST.get("action", "")
        form = ReclassifyErratumForm(data=request.POST, instance=erratum, action=action)
        if form.is_valid():
            if action == "save":
                form.save()
                return redirect("errata_rpc_reclassify", erratum_id=erratum.id)
            elif action.startswith("mark_") and action[5:] in (
                "verified",
                "rejected",
                "held_for_doc_update",
            ):
                erratum = form.save(commit=False)
                erratum.status_id = action[5:]
                if (
                    form.cleaned_data["on_behalf_of"]
                    == ReclassifyErratumForm.ON_BEHALF_OF_MYSELF
                ):
                    erratum.verifier_name = request.user.name
                    erratum.verifier_email = request.user.email
                else:
                    erratum.verifier_name = form.cleaned_data["verifier_name"]
                    erratum.verifier_email = form.cleaned_data["verifier_email"]
                erratum.verified_at = datetime.datetime.now(datetime.UTC)
                erratum.save()
                send_erratum_classified_notification(erratum, request.user)
                return redirect("errata_detail", pk=erratum.id)
            else:
                pass
    else:
        form = ReclassifyErratumForm(instance=erratum)
    return render(request, "errata/rpc_reclassify.html", dict(form=form))


@role_required("rpc")
def rpc_delete_erratum(request, erratum_id: int):
    """Delete an erratum that should not have been moved to Reported"""
    # A classified erratum has to be returned to Reported first.
    reported = Erratum.objects.select_related("rfc_metadata", "erratum_type").filter(
        status_id="reported"
    )
    erratum = get_object_or_404(reported, id=erratum_id)
    if request.method == "POST":
        form = DeleteErratumForm(request.POST, erratum=erratum)
        if form.is_valid():
            reason = form.cleaned_data["reason"]
            duplicate_of = form.cleaned_data["duplicate_of"]
            with transaction.atomic():
                # Locked so that it is deleted, and its recipients told, only once.
                # Kept apart from erratum, which still has its ID for the message.
                locked = get_object_or_404(
                    Erratum.objects.select_for_update().filter(status_id="reported"),
                    id=erratum_id,
                )
                delete_erratum(locked, reason, request.user, duplicate_of)
            logger.info(f"{request.user.name} deleted erratum {erratum_id} as {reason}")
            send_erratum_deleted_notification(
                erratum, reason, duplicate_of, form.cleaned_data["note"], request.user
            )
            return redirect("errata_detail", pk=erratum_id)
    else:
        form = DeleteErratumForm(erratum=erratum)
    return render(
        request, "errata/rpc_delete_erratum.html", dict(erratum=erratum, form=form)
    )


@role_required("rpc")
def rpc_force_metadata_update(request):
    if request.method == "POST":
        form = RfcNumberListForm(request.POST)
        if form.is_valid():
            rfc_numbers = form.cleaned_data["rfc_numbers"]
            update_rfc_metadata_task.delay(rfc_numbers)
            return redirect("errata_rpc_force_metadata_update_accepted")
    else:
        form = RfcNumberListForm()
    return render(request, "errata/rpc_force_metadata_update.html", dict(form=form))


@role_required("rpc")
def rpc_force_metadata_update_accepted(request):
    return render(request, "errata/rpc_force_metadata_update_accepted.html")


RECENT_HISTORY_LENGTH = 20


def _routing_edit(request, form, preview, list_url_name, title):
    """Edit an area assignment or group replacement, previewing before saving.

    The first submission shows what the change would do, with the values held
    in hidden fields. Saving from there applies it; going back edits again.
    """
    context = dict(form=form, title=title, list_url=reverse(list_url_name))
    if request.method == "POST" and form.is_valid():
        action = request.POST.get("action", "")
        if action == "save":
            form.save()
            return redirect(list_url_name)
        elif action == "preview":
            context["preview"] = preview(form.instance)
            return render(request, "errata/rpc_routing_confirm.html", context)
    return render(request, "errata/rpc_routing_edit.html", context)


def _routing_remove(request, instance, preview, list_url_name, title):
    if request.method == "POST":
        instance.delete()
        return redirect(list_url_name)
    return render(
        request,
        "errata/rpc_routing_remove.html",
        dict(
            title=title,
            preview=preview,
            list_url=reverse(list_url_name),
        ),
    )


@role_required("rpc")
def rpc_area_assignments(request):
    assignments = list(AreaAssignment.objects.all())
    titles = dict(
        RfcMetadata.objects.filter(
            rfc_number__in=[a.rfc_metadata_id for a in assignments]
        ).values_list("rfc_number", "title")
    )
    for assignment in assignments:
        assignment.title = titles.get(assignment.rfc_metadata_id, "")
    history = AreaAssignment.history.select_related("history_user").order_by(
        "-history_date", "-history_id"
    )[:RECENT_HISTORY_LENGTH]
    return render(
        request,
        "errata/rpc_area_assignments.html",
        dict(assignments=assignments, history=history),
    )


@role_required("rpc")
def rpc_area_assignment_edit(request, pk=None):
    instance = None if pk is None else get_object_or_404(AreaAssignment, pk=pk)
    form = AreaAssignmentForm(
        data=request.POST if request.method == "POST" else None, instance=instance
    )
    return _routing_edit(
        request,
        form,
        lambda assignment: preview_area_assignment(
            assignment.rfc_metadata_id, assignment.area
        ),
        "errata_rpc_area_assignments",
        "Add Area Assignment"
        if instance is None
        else f"Edit Area Assignment for RFC {instance.rfc_metadata_id}",
    )


@role_required("rpc")
def rpc_area_assignment_remove(request, pk):
    assignment = get_object_or_404(AreaAssignment, pk=pk)
    return _routing_remove(
        request,
        assignment,
        preview_area_assignment(assignment.rfc_metadata_id, ""),
        "errata_rpc_area_assignments",
        f"Remove Area Assignment for RFC {assignment.rfc_metadata_id}",
    )


@role_required("rpc")
def rpc_group_replacements(request):
    replacements = list(GroupReplacement.objects.all())
    rfc_counts = dict(
        RfcMetadata.objects.filter(group_acronym__in=[r.group for r in replacements])
        .values("group_acronym")
        .annotate(count=Count("rfc_number"))
        .values_list("group_acronym", "count")
    )
    for replacement in replacements:
        replacement.rfc_count = rfc_counts.get(replacement.group, 0)
    history = GroupReplacement.history.select_related("history_user").order_by(
        "-history_date", "-history_id"
    )[:RECENT_HISTORY_LENGTH]
    return render(
        request,
        "errata/rpc_group_replacements.html",
        dict(replacements=replacements, history=history),
    )


@role_required("rpc")
def rpc_group_replacement_edit(request, pk=None):
    instance = None if pk is None else get_object_or_404(GroupReplacement, pk=pk)
    form = GroupReplacementForm(
        data=request.POST if request.method == "POST" else None, instance=instance
    )
    return _routing_edit(
        request,
        form,
        preview_group_replacement,
        "errata_rpc_group_replacements",
        "Add Group Replacement"
        if instance is None
        else f"Edit Replacement of {instance.group}",
    )


@role_required("rpc")
def rpc_group_replacement_remove(request, pk):
    replacement = get_object_or_404(GroupReplacement, pk=pk)
    return _routing_remove(
        request,
        replacement,
        preview_group_replacement(replacement, delete=True),
        "errata_rpc_group_replacements",
        f"Remove Replacement of {replacement.group}",
    )


@requires_api_token
@csrf_exempt
def api_rfc_metadata_update(request):
    if request.method != "POST":
        return JsonResponse({"error": "Only POST requests are allowed."}, status=405)
    try:
        data = json.loads(request.body)
        rfc_number_list = data.get("rfc_number_list", None)
        if rfc_number_list is None:
            return JsonResponse({"error": "rfc_number_list is required."}, status=400)
        if type(rfc_number_list) is not list:
            return JsonResponse(
                {"error": "rfc_number_list must be a list."},
                status=400,
            )
        if any([type(num) is not int or num <= 0 for num in rfc_number_list]):
            return JsonResponse(
                {"error": "rfc_number_list must be a list of positive integers."},
                status=400,
            )
        update_rfc_metadata_task.delay(rfc_number_list)
        return JsonResponse(
            {"message": f"Metadata update for RFCs {rfc_number_list} has been queued."}
        )
    except json.JSONDecodeError:
        return JsonResponse({"error": "Invalid JSON."}, status=400)
