# Copyright The IETF Trust 2025-2026, All Rights Reserved

import calendar

from django import template

from errata.utils import can_classify, rfc_info_url, rfc_inline_errata_url

register = template.Library()

register.filter("rfc_info_url", rfc_info_url)
register.filter("rfc_inline_errata_url", rfc_inline_errata_url)


@register.filter
def suppress_strings_starting_with_99(value):
    """
    Returns "-" if string starts with "99", otherwise returns the input string.
    """
    if isinstance(value, str) and value.startswith("99"):
        return "-"
    return value


@register.filter
def month_name(month_number):
    return calendar.month_name[month_number]


@register.filter
def has_role(user, role_names):
    from errata_auth.utils import has_role

    if not user:
        return False
    return has_role(user, role_names.split(","))


@register.filter
def is_classifiable_by(erratum, user):
    return can_classify(user, erratum.id)


@register.filter
def txt_errata_section(erratum):
    if erratum.section.upper() == "GLOBAL":
        return "Throughout the document, when it says:"
    elif suppress_strings_starting_with_99(erratum.section) != "-":
        return f"Section {erratum.section} says:"
    else:
        # Covers the html branch for strings of len < 2
        # with a return of "" instead of &nbsp;
        return erratum.section[2:]


@register.filter
def txt_errata_verifying_party(erratum, rpc_classifying=False):
    if rpc_classifying:
        return "RFC Production Center"
    rfc_meta = erratum.rfc_metadata
    if rfc_meta.assigned_area != "" or rfc_meta.stream == "ietf":
        return "IESG"
    elif rfc_meta.stream == "irtf":
        return "IRSG"
    elif rfc_meta.stream == "iab":
        return "IAB"
    elif rfc_meta.stream == "ise":
        return "ISE & Editorial Board"
    elif rfc_meta.stream == "editorial":
        return "RSAB"
    else:
        return "RFC-Editor"


JEV_QUESTION_LABELS = {
    "meaningful": "Jev: meaningful technical writing?",
    "related": "Jev: correction is about the original text?",
    "mistaken": "Jev: submitter mistook what the form is for?",
}


@register.filter
def jev_answers(screening):
    """Return (question, answer) pairs to show for a Screening, if Jev answered."""
    if not screening:
        return []
    return [
        (label, f"{screening.jev_answers[name]:.0%} likely")
        for name, label in JEV_QUESTION_LABELS.items()
        if name in screening.jev_answers
    ]


@register.filter
def duration(seconds):
    """Show a number of seconds to the nearest unit that suits it."""
    if seconds is None:
        return "Not known"
    units = (("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1))
    unit, size = next((u for u in units if seconds >= u[1]), units[-1])
    count = round(seconds / size)
    return f"{count} {unit}{'' if count == 1 else 's'}"
