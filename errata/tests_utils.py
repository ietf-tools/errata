# Copyright The IETF Trust 2026, All Rights Reserved

import datetime
import json

from django.test import TestCase

from errata.factories import ErratumFactory, RfcMetadataFactory, UserFactory
from errata.models import ErratumType, GroupReplacement, Status
from errata.utils import (
    can_classify,
    counts_per_authority,
    errata_json,
    unverified_errata,
)


def _verifier(**roles_kwargs):
    """Return a user who passes is_verifier() with the given roles list."""
    return UserFactory(**roles_kwargs)


class UnverifiedErratumVerifierTest(TestCase):
    """Tests for the verifier-role query-building path of unverified_errata()

    The rpc and non-verifier paths are already covered by UtilsTest in tests.py.
    """

    def setUp(self):
        self.reported = Status.objects.get(slug="reported")
        self.iab_rfc = RfcMetadataFactory(stream="iab")
        self.irtf_rfc = RfcMetadataFactory(stream="irtf")
        self.editorial_rfc = RfcMetadataFactory(stream="editorial")
        self.ise_rfc = RfcMetadataFactory(stream="ise")
        self.cfrg_rfc = RfcMetadataFactory(stream="irtf", group_acronym="cfrg")
        self.ops_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="ops", area_assignment=""
        )
        self.art_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="art", area_assignment=""
        )
        self.iab_erratum = ErratumFactory(
            rfc_metadata=self.iab_rfc, rfc_number=self.iab_rfc.rfc_number
        )
        self.irtf_erratum = ErratumFactory(
            rfc_metadata=self.irtf_rfc, rfc_number=self.irtf_rfc.rfc_number
        )
        self.editorial_erratum = ErratumFactory(
            rfc_metadata=self.editorial_rfc, rfc_number=self.editorial_rfc.rfc_number
        )
        self.ise_erratum = ErratumFactory(
            rfc_metadata=self.ise_rfc, rfc_number=self.ise_rfc.rfc_number
        )
        self.cfrg_erratum = ErratumFactory(
            rfc_metadata=self.cfrg_rfc, rfc_number=self.cfrg_rfc.rfc_number
        )
        self.ops_erratum = ErratumFactory(
            rfc_metadata=self.ops_rfc, rfc_number=self.ops_rfc.rfc_number
        )
        self.art_erratum = ErratumFactory(
            rfc_metadata=self.art_rfc, rfc_number=self.art_rfc.rfc_number
        )

    def test_iab_chair_sees_iab_errata(self):
        user = UserFactory(roles=[["chair", "iab"]])
        result = unverified_errata(user)
        self.assertIn(self.iab_erratum, result)

    def test_iab_delegate_stream_manager_sees_iab_errata(self):
        user = UserFactory(roles=[["delegate_stream_manager", "iab"]])
        result = unverified_errata(user)
        self.assertIn(self.iab_erratum, result)

    def test_irtf_chair_sees_irtf_errata(self):
        user = UserFactory(roles=[["chair", "irtf"]])
        result = unverified_errata(user)
        self.assertIn(self.irtf_erratum, result)

    def test_irtf_delegate_stream_manager_sees_irtf_errata(self):
        user = UserFactory(roles=[["delegate_stream_manager", "irtf"]])
        result = unverified_errata(user)
        self.assertIn(self.irtf_erratum, result)

    def test_cfrg_chair_sees_cfrg_errata(self):
        user = UserFactory(roles=[["chair", "cfrg"]])
        result = unverified_errata(user)
        self.assertIn(self.cfrg_erratum, result)

    def test_cfrg_chair_does_not_see_other_irtf_errata(self):
        # A non-CFRG IRTF RFC must not be visible to the CFRG chair.
        user = UserFactory(roles=[["chair", "cfrg"]])
        result = unverified_errata(user)
        self.assertNotIn(self.irtf_erratum, result)

    def test_irtf_chair_sees_cfrg_errata(self):
        # The IRTF stream chair still sees CFRG errata (it is IRTF stream).
        user = UserFactory(roles=[["chair", "irtf"]])
        result = unverified_errata(user)
        self.assertIn(self.cfrg_erratum, result)

    def test_rsab_chair_sees_editorial_errata(self):
        user = UserFactory(roles=[["chair", "rsab"]])
        result = unverified_errata(user)
        self.assertIn(self.editorial_erratum, result)

    def test_rsab_delegate_stream_manager_sees_editorial_errata(self):
        user = UserFactory(roles=[["delegate_stream_manager", "rsab"]])
        result = unverified_errata(user)
        self.assertIn(self.editorial_erratum, result)

    def test_ise_chair_sees_ise_errata(self):
        user = UserFactory(roles=[["chair", "ise"]])
        result = unverified_errata(user)
        self.assertIn(self.ise_erratum, result)

    def test_ise_chair_does_not_see_irtf_errata(self):
        user = UserFactory(roles=[["chair", "ise"]])
        result = unverified_errata(user)
        self.assertNotIn(self.irtf_erratum, result)

    def test_iesg_ad_sees_own_area_errata(self):
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]])
        result = unverified_errata(user)
        self.assertIn(self.ops_erratum, result)

    def test_iesg_ad_does_not_see_other_area_errata(self):
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]])
        result = unverified_errata(user)
        self.assertNotIn(self.iab_erratum, result)

    def test_iesg_art_ad_sees_art_area_errata(self):
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "art"]])
        result = unverified_errata(user)
        self.assertIn(self.art_erratum, result)

    def test_iesg_ad_without_area_role_does_not_see_area_errata(self):
        # Has ad/iesg but no specific area role — area queries are not added.
        user = UserFactory(roles=[["ad", "iesg"]])
        result = unverified_errata(user)
        self.assertNotIn(self.ops_erratum, result)

    def test_area_assignment_overrides_area_acronym(self):
        assigned_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="art", area_assignment="ops"
        )
        assigned_erratum = ErratumFactory(
            rfc_metadata=assigned_rfc, rfc_number=assigned_rfc.rfc_number
        )
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]])
        result = unverified_errata(user)
        self.assertIn(assigned_erratum, result)

    def test_iesg_ad_sees_errata_for_group_outside_area(self):
        # e.g. an OPS AD serving as the AD for an INT working group
        ntp_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="int", area_assignment="", group_acronym="ntp"
        )
        ntp_erratum = ErratumFactory(
            rfc_metadata=ntp_rfc, rfc_number=ntp_rfc.rfc_number
        )
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"], ["ad", "ntp"]])
        result = unverified_errata(user)
        self.assertIn(ntp_erratum, result)
        self.assertIn(self.ops_erratum, result)

    def test_group_ad_role_requires_iesg_role(self):
        ntp_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="int", area_assignment="", group_acronym="ntp"
        )
        ntp_erratum = ErratumFactory(
            rfc_metadata=ntp_rfc, rfc_number=ntp_rfc.rfc_number
        )
        user = UserFactory(roles=[["ad", "ntp"]])
        result = unverified_errata(user)
        self.assertNotIn(ntp_erratum, result)

    def test_group_ad_role_limited_to_ietf_stream(self):
        ise_rfc = RfcMetadataFactory(stream="ise", group_acronym="ntp")
        ise_erratum = ErratumFactory(
            rfc_metadata=ise_rfc, rfc_number=ise_rfc.rfc_number
        )
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ntp"]])
        result = unverified_errata(user)
        self.assertNotIn(ise_erratum, result)

    def test_area_ad_role_does_not_match_area_group(self):
        # RFCs from the area-level group (e.g. group "ops") are not picked up
        # by the group match; access to those is unchanged.
        area_group_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="", area_assignment="", group_acronym="ops"
        )
        area_group_erratum = ErratumFactory(
            rfc_metadata=area_group_rfc, rfc_number=area_group_rfc.rfc_number
        )
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]])
        result = unverified_errata(user)
        self.assertNotIn(area_group_erratum, result)

    def test_area_ad_without_group_role_sees_group_errata(self):
        # The area's own ADs keep access when another AD holds the group role.
        ntp_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="int", area_assignment="", group_acronym="ntp"
        )
        ntp_erratum = ErratumFactory(
            rfc_metadata=ntp_rfc, rfc_number=ntp_rfc.rfc_number
        )
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "int"]])
        result = unverified_errata(user)
        self.assertIn(ntp_erratum, result)

    def test_group_ad_role_does_not_extend_to_other_groups_in_area(self):
        other_int_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="int", area_assignment="", group_acronym="dhc"
        )
        other_int_erratum = ErratumFactory(
            rfc_metadata=other_int_rfc, rfc_number=other_int_rfc.rfc_number
        )
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"], ["ad", "ntp"]])
        result = unverified_errata(user)
        self.assertNotIn(other_int_erratum, result)

    def test_non_ad_group_role_does_not_grant_group_errata(self):
        # Only the "ad" role on a group counts; e.g. chairing it does not.
        ntp_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="int", area_assignment="", group_acronym="ntp"
        )
        ntp_erratum = ErratumFactory(
            rfc_metadata=ntp_rfc, rfc_number=ntp_rfc.rfc_number
        )
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"], ["chair", "ntp"]])
        result = unverified_errata(user)
        self.assertNotIn(ntp_erratum, result)

    def test_iesg_art_ad_sees_app_and_rai_errata(self):
        # art took over the closed app and rai areas, by acronym or assignment.
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "art"]])
        for oldarea in ["app", "rai"]:
            for field in ["area_acronym", "area_assignment"]:
                with self.subTest(oldarea=oldarea, field=field):
                    rfc_fields = {"area_acronym": "", "area_assignment": ""}
                    rfc_fields[field] = oldarea
                    rfc = RfcMetadataFactory(stream="ietf", **rfc_fields)
                    erratum = ErratumFactory(
                        rfc_metadata=rfc, rfc_number=rfc.rfc_number
                    )
                    self.assertIn(erratum, unverified_errata(user))

    def test_non_art_ad_does_not_see_app_or_rai_errata(self):
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]])
        for oldarea in ["app", "rai"]:
            with self.subTest(oldarea=oldarea):
                rfc = RfcMetadataFactory(stream="ietf", area_acronym=oldarea)
                erratum = ErratumFactory(rfc_metadata=rfc, rfc_number=rfc.rfc_number)
                self.assertNotIn(erratum, unverified_errata(user))

    def test_iesg_wit_ad_sees_tsv_errata(self):
        # wit took over the RFCs of groups that concluded in the closed tsv area.
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "wit"]])
        for field in ["area_acronym", "area_assignment"]:
            with self.subTest(field=field):
                rfc_fields = {"area_acronym": "", "area_assignment": ""}
                rfc_fields[field] = "tsv"
                rfc = RfcMetadataFactory(stream="ietf", **rfc_fields)
                erratum = ErratumFactory(rfc_metadata=rfc, rfc_number=rfc.rfc_number)
                self.assertIn(erratum, unverified_errata(user))

    def test_non_wit_ad_does_not_see_tsv_errata(self):
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]])
        rfc = RfcMetadataFactory(stream="ietf", area_acronym="tsv")
        erratum = ErratumFactory(rfc_metadata=rfc, rfc_number=rfc.rfc_number)
        self.assertNotIn(erratum, unverified_errata(user))

    def test_group_moved_out_of_tsv_stays_with_its_new_area(self):
        # e.g. ippm moved from tsv to ops; the datatracker reports ops.
        rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="ops", area_assignment="", group_acronym="ippm"
        )
        erratum = ErratumFactory(rfc_metadata=rfc, rfc_number=rfc.rfc_number)
        wit_ad = UserFactory(roles=[["ad", "iesg"], ["ad", "wit"]])
        ops_ad = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]])
        self.assertNotIn(erratum, unverified_errata(wit_ad))
        self.assertIn(erratum, unverified_errata(ops_ad))

    def _replaced_ippm_erratum(self, **replacement):
        rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="ops", area_assignment="", group_acronym="ippm"
        )
        erratum = ErratumFactory(rfc_metadata=rfc, rfc_number=rfc.rfc_number)
        GroupReplacement.objects.create(
            group="ippm",
            replacement_group="bpm",
            replacement_list_email="bpm@ietf.org",
            **replacement,
        )
        return erratum

    def test_replacement_groups_ad_sees_replaced_groups_errata(self):
        erratum = self._replaced_ippm_erratum()
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "bpm"]])
        self.assertIn(erratum, unverified_errata(user))

    def test_replaced_groups_ad_keeps_access(self):
        erratum = self._replaced_ippm_erratum()
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ippm"]])
        self.assertIn(erratum, unverified_errata(user))

    def test_replacement_area_ads_get_access(self):
        erratum = self._replaced_ippm_erratum(replacement_area="wit")
        wit_ad = UserFactory(roles=[["ad", "iesg"], ["ad", "wit"]])
        ops_ad = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]])
        self.assertIn(erratum, unverified_errata(wit_ad))
        # As with an area assignment, the original area's ADs keep access.
        self.assertIn(erratum, unverified_errata(ops_ad))

    def test_original_area_ad_keeps_access_after_area_assignment(self):
        # Documents current behavior: area_assignment adds the assigned area's
        # ADs without removing the original area's ADs.
        assigned_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="art", area_assignment="ops"
        )
        assigned_erratum = ErratumFactory(
            rfc_metadata=assigned_rfc, rfc_number=assigned_rfc.rfc_number
        )
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "art"]])
        result = unverified_errata(user)
        self.assertIn(assigned_erratum, result)

    def test_verifier_sees_only_reported_errata(self):
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"], ["ad", "ntp"]])
        ntp_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="int", area_assignment="", group_acronym="ntp"
        )
        for slug in ["verified", "rejected", "held_for_doc_update", "sort_fix"]:
            with self.subTest(status=slug):
                status = Status.objects.get(slug=slug)
                ops_erratum = ErratumFactory(
                    rfc_metadata=self.ops_rfc,
                    rfc_number=self.ops_rfc.rfc_number,
                    status=status,
                )
                ntp_erratum = ErratumFactory(
                    rfc_metadata=ntp_rfc, rfc_number=ntp_rfc.rfc_number, status=status
                )
                result = unverified_errata(user)
                self.assertNotIn(ops_erratum, result)
                self.assertNotIn(ntp_erratum, result)

    def test_roles_from_several_streams_combine(self):
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"], ["chair", "ise"]])
        result = unverified_errata(user)
        self.assertIn(self.ops_erratum, result)
        self.assertIn(self.ise_erratum, result)
        self.assertNotIn(self.iab_erratum, result)
        self.assertNotIn(self.art_erratum, result)


class SponsoringADTest(TestCase):
    """An AD may verify errata on the non-WG RFCs they sponsored"""

    def setUp(self):
        self.sponsor = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]])

    def sponsored_erratum(self, **kwargs):
        metadata = dict(
            stream="ietf",
            group_acronym="none",
            area_acronym="gen",
            doc_ad_email=self.sponsor.email,
        )
        return ErratumFactory(rfc_metadata=RfcMetadataFactory(**(metadata | kwargs)))

    def test_sponsor_sees_and_can_classify(self):
        erratum = self.sponsored_erratum()
        self.assertIn(erratum, unverified_errata(self.sponsor))
        self.assertTrue(can_classify(self.sponsor, erratum.id))

    def test_email_case_is_ignored(self):
        erratum = self.sponsored_erratum(doc_ad_email=self.sponsor.email.upper())
        self.assertIn(erratum, unverified_errata(self.sponsor))

    def test_sponsor_without_area_role_sees_erratum(self):
        self.sponsor.roles = [["ad", "iesg"]]
        self.assertIn(self.sponsored_erratum(), unverified_errata(self.sponsor))

    def test_other_ad_does_not_see_erratum(self):
        other = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]])
        self.assertNotIn(self.sponsored_erratum(), unverified_errata(other))

    def test_gen_ad_keeps_access(self):
        gen_ad = UserFactory(roles=[["ad", "iesg"], ["ad", "gen"]])
        self.assertIn(self.sponsored_erratum(), unverified_errata(gen_ad))

    def test_former_ad_does_not_see_erratum(self):
        erratum = self.sponsored_erratum()
        for roles in ([], [["ad", "ops"]], [["chair", "ise"]]):
            with self.subTest(roles=roles):
                self.sponsor.roles = roles
                self.assertNotIn(erratum, unverified_errata(self.sponsor))

    def test_area_assignment_does_not_remove_sponsors_access(self):
        erratum = self.sponsored_erratum(area_assignment="sec")
        sec_ad = UserFactory(roles=[["ad", "iesg"], ["ad", "sec"]])
        self.assertIn(erratum, unverified_errata(self.sponsor))
        self.assertIn(erratum, unverified_errata(sec_ad))

    def test_working_group_rfc_is_not_included(self):
        erratum = self.sponsored_erratum(group_acronym="quic", area_acronym="wit")
        self.assertNotIn(erratum, unverified_errata(self.sponsor))

    def test_other_streams_are_not_included(self):
        for stream in ("ise", "iab", "irtf", "editorial", "legacy"):
            with self.subTest(stream=stream):
                erratum = self.sponsored_erratum(stream=stream, area_acronym="")
                self.assertNotIn(erratum, unverified_errata(self.sponsor))

    def test_ad_without_email_does_not_match_rfc_without_sponsor(self):
        erratum = self.sponsored_erratum(doc_ad_email="")
        user = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]], email="")
        self.assertNotIn(erratum, unverified_errata(user))


class ErrataJsonTest(TestCase):
    def test_no_errata_returns_empty_json_array(self):
        result = errata_json()
        self.assertEqual(json.loads(result), [])

    def test_erratum_produces_correct_fields(self):
        rfc = RfcMetadataFactory(rfc_number=9999)
        erratum = ErratumFactory(
            rfc_metadata=rfc,
            rfc_number=rfc.rfc_number,
            section="3.1",
            orig_text="Old text",
            corrected_text="New text",
            notes="A note",
            submitter_name="Alice",
            verifier_name=None,
        )
        rows = json.loads(errata_json())
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["errata_id"], str(erratum.id))
        self.assertEqual(row["doc-id"], "RFC9999")
        self.assertEqual(row["errata_status_code"], erratum.status.name)
        self.assertEqual(row["errata_type_code"], erratum.erratum_type.name)
        self.assertEqual(row["section"], "3.1")
        self.assertEqual(row["orig_text"], "Old text")
        self.assertEqual(row["correct_text"], "New text")
        self.assertEqual(row["notes"], "A note")
        self.assertEqual(row["submitter_name"], "Alice")
        self.assertEqual(row["verifier_id"], "")
        self.assertIsNone(row["verifier_name"])

    def test_section_starting_with_99_is_stripped(self):
        erratum = ErratumFactory(section="99Introduction")
        rows = json.loads(errata_json())
        row = next(r for r in rows if r["errata_id"] == str(erratum.id))
        self.assertEqual(row["section"], "Introduction")

    def test_updated_at_none_produces_null_update_date(self):
        erratum = ErratumFactory()
        erratum._take_given_updated_at_value = True
        erratum.updated_at = None
        erratum.save()
        rows = json.loads(errata_json())
        row = next(r for r in rows if r["errata_id"] == str(erratum.id))
        self.assertIsNone(row["update_date"])

    def test_updated_at_set_produces_formatted_date_string(self):
        erratum = ErratumFactory()
        fixed = datetime.datetime(2024, 6, 15, 12, 30, 45, tzinfo=datetime.UTC)
        erratum._take_given_updated_at_value = True
        erratum.updated_at = fixed
        erratum.save()
        rows = json.loads(errata_json())
        row = next(r for r in rows if r["errata_id"] == str(erratum.id))
        self.assertEqual(row["update_date"], "2024-06-15 12:30:45")

    def test_submit_date_is_iso_date_string(self):
        erratum = ErratumFactory()
        rows = json.loads(errata_json())
        row = next(r for r in rows if r["errata_id"] == str(erratum.id))
        # Verify it's a valid ISO date (YYYY-MM-DD)
        datetime.date.fromisoformat(row["submit_date"])


class CountsPerAuthorityTest(TestCase):
    def _technical_reported(self, **rfc_kwargs):
        rfc = RfcMetadataFactory(**rfc_kwargs)
        return ErratumFactory(
            rfc_metadata=rfc,
            rfc_number=rfc.rfc_number,
            erratum_type__slug="technical",
            status=Status.objects.get(slug="reported"),
        )

    def test_no_errata_all_counts_zero(self):
        result = counts_per_authority()
        for authority, count in result.items():
            with self.subTest(authority=authority):
                self.assertEqual(count, 0)

    def test_returns_all_expected_authority_keys(self):
        result = counts_per_authority()
        expected = {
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
        }
        self.assertEqual(set(result.keys()), expected)

    def test_iab_stream_counted_under_iab(self):
        self._technical_reported(stream="iab")
        result = counts_per_authority()
        self.assertEqual(result["iab"], 1)
        self.assertEqual(result["ise"], 0)

    def test_ise_stream_counted_under_ise(self):
        self._technical_reported(stream="ise")
        result = counts_per_authority()
        self.assertEqual(result["ise"], 1)
        self.assertEqual(result["iab"], 0)

    def test_irtf_stream_counted_under_irtf(self):
        self._technical_reported(stream="irtf")
        result = counts_per_authority()
        self.assertEqual(result["irtf"], 1)

    def test_editorial_stream_counted_under_editorial(self):
        self._technical_reported(stream="editorial")
        result = counts_per_authority()
        self.assertEqual(result["editorial"], 1)

    def test_legacy_stream_counted_under_legacy(self):
        self._technical_reported(stream="legacy", area_assignment="")
        result = counts_per_authority()
        self.assertEqual(result["legacy"], 1)

    def test_art_area_acronym_counted_under_art(self):
        self._technical_reported(area_acronym="art", area_assignment="")
        result = counts_per_authority()
        self.assertEqual(result["art"], 1)

    def test_app_area_acronym_counted_under_art(self):
        self._technical_reported(area_acronym="app", area_assignment="")
        result = counts_per_authority()
        self.assertEqual(result["art"], 1)

    def test_rai_area_acronym_counted_under_art(self):
        self._technical_reported(area_acronym="rai", area_assignment="")
        result = counts_per_authority()
        self.assertEqual(result["art"], 1)

    def test_tsv_area_acronym_counted_under_wit(self):
        self._technical_reported(area_acronym="tsv", area_assignment="")
        result = counts_per_authority()
        self.assertEqual(result["wit"], 1)

    def test_tsv_area_assignment_counted_under_wit(self):
        # e.g. RFC 4380, from int's group with no area, assigned to tsv.
        self._technical_reported(
            group_acronym="int", area_acronym="", area_assignment="tsv"
        )
        result = counts_per_authority()
        self.assertEqual(result["wit"], 1)
        self.assertEqual(result["int"], 0)

    def test_replacement_area_counted_under_that_area(self):
        self._technical_reported(
            area_acronym="app", area_assignment="", group_acronym="httpstate"
        )
        GroupReplacement.objects.create(
            group="httpstate",
            replacement_group="httpbis",
            replacement_list_email="ietf-http-wg@w3.org",
            replacement_area="wit",
        )
        result = counts_per_authority()
        self.assertEqual(result["wit"], 1)
        self.assertEqual(result["art"], 0)

    def test_ops_area_assignment_counted_under_ops(self):
        self._technical_reported(area_acronym="art", area_assignment="ops")
        result = counts_per_authority()
        self.assertEqual(result["ops"], 1)
        self.assertEqual(result["art"], 0)

    def test_ops_area_acronym_counted_under_ops(self):
        self._technical_reported(area_acronym="ops", area_assignment="")
        result = counts_per_authority()
        self.assertEqual(result["ops"], 1)

    def test_only_technical_reported_are_counted(self):
        rfc = RfcMetadataFactory(stream="iab")
        # editorial type — should not count
        ErratumFactory(
            rfc_metadata=rfc,
            rfc_number=rfc.rfc_number,
            erratum_type=ErratumType.objects.get(slug="editorial"),
            status=Status.objects.get(slug="reported"),
        )
        # technical but verified — should not count
        ErratumFactory(
            rfc_metadata=rfc,
            rfc_number=rfc.rfc_number,
            erratum_type=ErratumType.objects.get(slug="technical"),
            status=Status.objects.get(slug="verified"),
        )
        result = counts_per_authority()
        self.assertEqual(result["iab"], 0)

    def test_as_of_uses_historical_records(self):
        self._technical_reported(stream="iab")
        future = datetime.datetime(2099, 1, 1, tzinfo=datetime.UTC)
        result = counts_per_authority(as_of=future)
        self.assertEqual(result["iab"], 1)

    def test_as_of_past_excludes_errata_created_after(self):
        self._technical_reported(stream="iab")
        past = datetime.datetime(2000, 1, 1, tzinfo=datetime.UTC)
        result = counts_per_authority(as_of=past)
        self.assertEqual(result["iab"], 0)
