# Copyright The IETF Trust 2026, All Rights Reserved
"""Deleting errata that were already public, and saying so afterwards

The deleted erratum's last history record is all that is kept. Its change reason
holds the reason, followed by the ID of the erratum it duplicated if there is one.
"""

from dataclasses import dataclass
from datetime import datetime

from .models import Erratum, ScreeningDecision


@dataclass(frozen=True)
class Deletion:
    erratum_id: int
    rfc_number: int
    deleted_at: datetime
    # One of ScreeningDecision.DELETE_REASONS, or "" if none was recorded
    reason: str
    duplicate_of_id: int | None


def delete_erratum(erratum, reason, duplicate_of=None):
    """Delete an erratum, keeping the reason in its history"""
    erratum._change_reason = (
        f"{reason} {duplicate_of.pk}" if duplicate_of is not None else str(reason)
    )
    erratum.delete()


def get_deletion(erratum_id):
    """Return the Deletion of the erratum that had this ID, or None"""
    record = Erratum.history.filter(id=erratum_id).first()
    if record is None or record.history_type != "-":
        return None
    reason, _, duplicate_of_id = (record.history_change_reason or "").partition(" ")
    if reason not in ScreeningDecision.DELETE_REASONS:
        reason = duplicate_of_id = ""  # deleted in the admin
    return Deletion(
        erratum_id=erratum_id,
        rfc_number=record.rfc_number,
        deleted_at=record.history_date,
        reason=reason,
        duplicate_of_id=int(duplicate_of_id) if duplicate_of_id else None,
    )
