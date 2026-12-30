# Copyright The IETF Trust 2025-2026, All Rights Reserved

import datetime
import json
import operator
from email.policy import EmailPolicy
from functools import reduce

import rpcapi_client
from django.conf import settings
from django.db.models import Exists, OuterRef, Q

from errata_auth.utils import is_rpc, verification_scope

from .models import Erratum, RfcMetadata
from .rpcapi import with_rpcapi


def rfc_info_url(rfc_number):
    """URL of the RFC Editor info page for the given RFC number."""
    base = settings.RFC_EDITOR_BASE.rstrip("/")
    return f"{base}/info/rfc{rfc_number}"


def rfc_inline_errata_url(rfc_number):
    """URL of the RFC Editor inline-errata page for the given RFC number."""
    base = settings.RFC_EDITOR_BASE.rstrip("/")
    return f"{base}/rfc/inline-errata/rfc{rfc_number}.html"


def with_rfc_has_verified(queryset):
    """Annotate each row with whether its RFC has any verified erratum.

    The annotation is named ``rfc_has_verified``. Works for querysets of any
    model exposing ``rfc_number`` (Erratum and StagedErratum), avoiding a
    per-row query in the templates.
    """
    return queryset.annotate(
        rfc_has_verified=Exists(
            Erratum.objects.filter(
                rfc_number=OuterRef("rfc_number"), status_id="verified"
            )
        )
    )


def unverified_errata(user):
    unverified = Erratum.objects.filter(status_id="reported")
    if is_rpc(user):
        return unverified
    scope = verification_scope(user)
    if not scope:
        return unverified.none()

    queries_to_union = []
    if scope.areas:
        # An area assignment gives the assigned area's ADs access without
        # removing the access of the ADs of the area the datatracker reports.
        queries_to_union.append(Q(rfc_metadata__area_acronym__in=scope.areas))
        queries_to_union.append(Q(rfc_metadata__resolved_area__in=scope.areas))
    # Group roles give access to the group's RFCs and to those of the groups it
    # replaced. A replaced group's roles keep their access.
    if scope.ietf_groups:
        queries_to_union.append(
            Q(rfc_metadata__stream="ietf")
            & (
                Q(rfc_metadata__group_acronym__in=scope.ietf_groups)
                | Q(rfc_metadata__resolved_group_acronym__in=scope.ietf_groups)
            )
        )
    if scope.groups:
        queries_to_union.append(Q(rfc_metadata__group_acronym__in=scope.groups))
        queries_to_union.append(
            Q(rfc_metadata__resolved_group_acronym__in=scope.groups)
        )
    if scope.streams:
        queries_to_union.append(Q(rfc_metadata__stream__in=scope.streams))
    if scope.sponsor_email:
        # The datatracker puts RFCs from outside a working group in the General
        # Area, whichever area their sponsoring AD is in.
        queries_to_union.append(
            Q(
                rfc_metadata__stream="ietf",
                rfc_metadata__group_acronym="none",
                rfc_metadata__doc_ad_email__iexact=scope.sponsor_email,
            )
        )
    combined_queries = reduce(operator.or_, queries_to_union)
    return unverified.filter(combined_queries)


def can_classify(user, erratum_id):
    return unverified_errata(user).filter(id=erratum_id).exists()


@with_rpcapi
def update_rfc_metadata(rfc_numbers=(), *, rpcapi: rpcapi_client.RedApi) -> None:
    """Update the rfc_metadata table for a given list of rfc numbers.

    If no list is provided, update metadata for all RFCs.
    """
    api_kwargs = dict(sort=["published"], limit=500)
    if rfc_numbers != ():
        api_kwargs["number"] = list(rfc_numbers)
    policy = EmailPolicy(utf8=True)
    page = rpcapi.red_doc_list(**api_kwargs)
    offset = 0
    while offset < page.count:
        for r in page.results:
            authors = []
            for a in r.authors:
                name = a.titlepage_name
                if a.is_editor:
                    name += ", Ed."
                authors.append(name)
            author_emails = []
            for a in r.authors:
                if a.email is not None:
                    header = policy.header_factory("To", a.email)
                    if len(header.defects) == 0:
                        author_emails.append(a.email)
            area_ad_emails = []
            if r.area and r.area.ads:
                for ad in r.area.ads:
                    if ad.email is not None:
                        header = policy.header_factory("To", ad.email)
                        if len(header.defects) == 0:
                            area_ad_emails.append(ad.email)
            RfcMetadata.objects.filter(rfc_number=r.number).update_or_create(
                rfc_number=r.number,
                defaults=dict(
                    title=r.title,
                    draft_name=r.draft.name if r.draft else "",
                    author_names=", ".join(authors),
                    author_emails=", ".join(author_emails),
                    shepherd_email=r.draft.shepherd.email
                    if r.draft and r.draft.shepherd and r.draft.shepherd.email
                    else "",
                    doc_ad_email=r.ad.email if r.ad and r.ad.email else "",
                    area_ad_emails=", ".join(area_ad_emails),
                    std_level=r.status.name.title(),
                    publication_year=r.published.year,
                    publication_month=r.published.month,
                    group_acronym=r.group.acronym,
                    group_name=r.group.name,
                    group_list_email=r.group_list_email,
                    area_acronym=r.area.acronym if r.area else "",
                    stream=r.stream.slug,
                    obsoleted_by=", ".join(
                        [
                            f"RFC{o.number}"
                            for o in sorted(r.obsoleted_by, key=lambda x: x.number)
                        ]
                    ),
                    updated_by=", ".join(
                        [
                            f"RFC{u.number}"
                            for u in sorted(r.updated_by, key=lambda x: x.number)
                        ]
                    ),
                ),
            )
        offset += len(page.results)
        api_kwargs["offset"] = offset
        if offset < page.count:
            page = rpcapi.red_doc_list(**api_kwargs)
    return


def errata_json():
    """Return a JSON object of all errata with their metadata."""
    # Used to test emitting errata.json in Pacific time:
    # from zoneinfo import ZoneInfo
    # pacific_tz = ZoneInfo("America/Los_Angeles")

    rows = [
        {
            "errata_id": f"{e.id}",
            "doc-id": f"RFC{e.rfc_metadata.rfc_number}",  # Note the hyphen in the key
            "errata_status_code": f"{e.status.name}",
            "errata_type_code": f"{e.erratum_type.name}",
            "section": e.section if not e.section.startswith("99") else e.section[2:],
            "orig_text": e.orig_text,
            "correct_text": e.corrected_text,
            "notes": e.notes,
            "submit_date": e.submitted_at.date().isoformat(),
            "submitter_name": e.submitter_name,
            "verifier_id": "",  # deprecating verifier_id
            "verifier_name": e.verifier_name,
            "update_date": e.updated_at.strftime("%Y-%m-%d %H:%M:%S")
            if e.updated_at is not None
            else None,
            # "update_date": e.updated_at.astimezone(pacific_tz)
            #     .strftime("%Y-%m-%d %H:%M:%S"),
        }
        for e in Erratum.objects.select_related("rfc_metadata").all()
    ]
    return json.dumps(rows)


def counts_per_authority(as_of: datetime.datetime = None):
    """Return a JSON object of counts of errata by authority as of a given date."""
    if as_of is None:
        qs = Erratum.objects.filter(erratum_type_id="technical", status_id="reported")
    else:
        qs = Erratum.history.as_of(as_of).filter(
            erratum_type_id="technical",
            status_id="reported",
        )
    results = {}
    for authority in [
        "art",
        "gen",
        "int",
        "ops",
        "rtg",
        "sec",
        "wit",
        "iab",
        "ise",
        "irtf",
        "legacy",
        "editorial",
    ]:
        if authority == "legacy":
            authority_q = Q(
                rfc_metadata__stream=authority,
                rfc_metadata__area_assignment__isnull=True,
            )
        elif authority in ["iab", "ise", "irtf", "editorial"]:
            authority_q = Q(rfc_metadata__stream=authority)
        else:
            authority_q = Q(rfc_metadata__resolved_area=authority)
        count = qs.filter(authority_q).count()
        results[authority] = count
    return results
