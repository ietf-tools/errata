# Copyright The IETF Trust 2026, All Rights Reserved

from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from errata.factories import (
    ErratumFactory,
    RfcMetadataFactory,
    RpcUserFactory,
    StagedErratumFactory,
    UserFactory,
)
from errata.mail import (
    send_erratum_classified_notification,
    send_new_erratum_notification,
)
from errata.models import (
    Erratum,
    ErratumType,
    MailMessage,
    Screening,
    ScreeningDecision,
    StagedErratum,
    StagedErratumStatus,
    Status,
)


class StagedEditAndClassifyTest(TestCase):
    """The staged report edit page can also accept and classify the report"""

    def setUp(self):
        self.user = RpcUserFactory()
        self.client.force_login(self.user)
        self.rfc = RfcMetadataFactory(rfc_number=9000)
        self.staged = self.make_staged()
        patcher = patch("errata.mail.send_mail_task")
        self.mail_task = patcher.start()
        self.addCleanup(patcher.stop)

    def make_staged(self, **kwargs):
        defaults = dict(
            rfc_metadata=self.rfc,
            entry_status=StagedErratumStatus.SUBMITTED,
            submitted_at=timezone.now(),
            orig_text="teh",
            corrected_text="the",
            notes="Typo",
            formats=["TXT"],
        )
        return StagedErratumFactory(**(defaults | kwargs))

    def url(self, staged=None):
        return reverse(
            "errata_staged_rpc_edit",
            kwargs={"staged_erratum_id": (staged or self.staged).pk},
        )

    def post(self, action, staged=None, **kwargs):
        staged = staged or self.staged
        data = dict(
            submitter_name=staged.submitter_name,
            submitter_email=staged.submitter_email,
            formats=staged.formats,
            section=staged.section,
            orig_text=staged.orig_text,
            corrected_text=staged.corrected_text,
            notes=staged.notes,
            action=action,
        )
        return self.client.post(self.url(staged), data | kwargs)

    def assertStillStaged(self):
        self.assertTrue(StagedErratum.objects.filter(pk=self.staged.pk).exists())
        self.assertFalse(Erratum.objects.exists())
        self.assertFalse(ScreeningDecision.objects.exists())
        self.assertFalse(MailMessage.objects.exists())

    def test_page_offers_type_and_status_with_no_type_chosen(self):
        response = self.client.get(self.url())
        for action in (
            "save",
            "add_reported",
            "add_verified",
            "add_rejected",
            "add_held_for_doc_update",
        ):
            self.assertContains(response, f'name="action" value="{action}"')
        self.assertContains(response, 'name="erratum_type"', count=2)
        self.assertIsNone(response.context["form"]["erratum_type"].value())
        self.assertContains(response, "Submitter Name")
        self.assertNotContains(response, "Your Name")

    def test_classifying_an_editorial_report(self):
        submitted_at = self.staged.submitted_at
        for action, status in (
            ("add_verified", "verified"),
            ("add_rejected", "rejected"),
            ("add_held_for_doc_update", "held_for_doc_update"),
        ):
            with self.subTest(action=action):
                MailMessage.objects.all().delete()
                staged = self.make_staged(submitted_at=submitted_at)
                response = self.post(action, staged, erratum_type="editorial")
                self.assertRedirects(response, reverse("errata_staged_list"))
                self.assertFalse(StagedErratum.objects.filter(pk=staged.pk).exists())
                erratum = Erratum.objects.latest("id")
                self.assertEqual(erratum.status_id, status)
                self.assertEqual(erratum.erratum_type_id, "editorial")
                self.assertEqual(erratum.verifier_name, self.user.name)
                self.assertEqual(erratum.verifier_email, self.user.email)
                self.assertIsNotNone(erratum.verified_at)
                self.assertEqual(erratum.submitted_at, submitted_at)
                # One message, about the classification
                message = MailMessage.objects.get()
                self.assertIn(f"[Errata {erratum.status.name}]", message.subject)
                self.assertIn("(RFC Production Center)", message.body)
        self.assertEqual(
            list(ScreeningDecision.objects.values_list("decision", flat=True)),
            [ScreeningDecision.Decision.ACCEPTED] * 3,
        )

    def test_history_shows_the_report_as_staged_then_the_changes(self):
        self.post("add_verified", erratum_type="editorial", corrected_text="The")
        erratum = Erratum.objects.get()
        self.assertEqual(erratum.corrected_text, "The")
        self.assertEqual(
            list(
                erratum.history.order_by("history_id").values_list(
                    "status_id", "corrected_text", "verifier_name", "history_user"
                )
            ),
            [
                ("reported", "the", None, self.user.pk),
                ("verified", "The", self.user.name, self.user.pk),
            ],
        )

    def test_adding_as_reported(self):
        for erratum_type in ("editorial", "technical"):
            with self.subTest(erratum_type=erratum_type):
                MailMessage.objects.all().delete()
                staged = self.make_staged()
                self.post(
                    "add_reported", staged, erratum_type=erratum_type, notes="Edited"
                )
                erratum = Erratum.objects.latest("id")
                self.assertEqual(erratum.status_id, "reported")
                self.assertEqual(erratum.erratum_type_id, erratum_type)
                self.assertEqual(erratum.notes, "Edited")
                self.assertIsNone(erratum.verifier_name)
                self.assertIsNone(erratum.verified_at)
                self.assertIn("Errata Reported]", MailMessage.objects.get().subject)

    def test_adding_unchanged_makes_one_history_entry(self):
        self.post("add_reported", erratum_type="technical")
        self.assertEqual(Erratum.objects.get().history.count(), 1)

    def test_technical_reports_cannot_be_classified(self):
        response = self.post("add_verified", erratum_type="technical", notes="Edited")
        self.assertContains(response, "Only editorial reports can be classified here.")
        # What was typed is kept
        self.assertContains(response, "Edited")
        self.assertStillStaged()

    def test_adding_needs_a_known_type(self):
        for action in ("add_reported", "add_verified"):
            with self.subTest(action=action):
                self.assertContains(self.post(action), "Choose a type to add")
                response = self.post(action, erratum_type="other")
                self.assertContains(response, "Select a valid choice")
        self.assertStillStaged()

    def test_adding_needs_valid_text(self):
        response = self.post(
            "add_verified", erratum_type="editorial", corrected_text="teh"
        )
        self.assertContains(response, "must be different from Original Text")
        self.assertStillStaged()

    def test_unknown_action_is_refused(self):
        self.assertEqual(
            self.post("add_unknown", erratum_type="editorial").status_code, 400
        )
        self.assertStillStaged()

    @patch("errata.views.queue_screening")
    def test_saving_needs_no_type_and_leaves_the_report_staged(self, mock_queue):
        self.assertRedirects(
            self.post("save", notes="Edited"), reverse("errata_staged_list")
        )
        self.staged.refresh_from_db()
        self.assertEqual(self.staged.notes, "Edited")
        self.assertStillStaged()
        mock_queue.assert_called_once()

    def test_second_submission_does_not_add_another(self):
        self.post("add_verified", erratum_type="editorial")
        response = self.post("add_verified", erratum_type="editorial")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(Erratum.objects.count(), 1)
        self.assertEqual(MailMessage.objects.count(), 1)

    def test_drafts_cannot_be_added(self):
        draft = self.make_staged(entry_status=StagedErratumStatus.INCOMPLETE)
        response = self.post("add_verified", draft, erratum_type="editorial")
        self.assertEqual(response.status_code, 404)
        self.assertFalse(Erratum.objects.exists())

    def test_returns_to_likely_spam_if_the_report_came_from_there(self):
        Screening.objects.create(staged_erratum=self.staged)
        queue_url = reverse("errata_likely_spam_list")
        with patch.object(Screening, "likely_spam", True):
            self.assertContains(self.client.get(self.url()), f'href="{queue_url}"')
            response = self.post("add_verified", erratum_type="editorial")
        self.assertRedirects(response, queue_url)

    def test_before_v3_rfcs_are_txt_only(self):
        staged = self.make_staged(rfc_metadata=RfcMetadataFactory(rfc_number=8000))
        self.post("add_verified", staged, erratum_type="editorial")
        self.assertEqual(Erratum.objects.get().formats, ["TXT"])

    def test_only_the_rpc_may_classify(self):
        self.client.force_login(UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]]))
        response = self.post("add_verified", erratum_type="editorial")
        self.assertEqual(response.status_code, 403)
        self.assertStillStaged()

    def test_everyone_told_of_a_new_editorial_report_is_told_its_classification(self):
        """Sending only the classification must not leave anyone out"""
        for i, stream in enumerate(
            ("ietf", "iab", "irtf", "ise", "editorial", "legacy")
        ):
            with self.subTest(stream=stream):
                MailMessage.objects.all().delete()
                erratum = ErratumFactory(
                    rfc_metadata=RfcMetadataFactory(
                        rfc_number=9100 + i,
                        stream=stream,
                        author_emails="author@example.com",
                        group_list_email="group@example.com",
                    ),
                    erratum_type=ErratumType.objects.get(slug="editorial"),
                )
                send_new_erratum_notification(erratum, self.user)
                erratum.status = Status.objects.get(slug="verified")
                erratum.verifier_email = self.user.email
                send_erratum_classified_notification(erratum, self.user)
                new, classified = MailMessage.objects.order_by("pk")
                self.assertLessEqual(
                    {*new.to, *new.cc}, {*classified.to, *classified.cc}
                )
