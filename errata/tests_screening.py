# Copyright The IETF Trust 2026, All Rights Reserved

import datetime
import http.client
import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

import requests
from celery.exceptions import Retry
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from errata import jev, screening
from errata.factories import (
    RfcMetadataFactory,
    RpcUserFactory,
    StagedErratumFactory,
    UserFactory,
)
from errata.models import (
    Erratum,
    Screening,
    ScreeningDecision,
    StagedErratum,
    StagedErratumStatus,
)
from errata.tasks import screen_staged_errata_task, screen_staged_erratum_task
from errata.templatetags.filters import duration
from errata.views import _submitter_country

Decision = ScreeningDecision.Decision

RFC_TEXT = """
   The sender MUST include the token in every request that it makes to

Doe                          Standards Track                    [Page 3]
\f
RFC 9999                      Token Requests                January 2026

   the server, and the server MUST verify it.
"""

GOOD_ANSWERS = {"meaningful": 0.97, "related": 0.99, "mistaken": 0.02}
SPAM_ANSWERS = {"meaningful": 0.03, "related": 0.2, "mistaken": 0.9}


def submitted_report(**kwargs):
    kwargs.setdefault("entry_status", StagedErratumStatus.SUBMITTED)
    kwargs.setdefault("submitted_at", timezone.now())
    return StagedErratumFactory(**kwargs)


def screened_report(answers=None, quote="exact", word_count=100, **kwargs):
    report = submitted_report(**kwargs)
    Screening.objects.create(
        staged_erratum=report,
        report_hash=screening.hash_report(report),
        quote=quote,
        word_count=word_count,
        jev_answers=answers or {},
        classifier=jev.CLASSIFIER if answers else "",
    )
    return report


def http_error(code):
    return urllib.error.HTTPError(jev.ENDPOINT, code, "", {}, None)


class JevTest(SimpleTestCase):
    def ask(self, payload):
        response = MagicMock()
        response.__enter__.return_value = io.BytesIO(json.dumps(payload).encode())
        with patch("errata.jev.urllib.request.urlopen", return_value=response) as m:
            answers = jev.ask({"rfc": "RFC 1"}, "the-key")
        return answers, m.call_args.args[0]

    def payload(self, **changes):
        answers = {name: {"type": "noul", "noul": 0.5} for name in jev.QUESTIONS}
        return {"answers": answers | changes}

    def test_request_and_answers(self):
        answers, request = self.ask(self.payload(meaningful={"noul": 1}))
        self.assertEqual(answers, {"meaningful": 1.0, "related": 0.5, "mistaken": 0.5})
        self.assertEqual(request.get_header("Authorization"), "Bearer the-key")
        body = json.loads(request.data)
        self.assertEqual(body["model"], jev.MODEL)
        self.assertEqual(body["state"], {"rfc": "RFC 1"})
        self.assertEqual(set(body["questions"]), set(jev.QUESTIONS))

    def test_unexpected_answers_are_errors(self):
        for payload in (
            {},
            {"answers": None},
            self.payload(meaningful={}),
            self.payload(meaningful={"noul": 1.2}),
            self.payload(meaningful={"noul": True}),
            self.payload(meaningful={"noul": "0.5"}),
        ):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.ask(payload)

    def test_long_fields_are_cut(self):
        state = jev.build_state(1, "Title", "1", "a" * 50_000, "b", "c")
        self.assertEqual(len(state["original_text"]), jev.MAX_FIELD_CHARS)


class LocalChecksTest(SimpleTestCase):
    def test_find_quote(self):
        with patch("errata.screening.requests.get") as mock_get:
            mock_get.return_value.status_code = 200
            mock_get.return_value.content = RFC_TEXT.encode()
            rfc_text = screening.fetch_rfc_text(9999)
        for orig_text, expected in (
            ("every request that it makes to the server,\nand the server", "exact"),
            ("The sender MUST include the token in every message.", "partly"),
            ("token sender", "partly"),
            ("token gibberish", "not_found"),
            ("One two three four five six seven eight nine ten", "not_found"),
            # Part of a word isn't a quotation.
            ("erver", "not_found"),
            ("$$$$", "empty"),
        ):
            with self.subTest(orig_text=orig_text):
                self.assertEqual(screening.find_quote(orig_text, rfc_text), expected)

    def test_find_quote_without_rfc_text(self):
        self.assertEqual(screening.find_quote("text", None), "no_rfc_text")

    def test_fetch_rfc_text_failures(self):
        with patch("errata.screening.requests.get") as mock_get:
            mock_get.return_value.status_code = 404
            self.assertIsNone(screening.fetch_rfc_text(9999))
            for code, error in (
                (403, screening.CheckRefused),
                (429, screening.CheckUnavailable),
                (503, screening.CheckUnavailable),
            ):
                response = requests.Response()
                response.status_code = code
                mock_get.return_value = response
                with self.subTest(code=code), self.assertRaises(error):
                    screening.fetch_rfc_text(9999)
            mock_get.side_effect = requests.ConnectionError
            with self.assertRaises(screening.CheckUnavailable):
                screening.fetch_rfc_text(9999)

    def test_find_outside_links(self):
        self.assertEqual(
            screening.find_outside_links(
                "https://www.rfc-editor.org/rfc/rfc1 http://Example.COM/a",
                "https://spam.test/x and https://notietf.org. https://spam.test/y",
            ),
            ["notietf.org", "spam.test"],
        )

    def test_duration(self):
        for seconds, expected in (
            (None, "Not known"),
            (0, "0 seconds"),
            (1, "1 second"),
            (59, "59 seconds"),
            (100, "2 minutes"),
            (3600, "1 hour"),
            (200_000, "2 days"),
        ):
            with self.subTest(seconds=seconds):
                self.assertEqual(duration(seconds), expected)

    def test_submitter_country(self):
        for header, expected in (
            ("us", "US"),
            ("T1", "T1"),
            ("XX", ""),
            ("", ""),
            ("<b>", ""),
        ):
            with self.subTest(header=header):
                request = MagicMock(headers={"CF-IPCountry": header})
                self.assertEqual(_submitter_country(request), expected)


@override_settings(JEV_API_KEY="the-key")
class ScreenTest(TestCase):
    def setUp(self):
        self.report = submitted_report(
            orig_text="every request that it makes",
            corrected_text="each request that it makes",
            notes="See https://spam.test/",
            submitter_name="Pat Private",
            submitter_email="pat@private.test",
        )
        self.fetch = self.patch("fetch_rfc_text", return_value=RFC_TEXT)
        self.ask = self.patch("jev.ask", return_value=GOOD_ANSWERS)

    def patch(self, name, **kwargs):
        patcher = patch(f"errata.screening.{name}", **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def screen(self):
        screening.screen(str(self.report.pk))
        return Screening.objects.get(staged_erratum=self.report)

    def test_results_are_stored(self):
        result = self.screen()
        self.assertEqual(result.quote, "exact")
        self.assertEqual(result.word_count, 14)
        self.assertEqual(result.outside_links, ["spam.test"])
        self.assertEqual(result.jev_answers, GOOD_ANSWERS)
        self.assertEqual(result.classifier, jev.CLASSIFIER)
        self.assertFalse(result.likely_spam)

    def test_submitter_is_not_sent_to_jev(self):
        self.screen()
        sent = json.dumps(self.ask.call_args.args[0]).lower()
        self.assertIn("every request that it makes", sent)
        self.assertNotIn("private", sent)

    def test_nothing_is_sent_without_a_key(self):
        with override_settings(JEV_API_KEY=""):
            result = self.screen()
        self.ask.assert_not_called()
        self.assertEqual(result.quote, "exact")
        self.assertEqual(result.jev_answers, {})

    def test_finished_checks_are_not_repeated(self):
        self.screen()
        self.screen()
        for check in (self.fetch, self.ask):
            check.assert_called_once()

    def test_edited_report_is_checked_again(self):
        self.screen()
        self.ask.return_value = SPAM_ANSWERS
        StagedErratum.objects.filter(pk=self.report.pk).update(orig_text="Nonsense")
        result = self.screen()
        self.assertEqual(result.quote, "not_found")
        self.assertEqual(result.jev_answers, SPAM_ANSWERS)
        self.assertTrue(result.likely_spam)

    def test_one_failure_does_not_stop_the_other_checks(self):
        self.fetch.side_effect = screening.CheckUnavailable("no RFC")
        self.ask.side_effect = http_error(529)
        with self.assertRaises(screening.CheckUnavailable):
            self.screen()
        result = Screening.objects.get(staged_erratum=self.report)
        self.assertEqual(result.quote, "")
        self.assertEqual(result.jev_error, "Jev answered HTTP 529")
        self.assertEqual(result.word_count, 14)
        self.assertFalse(result.likely_spam)
        # The retry fills in the rest.
        self.fetch.side_effect = self.ask.side_effect = None
        result = self.screen()
        self.assertEqual((result.quote, result.jev_error), ("exact", ""))
        self.assertEqual(result.jev_answers, GOOD_ANSWERS)

    def test_refused_rfc_text_is_not_retried(self):
        self.fetch.side_effect = screening.CheckRefused("HTTP 403")
        with self.assertLogs("errata.screening", level="ERROR") as cm:
            result = self.screen()
        self.assertIn("HTTP 403", cm.output[0])
        # Shown as not checked, and found by screen_staged_errata_task
        self.assertEqual(result.quote, "")
        self.assertIn(self.report, screening.unscreened_errata())
        self.assertEqual(result.jev_answers, GOOD_ANSWERS)

    def test_which_jev_failures_are_retried(self):
        for error, retried in (
            (http_error(429), True),
            (http_error(503), True),
            (urllib.error.URLError("down"), True),
            (TimeoutError(), True),
            (http.client.IncompleteRead(b""), True),
            (http.client.BadStatusLine(""), True),
            (http_error(401), False),
            (http_error(422), False),
            (ValueError(), False),
        ):
            with self.subTest(error=error):
                self.ask.side_effect = error
                if retried:
                    with self.assertRaises(screening.CheckUnavailable):
                        self.screen()
                else:
                    with self.assertLogs("errata.screening", level="ERROR"):
                        self.assertTrue(self.screen().jev_error)

    def test_drafts_and_deleted_reports_are_ignored(self):
        draft = StagedErratumFactory()
        screening.screen(str(draft.pk))
        report_id = str(self.report.pk)
        self.report.delete()
        screening.screen(report_id)
        self.assertFalse(Screening.objects.exists())
        self.ask.assert_not_called()

    def test_report_deleted_while_being_screened(self):
        def delete_then_answer(*args):
            StagedErratum.objects.filter(pk=self.report.pk).delete()
            return GOOD_ANSWERS

        self.ask.side_effect = delete_then_answer
        screening.screen(str(self.report.pk))
        self.assertFalse(Screening.objects.exists())


class ScreenTaskTest(SimpleTestCase):
    def test_unavailable_check_is_retried(self):
        error = screening.CheckUnavailable("down")
        with patch("errata.tasks.screening.screen", side_effect=error):
            with patch.object(
                screen_staged_erratum_task, "retry", side_effect=Retry
            ) as mock_retry:
                with self.assertRaises(Retry):
                    screen_staged_erratum_task("some-id")
        self.assertIs(mock_retry.call_args.kwargs["exc"], error)


class LikelySpamTest(TestCase):
    def test_property_and_queryset_agree(self):
        cases = [
            (dict(answers=GOOD_ANSWERS), False),
            (dict(answers=SPAM_ANSWERS), True),
            (dict(answers=GOOD_ANSWERS | {"meaningful": 0.5}), False),
            (dict(answers=GOOD_ANSWERS | {"meaningful": 0.49}), True),
            (dict(answers=GOOD_ANSWERS, quote="not_found", word_count=29), True),
            (dict(answers=GOOD_ANSWERS, quote="not_found", word_count=30), False),
            (dict(quote="empty", word_count=0), True),
            (dict(quote="partly", word_count=3), False),
            (dict(quote="no_rfc_text", word_count=3), False),
            (dict(quote="", word_count=3), False),
        ]
        expected = {screened_report(**kwargs).pk: spam for kwargs, spam in cases}
        # Answers from another model or wording don't count.
        old = screened_report(answers=SPAM_ANSWERS)
        Screening.objects.filter(staged_erratum=old).update(classifier="jev:old")
        expected[old.pk] = False
        expected[submitted_report().pk] = False  # not screened

        reports = StagedErratum.objects.all()
        self.assertEqual({r.pk: r.likely_spam for r in reports}, expected)
        for likely_spam in (True, False):
            self.assertEqual(
                {r.pk for r in screening.with_likely_spam(reports, likely_spam)},
                {pk for pk, spam in expected.items() if spam == likely_spam},
            )


class QueueTest(TestCase):
    def test_submitting_queues_screening(self):
        draft = StagedErratumFactory()
        url = reverse("errata_new_preview", kwargs={"staged_erratum_id": draft.pk})
        with patch("errata.tasks.screen_staged_erratum_task.delay") as mock_delay:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    url,
                    {"submit_for_screening": "1"},
                    headers={"CF-IPCountry": "NZ"},
                )
        self.assertEqual(response.status_code, 200)
        mock_delay.assert_called_once_with(str(draft.pk))
        draft.refresh_from_db()
        self.assertEqual(draft.submitter_country, "NZ")

    def test_submitting_survives_a_broken_queue(self):
        draft = StagedErratumFactory()
        url = reverse("errata_new_preview", kwargs={"staged_erratum_id": draft.pk})
        with patch(
            "errata.tasks.screen_staged_erratum_task.delay", side_effect=OSError
        ):
            with self.assertLogs("errata.screening", level="WARNING"):
                with self.captureOnCommitCallbacks(execute=True):
                    response = self.client.post(url, {"submit_for_screening": "1"})
        self.assertEqual(response.status_code, 200)
        draft.refresh_from_db()
        self.assertEqual(draft.entry_status, StagedErratumStatus.SUBMITTED)

    def test_task_queues_what_is_not_screened(self):
        waiting = submitted_report()
        no_quote = screened_report(answers=GOOD_ANSWERS, quote="")
        no_answers = screened_report()
        screened_report(answers=GOOD_ANSWERS)
        StagedErratumFactory()

        def queued(limit=10):
            with patch("errata.tasks.screen_staged_erratum_task.delay") as mock_delay:
                with self.captureOnCommitCallbacks(execute=True):
                    screen_staged_errata_task(limit=limit)
            return [call.args[0] for call in mock_delay.call_args_list]

        self.assertCountEqual(queued(), [str(waiting.pk), str(no_quote.pk)])
        with override_settings(JEV_API_KEY="the-key"):
            self.assertCountEqual(
                queued(), [str(r.pk) for r in (waiting, no_quote, no_answers)]
            )
            self.assertEqual(len(queued(limit=1)), 1)


class ScreeningViewTest(TestCase):
    def setUp(self):
        self.user = RpcUserFactory()
        self.client.force_login(self.user)
        self.good = screened_report(answers=GOOD_ANSWERS)
        self.spam = screened_report(
            answers=SPAM_ANSWERS,
            submitter_name="Pat Private",
            submitter_email="Pat@Private.test",
            submitter_country="NZ",
        )
        self.unscreened = submitted_report()

    def url(self, name, report):
        return reverse(name, kwargs={"staged_erratum_id": report.pk})

    def test_reports_are_split_between_the_lists(self):
        response = self.client.get(reverse("errata_staged_list"))
        self.assertCountEqual(
            response.context["staged_errata"], [self.good, self.unscreened]
        )
        self.assertContains(response, "Likely Spam (1)")
        self.assertContains(response, "Not checked")
        response = self.client.get(reverse("errata_likely_spam_list"))
        self.assertCountEqual(response.context["staged_errata"], [self.spam])
        self.assertContains(response, "Jev doubts that this is meaningful")
        self.assertContains(response, "3% likely")

    def test_new_pages_need_the_rpc_role(self):
        self.client.force_login(UserFactory())
        for name in ("errata_likely_spam_list", "errata_rpc_screening_statistics"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_delete_records_the_reason(self):
        response = self.client.post(
            self.url("errata_staged_confirm_delete", self.spam),
            {"action": "delete", "reason": "duplicate"},
        )
        self.assertRedirects(response, reverse("errata_likely_spam_list"))
        decision = ScreeningDecision.objects.get()
        self.assertEqual(decision.decision, Decision.DUPLICATE)
        self.assertEqual(decision.decided_by, self.user)
        self.assertEqual(decision.decided_by_name, self.user.name)
        self.assertEqual(decision.rfc_number, self.spam.rfc_number)
        self.assertIs(decision.likely_spam, True)
        self.assertEqual(decision.jev_answers, SPAM_ANSWERS)
        self.assertEqual(decision.email_domain, "private.test")
        self.assertEqual(decision.country, "NZ")

    def test_decision_does_not_name_the_submitter_or_keep_the_text(self):
        StagedErratum.objects.filter(pk=self.spam.pk).update(notes="Very secret")
        self.client.post(
            self.url("errata_staged_confirm_delete", self.spam),
            {"action": "delete", "reason": "spam"},
        )
        kept = str(ScreeningDecision.objects.values().get()).lower()
        for text in ("pat@", "pat private", "secret", "original text"):
            self.assertNotIn(text, kept)

    def test_unknown_reason_deletes_nothing(self):
        for name, data in (
            (self.url("errata_staged_confirm_delete", self.spam), {"action": "delete"}),
            (
                reverse("errata_staged_bulk_delete"),
                {"selected": [str(self.spam.pk)]},
            ),
        ):
            self.client.post(name, data | {"reason": "accepted"})
        self.assertTrue(StagedErratum.objects.filter(pk=self.spam.pk).exists())
        self.assertFalse(ScreeningDecision.objects.exists())

    def test_bulk_delete_records_each_decision(self):
        response = self.client.get(
            reverse("errata_staged_bulk_delete"), {"screened": "likely_spam"}
        )
        self.assertCountEqual(response.context["staged_errata"], [self.spam])
        self.client.post(
            reverse("errata_staged_bulk_delete"),
            {
                "selected": [str(self.spam.pk), str(self.unscreened.pk)],
                "reason": "spam",
            },
        )
        self.assertEqual(
            sorted(
                ScreeningDecision.objects.values_list("decision", "likely_spam"),
                key=str,
            ),
            [("spam", None), ("spam", True)],
        )
        self.assertEqual(StagedErratum.objects.get(), self.good)

    @patch("errata.views.send_new_erratum_notification")
    def test_accepting_records_the_decision(self, mock_notify):
        url = reverse(
            "errata_staged_rpc_add_to_unverified",
            kwargs={"staged_erratum_id": self.good.pk, "erratum_type": "technical"},
        )
        self.client.post(url, {"action": "confirm"})
        self.assertEqual(Erratum.objects.count(), 1)
        decision = ScreeningDecision.objects.get()
        self.assertEqual(decision.decision, Decision.ACCEPTED)
        self.assertIs(decision.likely_spam, False)
        # A second click neither accepts it again nor records it again.
        self.assertEqual(self.client.post(url, {"action": "confirm"}).status_code, 404)
        self.assertEqual(ScreeningDecision.objects.count(), 1)

    def test_editing_queues_screening(self):
        with patch("errata.tasks.screen_staged_erratum_task.delay") as mock_delay:
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(
                    self.url("errata_staged_rpc_edit", self.good),
                    {
                        "submitter_name": "A",
                        "submitter_email": "a@example.com",
                        "formats": ["TXT"],
                        "section": "1",
                        "orig_text": "a",
                        "corrected_text": "b",
                        "notes": "c",
                    },
                )
        mock_delay.assert_called_once_with(str(self.good.pk))


class StatisticsTest(TestCase):
    def setUp(self):
        self.user = RpcUserFactory()
        self.rfc = RfcMetadataFactory()

    def decide(self, decision, month, **kwargs):
        report = screened_report(
            rfc_metadata=self.rfc,
            submitted_at=datetime.datetime(2026, month, 5, tzinfo=datetime.UTC),
            **kwargs,
        )
        screening.record_decision(report, decision, self.user)
        report.delete()

    def test_waiting_report_without_a_submission_time(self):
        report = submitted_report(rfc_metadata=self.rfc, submitted_at=None)
        submitted_report(rfc_metadata=self.rfc)
        self.client.force_login(self.user)
        response = self.client.get(reverse("errata_rpc_screening_statistics"))
        self.assertEqual(response.status_code, 200)
        (month,) = screening.monthly_statistics()
        self.assertEqual(month["month"].month, report.created_at.month)
        self.assertEqual(month["waiting"], 2)

    def test_statistics(self):
        self.decide("spam", 10, answers=SPAM_ANSWERS, submitter_email="a@one.test")
        self.decide("spam", 11, answers=SPAM_ANSWERS, submitter_email="A@one.test")
        self.decide("spam", 11, answers=GOOD_ANSWERS, submitter_email="b@two.test")
        self.decide("accepted", 11, answers=SPAM_ANSWERS)
        self.decide("duplicate", 11, answers=GOOD_ANSWERS)
        submitted_report(
            submitted_at=datetime.datetime(2026, 12, 1, tzinfo=datetime.UTC)
        )
        december, november, october = screening.monthly_statistics()
        self.assertEqual((december["submitted"], december["waiting"]), (1, 1))
        self.assertEqual((october["submitted"], october["spam"]), (1, 1))
        for name, count in dict(
            submitted=4,
            accepted=1,
            spam=2,
            duplicate=1,
            other=0,
            spam_flagged=1,
            spam_missed=1,
            accepted_flagged=1,
        ).items():
            self.assertEqual(november[name], count, name)

        summary = screening.spam_summary()
        self.assertEqual(summary["total"], 3)
        self.assertEqual((summary["senders"], summary["repeat_senders"]), (2, 1))
        self.assertEqual(summary["domains"], [("one.test", 2), ("two.test", 1)])
        self.assertEqual(summary["rfcs"], [(self.rfc.rfc_number, 3)])
        since = datetime.datetime(2026, 11, 1, tzinfo=datetime.UTC)
        self.assertEqual(screening.spam_summary(since)["total"], 2)

        self.client.force_login(self.user)
        response = self.client.get(reverse("errata_rpc_screening_statistics"))
        self.assertContains(response, "November 2026")
        self.assertContains(response, "one.test (2)")

    def test_page_with_no_decisions(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("errata_rpc_screening_statistics"))
        self.assertContains(response, "No reports deleted as spam.")

    def test_decisions_are_append_only(self):
        self.decide("spam", 10)
        with self.assertRaises(ValueError):
            ScreeningDecision.objects.get().save()

    def test_drafts_are_not_recorded(self):
        draft = StagedErratumFactory()
        self.assertIsNone(screening.record_decision(draft, "spam", self.user))
        self.assertFalse(ScreeningDecision.objects.exists())
