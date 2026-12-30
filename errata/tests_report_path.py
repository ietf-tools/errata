# Copyright The IETF Trust 2026, All Rights Reserved

from django.test import TestCase
from django.urls import reverse

from errata.factories import ErratumFactory, RfcMetadataFactory
from errata.models import StagedErratum


class PathToNewReportTest(TestCase):
    """Getting from a search or an erratum to the form for a new report"""

    def setUp(self):
        self.rfc = RfcMetadataFactory(rfc_number=9000)
        self.generic_url = reverse("errata_new_entry_instructions")
        self.review_url = self.review_url_for(9000)

    def review_url_for(self, rfc_number):
        return reverse("errata_new_review_existing", kwargs={"rfc_number": rfc_number})

    def assertReportButtonGoesTo(self, response, url):
        self.assertContains(
            response,
            f'<a href="{url}" class="btn btn-primary">Report New Erratum</a>',
            count=1,
        )

    def test_search_for_an_rfc_leads_to_its_review_page(self):
        for has_errata in (False, True):
            if has_errata:
                ErratumFactory(rfc_metadata=self.rfc)
            for presentation in ("table", "records"):
                with self.subTest(has_errata=has_errata, presentation=presentation):
                    response = self.client.get(
                        reverse("errata_search"),
                        {"rfc_number": 9000, "presentation": presentation},
                    )
                    self.assertReportButtonGoesTo(response, self.review_url)

    def test_other_searches_lead_to_the_instructions(self):
        ErratumFactory(rfc_metadata=self.rfc)
        for params in (
            {"status": "reported"},
            {"rfc_number": 999999},
            {"rfc_number": 0},
            {"rfc_number": -1},
            {"rfc_number": 10**30},
        ):
            with self.subTest(params=params):
                response = self.client.get(reverse("errata_search"), params)
                self.assertReportButtonGoesTo(response, self.generic_url)

    def test_invalid_search_has_no_report_button(self):
        response = self.client.get(
            reverse("errata_search"), {"rfc_number": 9000, "date": "bad"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Report New Erratum")

    def test_erratum_page_leads_to_the_review_page_of_its_rfc(self):
        erratum = ErratumFactory(rfc_metadata=self.rfc)
        response = self.client.get(reverse("errata_detail", kwargs={"pk": erratum.pk}))
        self.assertReportButtonGoesTo(response, self.review_url)

    def test_rfc_without_errata_needs_no_confirmation(self):
        response = self.client.get(self.review_url)
        self.assertContains(response, "No errata are listed for RFC9000.")
        self.assertNotContains(response, 'name="confirm"')
        self.assertNotContains(response, "an existing erratum")
        # Only submitting the form starts a report
        self.assertFalse(StagedErratum.objects.exists())
        response = self.client.post(self.review_url)
        staged = StagedErratum.objects.get()
        self.assertEqual(staged.rfc_number, 9000)
        self.assertRedirects(
            response,
            reverse("errata_new_edit", kwargs={"staged_erratum_id": staged.pk}),
        )

    def test_rfc_with_errata_needs_confirmation(self):
        # Also what happens if one was added after the page was shown without any
        erratum = ErratumFactory(rfc_metadata=self.rfc)
        response = self.client.get(self.review_url)
        self.assertContains(response, 'name="confirm"')
        self.assertContains(response, "To report an error in an existing erratum")
        response = self.client.post(self.review_url)
        self.assertContains(response, 'name="confirm"')
        self.assertContains(response, "This field is required.")
        self.assertContains(response, erratum.orig_text)
        self.assertFalse(StagedErratum.objects.exists())
        self.client.post(self.review_url, {"confirm": "on"})
        self.assertEqual(StagedErratum.objects.count(), 1)

    def test_unknown_rfc_cannot_be_reported_on(self):
        response = self.client.post(self.review_url_for(999999))
        self.assertContains(response, "has not been published")
        self.assertFalse(StagedErratum.objects.exists())

    def test_generated_html_note_is_only_for_rfcs_before_v3(self):
        for rfc_number, shown in ((8649, True), (8650, False)):
            with self.subTest(rfc_number=rfc_number):
                RfcMetadataFactory(rfc_number=rfc_number)
                response = self.client.get(self.review_url_for(rfc_number))
                self.assertEqual("rfc2html" in response.text, shown)
