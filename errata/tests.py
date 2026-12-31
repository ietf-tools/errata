# Copyright The IETF Trust 2025-2026, All Rights Reserved

import datetime
from unittest.mock import patch

from django.contrib import admin
from django.core.exceptions import ValidationError
from django.db import connection
from django.forms.widgets import MultiWidget
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from errata.admin import (
    AreaAssignmentAdmin,
    ErratumAdmin,
    ErratumAdminForm,
    GroupReplacementAdmin,
    RfcMetadataAdmin,
)
from errata.factories import (
    ErratumFactory,
    MailMessageFactory,
    RfcMetadataFactory,
    RpcUserFactory,
    StagedErratumFactory,
    UserFactory,
)
from errata.forms import (
    ChooseRfcForm,
    EditErratumForm,
    EditStagedErratumForm,
    ErrataSearchForm,
    ReportedErrataFilterForm,
    RfcNumberListForm,
    StagedErrataFilterForm,
)
from errata.models import (
    AddressListField,
    AreaAssignment,
    Erratum,
    ErratumType,
    GroupReplacement,
    MailMessage,
    RfcMetadata,
    StagedErratum,
    StagedErratumStatus,
    Status,
)
from errata.search import (
    filter_reported_errata,
    filter_staged_errata,
    search_errata,
    working_group_choices,
)
from errata.utils import (
    can_classify,
    rfc_info_url,
    rfc_inline_errata_url,
    unverified_errata,
    with_rfc_has_verified,
)
from errata.views import REPORTED_LIST_TOC_THRESHOLD


class AddressListFieldTest(TestCase):
    def test_parse_valid_single_email(self):
        result = AddressListField._parse_header_value("test@example.com")
        self.assertEqual(result, ["test@example.com"])

    def test_parse_multiple_emails(self):
        result = AddressListField._parse_header_value("a@b.com, c@d.com")
        self.assertIn("a@b.com", result)
        self.assertIn("c@d.com", result)
        self.assertEqual(len(result), 2)

    def test_parse_empty_string(self):
        result = AddressListField._parse_header_value("")
        self.assertEqual(result, [])

    def test_get_prep_value_with_list(self):
        field = AddressListField()
        result = field.get_prep_value(["a@b.com", "c@d.com"])
        self.assertIn("a@b.com", result)
        self.assertIn("c@d.com", result)

    def test_get_prep_value_with_string(self):
        field = AddressListField()
        result = field.get_prep_value("test@example.com")
        self.assertEqual(result, "test@example.com")

    def test_to_python_with_string(self):
        field = AddressListField()
        result = field.to_python("test@example.com")
        self.assertEqual(result, ["test@example.com"])

    def test_to_python_with_list(self):
        field = AddressListField()
        result = field.to_python(["a@b.com", "c@d.com"])
        self.assertIn("a@b.com", result)
        self.assertIn("c@d.com", result)


class RfcMetadataModelTest(TestCase):
    def test_display_source_ise(self):
        rfc = RfcMetadataFactory(stream="ise")
        self.assertEqual(rfc.display_source(), "INDEPENDENT")

    def test_display_source_iab(self):
        rfc = RfcMetadataFactory(stream="iab")
        self.assertEqual(rfc.display_source(), "IAB")

    def test_display_source_ietf_group_none(self):
        rfc = RfcMetadataFactory(
            stream="ietf", group_acronym="none", area_acronym="ops"
        )
        self.assertEqual(rfc.display_source(), "IETF - NON WORKING GROUP")

    def test_display_source_ietf_group_gen(self):
        rfc = RfcMetadataFactory(stream="ietf", group_acronym="gen", area_acronym="")
        self.assertEqual(rfc.display_source(), "IETF - NON WORKING GROUP")

    def test_display_source_ietf_wg_with_area(self):
        rfc = RfcMetadataFactory(
            stream="ietf", group_acronym="httpbis", area_acronym="art"
        )
        self.assertEqual(rfc.display_source(), "httpbis (art)")

    def test_display_source_legacy(self):
        rfc = RfcMetadataFactory(stream="legacy", group_acronym="none")
        self.assertEqual(rfc.display_source(), "Legacy")

    def test_display_source_irtf(self):
        rfc = RfcMetadataFactory(stream="irtf", group_acronym="none")
        self.assertEqual(rfc.display_source(), "IRTF")

    def test_display_source_empty_stream(self):
        rfc = RfcMetadataFactory(stream="", group_acronym="none")
        self.assertEqual(rfc.display_source(), "")

    def test_display_source_with_assignment(self):
        rfc = RfcMetadataFactory(
            stream="ietf",
            group_acronym="httpbis",
            area_acronym="art",
            area_assignment="ops",
        )
        result = rfc.display_source_with_assignment()
        self.assertTrue(result.endswith("(ops)"))

    def test_display_source_with_assignment_empty(self):
        rfc = RfcMetadataFactory(
            stream="ietf",
            group_acronym="httpbis",
            area_acronym="art",
            area_assignment="",
        )
        self.assertEqual(rfc.display_source_with_assignment(), rfc.display_source())

    def test_str(self):
        rfc = RfcMetadataFactory(rfc_number=4321, title="Some Protocol")
        self.assertEqual(str(rfc), "RFC 4321: Some Protocol")

    def test_with_rfc_has_verified_annotation(self):
        rfc = RfcMetadataFactory()
        # A reported (unverified) erratum does not count.
        reported = ErratumFactory(rfc_metadata=rfc, rfc_number=rfc.rfc_number)
        annotated = with_rfc_has_verified(Erratum.objects.filter(pk=reported.pk)).get()
        self.assertFalse(annotated.rfc_has_verified)
        ErratumFactory(
            rfc_metadata=rfc,
            rfc_number=rfc.rfc_number,
            status=Status.objects.get(slug="verified"),
        )
        annotated = with_rfc_has_verified(Erratum.objects.filter(pk=reported.pk)).get()
        self.assertTrue(annotated.rfc_has_verified)


class RfcMetadataAdminTest(TestCase):
    def test_admin_is_read_only(self):
        request = RequestFactory().get("/")
        request.user = UserFactory(is_staff=True, is_superuser=True)
        model_admin = RfcMetadataAdmin(RfcMetadata, admin.site)
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))
        self.assertTrue(model_admin.has_view_permission(request))


class ResolveRoutingTest(TestCase):
    def test_uses_datatracker_area_and_group(self):
        rfc = RfcMetadataFactory(
            area_acronym="ops",
            area_assignment="",
            group_acronym="opsawg",
            group_list_email="opsawg@ietf.org",
        )
        self.assertEqual(rfc.resolved_area, "ops")
        self.assertEqual(rfc.resolved_group_acronym, "opsawg")
        self.assertEqual(rfc.resolved_group_list_email, "opsawg@ietf.org")

    def test_area_assignment_takes_precedence(self):
        rfc = RfcMetadataFactory(area_acronym="art", area_assignment="sec")
        self.assertEqual(rfc.resolved_area, "sec")

    def test_closed_area_maps_to_successor(self):
        for closed, successor in [("app", "art"), ("rai", "art"), ("tsv", "wit")]:
            for field in ["area_acronym", "area_assignment"]:
                with self.subTest(closed=closed, field=field):
                    fields = {"area_acronym": "", "area_assignment": ""}
                    fields[field] = closed
                    rfc = RfcMetadataFactory(**fields)
                    self.assertEqual(rfc.resolved_area, successor)

    def test_no_area(self):
        rfc = RfcMetadataFactory(stream="iab", area_acronym="", area_assignment="")
        self.assertEqual(rfc.resolved_area, "")

    def test_adding_area_assignment_updates_resolved_area(self):
        rfc = RfcMetadataFactory(area_acronym="art")
        AreaAssignment.objects.create(rfc_metadata=rfc, area="sec")
        rfc.refresh_from_db()
        self.assertEqual(rfc.resolved_area, "sec")

    def test_changing_area_assignment_updates_resolved_area(self):
        rfc = RfcMetadataFactory(area_acronym="art", area_assignment="sec")
        assignment = rfc.area_assignment
        assignment.area = "ops"
        assignment.save()
        rfc.refresh_from_db()
        self.assertEqual(rfc.resolved_area, "ops")

    def test_moving_area_assignment_updates_both_rfcs(self):
        first = RfcMetadataFactory(area_acronym="art", area_assignment="sec")
        second = RfcMetadataFactory(area_acronym="art")
        assignment = first.area_assignment
        assignment.rfc_metadata = second
        assignment.save()
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.resolved_area, "art")
        self.assertEqual(second.resolved_area, "sec")

    def test_deleting_area_assignment_updates_resolved_area(self):
        rfc = RfcMetadataFactory(area_acronym="art", area_assignment="sec")
        rfc.area_assignment.delete()
        rfc.refresh_from_db()
        self.assertEqual(rfc.resolved_area, "art")

    def test_area_assignment_applies_when_metadata_arrives(self):
        AreaAssignment.objects.create(rfc_metadata_id=99999, area="sec")
        rfc = RfcMetadataFactory(rfc_number=99999, area_acronym="art")
        self.assertEqual(rfc.resolved_area, "sec")


def replace_group(group, replacement_group, list_email, area=""):
    return GroupReplacement.objects.create(
        group=group,
        replacement_group=replacement_group,
        replacement_list_email=list_email,
        replacement_area=area,
    )


class GroupReplacementTest(TestCase):
    def _ippm_rfc(self, **kwargs):
        fields = dict(
            stream="ietf",
            area_acronym="ops",
            area_assignment="",
            group_acronym="ippm",
            group_list_email="ippm@ietf.org",
        )
        fields.update(kwargs)
        return RfcMetadataFactory(**fields)

    def test_replacement_sets_group_and_list(self):
        rfc = self._ippm_rfc()
        replace_group("ippm", "bpm", "bpm@ietf.org")
        rfc.refresh_from_db()
        self.assertEqual(rfc.resolved_group_acronym, "bpm")
        self.assertEqual(rfc.resolved_group_list_email, "bpm@ietf.org")
        self.assertEqual(rfc.resolved_area, "ops")
        # The datatracker's values are kept.
        self.assertEqual(rfc.group_acronym, "ippm")
        self.assertEqual(rfc.group_list_email, "ippm@ietf.org")

    def test_new_rfc_of_replaced_group_is_routed(self):
        replace_group("ippm", "bpm", "bpm@ietf.org")
        rfc = self._ippm_rfc()
        self.assertEqual(rfc.resolved_group_list_email, "bpm@ietf.org")

    def test_replacement_area_moves_ietf_rfcs(self):
        rfc = self._ippm_rfc(
            group_acronym="httpstate",
            group_list_email="http-state@ietf.org",
            area_acronym="app",
        )
        replace_group("httpstate", "httpbis", "ietf-http-wg@w3.org", area="wit")
        rfc.refresh_from_db()
        self.assertEqual(rfc.resolved_area, "wit")
        self.assertEqual(rfc.resolved_group_list_email, "ietf-http-wg@w3.org")

    def test_area_assignment_beats_replacement_area(self):
        rfc = self._ippm_rfc(area_assignment="sec")
        replace_group("ippm", "bpm", "bpm@ietf.org", area="wit")
        rfc.refresh_from_db()
        self.assertEqual(rfc.resolved_area, "sec")

    def test_replacement_area_ignored_outside_ietf_stream(self):
        rfc = RfcMetadataFactory(stream="irtf", area_acronym="", group_acronym="oldrg")
        replace_group("oldrg", "newrg", "newrg@irtf.org", area="wit")
        rfc.refresh_from_db()
        self.assertEqual(rfc.resolved_area, "")
        self.assertEqual(rfc.resolved_group_list_email, "newrg@irtf.org")

    def test_chain_is_followed(self):
        rfc = self._ippm_rfc(group_acronym="sipping")
        replace_group("sipping", "sip", "sip@ietf.org", area="art")
        replace_group("sip", "sipcore", "sipcore@ietf.org")
        rfc.refresh_from_db()
        self.assertEqual(rfc.resolved_group_acronym, "sipcore")
        self.assertEqual(rfc.resolved_group_list_email, "sipcore@ietf.org")
        self.assertEqual(rfc.resolved_area, "art")

    def test_editing_a_replacement_updates_rfcs(self):
        rfc = self._ippm_rfc()
        replacement = replace_group("ippm", "bpm", "bpm@ietf.org")
        replacement.replacement_list_email = "bpm-discuss@ietf.org"
        replacement.save()
        rfc.refresh_from_db()
        self.assertEqual(rfc.resolved_group_list_email, "bpm-discuss@ietf.org")

    def test_changing_group_restores_previous_group(self):
        rfc = self._ippm_rfc()
        replacement = replace_group("ippm", "bpm", "bpm@ietf.org")
        replacement.group = "bmwg"
        replacement.save()
        rfc.refresh_from_db()
        self.assertEqual(rfc.resolved_group_acronym, "ippm")
        self.assertEqual(rfc.resolved_group_list_email, "ippm@ietf.org")

    def test_delete_restores_datatracker_routing(self):
        rfc = self._ippm_rfc(area_acronym="app")
        replace_group("ippm", "bpm", "bpm@ietf.org", area="ops").delete()
        rfc.refresh_from_db()
        self.assertEqual(rfc.resolved_group_acronym, "ippm")
        self.assertEqual(rfc.resolved_group_list_email, "ippm@ietf.org")
        self.assertEqual(rfc.resolved_area, "art")

    def test_resolving_a_stored_loop_terminates(self):
        # clean() refuses loops, but resolution must not hang on one.
        rfc = self._ippm_rfc()
        GroupReplacement.objects.bulk_create(
            [
                GroupReplacement(
                    group="ippm", replacement_group="bpm", replacement_list_email="b@x"
                ),
                GroupReplacement(
                    group="bpm", replacement_group="ippm", replacement_list_email="i@x"
                ),
            ]
        )
        rfc.save()
        self.assertEqual(rfc.resolved_group_acronym, "ippm")

    def test_clean_refuses_self_replacement(self):
        replacement = GroupReplacement(
            group="ippm", replacement_group="ippm", replacement_list_email="i@x"
        )
        with self.assertRaises(ValidationError):
            replacement.clean()

    def test_clean_refuses_loop(self):
        replace_group("ippm", "bpm", "bpm@ietf.org")
        replace_group("bpm", "opsawg", "opsawg@ietf.org")
        replacement = GroupReplacement(
            group="opsawg", replacement_group="ippm", replacement_list_email="i@x"
        )
        with self.assertRaisesMessage(ValidationError, "ippm"):
            replacement.clean()

    def test_clean_allows_chain(self):
        replace_group("ippm", "bpm", "bpm@ietf.org")
        GroupReplacement(
            group="bpm", replacement_group="opsawg", replacement_list_email="o@x"
        ).clean()

    def test_history_is_recorded(self):
        replace_group("oldwg", "newwg", "newwg@ietf.org").delete()
        self.assertEqual(
            list(
                GroupReplacement.history.filter(group="oldwg")
                .order_by("history_id")
                .values_list("history_type", flat=True)
            ),
            ["+", "-"],
        )

    def test_display_source_with_assignment_names_replacement(self):
        rfc = self._ippm_rfc()
        replace_group("ippm", "bpm", "bpm@ietf.org")
        rfc.refresh_from_db()
        self.assertEqual(
            rfc.display_source_with_assignment(), "ippm (ops) (replaced by bpm)"
        )

    def test_search_by_replacement_group_finds_replaced_groups_errata(self):
        rfc = self._ippm_rfc()
        erratum = ErratumFactory(rfc_metadata=rfc, rfc_number=rfc.rfc_number)
        replace_group("ippm", "bpm", "bpm@ietf.org")
        for wg in ["bpm", "ippm"]:
            with self.subTest(wg=wg):
                result = search_errata(ErrataSearchForm(data={"wg_acronym": wg}))
                self.assertIn(erratum, result)

    def test_detail_shows_replacement_group(self):
        rfc = self._ippm_rfc()
        erratum = ErratumFactory(rfc_metadata=rfc, rfc_number=rfc.rfc_number)
        replace_group("ippm", "bpm", "bpm@ietf.org")
        response = self.client.get(reverse("errata_detail", kwargs={"pk": erratum.pk}))
        self.assertContains(response, "Replacement group: bpm")

    def test_admin_is_read_only(self):
        request = RequestFactory().get("/")
        request.user = UserFactory(is_staff=True, is_superuser=True)
        model_admin = GroupReplacementAdmin(GroupReplacement, admin.site)
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))
        self.assertTrue(model_admin.has_view_permission(request))


class AreaAssignmentModelTest(TestCase):
    def test_assigned_area_is_the_assignments_area(self):
        rfc = RfcMetadataFactory()
        AreaAssignment.objects.create(rfc_metadata=rfc, area="sec")
        self.assertEqual(RfcMetadata.objects.get(pk=rfc.pk).assigned_area, "sec")

    def test_assigned_area_is_empty_without_an_assignment(self):
        rfc = RfcMetadataFactory()
        self.assertEqual(RfcMetadata.objects.get(pk=rfc.pk).assigned_area, "")

    def test_assignment_for_rfc_without_metadata_is_allowed(self):
        # It applies once the RFC's metadata arrives.
        AreaAssignment.objects.create(rfc_metadata_id=99999, area="sec")
        rfc = RfcMetadataFactory(rfc_number=99999)
        self.assertEqual(rfc.assigned_area, "sec")

    def test_assignment_survives_deleting_rfc_metadata(self):
        rfc = RfcMetadataFactory(rfc_number=1234, area_assignment="sec")
        rfc.delete()
        self.assertTrue(AreaAssignment.objects.filter(rfc_metadata_id=1234).exists())

    def test_history_is_recorded(self):
        assignment = AreaAssignment.objects.create(rfc_metadata_id=99999, area="sec")
        assignment.area = "ops"
        assignment.save()
        assignment.delete()
        self.assertEqual(
            list(
                AreaAssignment.history.order_by("history_id").values_list(
                    "history_type", "area"
                )
            ),
            [("+", "sec"), ("~", "ops"), ("-", "ops")],
        )


class AreaAssignmentAdminTest(TestCase):
    def test_admin_is_read_only(self):
        request = RequestFactory().get("/")
        request.user = UserFactory(is_staff=True, is_superuser=True)
        model_admin = AreaAssignmentAdmin(AreaAssignment, admin.site)
        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))
        self.assertTrue(model_admin.has_view_permission(request))


class RpcAreaAssignmentViewTest(TestCase):
    def setUp(self):
        self.rpc_user = RpcUserFactory()
        self.rfc = RfcMetadataFactory(
            rfc_number=1234, area_acronym="art", area_assignment=""
        )
        ErratumFactory(rfc_metadata=self.rfc, rfc_number=1234)
        self.client.force_login(self.rpc_user)

    def test_pages_require_rpc_role(self):
        assignment = AreaAssignment.objects.create(rfc_metadata=self.rfc, area="sec")
        self.client.force_login(UserFactory(roles=[["ad", "iesg"], ["ad", "sec"]]))
        for url in [
            reverse("errata_rpc_area_assignments"),
            reverse("errata_rpc_area_assignment_add"),
            reverse("errata_rpc_area_assignment_edit", kwargs={"pk": assignment.pk}),
            reverse("errata_rpc_area_assignment_remove", kwargs={"pk": assignment.pk}),
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)
                self.assertEqual(self.client.post(url).status_code, 403)

    def test_list_shows_assignments_and_history(self):
        AreaAssignment.objects.create(rfc_metadata=self.rfc, area="sec")
        response = self.client.get(reverse("errata_rpc_area_assignments"))
        self.assertContains(response, "RFC 1234")
        self.assertContains(response, self.rfc.title)
        self.assertContains(response, "Added")
        self.assertContains(response, self.rpc_user.name)

    def test_preview_shows_change_without_saving(self):
        response = self.client.post(
            reverse("errata_rpc_area_assignment_add"),
            {"rfc_number": "1234", "area": "sec", "action": "preview"},
        )
        self.assertTemplateUsed(response, "errata/rpc_routing_confirm.html")
        preview = response.context["preview"]
        self.assertEqual(preview.rfc_count, 1)
        self.assertEqual(preview.errata_count, 1)
        self.assertEqual(preview.changes[0].after.area, "sec")
        self.assertContains(response, "art → <strong>sec</strong>")
        self.assertFalse(AreaAssignment.objects.exists())

    def test_save_adds_assignment(self):
        response = self.client.post(
            reverse("errata_rpc_area_assignment_add"),
            {"rfc_number": "1234", "area": "sec", "action": "save"},
        )
        self.assertRedirects(response, reverse("errata_rpc_area_assignments"))
        self.rfc.refresh_from_db()
        self.assertEqual(self.rfc.area_assignment.area, "sec")
        self.assertEqual(self.rfc.resolved_area, "sec")
        self.assertEqual(AreaAssignment.history.get().history_user, self.rpc_user)

    def test_go_back_returns_to_edit_form(self):
        response = self.client.post(
            reverse("errata_rpc_area_assignment_add"),
            {"rfc_number": "1234", "area": "sec", "action": "edit"},
        )
        self.assertTemplateUsed(response, "errata/rpc_routing_edit.html")
        self.assertFalse(AreaAssignment.objects.exists())

    def test_unknown_rfc_is_refused(self):
        response = self.client.post(
            reverse("errata_rpc_area_assignment_add"),
            {"rfc_number": "99999", "area": "sec", "action": "save"},
        )
        self.assertTemplateUsed(response, "errata/rpc_routing_edit.html")
        self.assertContains(response, "There is no metadata for RFC 99999")
        self.assertFalse(AreaAssignment.objects.exists())

    def test_second_assignment_for_an_rfc_is_refused(self):
        AreaAssignment.objects.create(rfc_metadata=self.rfc, area="sec")
        response = self.client.post(
            reverse("errata_rpc_area_assignment_add"),
            {"rfc_number": "1234", "area": "ops", "action": "save"},
        )
        self.assertTemplateUsed(response, "errata/rpc_routing_edit.html")
        self.assertContains(response, "RFC 1234 already has an area assignment")
        self.assertEqual(AreaAssignment.objects.get().area, "sec")

    def test_closed_area_is_not_offered_for_new_assignments(self):
        response = self.client.post(
            reverse("errata_rpc_area_assignment_add"),
            {"rfc_number": "1234", "area": "tsv", "action": "save"},
        )
        self.assertTemplateUsed(response, "errata/rpc_routing_edit.html")
        self.assertFalse(AreaAssignment.objects.exists())

    def test_edit_keeps_rfc_number_and_existing_closed_area(self):
        assignment = AreaAssignment.objects.create(rfc_metadata=self.rfc, area="tsv")
        RfcMetadataFactory(rfc_number=5678)
        url = reverse("errata_rpc_area_assignment_edit", kwargs={"pk": assignment.pk})
        response = self.client.post(
            url, {"rfc_number": "5678", "area": "tsv", "action": "save"}
        )
        self.assertRedirects(response, reverse("errata_rpc_area_assignments"))
        assignment.refresh_from_db()
        self.assertEqual(assignment.rfc_metadata_id, 1234)
        self.assertEqual(assignment.area, "tsv")

    def test_remove_previews_then_removes(self):
        assignment = AreaAssignment.objects.create(rfc_metadata=self.rfc, area="sec")
        url = reverse("errata_rpc_area_assignment_remove", kwargs={"pk": assignment.pk})
        response = self.client.get(url)
        self.assertContains(response, "sec → <strong>art</strong>")
        response = self.client.post(url)
        self.assertRedirects(response, reverse("errata_rpc_area_assignments"))
        self.rfc.refresh_from_db()
        self.assertFalse(AreaAssignment.objects.exists())
        self.assertEqual(self.rfc.resolved_area, "art")


class RpcGroupReplacementViewTest(TestCase):
    def setUp(self):
        self.rpc_user = RpcUserFactory()
        self.rfcs = [
            RfcMetadataFactory(
                area_acronym="ops",
                area_assignment="",
                group_acronym=group,
                group_list_email=f"{group}@ietf.org",
            )
            for group in ["ippm", "ippm", "bmwg"]
        ]
        for rfc in self.rfcs:
            ErratumFactory(rfc_metadata=rfc, rfc_number=rfc.rfc_number)
        self.client.force_login(self.rpc_user)

    def _post(self, url_name, action, **fields):
        data = dict(
            group="ippm",
            replacement_group="bpm",
            replacement_list_email="bpm@ietf.org",
            replacement_area="",
            action=action,
        )
        data.update(fields)
        return self.client.post(reverse(url_name), data)

    def test_pages_require_rpc_role(self):
        replacement = replace_group("ippm", "bpm", "bpm@ietf.org")
        self.client.force_login(UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]]))
        for url in [
            reverse("errata_rpc_group_replacements"),
            reverse("errata_rpc_group_replacement_add"),
            reverse("errata_rpc_group_replacement_edit", kwargs={"pk": replacement.pk}),
            reverse(
                "errata_rpc_group_replacement_remove", kwargs={"pk": replacement.pk}
            ),
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)
                self.assertEqual(self.client.post(url).status_code, 403)

    def test_history_without_a_user_is_an_app_update(self):
        replacement = GroupReplacement(
            group="sipping",
            replacement_group="sipcore",
            replacement_list_email="sipcore@ietf.org",
        )
        replacement._change_reason = "Data migration"
        replacement.save()
        response = self.client.get(reverse("errata_rpc_group_replacements"))
        self.assertContains(response, "<td>Errata app update</td>", html=True)
        self.assertNotContains(response, "Data migration")

    def test_list_shows_replacements_with_rfc_counts(self):
        replace_group("ippm", "bpm", "bpm@ietf.org")
        response = self.client.get(reverse("errata_rpc_group_replacements"))
        [replacement] = response.context["replacements"]
        self.assertEqual(replacement.rfc_count, 2)
        self.assertContains(response, "bpm@ietf.org")

    def test_preview_counts_affected_rfcs_and_errata(self):
        response = self._post("errata_rpc_group_replacement_add", "preview")
        preview = response.context["preview"]
        self.assertEqual(preview.rfc_count, 2)
        self.assertEqual(preview.errata_count, 2)
        self.assertEqual(preview.reported_count, 2)
        self.assertContains(response, "ippm@ietf.org → <strong>bpm@ietf.org</strong>")
        self.assertFalse(GroupReplacement.objects.exists())

    def test_save_adds_replacement_and_reroutes(self):
        response = self._post("errata_rpc_group_replacement_add", "save")
        self.assertRedirects(response, reverse("errata_rpc_group_replacements"))
        self.rfcs[0].refresh_from_db()
        self.assertEqual(self.rfcs[0].resolved_group_list_email, "bpm@ietf.org")

    def test_acronyms_are_normalized(self):
        self._post(
            "errata_rpc_group_replacement_add",
            "save",
            group=" IPPM ",
            replacement_group="BPM",
        )
        replacement = GroupReplacement.objects.get()
        self.assertEqual(
            (replacement.group, replacement.replacement_group), ("ippm", "bpm")
        )

    def test_loop_is_refused(self):
        replace_group("bpm", "ippm", "ippm@ietf.org")
        response = self._post("errata_rpc_group_replacement_add", "save")
        self.assertTemplateUsed(response, "errata/rpc_routing_edit.html")
        self.assertContains(response, "loop")
        self.assertEqual(GroupReplacement.objects.count(), 1)

    def test_list_address_is_required(self):
        response = self._post(
            "errata_rpc_group_replacement_add", "save", replacement_list_email=""
        )
        self.assertTemplateUsed(response, "errata/rpc_routing_edit.html")
        self.assertFalse(GroupReplacement.objects.exists())

    def test_edit_previews_only_the_change(self):
        replacement = replace_group("ippm", "bpm", "bpm@ietf.org")
        response = self.client.post(
            reverse("errata_rpc_group_replacement_edit", kwargs={"pk": replacement.pk}),
            dict(
                group="bmwg",  # disabled when editing, so ignored
                replacement_group="bpm",
                replacement_list_email="bpm@ietf.org",
                replacement_area="wit",
                action="preview",
            ),
        )
        preview = response.context["preview"]
        self.assertEqual(preview.rfc_count, 2)
        self.assertEqual(preview.changes[0].before.area, "ops")
        self.assertEqual(preview.changes[0].after.area, "wit")

    def test_remove_previews_then_removes(self):
        replacement = replace_group("ippm", "bpm", "bpm@ietf.org")
        url = reverse(
            "errata_rpc_group_replacement_remove", kwargs={"pk": replacement.pk}
        )
        response = self.client.get(url)
        self.assertEqual(response.context["preview"].rfc_count, 2)
        self.client.post(url)
        self.assertFalse(GroupReplacement.objects.exists())
        self.rfcs[0].refresh_from_db()
        self.assertEqual(self.rfcs[0].resolved_group_list_email, "ippm@ietf.org")

    def test_user_info_links_to_pages(self):
        response = self.client.get(reverse("errata_user_info"))
        self.assertContains(response, reverse("errata_rpc_group_replacements"))
        self.assertContains(response, reverse("errata_rpc_area_assignments"))

    def test_pages_link_back_to_user_info(self):
        for url_name in [
            "errata_rpc_group_replacements",
            "errata_rpc_area_assignments",
        ]:
            with self.subTest(url_name=url_name):
                response = self.client.get(reverse(url_name))
                self.assertContains(
                    response,
                    f'<a href="{reverse("errata_user_info")}" '
                    'class="btn btn-outline-secondary">Return to User Info</a>',
                    html=True,
                )


class ErratumModelTest(TestCase):
    def test_save_sets_updated_at(self):
        erratum = ErratumFactory()
        past_time = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)
        Erratum.objects.filter(pk=erratum.pk).update(updated_at=past_time)
        erratum.refresh_from_db()
        original = erratum.updated_at
        erratum.section = "2"
        erratum.save()
        self.assertIsNotNone(erratum.updated_at)
        self.assertGreater(erratum.updated_at, original)

    def test_save_respects_take_given_updated_at_value(self):
        erratum = ErratumFactory()
        fixed_time = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)
        erratum._take_given_updated_at_value = True
        erratum.updated_at = fixed_time
        erratum.save()
        self.assertEqual(erratum.updated_at, fixed_time)

    def test_str(self):
        erratum = ErratumFactory()
        self.assertEqual(
            str(erratum), f"Erratum {erratum.id} for RFC {erratum.rfc_number}"
        )


class StagedErratumModelTest(TestCase):
    def test_default_formats(self):
        staged = StagedErratumFactory()
        self.assertEqual(staged.formats, ["TXT"])

    def test_str(self):
        staged = StagedErratumFactory()
        self.assertEqual(
            str(staged), f"StagedErratum {staged.id} for RFC {staged.rfc_number}"
        )


class MailMessageModelTest(TestCase):
    def test_as_emailmessage_plain(self):
        msg = MailMessageFactory(body="plain text body")
        em = msg.as_emailmessage()
        self.assertEqual(em.subject, msg.subject)
        self.assertNotEqual(em.content_subtype, "html")

    def test_as_emailmessage_html(self):
        msg = MailMessageFactory(body="<html><body>content</body></html>")
        em = msg.as_emailmessage()
        self.assertEqual(em.content_subtype, "html")


class ErrataSearchFormTest(TestCase):
    def test_valid_date_year_only(self):
        form = ErrataSearchForm(data={"date": "2020"})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["date"], "2020")

    def test_valid_date_year_month(self):
        form = ErrataSearchForm(data={"date": "2020-06"})
        self.assertTrue(form.is_valid())

    def test_valid_date_year_month_day(self):
        form = ErrataSearchForm(data={"date": "2020-06-15"})
        self.assertTrue(form.is_valid())

    def test_valid_empty_date(self):
        form = ErrataSearchForm(data={"date": ""})
        self.assertTrue(form.is_valid())

    def test_invalid_date_slash_format(self):
        form = ErrataSearchForm(data={"date": "06/2020"})
        self.assertFalse(form.is_valid())
        self.assertIn("date", form.errors)

    def test_invalid_date_no_separators(self):
        form = ErrataSearchForm(data={"date": "20200615"})
        self.assertFalse(form.is_valid())
        self.assertIn("date", form.errors)


class ChooseRfcFormTest(TestCase):
    def setUp(self):
        self.rfc = RfcMetadataFactory()

    def test_valid_existing_rfc_number(self):
        form = ChooseRfcForm(data={"rfc_number": self.rfc.rfc_number})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["rfc_number"], self.rfc.rfc_number)

    def test_negative_rfc_number(self):
        form = ChooseRfcForm(data={"rfc_number": -1})
        self.assertFalse(form.is_valid())
        self.assertIn("rfc_number", form.errors)

    def test_zero_rfc_number(self):
        form = ChooseRfcForm(data={"rfc_number": 0})
        self.assertFalse(form.is_valid())
        self.assertIn("rfc_number", form.errors)

    def test_nonexistent_rfc_number(self):
        form = ChooseRfcForm(data={"rfc_number": 999999})
        self.assertFalse(form.is_valid())
        self.assertIn("rfc_number", form.errors)


class EditStagedErratumFormTest(TestCase):
    def _valid_data(self, rfc_number):
        data = {
            "submitter_name": "Test User",
            "submitter_email": "test@example.com",
            "section": "1",
            "orig_text": "Original text",
            "corrected_text": "Corrected text",
            "notes": "Some notes",
        }
        if rfc_number >= 8650:
            data["formats"] = ["TXT"]
        return data

    def test_valid_old_rfc(self):
        form = EditStagedErratumForm(rfc_number=1000, data=self._valid_data(1000))
        self.assertTrue(form.is_valid())

    def test_valid_new_rfc(self):
        form = EditStagedErratumForm(rfc_number=9000, data=self._valid_data(9000))
        self.assertTrue(form.is_valid())

    def test_same_orig_and_corrected_text_is_invalid(self):
        data = self._valid_data(1000)
        data["corrected_text"] = data["orig_text"]
        form = EditStagedErratumForm(rfc_number=1000, data=data)
        self.assertFalse(form.is_valid())
        self.assertIn("corrected_text", form.errors)

    def test_old_rfc_has_no_formats_field(self):
        form = EditStagedErratumForm(rfc_number=1000, data={})
        self.assertNotIn("formats", form.fields)

    def test_new_rfc_has_formats_field(self):
        form = EditStagedErratumForm(rfc_number=9000, data={})
        self.assertIn("formats", form.fields)


class EditErratumFormTest(TestCase):
    def setUp(self):
        self.old_erratum = ErratumFactory(
            rfc_metadata=RfcMetadataFactory(rfc_number=1000),
            rfc_number=1000,
        )
        self.new_erratum = ErratumFactory(
            rfc_metadata=RfcMetadataFactory(rfc_number=9000),
            rfc_number=9000,
        )

    def _valid_data(self, rfc_number):
        data = {
            "erratum_type": "technical",
            "section": "1",
            "orig_text": "Original text",
            "corrected_text": "Corrected text",
            "submitter_name": "Test User",
            "submitter_email": "test@example.com",
            "notes": "",
        }
        if rfc_number >= 8650:
            data["formats"] = ["TXT"]
        return data

    def test_old_rfc_form_has_no_formats_field(self):
        form = EditErratumForm(instance=self.old_erratum)
        self.assertNotIn("formats", form.fields)

    def test_new_rfc_form_has_formats_field(self):
        form = EditErratumForm(instance=self.new_erratum)
        self.assertIn("formats", form.fields)

    def test_same_orig_and_corrected_text_is_invalid(self):
        data = self._valid_data(9000)
        data["corrected_text"] = data["orig_text"]
        form = EditErratumForm(instance=self.new_erratum, data=data)
        self.assertFalse(form.is_valid())
        self.assertIn("corrected_text", form.errors)

    def test_valid_old_rfc_form(self):
        form = EditErratumForm(instance=self.old_erratum, data=self._valid_data(1000))
        self.assertTrue(form.is_valid())

    def test_valid_new_rfc_form(self):
        form = EditErratumForm(instance=self.new_erratum, data=self._valid_data(9000))
        self.assertTrue(form.is_valid())


class RfcNumberListFormTest(TestCase):
    def test_empty_returns_empty_list(self):
        form = RfcNumberListForm(data={"rfc_numbers": ""})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["rfc_numbers"], [])

    def test_single_number(self):
        form = RfcNumberListForm(data={"rfc_numbers": "1234"})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["rfc_numbers"], [1234])

    def test_range(self):
        form = RfcNumberListForm(data={"rfc_numbers": "1234-1236"})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["rfc_numbers"], [1234, 1235, 1236])

    def test_comma_separated(self):
        form = RfcNumberListForm(data={"rfc_numbers": "1234,5678"})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["rfc_numbers"], [1234, 5678])

    def test_mixed_single_and_range(self):
        form = RfcNumberListForm(data={"rfc_numbers": "100, 200-202"})
        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data["rfc_numbers"], [100, 200, 201, 202])

    def test_invalid_non_numeric(self):
        form = RfcNumberListForm(data={"rfc_numbers": "abc"})
        self.assertFalse(form.is_valid())

    def test_reversed_range(self):
        form = RfcNumberListForm(data={"rfc_numbers": "1236-1234"})
        self.assertFalse(form.is_valid())

    def test_non_numeric_range_bounds_are_invalid(self):
        form = RfcNumberListForm(data={"rfc_numbers": "abc-def"})
        self.assertFalse(form.is_valid())


class SearchErrataTest(TestCase):
    def setUp(self):
        self.rfc1 = RfcMetadataFactory(
            stream="ietf", area_acronym="ops", group_acronym="wgone"
        )
        self.rfc2 = RfcMetadataFactory(
            stream="iab", area_acronym="", group_acronym="none"
        )
        self.technical = ErratumType.objects.get(slug="technical")
        self.editorial = ErratumType.objects.get(slug="editorial")
        self.reported = Status.objects.get(slug="reported")
        self.verified = Status.objects.get(slug="verified")
        self.erratum1 = ErratumFactory(
            rfc_metadata=self.rfc1,
            rfc_number=self.rfc1.rfc_number,
            erratum_type=self.technical,
            status=self.reported,
            submitter_name="Alice Smith",
            submitted_at=datetime.datetime(2022, 3, 15, tzinfo=datetime.UTC),
        )
        self.erratum2 = ErratumFactory(
            rfc_metadata=self.rfc2,
            rfc_number=self.rfc2.rfc_number,
            erratum_type=self.editorial,
            status=self.verified,
            submitter_name="Bob Jones",
            submitted_at=datetime.datetime(2021, 7, 20, tzinfo=datetime.UTC),
        )

    def test_unbound_form_returns_empty(self):
        form = ErrataSearchForm()
        self.assertFalse(form.is_bound)
        self.assertEqual(search_errata(form).count(), 0)

    def test_search_by_rfc_number(self):
        form = ErrataSearchForm(data={"rfc_number": self.rfc1.rfc_number})
        result = search_errata(form)
        self.assertIn(self.erratum1, result)
        self.assertNotIn(self.erratum2, result)

    def test_search_by_errata_id(self):
        form = ErrataSearchForm(data={"errata_id": self.erratum1.pk})
        result = search_errata(form)
        self.assertIn(self.erratum1, result)
        self.assertNotIn(self.erratum2, result)

    def test_search_by_status_reported(self):
        form = ErrataSearchForm(data={"status": "reported"})
        result = search_errata(form)
        self.assertIn(self.erratum1, result)
        self.assertNotIn(self.erratum2, result)

    def test_search_by_status_verified(self):
        form = ErrataSearchForm(data={"status": "verified"})
        result = search_errata(form)
        self.assertNotIn(self.erratum1, result)
        self.assertIn(self.erratum2, result)

    def test_search_by_status_verified_reported(self):
        form = ErrataSearchForm(data={"status": "verified_reported"})
        result = search_errata(form)
        self.assertIn(self.erratum1, result)
        self.assertIn(self.erratum2, result)

    def test_search_by_status_held_for_doc_update(self):
        held = Status.objects.get(slug="held_for_doc_update")
        held_erratum = ErratumFactory(
            rfc_metadata=self.rfc1,
            rfc_number=self.rfc1.rfc_number,
            status=held,
        )
        form = ErrataSearchForm(data={"status": "held_for_doc_update"})
        result = search_errata(form)
        self.assertIn(held_erratum, result)
        self.assertNotIn(self.erratum1, result)
        self.assertNotIn(self.erratum2, result)

    def test_search_by_errata_type_technical(self):
        form = ErrataSearchForm(data={"errata_type": "technical"})
        result = search_errata(form)
        self.assertIn(self.erratum1, result)
        self.assertNotIn(self.erratum2, result)

    def test_search_by_errata_type_editorial(self):
        form = ErrataSearchForm(data={"errata_type": "editorial"})
        result = search_errata(form)
        self.assertNotIn(self.erratum1, result)
        self.assertIn(self.erratum2, result)

    def test_search_by_submitter_name(self):
        form = ErrataSearchForm(data={"submitter_name": "Alice"})
        result = search_errata(form)
        self.assertIn(self.erratum1, result)
        self.assertNotIn(self.erratum2, result)

    def test_search_by_date_year(self):
        form = ErrataSearchForm(data={"date": "2022"})
        result = search_errata(form)
        self.assertIn(self.erratum1, result)
        self.assertNotIn(self.erratum2, result)

    def test_search_by_date_year_month(self):
        form = ErrataSearchForm(data={"date": "2022-03"})
        result = search_errata(form)
        self.assertIn(self.erratum1, result)
        self.assertNotIn(self.erratum2, result)

    def test_search_by_date_year_month_day(self):
        form = ErrataSearchForm(data={"date": "2022-03-15"})
        result = search_errata(form)
        self.assertIn(self.erratum1, result)
        self.assertNotIn(self.erratum2, result)

    def test_search_by_wg_acronym(self):
        for wg_acronym in ("wgone", "WGONE", "WgOne"):
            with self.subTest(wg_acronym=wg_acronym):
                form = ErrataSearchForm(data={"wg_acronym": wg_acronym})
                result = search_errata(form)
                self.assertIn(self.erratum1, result)
                self.assertNotIn(self.erratum2, result)

    def test_search_no_filters_returns_all(self):
        form = ErrataSearchForm(data={})
        result = search_errata(form)
        self.assertIn(self.erratum1, result)
        self.assertIn(self.erratum2, result)

    def test_search_by_area_non_art(self):
        form = ErrataSearchForm(data={"area": "ops"})
        result = search_errata(form)
        self.assertIn(self.erratum1, result)
        self.assertNotIn(self.erratum2, result)

    def test_search_by_area_art_expands_to_app_and_rai(self):
        art_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="art", area_assignment=""
        )
        art_erratum = ErratumFactory(
            rfc_metadata=art_rfc, rfc_number=art_rfc.rfc_number
        )
        app_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="app", area_assignment=""
        )
        app_erratum = ErratumFactory(
            rfc_metadata=app_rfc, rfc_number=app_rfc.rfc_number
        )
        rai_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="rai", area_assignment=""
        )
        rai_erratum = ErratumFactory(
            rfc_metadata=rai_rfc, rfc_number=rai_rfc.rfc_number
        )
        form = ErrataSearchForm(data={"area": "art"})
        result = search_errata(form)
        self.assertIn(art_erratum, result)
        self.assertIn(app_erratum, result)
        self.assertIn(rai_erratum, result)
        self.assertNotIn(self.erratum1, result)

    def test_search_by_area_wit_expands_to_tsv(self):
        tsv_rfc = RfcMetadataFactory(
            stream="ietf", area_acronym="tsv", area_assignment=""
        )
        tsv_erratum = ErratumFactory(
            rfc_metadata=tsv_rfc, rfc_number=tsv_rfc.rfc_number
        )
        # e.g. RFC 4380, from int's group with no area, assigned to tsv.
        assigned_rfc = RfcMetadataFactory(
            stream="ietf",
            group_acronym="int",
            area_acronym="",
            area_assignment="tsv",
        )
        assigned_erratum = ErratumFactory(
            rfc_metadata=assigned_rfc, rfc_number=assigned_rfc.rfc_number
        )
        form = ErrataSearchForm(data={"area": "wit"})
        result = search_errata(form)
        self.assertIn(tsv_erratum, result)
        self.assertIn(assigned_erratum, result)
        self.assertNotIn(self.erratum1, result)

    def test_search_by_stream_iab(self):
        form = ErrataSearchForm(data={"stream": "IAB"})
        result = search_errata(form)
        self.assertIn(self.erratum2, result)
        self.assertNotIn(self.erratum1, result)

    def test_search_by_stream_is_case_insensitive(self):
        for value in ("iab", "Iab", "IAB"):
            form = ErrataSearchForm(data={"stream": value})
            result = search_errata(form)
            self.assertIn(self.erratum2, result, value)
            self.assertNotIn(self.erratum1, result, value)

    def test_search_by_status_is_case_insensitive(self):
        for value in ("REPORTED", "Reported", "reported"):
            form = ErrataSearchForm(data={"status": value})
            result = search_errata(form)
            self.assertIn(self.erratum1, result, value)
            self.assertNotIn(self.erratum2, result, value)

    def test_search_by_area_is_case_insensitive(self):
        for value in ("OPS", "Ops", "ops"):
            form = ErrataSearchForm(data={"area": value})
            result = search_errata(form)
            self.assertIn(self.erratum1, result, value)
            self.assertNotIn(self.erratum2, result, value)

    def test_search_by_errata_type_is_case_insensitive(self):
        for value in ("TECHNICAL", "Technical", "technical"):
            form = ErrataSearchForm(data={"errata_type": value})
            result = search_errata(form)
            self.assertIn(self.erratum1, result, value)
            self.assertNotIn(self.erratum2, result, value)

    def test_search_presentation_is_case_insensitive(self):
        for value in ("RECORDS", "Records", "records"):
            form = ErrataSearchForm(data={"presentation": value})
            self.assertTrue(form.is_valid(), value)
            self.assertEqual(form.cleaned_data["presentation"], "records", value)

    def test_search_by_stream_independent_maps_to_ise(self):
        ise_rfc = RfcMetadataFactory(stream="ise")
        ise_erratum = ErratumFactory(
            rfc_metadata=ise_rfc, rfc_number=ise_rfc.rfc_number
        )
        form = ErrataSearchForm(data={"stream": "INDEPENDENT"})
        result = search_errata(form)
        self.assertIn(ise_erratum, result)
        self.assertNotIn(self.erratum1, result)
        self.assertNotIn(self.erratum2, result)


class PublicViewTest(TestCase):
    def setUp(self):
        self.rfc = RfcMetadataFactory()
        self.erratum = ErratumFactory(
            rfc_metadata=self.rfc, rfc_number=self.rfc.rfc_number
        )
        self.staged = StagedErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            entry_status=StagedErratumStatus.INCOMPLETE,
        )

    def test_search_get_returns_200(self):
        response = self.client.get(reverse("errata_search"))
        self.assertEqual(response.status_code, 200)

    def test_search_get_with_rfc_number_returns_200(self):
        response = self.client.get(
            reverse("errata_search"), {"rfc_number": self.rfc.rfc_number}
        )
        self.assertEqual(response.status_code, 200)

    def test_search_form_shows_the_presentation_used(self):
        for params, presentation, template in (
            ({}, "records", "errata/list_detail.html"),
            ({"presentation": ""}, "records", "errata/list_detail.html"),
            ({"presentation": "records"}, "records", "errata/list_detail.html"),
            ({"presentation": "table"}, "table", "errata/list.html"),
        ):
            with self.subTest(params=params):
                response = self.client.get(
                    reverse("errata_search"),
                    {"rfc_number": self.rfc.rfc_number} | params,
                )
                self.assertTemplateUsed(response, template)
                self.assertContains(
                    response, f'<option value="{presentation}" selected>'
                )

    def test_search_table_links_rfc_to_rfc_editor(self):
        response = self.client.get(
            reverse("errata_search"),
            {"rfc_number": self.rfc.rfc_number, "presentation": "table"},
        )
        self.assertContains(
            response,
            f'href="https://www.rfc-editor.org/info/rfc{self.rfc.rfc_number}"',
        )

    def test_search_records_links_rfc_to_rfc_editor(self):
        response = self.client.get(
            reverse("errata_search"),
            {"rfc_number": self.rfc.rfc_number, "presentation": "records"},
        )
        self.assertContains(
            response,
            f'href="https://www.rfc-editor.org/info/rfc{self.rfc.rfc_number}"',
        )

    def test_detail_get_returns_200(self):
        response = self.client.get(
            reverse("errata_detail", kwargs={"pk": self.erratum.pk})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'href="https://www.rfc-editor.org/info/rfc{self.erratum.rfc_number}"',
        )

    @override_settings(RFC_EDITOR_BASE="https://example.test/")
    def test_detail_rfc_link_honors_rfc_editor_base_setting(self):
        response = self.client.get(
            reverse("errata_detail", kwargs={"pk": self.erratum.pk})
        )
        self.assertContains(
            response,
            f'href="https://example.test/info/rfc{self.erratum.rfc_number}"',
        )

    def test_detail_no_inline_errata_link_without_verified(self):
        # setUp's only erratum is reported, not verified.
        response = self.client.get(
            reverse("errata_detail", kwargs={"pk": self.erratum.pk})
        )
        self.assertNotContains(response, "inline-errata")

    def test_detail_shows_inline_errata_link_when_verified(self):
        ErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            status=Status.objects.get(slug="verified"),
        )
        response = self.client.get(
            reverse("errata_detail", kwargs={"pk": self.erratum.pk})
        )
        self.assertContains(
            response,
            f'href="https://www.rfc-editor.org/rfc/inline-errata/'
            f'rfc{self.rfc.rfc_number}.html"',
        )
        self.assertContains(response, ">inline-errata</a>")

    def test_new_entry_instructions_get_returns_200(self):
        response = self.client.get(reverse("errata_new_entry_instructions"))
        self.assertEqual(response.status_code, 200)

    def test_new_entry_instructions_post_valid_rfc_redirects(self):
        response = self.client.post(
            reverse("errata_new_entry_instructions"),
            {"rfc_number": self.rfc.rfc_number},
        )
        self.assertRedirects(
            response,
            reverse(
                "errata_new_review_existing",
                kwargs={"rfc_number": self.rfc.rfc_number},
            ),
        )

    def test_new_entry_instructions_post_nonexistent_rfc_returns_invalid_form(self):
        response = self.client.post(
            reverse("errata_new_entry_instructions"),
            {"rfc_number": 999999},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["form"].is_valid())

    def test_new_review_existing_get_unknown_rfc_shows_error(self):
        response = self.client.get(
            reverse("errata_new_review_existing", kwargs={"rfc_number": 999999})
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("error_message", response.context)

    def test_new_review_existing_get_known_rfc_returns_200(self):
        response = self.client.get(
            reverse(
                "errata_new_review_existing",
                kwargs={"rfc_number": self.rfc.rfc_number},
            )
        )
        self.assertEqual(response.status_code, 200)

    def test_new_review_existing_post_confirm_creates_staged_erratum(self):
        count_before = StagedErratum.objects.count()
        response = self.client.post(
            reverse(
                "errata_new_review_existing",
                kwargs={"rfc_number": self.rfc.rfc_number},
            ),
            {"confirm": True},
        )
        self.assertEqual(StagedErratum.objects.count(), count_before + 1)
        new_staged = StagedErratum.objects.latest("created_at")
        self.assertRedirects(
            response,
            reverse("errata_new_edit", kwargs={"staged_erratum_id": new_staged.id}),
        )

    def test_new_edit_get_returns_200(self):
        response = self.client.get(
            reverse("errata_new_edit", kwargs={"staged_erratum_id": self.staged.id})
        )
        self.assertEqual(response.status_code, 200)

    def test_new_edit_post_valid_redirects_to_preview(self):
        data = {
            "submitter_name": "Test Submitter",
            "submitter_email": "test@example.com",
            "section": "3",
            "orig_text": "Old text content",
            "corrected_text": "New text content",
            "notes": "Some notes",
        }
        if self.rfc.rfc_number >= 8650:
            data["formats"] = ["TXT"]
        response = self.client.post(
            reverse("errata_new_edit", kwargs={"staged_erratum_id": self.staged.id}),
            data,
        )
        self.assertRedirects(
            response,
            reverse("errata_new_preview", kwargs={"staged_erratum_id": self.staged.id}),
        )

    def test_new_edit_post_same_texts_returns_form_errors(self):
        data = {
            "submitter_name": "Test Submitter",
            "submitter_email": "test@example.com",
            "section": "3",
            "orig_text": "Same text",
            "corrected_text": "Same text",
            "notes": "Some notes",
        }
        response = self.client.post(
            reverse("errata_new_edit", kwargs={"staged_erratum_id": self.staged.id}),
            data,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("corrected_text", response.context["form"].errors)

    def test_new_preview_get_incomplete_returns_200(self):
        response = self.client.get(
            reverse("errata_new_preview", kwargs={"staged_erratum_id": self.staged.id})
        )
        self.assertContains(
            response, f"Preview New Erratum for RFC{self.rfc.rfc_number}<"
        )

    def test_new_preview_get_submitted_shows_success_template(self):
        submitted = StagedErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            entry_status=StagedErratumStatus.SUBMITTED,
        )
        response = self.client.get(
            reverse("errata_new_preview", kwargs={"staged_erratum_id": submitted.id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "errata/new_submission_success.html")

    def test_new_preview_post_return_to_edit_redirects(self):
        response = self.client.post(
            reverse("errata_new_preview", kwargs={"staged_erratum_id": self.staged.id}),
            {"return_to_edit": "1"},
        )
        self.assertRedirects(
            response,
            reverse("errata_new_edit", kwargs={"staged_erratum_id": self.staged.id}),
        )

    def test_new_preview_post_submit_for_screening_marks_submitted(self):
        response = self.client.post(
            reverse("errata_new_preview", kwargs={"staged_erratum_id": self.staged.id}),
            {"submit_for_screening": "1"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "errata/new_submission_success.html")
        self.assertContains(response, f"New Erratum for RFC{self.rfc.rfc_number} ")
        self.staged.refresh_from_db()
        self.assertEqual(self.staged.entry_status, StagedErratumStatus.SUBMITTED)
        self.assertIsNotNone(self.staged.submitted_at)


class RpcViewTest(TestCase):
    def setUp(self):
        self.rpc_user = RpcUserFactory()
        self.regular_user = UserFactory()
        # Verifier for ops-area IETF errata: needs ["ad", "iesg"] to enter the
        # IESG block in unverified_errata, and ["ad", "ops"] to match ops-area RFCs.
        self.ops_verifier = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]])
        self.rfc = RfcMetadataFactory()  # defaults to stream="ietf", area_acronym="ops"
        self.staged = StagedErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            entry_status=StagedErratumStatus.SUBMITTED,
        )
        self.erratum = ErratumFactory(
            rfc_metadata=self.rfc, rfc_number=self.rfc.rfc_number
        )

    def test_staged_list_unauthenticated_returns_403(self):
        response = self.client.get(reverse("errata_staged_list"))
        self.assertEqual(response.status_code, 403)

    def test_staged_list_regular_user_returns_403(self):
        self.client.force_login(self.regular_user)
        response = self.client.get(reverse("errata_staged_list"))
        self.assertEqual(response.status_code, 403)

    def test_staged_list_rpc_user_returns_200(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_staged_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'href="https://www.rfc-editor.org/info/rfc{self.staged.rfc_number}"',
        )

    def test_staged_list_shows_total_reports(self):
        # setUp already created one SUBMITTED staged erratum; add two more.
        for _ in range(2):
            StagedErratumFactory(
                rfc_metadata=self.rfc,
                rfc_number=self.rfc.rfc_number,
                entry_status=StagedErratumStatus.SUBMITTED,
            )
        # An unsubmitted entry must not be counted.
        StagedErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            entry_status=StagedErratumStatus.INCOMPLETE,
        )
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_staged_list"))
        self.assertContains(response, "Total reports: 3")

    def test_staged_list_post_delete_redirects_to_confirm(self):
        self.client.force_login(self.rpc_user)
        response = self.client.post(
            reverse("errata_staged_list"),
            {"uuid": str(self.staged.id), "action": "delete"},
        )
        self.assertRedirects(
            response,
            reverse(
                "errata_staged_confirm_delete",
                kwargs={"staged_erratum_id": self.staged.id},
            ),
        )

    def test_staged_list_post_edit_redirects_to_edit(self):
        self.client.force_login(self.rpc_user)
        response = self.client.post(
            reverse("errata_staged_list"),
            {"uuid": str(self.staged.id), "action": "edit"},
        )
        self.assertRedirects(
            response,
            reverse(
                "errata_staged_rpc_edit",
                kwargs={"staged_erratum_id": self.staged.id},
            ),
        )

    def test_staged_list_post_post_technical_redirects_to_add_to_unverified(self):
        self.client.force_login(self.rpc_user)
        response = self.client.post(
            reverse("errata_staged_list"),
            {"uuid": str(self.staged.id), "action": "post_technical"},
        )
        self.assertRedirects(
            response,
            reverse(
                "errata_staged_rpc_add_to_unverified",
                kwargs={
                    "staged_erratum_id": self.staged.id,
                    "erratum_type": "technical",
                },
            ),
        )

    def test_staged_confirm_delete_get_returns_200(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(
            reverse(
                "errata_staged_confirm_delete",
                kwargs={"staged_erratum_id": self.staged.id},
            )
        )
        self.assertEqual(response.status_code, 200)

    def test_staged_confirm_delete_post_deletes_and_redirects(self):
        self.client.force_login(self.rpc_user)
        staged_id = self.staged.id
        with self.assertLogs("errata.views", level="INFO") as cm:
            response = self.client.post(
                reverse(
                    "errata_staged_confirm_delete",
                    kwargs={"staged_erratum_id": staged_id},
                ),
                {"action": "delete"},
            )
        self.assertRedirects(response, reverse("errata_staged_list"))
        self.assertFalse(StagedErratum.objects.filter(id=staged_id).exists())
        self.assertEqual(len(cm.output), 1)
        self.assertIn(f"Deleted staged erratum {staged_id}", cm.output[0])

    def test_staged_rpc_edit_get_returns_200(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(
            reverse(
                "errata_staged_rpc_edit",
                kwargs={"staged_erratum_id": self.staged.id},
            )
        )
        self.assertContains(
            response,
            f'<a href="https://www.rfc-editor.org/info/rfc{self.staged.rfc_number}" '
            f'rel="noopener" target="_blank">RFC{self.staged.rfc_number}</a>',
        )

    def test_staged_rpc_edit_post_valid_redirects_to_staged_list(self):
        self.client.force_login(self.rpc_user)
        data = {
            "submitter_name": "Updated Name",
            "submitter_email": "updated@example.com",
            "section": "4",
            "orig_text": "Original text content",
            "corrected_text": "Corrected text content",
            "notes": "Some notes",
        }
        if self.rfc.rfc_number >= 8650:
            data["formats"] = ["TXT"]
        response = self.client.post(
            reverse(
                "errata_staged_rpc_edit",
                kwargs={"staged_erratum_id": self.staged.id},
            ),
            data,
        )
        self.assertRedirects(response, reverse("errata_staged_list"))

    def test_staged_rpc_add_to_unverified_get_returns_200(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(
            reverse(
                "errata_staged_rpc_add_to_unverified",
                kwargs={
                    "staged_erratum_id": self.staged.id,
                    "erratum_type": "technical",
                },
            )
        )
        self.assertEqual(response.status_code, 200)

    @patch("errata.views.send_new_erratum_notification")
    def test_staged_rpc_add_to_unverified_post_confirm_creates_erratum(
        self, mock_notify
    ):
        self.client.force_login(self.rpc_user)
        count_before = Erratum.objects.count()
        staged_id = self.staged.id
        with self.assertLogs("errata.views", level="INFO") as cm:
            response = self.client.post(
                reverse(
                    "errata_staged_rpc_add_to_unverified",
                    kwargs={
                        "staged_erratum_id": staged_id,
                        "erratum_type": "technical",
                    },
                ),
                {"action": "confirm"},
            )
        self.assertRedirects(response, reverse("errata_staged_list"))
        self.assertEqual(Erratum.objects.count(), count_before + 1)
        self.assertFalse(StagedErratum.objects.filter(id=staged_id).exists())
        mock_notify.assert_called_once()
        self.assertEqual(len(cm.output), 1)
        self.assertIn(f"Promoted staged erratum {staged_id}", cm.output[0])

    def test_reported_list_unauthenticated_returns_403(self):
        response = self.client.get(reverse("errata_reported_list"))
        self.assertEqual(response.status_code, 403)

    def test_reported_list_regular_user_returns_403(self):
        self.client.force_login(self.regular_user)
        response = self.client.get(reverse("errata_reported_list"))
        self.assertEqual(response.status_code, 403)

    def test_reported_list_rpc_user_returns_200(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"))
        self.assertEqual(response.status_code, 200)

    def test_reported_list_links_rfc_to_rfc_editor(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"))
        self.assertContains(
            response,
            f'href="https://www.rfc-editor.org/info/rfc{self.rfc.rfc_number}"',
        )

    def _reported_ids(self, title, **params):
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"), params)
        for section in response.context["sections"]:
            if section["title"] == title:
                return [erratum.id for erratum in section["errata"]]

    def test_reported_list_is_newest_first_with_each_rfc_together(self):
        Erratum.objects.all().delete()
        now = timezone.now()

        def report(rfc, days_ago, erratum_type="technical"):
            submitted_at = None
            if days_ago is not None:
                submitted_at = now - datetime.timedelta(days=days_ago)
            return ErratumFactory(
                rfc_metadata=rfc,
                erratum_type=ErratumType.objects.get(slug=erratum_type),
                submitted_at=submitted_at,
            ).id

        low, middle, high = [RfcMetadataFactory() for _ in range(3)]
        undated = report(low, None)
        middle_old = report(middle, 400)
        high_older = report(high, 300)
        low_only = report(low, 20)
        middle_new = report(middle, 1)
        high_newer = report(high, 10)
        self.assertEqual(
            self._reported_ids("Reported Technical"),
            [middle_new, middle_old, high_newer, high_older, low_only, undated],
        )
        # An RFC's place depends only on what is shown in the same section.
        editorial_low = report(low, 0, "editorial")
        editorial_high = report(high, 5, "editorial")
        self.assertEqual(
            self._reported_ids("Reported Editorial"), [editorial_low, editorial_high]
        )
        self.assertEqual(self._reported_ids("Reported Technical")[0], middle_new)
        self.assertEqual(
            self._reported_ids("Reported Technical", within="30"),
            [middle_new, high_newer, low_only],
        )

    def test_reported_list_names_the_rfc_beside_each_id(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"))
        self.assertContains(
            response,
            f'Errata-ID: {self.erratum.id} in <a href="https://www.rfc-editor.org/'
            f'info/rfc{self.rfc.rfc_number}"',
        )

    def test_reported_list_shows_total(self):
        # setUp created one technical reported erratum; add two editorial.
        editorial = ErratumType.objects.get(slug="editorial")
        for _ in range(2):
            ErratumFactory(
                rfc_metadata=self.rfc,
                rfc_number=self.rfc.rfc_number,
                erratum_type=editorial,
            )
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"))
        self.assertContains(response, "Total reported errata: 3")

    def test_reported_list_splits_technical_and_editorial(self):
        # setUp created self.erratum (technical, reported). Add editorial ones.
        editorial = ErratumType.objects.get(slug="editorial")
        for _ in range(2):
            ErratumFactory(
                rfc_metadata=self.rfc,
                rfc_number=self.rfc.rfc_number,
                erratum_type=editorial,
            )
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"))
        self.assertContains(response, "Reported Technical (1)")
        self.assertContains(response, "Reported Editorial (2)")

    def test_reported_list_no_toc_when_short(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"))
        self.assertNotContains(response, "On this page")

    def test_reported_list_shows_toc_when_long(self):
        for _ in range(REPORTED_LIST_TOC_THRESHOLD):
            ErratumFactory(rfc_metadata=self.rfc, rfc_number=self.rfc.rfc_number)
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"))
        self.assertContains(response, "On this page")
        self.assertContains(response, 'href="#reported-technical"')
        self.assertContains(response, 'href="#reported-editorial"')

    def test_reported_list_defaults_to_all(self):
        old = ErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            submitted_at=timezone.now() - datetime.timedelta(days=400),
        )
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"))
        self.assertContains(response, "Total reported errata: 2")
        self.assertContains(response, f"Errata-ID: {old.id} in <a")
        self.assertContains(response, f"Errata-ID: {self.erratum.id} in <a")

    def test_reported_list_within_excludes_older_errata(self):
        old = ErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            submitted_at=timezone.now() - datetime.timedelta(days=45),
        )
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"), {"within": "30"})
        self.assertNotContains(response, f"Errata-ID: {old.id} in <a")
        self.assertContains(response, f"Errata-ID: {self.erratum.id} in <a")
        self.assertContains(response, "Showing 1 of 2 reported errata.")

    def test_reported_list_within_boundaries(self):
        # Each erratum falls inside exactly the windows at least as wide as its age.
        ages = {7: 3, 14: 10, 30: 20, 90: 60, 365: 200}
        errata = {
            window: ErratumFactory(
                rfc_metadata=self.rfc,
                rfc_number=self.rfc.rfc_number,
                submitted_at=timezone.now() - datetime.timedelta(days=age),
            )
            for window, age in ages.items()
        }
        self.client.force_login(self.rpc_user)
        for window in ages:
            response = self.client.get(
                reverse("errata_reported_list"), {"within": str(window)}
            )
            for other, erratum in errata.items():
                if other <= window:
                    self.assertContains(response, f"Errata-ID: {erratum.id} in <a")
                else:
                    self.assertNotContains(response, f"Errata-ID: {erratum.id} in <a")

    def test_reported_list_section_counts_reflect_filter(self):
        editorial = ErratumType.objects.get(slug="editorial")
        ErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            erratum_type=editorial,
            submitted_at=timezone.now() - datetime.timedelta(days=400),
        )
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"), {"within": "30"})
        # setUp's technical erratum is recent; the editorial one is not.
        self.assertContains(response, "Reported Technical (1)")
        self.assertContains(response, "Reported Editorial (0)")

    def test_reported_list_unknown_within_shows_all(self):
        ErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            submitted_at=timezone.now() - datetime.timedelta(days=400),
        )
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"), {"within": "bogus"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Total reported errata: 2")

    def test_reported_list_within_is_case_insensitive(self):
        ErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            submitted_at=timezone.now() - datetime.timedelta(days=400),
        )
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"), {"within": "ALL"})
        self.assertContains(response, "Total reported errata: 2")

    def test_reported_list_marks_selected_window(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"), {"within": "90"})
        self.assertContains(
            response, '<a href="?within=90" class="btn btn-outline-primary active"'
        )
        self.assertContains(
            response, '<a href="?within=all" class="btn btn-outline-primary"'
        )

    def test_reported_list_toc_threshold_uses_filtered_count(self):
        # Enough old errata to cross the threshold, but none of them recent.
        for _ in range(REPORTED_LIST_TOC_THRESHOLD):
            ErratumFactory(
                rfc_metadata=self.rfc,
                rfc_number=self.rfc.rfc_number,
                submitted_at=timezone.now() - datetime.timedelta(days=400),
            )
        self.client.force_login(self.rpc_user)
        self.assertContains(
            self.client.get(reverse("errata_reported_list")), "On this page"
        )
        self.assertNotContains(
            self.client.get(reverse("errata_reported_list"), {"within": "30"}),
            "On this page",
        )

    def test_reported_list_filters_combine_and_carry_over(self):
        editorial = ErratumType.objects.get(slug="editorial")
        rfc = RfcMetadataFactory(group_acronym="ntp", area_acronym="int")
        wanted = ErratumFactory(
            rfc_metadata=rfc, erratum_type=editorial, submitter_name="Zoë O'Hara"
        )
        ErratumFactory(rfc_metadata=rfc, submitter_name="Zoë O'Hara")
        ErratumFactory(rfc_metadata=rfc, erratum_type=editorial)
        ErratumFactory(erratum_type=editorial, submitter_name="Zoë O'Hara")
        params = {"group": "NTP", "type": "editorial", "reporter": "zoë o'h"}
        self.assertEqual(
            self._reported_ids("Reported Editorial", **params), [wanted.id]
        )
        response = self.client.get(
            reverse("errata_reported_list"), {**params, "within": "30", "sort": "group"}
        )
        self.assertContains(response, "Showing 1 of 5 reported errata.")
        self.assertNotContains(response, "Reported Technical")
        self.assertContains(
            response, '<option value="ntp" selected>ntp (3)</option>', html=True
        )
        self.assertContains(response, 'href="/reported/list?sort=group">Show all')
        others = "group=ntp&type=editorial&reporter=zo%C3%AB+o%27h&sort=group"
        self.assertContains(
            response, f'href="?{others.replace("&", "&amp;")}&amp;within=7"'
        )
        classify = reverse("errata_reported_classify", kwargs={"erratum_id": wanted.pk})
        query = f"?within=30&{others}"
        self.assertContains(response, f'href="{classify}{query.replace("&", "&amp;")}"')
        with patch("errata.views.send_erratum_classified_notification"):
            response = self.client.post(
                classify + query, self.classify_post_data("mark_verified")
            )
        self.assertRedirects(response, reverse("errata_reported_list") + query)
        # The group is still selected, though it has nothing left that matches.
        response = self.client.get(response.url)
        self.assertContains(response, "Showing 0 of 4 reported errata.")
        self.assertContains(response, "No reported editorial errata match")
        self.assertNotContains(response, "No errata needing classification")

    def test_reported_list_ignores_only_the_bad_values(self):
        self._int_erratum()
        response = self._reported_ids(
            "Reported Technical", group="testgroup", type="x", within="x", sort="x"
        )
        self.assertEqual(response, [self.erratum.id])

    def test_reported_list_sorts(self):
        Erratum.objects.all().delete()
        now = timezone.now()
        ids = {}
        for group, days in (("zzz", (1, 50)), ("none", (0,)), ("aaa", (9, 30))):
            rfc = RfcMetadataFactory(group_acronym=group)
            for day in days:
                ids[group, day] = ErratumFactory(
                    rfc_metadata=rfc, submitted_at=now - datetime.timedelta(days=day)
                ).id
        none, zzz, aaa = (
            [ids["none", 0]],
            [ids["zzz", 1], ids["zzz", 50]],
            [ids["aaa", 9], ids["aaa", 30]],
        )
        for sort, expected in (
            ("newest", none + zzz + aaa),
            ("oldest", zzz[::-1] + aaa[::-1] + none),
            ("group", aaa + zzz + none),
        ):
            with self.subTest(sort=sort):
                self.assertEqual(
                    self._reported_ids("Reported Technical", sort=sort), expected
                )

    def test_reported_list_offers_only_groups_the_user_can_classify(self):
        self._int_erratum("ntp")
        self.client.force_login(self.ops_verifier)
        response = self.client.get(reverse("errata_reported_list"))
        self.assertContains(response, "testgroup (1)")
        self.assertNotContains(response, "ntp")

    def test_reported_list_queries_do_not_grow_with_errata(self):
        self.client.force_login(self.rpc_user)
        url = reverse("errata_reported_list")
        with CaptureQueriesContext(connection) as before:
            self.client.get(url)
        for _ in range(5):
            self._int_erratum()
        with self.assertNumQueries(len(before)):
            self.client.get(url)

    def _int_erratum(self, group_acronym="ntp", **kwargs):
        rfc = RfcMetadataFactory(
            stream="ietf",
            area_acronym="int",
            area_assignment="",
            group_acronym=group_acronym,
        )
        return ErratumFactory(rfc_metadata=rfc, rfc_number=rfc.rfc_number, **kwargs)

    def test_reported_list_verifier_sees_only_own_scope(self):
        int_erratum = self._int_erratum()
        self.client.force_login(self.ops_verifier)
        response = self.client.get(reverse("errata_reported_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Total reported errata: 1")
        self.assertContains(response, f"Errata-ID: {self.erratum.id} in <a")
        self.assertNotContains(response, f"Errata-ID: {int_erratum.id} in <a")

    def test_reported_list_within_counts_limited_to_verifier_scope(self):
        # Errata outside the verifier's scope count toward neither total.
        ErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            submitted_at=timezone.now() - datetime.timedelta(days=45),
        )
        self._int_erratum()
        self._int_erratum(submitted_at=timezone.now() - datetime.timedelta(days=45))
        self.client.force_login(self.ops_verifier)
        response = self.client.get(reverse("errata_reported_list"), {"within": "30"})
        self.assertContains(response, "Showing 1 of 2 reported errata.")

    def test_reported_list_group_ad_sees_group_errata(self):
        ntp_erratum = self._int_erratum()
        group_ad = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"], ["ad", "ntp"]])
        self.client.force_login(group_ad)
        response = self.client.get(reverse("errata_reported_list"))
        self.assertContains(response, f"Errata-ID: {ntp_erratum.id} in <a")
        self.assertContains(response, f"Errata-ID: {self.erratum.id} in <a")

    def test_reported_classify_verifier_in_scope_returns_200(self):
        self.client.force_login(self.ops_verifier)
        response = self.client.get(self.classify_url())
        self.assertEqual(response.status_code, 200)

    def test_reported_classify_verifier_out_of_scope_returns_404(self):
        int_erratum = self._int_erratum()
        self.client.force_login(self.ops_verifier)
        response = self.client.get(
            reverse("errata_reported_classify", kwargs={"erratum_id": int_erratum.id})
        )
        self.assertEqual(response.status_code, 404)

    @patch("errata.views.send_erratum_classified_notification")
    def test_reported_classify_verifier_out_of_scope_post_changes_nothing(
        self, mock_notify
    ):
        int_erratum = self._int_erratum()
        self.client.force_login(self.ops_verifier)
        response = self.client.post(
            reverse("errata_reported_classify", kwargs={"erratum_id": int_erratum.id}),
            self.classify_post_data("mark_verified"),
        )
        self.assertEqual(response.status_code, 404)
        int_erratum.refresh_from_db()
        self.assertEqual(int_erratum.status_id, "reported")
        mock_notify.assert_not_called()

    @patch("errata.views.send_erratum_classified_notification")
    def test_reported_classify_group_ad_can_mark_group_erratum(self, mock_notify):
        ntp_erratum = self._int_erratum()
        group_ad = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"], ["ad", "ntp"]])
        self.client.force_login(group_ad)
        data = self.classify_post_data("mark_verified")
        if ntp_erratum.rfc_number >= 8650:
            data["formats"] = ["TXT"]
        response = self.client.post(
            reverse("errata_reported_classify", kwargs={"erratum_id": ntp_erratum.id}),
            data,
        )
        self.assertEqual(response.status_code, 302)
        ntp_erratum.refresh_from_db()
        self.assertEqual(ntp_erratum.status_id, "verified")
        self.assertEqual(ntp_erratum.verifier_email, group_ad.email)
        mock_notify.assert_called_once()

    def test_reported_classify_iesg_ad_without_scope_returns_404(self):
        # ["ad", "iesg"] alone passes the verifier gate but grants no errata.
        self.client.force_login(UserFactory(roles=[["ad", "iesg"]]))
        self.assertEqual(
            self.client.get(reverse("errata_reported_list")).status_code, 200
        )
        self.assertEqual(self.client.get(self.classify_url()).status_code, 404)

    def test_reported_classify_get_returns_200(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(
            reverse("errata_reported_classify", kwargs={"erratum_id": self.erratum.id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'href="https://www.rfc-editor.org/info/rfc{self.erratum.rfc_number}"',
        )

    def classify_url(self, query=""):
        return (
            reverse("errata_reported_classify", kwargs={"erratum_id": self.erratum.id})
            + query
        )

    def classify_post_data(self, action):
        data = {
            "erratum_type": "technical",
            "section": "1",
            "orig_text": "Original text",
            "corrected_text": "Corrected text",
            "submitter_name": "Test Submitter",
            "submitter_email": "submitter@example.com",
            "notes": "",
            "action": action,
        }
        if self.rfc.rfc_number >= 8650:
            data["formats"] = ["TXT"]
        return data

    def test_reported_list_classify_link_carries_filter(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"), {"within": "30"})
        self.assertContains(response, f'href="{self.classify_url("?within=30")}"')

    def test_reported_list_classify_link_clean_when_unfiltered(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_reported_list"))
        # The closing quote pins this to a link with no query string. ("within=all"
        # does appear on this page -- it is the "All" chip's own href.)
        self.assertContains(response, f'href="{self.classify_url()}"')

    def test_reported_classify_cancel_carries_filter(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(self.classify_url("?within=30"))
        self.assertContains(
            response, f'href="{reverse("errata_reported_list")}?within=30"'
        )

    def test_reported_classify_cancel_clean_when_unfiltered(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(self.classify_url())
        self.assertContains(response, f'href="{reverse("errata_reported_list")}"')
        self.assertNotContains(response, "within=all")

    def test_reported_classify_cancel_ignores_unknown_filter(self):
        # A bad value must not be reflected back into the link.
        self.client.force_login(self.rpc_user)
        response = self.client.get(self.classify_url("?within=bogus"))
        self.assertContains(response, f'href="{reverse("errata_reported_list")}"')
        self.assertNotContains(response, "within=bogus")

    @patch("errata.views.send_erratum_classified_notification")
    def test_reported_classify_save_preserves_filter(self, mock_notify):
        self.client.force_login(self.rpc_user)
        response = self.client.post(
            self.classify_url("?within=30"), self.classify_post_data("save")
        )
        self.assertRedirects(response, self.classify_url("?within=30"))
        mock_notify.assert_not_called()

    @patch("errata.views.send_erratum_classified_notification")
    def test_reported_classify_mark_returns_to_filtered_list(self, mock_notify):
        self.client.force_login(self.ops_verifier)
        response = self.client.post(
            self.classify_url("?within=30"), self.classify_post_data("mark_verified")
        )
        self.assertRedirects(response, f"{reverse('errata_reported_list')}?within=30")
        self.erratum.refresh_from_db()
        self.assertEqual(self.erratum.status_id, "verified")
        mock_notify.assert_called_once()

    @patch("errata.views.send_erratum_classified_notification")
    def test_reported_classify_mark_unfiltered_returns_to_clean_list(self, mock_notify):
        self.client.force_login(self.ops_verifier)
        response = self.client.post(
            self.classify_url(), self.classify_post_data("mark_verified")
        )
        self.assertRedirects(response, reverse("errata_reported_list"))
        mock_notify.assert_called_once()

    @patch("errata.views.send_erratum_classified_notification")
    def test_reported_classify_post_mark_verified(self, mock_notify):
        self.client.force_login(self.ops_verifier)
        data = {
            "erratum_type": "technical",
            "section": "1",
            "orig_text": "Original text",
            "corrected_text": "Corrected text",
            "submitter_name": "Test Submitter",
            "submitter_email": "submitter@example.com",
            "notes": "",
            "action": "mark_verified",
        }
        if self.rfc.rfc_number >= 8650:
            data["formats"] = ["TXT"]
        response = self.client.post(
            reverse("errata_reported_classify", kwargs={"erratum_id": self.erratum.id}),
            data,
        )
        self.assertRedirects(response, reverse("errata_reported_list"))
        self.erratum.refresh_from_db()
        self.assertEqual(self.erratum.status_id, "verified")
        mock_notify.assert_called_once()

    @patch("errata.views.send_erratum_classified_notification")
    def test_reported_classify_post_save_stays_on_page(self, mock_notify):
        self.client.force_login(self.rpc_user)
        data = {
            "erratum_type": "technical",
            "section": "1",
            "orig_text": "Original text",
            "corrected_text": "Corrected text",
            "submitter_name": "Test Submitter",
            "submitter_email": "submitter@example.com",
            "notes": "",
            "action": "save",
        }
        if self.rfc.rfc_number >= 8650:
            data["formats"] = ["TXT"]
        response = self.client.post(
            reverse("errata_reported_classify", kwargs={"erratum_id": self.erratum.id}),
            data,
        )
        self.assertRedirects(
            response,
            reverse("errata_reported_classify", kwargs={"erratum_id": self.erratum.id}),
        )
        mock_notify.assert_not_called()

    @patch("errata.views.send_erratum_classified_notification")
    def test_reported_classify_post_mark_rejected(self, mock_notify):
        self.client.force_login(self.ops_verifier)
        data = {
            "erratum_type": "technical",
            "section": "1",
            "orig_text": "Original text",
            "corrected_text": "Corrected text",
            "submitter_name": "Test Submitter",
            "submitter_email": "submitter@example.com",
            "notes": "",
            "action": "mark_rejected",
        }
        if self.rfc.rfc_number >= 8650:
            data["formats"] = ["TXT"]
        response = self.client.post(
            reverse("errata_reported_classify", kwargs={"erratum_id": self.erratum.id}),
            data,
        )
        self.assertRedirects(response, reverse("errata_reported_list"))
        self.erratum.refresh_from_db()
        self.assertEqual(self.erratum.status_id, "rejected")
        mock_notify.assert_called_once()

    @patch("errata.views.send_erratum_classified_notification")
    def test_reported_classify_post_mark_held_for_doc_update(self, mock_notify):
        self.client.force_login(self.ops_verifier)
        data = {
            "erratum_type": "technical",
            "section": "1",
            "orig_text": "Original text",
            "corrected_text": "Corrected text",
            "submitter_name": "Test Submitter",
            "submitter_email": "submitter@example.com",
            "notes": "",
            "action": "mark_held_for_doc_update",
        }
        if self.rfc.rfc_number >= 8650:
            data["formats"] = ["TXT"]
        response = self.client.post(
            reverse("errata_reported_classify", kwargs={"erratum_id": self.erratum.id}),
            data,
        )
        self.assertRedirects(response, reverse("errata_reported_list"))
        self.erratum.refresh_from_db()
        self.assertEqual(self.erratum.status_id, "held_for_doc_update")
        mock_notify.assert_called_once()

    def _verified_erratum(self):
        return ErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            status=Status.objects.get(slug="verified"),
            verifier_name="Original Verifier",
            verifier_email="original@example.com",
            verified_at=datetime.datetime.now(datetime.UTC),
        )

    def test_rpc_reclassify_unauthenticated_returns_403(self):
        erratum = self._verified_erratum()
        response = self.client.get(
            reverse("errata_rpc_reclassify", kwargs={"erratum_id": erratum.id})
        )
        self.assertEqual(response.status_code, 403)

    def test_rpc_reclassify_regular_user_returns_403(self):
        erratum = self._verified_erratum()
        self.client.force_login(self.regular_user)
        response = self.client.get(
            reverse("errata_rpc_reclassify", kwargs={"erratum_id": erratum.id})
        )
        self.assertEqual(response.status_code, 403)

    def test_rpc_reclassify_verifier_returns_403(self):
        # Reclassifying an already-classified erratum is an RPC-only function;
        # stream verifiers only handle newly reported errata.
        erratum = self._verified_erratum()
        self.client.force_login(self.ops_verifier)
        response = self.client.get(
            reverse("errata_rpc_reclassify", kwargs={"erratum_id": erratum.id})
        )
        self.assertEqual(response.status_code, 403)

    def test_rpc_reclassify_get_returns_200(self):
        erratum = self._verified_erratum()
        self.client.force_login(self.rpc_user)
        response = self.client.get(
            reverse("errata_rpc_reclassify", kwargs={"erratum_id": erratum.id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'href="https://www.rfc-editor.org/info/rfc{erratum.rfc_number}"',
        )

    def test_rpc_reclassify_reported_erratum_returns_404(self):
        # Newly reported errata go through reported_classify, not reclassify.
        self.client.force_login(self.rpc_user)
        response = self.client.get(
            reverse("errata_rpc_reclassify", kwargs={"erratum_id": self.erratum.id})
        )
        self.assertEqual(response.status_code, 404)

    def _reclassify_post_data(self, **overrides):
        data = {
            "erratum_type": "technical",
            "section": "1",
            "orig_text": "Original text",
            "corrected_text": "Corrected text",
            "submitter_name": "Test Submitter",
            "submitter_email": "submitter@example.com",
            "notes": "",
            "on_behalf_of": "myself",
        }
        data.update(overrides)
        if self.rfc.rfc_number >= 8650:
            data["formats"] = ["TXT"]
        return data

    @patch("errata.views.send_erratum_classified_notification")
    def test_rpc_reclassify_post_on_behalf_of_self_records_rpc_as_verifier(
        self, mock_notify
    ):
        erratum = self._verified_erratum()
        self.client.force_login(self.rpc_user)
        response = self.client.post(
            reverse("errata_rpc_reclassify", kwargs={"erratum_id": erratum.id}),
            self._reclassify_post_data(on_behalf_of="myself", action="mark_rejected"),
        )
        self.assertRedirects(
            response, reverse("errata_detail", kwargs={"pk": erratum.id})
        )
        erratum.refresh_from_db()
        self.assertEqual(erratum.status_id, "rejected")
        self.assertEqual(erratum.verifier_name, self.rpc_user.name)
        self.assertEqual(erratum.verifier_email, self.rpc_user.email)
        mock_notify.assert_called_once()

    @patch("errata.mail.send_mail_task")
    def test_rpc_reclassify_post_on_behalf_of_other_records_and_notifies_named_party(
        self, mock_send_mail
    ):
        # End-to-end (notification not mocked): the named party is recorded on
        # the erratum and is the one CC'd on the real notification message.
        erratum = self._verified_erratum()
        self.client.force_login(self.rpc_user)
        response = self.client.post(
            reverse("errata_rpc_reclassify", kwargs={"erratum_id": erratum.id}),
            self._reclassify_post_data(
                on_behalf_of="other",
                verifier_name="Area Director",
                verifier_email="ad@example.com",
                action="mark_verified",
            ),
        )
        self.assertRedirects(
            response, reverse("errata_detail", kwargs={"pk": erratum.id})
        )
        erratum.refresh_from_db()
        self.assertEqual(erratum.status_id, "verified")
        self.assertEqual(erratum.verifier_name, "Area Director")
        self.assertEqual(erratum.verifier_email, "ad@example.com")
        message = MailMessage.objects.latest("id")
        self.assertIn("ad@example.com", message.cc)
        self.assertNotIn(self.rpc_user.email, message.cc)
        mock_send_mail.delay.assert_called_once_with(message.pk)

    @patch("errata.views.send_erratum_classified_notification")
    def test_rpc_reclassify_post_on_behalf_of_other_requires_identity_when_marking(
        self, mock_notify
    ):
        # Choosing "someone else" without a name/email is invalid for a
        # status-changing action; nothing changes and no notification is sent.
        erratum = self._verified_erratum()
        self.client.force_login(self.rpc_user)
        response = self.client.post(
            reverse("errata_rpc_reclassify", kwargs={"erratum_id": erratum.id}),
            self._reclassify_post_data(
                on_behalf_of="other",
                verifier_name="",
                verifier_email="",
                action="mark_rejected",
            ),
        )
        self.assertEqual(response.status_code, 200)
        self.assertFormError(
            response.context["form"],
            "verifier_name",
            ["Provide a name when reclassifying on behalf of someone else."],
        )
        erratum.refresh_from_db()
        self.assertEqual(erratum.status_id, "verified")
        self.assertEqual(erratum.verifier_name, "Original Verifier")
        mock_notify.assert_not_called()

    @patch("errata.views.send_erratum_classified_notification")
    def test_rpc_reclassify_post_save_does_not_require_named_party(self, mock_notify):
        # A plain save does not change the verifier, so "someone else" with
        # blank name/email must not block saving edits.
        erratum = self._verified_erratum()
        self.client.force_login(self.rpc_user)
        response = self.client.post(
            reverse("errata_rpc_reclassify", kwargs={"erratum_id": erratum.id}),
            self._reclassify_post_data(
                on_behalf_of="other",
                verifier_name="",
                verifier_email="",
                section="7",
                action="save",
            ),
        )
        self.assertRedirects(
            response,
            reverse("errata_rpc_reclassify", kwargs={"erratum_id": erratum.id}),
        )
        erratum.refresh_from_db()
        self.assertEqual(erratum.section, "7")
        # Verifier is left untouched by a plain save.
        self.assertEqual(erratum.verifier_name, "Original Verifier")
        self.assertEqual(erratum.verifier_email, "original@example.com")
        mock_notify.assert_not_called()

    @patch("errata.views.send_erratum_classified_notification")
    def test_rpc_reclassify_post_save_preserves_status_and_verifier(self, mock_notify):
        erratum = self._verified_erratum()
        self.client.force_login(self.rpc_user)
        response = self.client.post(
            reverse("errata_rpc_reclassify", kwargs={"erratum_id": erratum.id}),
            self._reclassify_post_data(
                erratum_type="editorial",
                section="2",
                corrected_text="Different corrected text",
                on_behalf_of="myself",
                action="save",
            ),
        )
        self.assertRedirects(
            response,
            reverse("errata_rpc_reclassify", kwargs={"erratum_id": erratum.id}),
        )
        erratum.refresh_from_db()
        # status and verifier are unchanged by a plain save, but edits persist
        self.assertEqual(erratum.status_id, "verified")
        self.assertEqual(erratum.verifier_name, "Original Verifier")
        self.assertEqual(erratum.erratum_type_id, "editorial")
        self.assertEqual(erratum.section, "2")
        mock_notify.assert_not_called()

    def test_rpc_force_metadata_update_get_returns_200(self):
        self.client.force_login(self.rpc_user)
        response = self.client.get(reverse("errata_rpc_force_metadata_update"))
        self.assertEqual(response.status_code, 200)

    @patch("errata.views.update_rfc_metadata_task")
    def test_rpc_force_metadata_update_post_valid_redirects(self, mock_task):
        self.client.force_login(self.rpc_user)
        response = self.client.post(
            reverse("errata_rpc_force_metadata_update"),
            {"rfc_numbers": "1234"},
        )
        self.assertRedirects(
            response, reverse("errata_rpc_force_metadata_update_accepted")
        )
        mock_task.delay.assert_called_once_with([1234])


@override_settings(
    APP_API_TOKENS={"errata.views.api_rfc_metadata_update": ["test-api-token"]}
)
class ApiViewTest(TestCase):
    VALID_TOKEN = "test-api-token"

    def setUp(self):
        self.url = reverse("errata_api_rfc_metadata_update")

    def test_no_token_returns_403(self):
        response = self.client.post(
            self.url,
            data='{"rfc_number_list": [1]}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_wrong_token_returns_403(self):
        response = self.client.post(
            self.url,
            data='{"rfc_number_list": [1]}',
            content_type="application/json",
            HTTP_X_API_KEY="wrong-token",
        )
        self.assertEqual(response.status_code, 403)

    def test_get_method_returns_405(self):
        response = self.client.get(self.url, HTTP_X_API_KEY=self.VALID_TOKEN)
        self.assertEqual(response.status_code, 405)

    def test_invalid_json_returns_400(self):
        response = self.client.post(
            self.url,
            data="not-json",
            content_type="application/json",
            HTTP_X_API_KEY=self.VALID_TOKEN,
        )
        self.assertEqual(response.status_code, 400)

    def test_missing_rfc_number_list_returns_400(self):
        response = self.client.post(
            self.url,
            data="{}",
            content_type="application/json",
            HTTP_X_API_KEY=self.VALID_TOKEN,
        )
        self.assertEqual(response.status_code, 400)

    def test_rfc_number_list_not_a_list_returns_400(self):
        response = self.client.post(
            self.url,
            data='{"rfc_number_list": 123}',
            content_type="application/json",
            HTTP_X_API_KEY=self.VALID_TOKEN,
        )
        self.assertEqual(response.status_code, 400)

    def test_rfc_number_list_with_non_positive_returns_400(self):
        response = self.client.post(
            self.url,
            data='{"rfc_number_list": [0]}',
            content_type="application/json",
            HTTP_X_API_KEY=self.VALID_TOKEN,
        )
        self.assertEqual(response.status_code, 400)

    @patch("errata.views.update_rfc_metadata_task")
    def test_valid_request_queues_task_and_returns_200(self, mock_task):
        response = self.client.post(
            self.url,
            data='{"rfc_number_list": [1, 2, 3]}',
            content_type="application/json",
            HTTP_X_API_KEY=self.VALID_TOKEN,
        )
        self.assertEqual(response.status_code, 200)
        mock_task.delay.assert_called_once_with([1, 2, 3])


class UtilsTest(TestCase):
    def setUp(self):
        self.rpc_user = RpcUserFactory()
        self.regular_user = UserFactory()
        self.rfc = RfcMetadataFactory(stream="ietf", area_acronym="ops")
        self.erratum = ErratumFactory(
            rfc_metadata=self.rfc, rfc_number=self.rfc.rfc_number
        )

    def test_unverified_errata_includes_all_for_rpc_user(self):
        result = unverified_errata(self.rpc_user)
        self.assertIn(self.erratum, result)

    def test_unverified_errata_excludes_for_non_verifier(self):
        result = unverified_errata(self.regular_user)
        self.assertNotIn(self.erratum, result)

    def test_can_classify_true_for_rpc_user(self):
        self.assertTrue(can_classify(self.rpc_user, self.erratum.id))

    def test_can_classify_false_for_regular_user(self):
        self.assertFalse(can_classify(self.regular_user, self.erratum.id))

    def test_can_classify_false_for_nonexistent_erratum(self):
        self.assertFalse(can_classify(self.rpc_user, 999999))

    @override_settings(RFC_EDITOR_BASE="https://www.rfc-editor.org/")
    def test_rfc_info_url(self):
        self.assertEqual(rfc_info_url(1234), "https://www.rfc-editor.org/info/rfc1234")

    @override_settings(RFC_EDITOR_BASE="https://www.rfc-editor.org/")
    def test_rfc_inline_errata_url(self):
        self.assertEqual(
            rfc_inline_errata_url(1234),
            "https://www.rfc-editor.org/rfc/inline-errata/rfc1234.html",
        )

    @override_settings(RFC_EDITOR_BASE="https://example.test")
    def test_rfc_urls_honor_setting_without_trailing_slash(self):
        self.assertEqual(rfc_info_url(42), "https://example.test/info/rfc42")
        self.assertEqual(
            rfc_inline_errata_url(42),
            "https://example.test/rfc/inline-errata/rfc42.html",
        )


class ErratumAdminTest(TestCase):
    """Admin edits should fire the same notifications as the public workflow."""

    def setUp(self):
        self.admin = ErratumAdmin(Erratum, admin.site)
        # The admin builds its form from the acting user's permissions, so this
        # has to be a user who could really reach the change view.
        self.user = RpcUserFactory(is_staff=True, is_superuser=True)
        self.request = RequestFactory().post("/admin/")
        self.request.user = self.user
        self.rfc = RfcMetadataFactory(stream="ietf")

    def save(self, obj, change, form=None):
        """Save through the admin and let the deferred notification run."""
        with self.captureOnCommitCallbacks(execute=True):
            self.admin.save_model(self.request, obj, form, change)

    def edit(self, erratum, **changes):
        """Bind the real admin form to ``erratum``, altering only ``changes``.

        save_model distinguishes a verifier the admin typed from one the record
        already carried by looking at the form's changed_data, so tests of that
        behavior have to go through a genuinely bound form rather than mutating
        the instance. Returns the (form, instance) pair the change view would
        hand to save_model.
        """
        form_class = self.admin.get_form(self.request, erratum, change=True)
        unbound = form_class(instance=erratum)
        data = {}
        for name, field in unbound.fields.items():
            value = unbound[name].value()
            if isinstance(field.widget, MultiWidget):
                for i, part in enumerate(field.widget.decompress(value)):
                    data[f"{name}_{i}"] = "" if part is None else part
            else:
                data[name] = "" if value is None else value
        data.update(changes)
        form = form_class(data=data, instance=erratum)
        self.assertTrue(form.is_valid(), form.errors)
        return form, form.save(commit=False)

    def _build_erratum(self, status_slug):
        return Erratum(
            rfc_number=self.rfc.rfc_number,
            rfc_metadata=self.rfc,
            status=Status.objects.get(slug=status_slug),
            erratum_type=ErratumType.objects.get(slug="technical"),
            section="1",
            orig_text="Original text",
            corrected_text="Corrected text",
            submitter_name="Test Submitter",
            submitter_email="submitter@example.com",
            submitted_at=timezone.now(),
        )

    @patch("errata.admin.send_new_erratum_notification")
    def test_create_reported_erratum_sends_new_notification(self, mock_notify):
        obj = self._build_erratum("reported")
        self.save(obj, change=False)
        self.assertIsNotNone(obj.pk)
        mock_notify.assert_called_once_with(obj, self.user)

    @patch("errata.admin.send_new_erratum_notification")
    def test_create_non_reported_erratum_does_not_notify(self, mock_notify):
        obj = self._build_erratum("verified")
        self.save(obj, change=False)
        mock_notify.assert_not_called()

    @patch("errata.admin.send_erratum_classified_notification")
    def test_classifying_reported_erratum_sends_classified_notification(
        self, mock_notify
    ):
        erratum = ErratumFactory(rfc_metadata=self.rfc, rfc_number=self.rfc.rfc_number)
        form, obj = self.edit(erratum, status="verified")
        self.save(obj, change=True, form=form)
        erratum.refresh_from_db()
        self.assertEqual(erratum.status_id, "verified")
        # With no verifier supplied, the acting admin is recorded as verifier.
        self.assertEqual(erratum.verifier_name, self.user.name)
        self.assertEqual(erratum.verifier_email, self.user.email)
        self.assertIsNotNone(erratum.verified_at)
        mock_notify.assert_called_once_with(obj, self.user)

    @patch("errata.admin.send_erratum_classified_notification")
    def test_classifying_preserves_admin_supplied_verifier(self, mock_notify):
        erratum = ErratumFactory(rfc_metadata=self.rfc, rfc_number=self.rfc.rfc_number)
        form, obj = self.edit(
            erratum,
            status="verified",
            verifier_name="Real Verifier",
            verifier_email="real.verifier@example.com",
        )
        self.save(obj, change=True, form=form)
        erratum.refresh_from_db()
        # Verifier details entered in the form are kept, not overwritten by the
        # acting admin.
        self.assertEqual(erratum.verifier_name, "Real Verifier")
        self.assertEqual(erratum.verifier_email, "real.verifier@example.com")
        mock_notify.assert_called_once_with(obj, self.user)

    @patch("errata.admin.send_erratum_classified_notification")
    @patch("errata.admin.send_new_erratum_notification")
    def test_editing_reported_erratum_without_status_change_does_not_notify(
        self, mock_new, mock_classified
    ):
        erratum = ErratumFactory(rfc_metadata=self.rfc, rfc_number=self.rfc.rfc_number)
        form, obj = self.edit(erratum, notes="Edited via admin")
        self.save(obj, change=True, form=form)
        mock_new.assert_not_called()
        mock_classified.assert_not_called()

    @patch("errata.admin.send_erratum_classified_notification")
    def test_editing_already_classified_erratum_does_not_notify(self, mock_notify):
        erratum = ErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            status=Status.objects.get(slug="verified"),
        )
        form, obj = self.edit(erratum, notes="Edited again")
        self.save(obj, change=True, form=form)
        mock_notify.assert_not_called()

    @patch("errata.admin.send_erratum_classified_notification")
    def test_reclassifying_a_classified_erratum_notifies(self, mock_notify):
        """The admin mirrors rpc_reclassify, not just reported_classify."""
        erratum = ErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            status=Status.objects.get(slug="verified"),
            verifier_name="Old Verifier",
            verifier_email="old.verifier@example.com",
            verified_at=datetime.datetime(2001, 1, 1, tzinfo=datetime.UTC),
        )
        form, obj = self.edit(erratum, status="rejected")
        self.save(obj, change=True, form=form)
        erratum.refresh_from_db()
        self.assertEqual(erratum.status_id, "rejected")
        # The previous verifier came along on the record but was not supplied
        # by this save, so the acting admin replaces them and the timestamp is
        # re-stamped rather than left at the earlier classification.
        self.assertEqual(erratum.verifier_name, self.user.name)
        self.assertEqual(erratum.verifier_email, self.user.email)
        self.assertGreater(erratum.verified_at.year, 2001)
        mock_notify.assert_called_once_with(obj, self.user)

    @patch("errata.admin.send_erratum_classified_notification")
    def test_notification_waits_for_the_admin_transaction_to_commit(self, mock_notify):
        erratum = ErratumFactory(rfc_metadata=self.rfc, rfc_number=self.rfc.rfc_number)
        form, obj = self.edit(erratum, status="verified")
        with self.captureOnCommitCallbacks() as callbacks:
            self.admin.save_model(self.request, obj, form, change=True)
            mock_notify.assert_not_called()
        self.assertEqual(len(callbacks), 1)
        callbacks[0]()
        mock_notify.assert_called_once_with(obj, self.user)

    def test_untyped_erratum_is_saved_without_notifying(self):
        """The model allows a null erratum_type; notifying on one would crash."""
        obj = self._build_erratum("reported")
        obj.erratum_type = None
        with self.assertLogs("errata.admin", level="WARNING") as logs:
            self.save(obj, change=False)
        obj.refresh_from_db()
        self.assertEqual(obj.status_id, "reported")
        self.assertFalse(MailMessage.objects.exists())
        self.assertIn("no erratum_type", logs.output[0])

    def test_admin_form_requires_an_erratum_type(self):
        self.assertIn("erratum_type", ErratumAdminForm(data={}).errors)

    @patch("errata.mail.send_mail_task")
    def test_classification_builds_a_real_notification(self, mock_task):
        """Exercise the mail path itself, not just the call into it."""
        erratum = ErratumFactory(rfc_metadata=self.rfc, rfc_number=self.rfc.rfc_number)
        form, obj = self.edit(erratum, status="verified")
        self.save(obj, change=True, form=form)
        message = MailMessage.objects.get()
        self.assertIn(f"({obj.id})", message.subject)
        self.assertIn(self.user.email, message.cc)
        mock_task.delay.assert_called_once_with(message.pk)


class FilterReportedErrataTest(TestCase):
    def setUp(self):
        self.rfc = RfcMetadataFactory()
        self.recent = ErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            submitted_at=timezone.now() - datetime.timedelta(days=2),
        )
        self.old = ErratumFactory(
            rfc_metadata=self.rfc,
            rfc_number=self.rfc.rfc_number,
            submitted_at=timezone.now() - datetime.timedelta(days=400),
        )

    def filtered(self, data):
        return filter_reported_errata(
            Erratum.objects.all(), ReportedErrataFilterForm(data)
        )

    def test_empty_form_is_valid(self):
        self.assertTrue(ReportedErrataFilterForm({}).is_valid())

    def test_unbound_form_does_not_narrow(self):
        result = filter_reported_errata(
            Erratum.objects.all(), ReportedErrataFilterForm()
        )
        self.assertCountEqual(result, [self.recent, self.old])

    def test_all_does_not_narrow(self):
        self.assertCountEqual(self.filtered({"within": "all"}), [self.recent, self.old])

    def test_missing_within_does_not_narrow(self):
        self.assertCountEqual(self.filtered({}), [self.recent, self.old])

    def test_window_narrows_to_recent(self):
        self.assertCountEqual(self.filtered({"within": "30"}), [self.recent])

    def test_window_wider_than_age_includes_both(self):
        self.assertCountEqual(self.filtered({"within": "365"}), [self.recent])
        self.old.submitted_at = timezone.now() - datetime.timedelta(days=100)
        self.old.save()
        self.assertCountEqual(self.filtered({"within": "365"}), [self.recent, self.old])

    def test_invalid_within_does_not_narrow(self):
        form = ReportedErrataFilterForm({"within": "bogus"})
        self.assertFalse(form.is_valid())
        self.assertCountEqual(
            filter_reported_errata(Erratum.objects.all(), form),
            [self.recent, self.old],
        )

    def test_within_matches_regardless_of_case(self):
        self.assertCountEqual(self.filtered({"within": "All"}), [self.recent, self.old])

    def test_group(self):
        def report(**kwargs):
            return ErratumFactory(rfc_metadata=RfcMetadataFactory(**kwargs))

        GroupReplacement.objects.create(
            group="old",
            replacement_group="new",
            replacement_list_email="new@example.com",
        )
        new = [report(group_acronym="old"), report(group_acronym="new")]
        no_group = [
            report(group_acronym="none"),
            report(group_acronym="gen", area_acronym="gen"),
            report(group_acronym="sec", area_acronym=""),
            report(group_acronym="app", stream="ise"),
            report(group_acronym="none", stream="legacy"),
        ]
        irtf = report(group_acronym="cfrg", stream="irtf")
        self.assertCountEqual(self.filtered({"group": "new"}), new)
        self.assertCountEqual(self.filtered({"group": "old"}), [])
        self.assertCountEqual(self.filtered({"group": "none"}), no_group)
        self.assertCountEqual(self.filtered({"group": "cfrg"}), [irtf])
        self.assertEqual(
            working_group_choices(Erratum.objects.all(), "gone"),
            [
                ("cfrg", "cfrg (1)"),
                ("gone", "gone (0)"),
                ("new", "new (2)"),
                ("testgroup", "testgroup (2)"),
                ("none", "No working group (5)"),
            ],
        )

    def test_errata_without_a_submitted_date_are_only_in_all(self):
        # submitted_at is nullable in the schema; a null cannot satisfy a
        # bounded window, so such errata surface only under "all".
        undated = ErratumFactory(
            rfc_metadata=self.rfc, rfc_number=self.rfc.rfc_number, submitted_at=None
        )
        self.assertIn(undated, self.filtered({"within": "all"}))
        self.assertNotIn(undated, self.filtered({"within": "365"}))


class StagedErrataFilterFormTest(TestCase):
    def test_empty_form_is_valid(self):
        form = StagedErrataFilterForm({})
        self.assertTrue(form.is_valid())

    def test_valid_filters(self):
        form = StagedErrataFilterForm(
            {
                "rfc_number": "1234",
                "submitter": "alice",
                "date_from": "2026-01-01",
                "date_to": "2026-02-01",
            }
        )
        self.assertTrue(form.is_valid())

    def test_reversed_date_range_is_invalid(self):
        form = StagedErrataFilterForm(
            {"date_from": "2026-02-01", "date_to": "2026-01-01"}
        )
        self.assertFalse(form.is_valid())
        self.assertIn("date_to", form.errors)


class FilterStagedErrataTest(TestCase):
    def setUp(self):
        self.rfc_a = RfcMetadataFactory()
        self.rfc_b = RfcMetadataFactory()
        self.alice = StagedErratumFactory(
            rfc_metadata=self.rfc_a,
            rfc_number=self.rfc_a.rfc_number,
            entry_status=StagedErratumStatus.SUBMITTED,
            submitter_name="Alice Example",
            submitter_email="alice@example.com",
            submitted_at=datetime.datetime(2026, 1, 15, tzinfo=datetime.UTC),
        )
        self.bob = StagedErratumFactory(
            rfc_metadata=self.rfc_b,
            rfc_number=self.rfc_b.rfc_number,
            entry_status=StagedErratumStatus.SUBMITTED,
            submitter_name="Bob Sample",
            submitter_email="bob@sample.net",
            submitted_at=datetime.datetime(2026, 3, 20, tzinfo=datetime.UTC),
        )
        # An incomplete entry must never appear in the staged list.
        self.incomplete = StagedErratumFactory(
            rfc_metadata=self.rfc_a,
            rfc_number=self.rfc_a.rfc_number,
            entry_status=StagedErratumStatus.INCOMPLETE,
        )

    def test_no_filter_returns_only_submitted(self):
        form = StagedErrataFilterForm({})
        result = filter_staged_errata(form)
        self.assertCountEqual(result, [self.alice, self.bob])

    def test_unbound_form_returns_only_submitted(self):
        result = filter_staged_errata(StagedErrataFilterForm())
        self.assertCountEqual(result, [self.alice, self.bob])

    def test_filter_by_rfc_number(self):
        form = StagedErrataFilterForm({"rfc_number": str(self.rfc_a.rfc_number)})
        self.assertCountEqual(filter_staged_errata(form), [self.alice])

    def test_filter_by_submitter_name(self):
        form = StagedErrataFilterForm({"submitter": "alice"})
        self.assertCountEqual(filter_staged_errata(form), [self.alice])

    def test_filter_by_submitter_email(self):
        form = StagedErrataFilterForm({"submitter": "sample.net"})
        self.assertCountEqual(filter_staged_errata(form), [self.bob])

    def test_filter_by_date_from(self):
        form = StagedErrataFilterForm({"date_from": "2026-02-01"})
        self.assertCountEqual(filter_staged_errata(form), [self.bob])

    def test_filter_by_date_to(self):
        form = StagedErrataFilterForm({"date_to": "2026-02-01"})
        self.assertCountEqual(filter_staged_errata(form), [self.alice])

    def test_filter_by_date_range(self):
        form = StagedErrataFilterForm(
            {"date_from": "2026-01-01", "date_to": "2026-02-01"}
        )
        self.assertCountEqual(filter_staged_errata(form), [self.alice])


class StagedBulkDeleteViewTest(TestCase):
    def setUp(self):
        self.rpc_user = RpcUserFactory()
        self.regular_user = UserFactory()
        self.rfc_a = RfcMetadataFactory()
        self.rfc_b = RfcMetadataFactory()
        self.alice = StagedErratumFactory(
            rfc_metadata=self.rfc_a,
            rfc_number=self.rfc_a.rfc_number,
            entry_status=StagedErratumStatus.SUBMITTED,
            submitter_name="Alice Example",
            submitter_email="alice@example.com",
            submitted_at=datetime.datetime(2026, 1, 15, tzinfo=datetime.UTC),
        )
        self.alice_incomplete = StagedErratumFactory(
            rfc_metadata=self.rfc_b,
            rfc_number=self.rfc_b.rfc_number,
            entry_status=StagedErratumStatus.INCOMPLETE,  # not SUBMITTED status
            submitter_name="Alice Example",
            submitter_email="alice@example.com",
            submitted_at=datetime.datetime(2026, 4, 23, tzinfo=datetime.UTC),
        )
        self.bob = StagedErratumFactory(
            rfc_metadata=self.rfc_b,
            rfc_number=self.rfc_b.rfc_number,
            entry_status=StagedErratumStatus.SUBMITTED,
            submitter_name="Bob Sample",
            submitter_email="bob@sample.net",
            submitted_at=datetime.datetime(2026, 3, 20, tzinfo=datetime.UTC),
        )
        self.client.force_login(self.rpc_user)

    def test_unauthenticated_returns_403(self):
        self.client.logout()
        response = self.client.get(reverse("errata_staged_bulk_delete"))
        self.assertEqual(response.status_code, 403)

    def test_regular_user_returns_403(self):
        self.client.force_login(self.regular_user)
        response = self.client.get(reverse("errata_staged_bulk_delete"))
        self.assertEqual(response.status_code, 403)

    def test_get_returns_200(self):
        response = self.client.get(reverse("errata_staged_bulk_delete"))
        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(response.context["staged_errata"], [self.alice, self.bob])

    def test_get_with_filter_narrows_list(self):
        response = self.client.get(
            reverse("errata_staged_bulk_delete"), {"submitter": "alice"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertCountEqual(response.context["staged_errata"], [self.alice])

    def test_get_shows_matching_count(self):
        response = self.client.get(reverse("errata_staged_bulk_delete"))
        self.assertContains(response, "2 matching staged errata")
        response = self.client.get(
            reverse("errata_staged_bulk_delete"), {"submitter": "alice"}
        )
        self.assertContains(response, "1 matching staged erratum")

    def test_get_with_invalid_filter_still_renders(self):
        response = self.client.get(
            reverse("errata_staged_bulk_delete"),
            {"date_from": "2026-03-01", "date_to": "2026-01-01"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["filter_form"].is_valid())

    def test_bulk_delete_selected(self):
        response = self.client.post(
            reverse("errata_staged_bulk_delete"),
            {"selected": [str(self.alice.id)]},
        )
        self.assertRedirects(response, reverse("errata_staged_bulk_delete"))
        self.assertFalse(StagedErratum.objects.filter(id=self.alice.id).exists())
        self.assertTrue(StagedErratum.objects.filter(id=self.bob.id).exists())

    def test_bulk_delete_multiple_selected(self):
        # The incomplete erratum is selected, but should not be deleted because it does
        # not have SUBMITTED status.
        with self.assertLogs("errata.views", level="INFO") as cm:
            self.client.post(
                reverse("errata_staged_bulk_delete"),
                {
                    "selected": [
                        str(self.alice.id),
                        str(self.bob.id),
                        str(self.alice_incomplete.id),
                    ]
                },
            )
        self.assertFalse(
            StagedErratum.objects.filter(id__in=[self.alice.id, self.bob.id]).exists()
        )
        self.assertTrue(
            StagedErratum.objects.filter(id=self.alice_incomplete.id).exists()
        )
        self.assertTrue(any("Bulk deleted 2" in line for line in cm.output))

    def test_bulk_delete_all_matching_filter(self):
        # Selecting "all matching" with a submitter filter only deletes matches.
        response = self.client.post(
            reverse("errata_staged_bulk_delete"),
            {"select_all_matching": "1", "submitter": "alice"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(StagedErratum.objects.filter(id=self.alice.id).exists())
        self.assertTrue(
            StagedErratum.objects.filter(id=self.alice_incomplete.id).exists()
        )
        self.assertTrue(StagedErratum.objects.filter(id=self.bob.id).exists())

    def test_bulk_delete_all_matching_no_filter_deletes_all(self):
        self.client.post(
            reverse("errata_staged_bulk_delete"),
            {"select_all_matching": "1"},
        )
        self.assertEqual(
            StagedErratum.objects.filter(
                entry_status=StagedErratumStatus.SUBMITTED
            ).count(),
            0,
        )
        self.assertEqual(
            StagedErratum.objects.filter(
                entry_status=StagedErratumStatus.INCOMPLETE
            ).count(),
            1,
        )

    def test_bulk_delete_nothing_selected_is_noop(self):
        response = self.client.post(reverse("errata_staged_bulk_delete"), {})
        self.assertRedirects(response, reverse("errata_staged_bulk_delete"))
        self.assertEqual(StagedErratum.objects.count(), 3)

    def test_bulk_delete_preserves_filter_querystring(self):
        response = self.client.post(
            reverse("errata_staged_bulk_delete"),
            {
                "selected": [str(self.alice.id)],
                "querystring": "submitter=alice&invalidparam=value",
            },
        )
        self.assertRedirects(
            response, f"{reverse('errata_staged_bulk_delete')}?submitter=alice"
        )

    def test_bulk_delete_invalid_querystring_is_dropped(self):
        response = self.client.post(
            reverse("errata_staged_bulk_delete"),
            {
                "selected": [str(self.alice.id)],
                "querystring": "date_from=2026-03-01&date_to=2026-01-01",
                # reversed range
            },
        )
        self.assertRedirects(response, reverse("errata_staged_bulk_delete"))
