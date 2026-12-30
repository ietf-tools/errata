# Copyright The IETF Trust 2026, All Rights Reserved

import datetime
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from errata import screening
from errata.deletion import delete_erratum, get_deletion
from errata.factories import (
    ErratumFactory,
    RfcMetadataFactory,
    RpcUserFactory,
    StagedErratumFactory,
    UserFactory,
)
from errata.mail import (
    send_erratum_classified_notification,
    send_erratum_deleted_notification,
    send_new_erratum_notification,
)
from errata.models import (
    DirtyBits,
    Erratum,
    ErratumType,
    MailMessage,
    Screening,
    ScreeningDecision,
    StagedErratumStatus,
    Status,
)


@patch("errata.mail.send_mail_task")
class DeleteErratumViewTest(TestCase):
    def setUp(self):
        self.user = RpcUserFactory()
        self.client.force_login(self.user)
        self.rfc = RfcMetadataFactory(author_emails="author@example.com")
        self.erratum = ErratumFactory(
            rfc_metadata=self.rfc,
            orig_text="Some secret text",
            submitted_at=timezone.now(),
        )
        self.other = ErratumFactory(rfc_metadata=self.rfc)

    def url(self, name="errata_rpc_delete_erratum"):
        arg = "pk" if name == "errata_detail" else "erratum_id"
        return reverse(name, kwargs={arg: self.erratum.id})

    def exists(self):
        return Erratum.objects.filter(pk=self.erratum.pk).exists()

    def test_delete_as_duplicate(self, mock_send_mail):
        response = self.client.post(
            self.url(),
            {"reason": "duplicate", "duplicate_of": self.other.pk, "note": "Sorry!"},
        )
        self.assertRedirects(
            response, self.url("errata_detail"), target_status_code=410
        )
        self.assertFalse(self.exists())
        record = Erratum.history.filter(id=self.erratum.pk).first()
        self.assertEqual(record.history_type, "-")
        self.assertEqual(record.history_user, self.user)
        message = MailMessage.objects.get()
        self.assertEqual(
            message.subject,
            f"[Errata Deleted] RFC{self.rfc.rfc_number} ({self.erratum.pk})",
        )
        self.assertIn("author@example.com", message.to)
        for text in (
            reverse("errata_detail", kwargs={"pk": self.other.pk}),
            "Sorry!",
            "Some secret text",
        ):
            self.assertIn(text, message.body)
        mock_send_mail.delay.assert_called_once_with(message.pk)

    def test_public_page_gives_the_reason_only(self, mock_send_mail):
        self.client.post(
            self.url(),
            {"reason": "duplicate", "duplicate_of": self.other.pk, "note": "Sorry!"},
        )
        self.client.logout()
        response = self.client.get(self.url("errata_detail"))
        self.assertContains(
            response,
            f'<a href="/eid{self.other.pk}/">erratum {self.other.pk}</a>',
            status_code=410,
        )
        for text in ("secret", "Sorry!", "Test Submitter", self.user.name):
            self.assertNotContains(response, text, status_code=410)

    def test_each_reason_is_shown(self, mock_send_mail):
        for reason, text in (
            ("spam", "because it was spam."),
            ("duplicate", "because it is a duplicate of another report."),
            ("other", f"was deleted on {timezone.now():%Y-%m-%d}."),
        ):
            with self.subTest(reason=reason):
                self.erratum = ErratumFactory(rfc_metadata=self.rfc)
                self.client.post(self.url(), {"reason": reason})
                response = self.client.get(self.url("errata_detail"))
                self.assertContains(response, text, status_code=410)

    def test_spam_is_not_sent_out_again(self, mock_send_mail):
        self.client.post(self.url(), {"reason": "spam"})
        body = MailMessage.objects.get().body
        self.assertIn("It was spam.", body)
        self.assertNotIn("secret", body)
        self.assertNotIn("Test Submitter", body)

    def test_invalid_posts_delete_nothing(self, mock_send_mail):
        elsewhere = ErratumFactory()
        for data, field in (
            ({}, "reason"),
            ({"reason": "accepted"}, "reason"),
            ({"reason": "duplicate", "duplicate_of": elsewhere.pk}, "duplicate_of"),
            ({"reason": "duplicate", "duplicate_of": self.erratum.pk}, "duplicate_of"),
            ({"reason": "spam", "duplicate_of": self.other.pk}, "duplicate_of"),
        ):
            with self.subTest(data=data):
                response = self.client.post(self.url(), data)
                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context["form"].errors)
        self.assertTrue(self.exists())
        self.assertFalse(MailMessage.objects.exists())

    def test_classified_erratum_cannot_be_deleted(self, mock_send_mail):
        for slug in ("verified", "rejected", "held_for_doc_update"):
            with self.subTest(slug=slug):
                self.erratum.status = Status.objects.get(slug=slug)
                self.erratum.save()
                for response in (
                    self.client.get(self.url()),
                    self.client.post(self.url(), {"reason": "spam"}),
                ):
                    self.assertEqual(response.status_code, 404)
                self.assertTrue(self.exists())
                page = self.client.get(self.url("errata_detail"))
                self.assertNotContains(page, self.url())

    def test_only_the_rpc_can_delete(self, mock_send_mail):
        verifier = UserFactory(roles=[["ad", "iesg"], ["ad", "ops"]])
        for user in (None, UserFactory(), verifier):
            with self.subTest(user=user):
                self.client.logout()
                if user is not None:
                    self.client.force_login(user)
                response = self.client.post(self.url(), {"reason": "spam"})
                self.assertEqual(response.status_code, 403)
                page = self.client.get(self.url("errata_detail"))
                self.assertNotContains(page, self.url())
        self.assertTrue(self.exists())

    def test_rpc_is_offered_the_page(self, mock_send_mail):
        self.assertContains(self.client.get(self.url("errata_detail")), self.url())
        response = self.client.get(self.url())
        self.assertContains(response, "Some secret text")
        self.assertContains(response, "Delete and Notify")

    def test_unknown_erratum_is_not_found(self, mock_send_mail):
        response = self.client.get(reverse("errata_detail", kwargs={"pk": 99999999}))
        self.assertEqual(response.status_code, 404)


class DeletionTest(TestCase):
    def test_existing_erratum_has_no_deletion(self):
        self.assertIsNone(get_deletion(ErratumFactory().pk))

    def test_reason_and_duplicate_are_read_back(self):
        rfc = RfcMetadataFactory()
        other = ErratumFactory(rfc_metadata=rfc)
        for reason, duplicate_of in (
            ("spam", None),
            ("other", None),
            ("duplicate", None),
            ("duplicate", other),
        ):
            with self.subTest(reason=reason, duplicate_of=duplicate_of):
                erratum = ErratumFactory(rfc_metadata=rfc)
                pk = erratum.pk
                delete_erratum(erratum, reason, RpcUserFactory(), duplicate_of)
                deletion = get_deletion(pk)
                self.assertEqual(deletion.rfc_number, rfc.rfc_number)
                self.assertEqual(deletion.reason, reason)
                self.assertEqual(
                    deletion.duplicate_of_id, duplicate_of and duplicate_of.pk
                )

    def test_deletion_without_a_known_reason(self):
        # Such as one made in the admin
        for change_reason in (None, "tidying up 12"):
            with self.subTest(change_reason=change_reason):
                erratum = ErratumFactory()
                pk = erratum.pk
                erratum._change_reason = change_reason
                erratum.delete()
                self.assertEqual(get_deletion(pk).reason, "")
                self.assertIsNone(get_deletion(pk).duplicate_of_id)
                response = self.client.get(reverse("errata_detail", kwargs={"pk": pk}))
                self.assertContains(response, "was deleted on", status_code=410)

    def test_deleting_refreshes_errata_json(self):
        long_ago = datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC)
        bits = DirtyBits.objects.filter(slug=DirtyBits.Slugs.ERRATA_JSON)
        for delete in (
            lambda erratum: erratum.delete(),
            lambda erratum: Erratum.objects.filter(pk=erratum.pk).delete(),
        ):
            erratum = ErratumFactory()
            self.assertEqual(bits.update(dirty_time=long_ago), 1)
            delete(erratum)
            self.assertGreater(bits.get().dirty_time, long_ago)

    @patch("errata.mail.send_mail_task")
    def test_goes_to_those_told_of_the_report(self, mock_task):
        user = RpcUserFactory()
        for stream in ("ietf", "iab", "irtf", "ise", "editorial", "legacy"):
            for type_slug in ("technical", "editorial"):
                with self.subTest(stream=stream, type_slug=type_slug):
                    erratum = ErratumFactory(
                        rfc_metadata=RfcMetadataFactory(
                            stream=stream,
                            author_emails="author@example.com",
                            doc_ad_email="ad@example.com",
                            group_list_email="list@example.com",
                        ),
                        erratum_type=ErratumType.objects.get(slug=type_slug),
                    )
                    # Address lists are only lists once read from the database.
                    erratum = Erratum.objects.get(pk=erratum.pk)
                    send_new_erratum_notification(erratum, user)
                    reported = MailMessage.objects.latest("id")
                    send_erratum_deleted_notification(erratum, "other", None, "", user)
                    deleted = MailMessage.objects.latest("id")
                    self.assertNotEqual(deleted.pk, reported.pk)
                    self.assertCountEqual(deleted.to, reported.to)
                    self.assertCountEqual(deleted.cc, reported.cc)

    @patch("errata.mail.send_mail_task")
    def test_goes_to_those_told_of_a_classification(self, mock_task):
        user = RpcUserFactory()
        rfc = RfcMetadataFactory(
            stream="ietf",
            author_emails="author@example.com",
            group_list_email="list@example.com",
        )
        erratum = ErratumFactory(rfc_metadata=rfc)
        erratum = Erratum.objects.get(pk=erratum.pk)
        send_new_erratum_notification(erratum, user)
        told = MailMessage.objects.latest("id")
        told = {*told.to, *told.cc}
        for slug, verifier_email in (
            ("verified", "first@example.com"),
            ("rejected", "second@example.com"),
        ):
            erratum.status = Status.objects.get(slug=slug)
            erratum.verifier_email = verifier_email
            erratum.save()
            send_erratum_classified_notification(erratum, user)
            message = MailMessage.objects.latest("id")
            told |= {*message.to, *message.cc}
        erratum.status = Status.objects.get(slug="reported")
        erratum.verifier_email = ""
        erratum.save()

        send_erratum_deleted_notification(erratum, "other", None, "", user)
        deleted = MailMessage.objects.latest("id")
        self.assertLessEqual({"first@example.com", "second@example.com"}, told)
        self.assertCountEqual([*deleted.to, *deleted.cc], told)


class DeletedReportStatisticsTest(TestCase):
    def setUp(self):
        self.user = RpcUserFactory()
        self.report = StagedErratumFactory(
            entry_status=StagedErratumStatus.SUBMITTED, submitted_at=timezone.now()
        )
        Screening.objects.create(
            staged_erratum=self.report, report_hash="x", quote="exact", word_count=9
        )

    def accept(self):
        screening.record_decision(self.report, "accepted", self.user)
        return ErratumFactory(
            rfc_metadata=self.report.rfc_metadata,
            rfc_number=self.report.rfc_number,
            submitted_at=self.report.submitted_at,
            submitter_email=self.report.submitter_email,
        )

    def counts(self):
        self.report.delete()
        (month,) = screening.monthly_statistics()
        return {name: month[name] for name in ("submitted", "accepted", "spam")}

    def test_report_counts_under_the_reason_its_erratum_was_deleted(self):
        erratum = self.accept()
        deleter = RpcUserFactory()
        delete_erratum(erratum, "spam", deleter)
        latest, first = ScreeningDecision.objects.order_by("-id")
        self.assertEqual((first.decision, latest.decision), ("accepted", "spam"))
        self.assertEqual(first.decided_by, self.user)
        self.assertEqual(latest.decided_by, deleter)
        self.assertEqual(latest.decided_by_name, deleter.name)
        self.assertGreater(latest.decided_at, first.decided_at)
        for field in ("word_count", "quote", "likely_spam", "email_hash"):
            self.assertEqual(getattr(latest, field), getattr(first, field), field)
        self.assertEqual(self.counts(), dict(submitted=1, accepted=0, spam=1))
        self.assertEqual(screening.spam_summary()["total"], 1)

    def test_other_errata_leave_the_acceptance_alone(self):
        self.accept()
        delete_erratum(ErratumFactory(submitted_at=timezone.now()), "spam", self.user)
        delete_erratum(ErratumFactory(submitted_at=None), "spam", self.user)
        self.assertEqual(ScreeningDecision.objects.count(), 1)
        self.assertEqual(self.counts(), dict(submitted=1, accepted=1, spam=0))
