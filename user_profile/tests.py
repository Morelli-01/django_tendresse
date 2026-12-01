from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse

from core.models import Recipient, Slip

from .models import PriceList, PriceListItem, SlipEmailAddress


class PriceListItemEditorTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="tester",
            password="secret123",
        )
        self.client.force_login(self.user)
        self.price_list = PriceList.objects.create(name="Maglieria AI")
        self.item = PriceListItem.objects.create(
            price_list=self.price_list,
            sku="ART-001",
            name="Cardigan",
        )

    def test_item_edit_page_contains_pdf_preview_tab(self):
        response = self.client.get(
            reverse(
                "price_list_item_edit",
                kwargs={"pk": self.price_list.pk, "item_pk": self.item.pk},
            ),
            {"tab": "pdf"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-tab-key="pdf"')
        self.assertContains(response, 'id="pdf-pane"')
        self.assertContains(response, 'js-item-editor-pdf-preview')
        self.assertContains(
            response,
            reverse(
                "price_list_item_pdf",
                kwargs={"pk": self.price_list.pk, "item_pk": self.item.pk},
            ),
        )

    def test_item_pdf_view_returns_inline_pdf(self):
        response = self.client.get(
            reverse(
                "price_list_item_pdf",
                kwargs={"pk": self.price_list.pk, "item_pk": self.item.pk},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response["Content-Disposition"].startswith("inline;"))
        self.assertEqual(response["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual(response.content[:4], b"%PDF")


@override_settings(
    SLIP_EMAIL_HOST_USER="services@example.com",
    SLIP_EMAIL_HOST_PASSWORD="secret",
    SLIP_EMAIL_ENABLED=True,
)
class SendSlipEmailTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="tester", password="secret123")
        self.client.force_login(self.user)
        recipient = Recipient.objects.create(
            company_name="Cliente Srl",
            address_line1="Via Roma 1",
            city="Carpi",
            postal_code="41012",
            email="cliente@example.com",
        )
        self.slip = Slip.objects.create(
            slip_number=7,
            slip_year=2026,
            date=date(2026, 12, 1),
            recipient=recipient,
            created_by=self.user,
        )
        self.url = reverse("send_slip_email", kwargs={"pk": self.slip.pk})

    def test_dashboard_shows_button_prefilled_with_recipient_email(self):
        response = self.client.get(reverse("dashboard"))

        self.assertContains(response, "js-send-slip-email")
        self.assertContains(response, f'data-send-url="{self.url}"')
        self.assertContains(response, f'data-recipient-id="{self.slip.recipient_id}"')
        self.assertEqual(
            response.context["slip_email_suggestions"],
            {"by_recipient": {self.slip.recipient_id: ["cliente@example.com"]}, "all": ["cliente@example.com"]},
        )

    @override_settings(SLIP_EMAIL_ENABLED=False)
    def test_feature_is_absent_when_not_configured(self):
        response = self.client.get(reverse("dashboard"))
        self.assertNotContains(response, "data-send-url")
        self.assertNotContains(response, 'id="sendSlipEmailModal"')

        self.assertEqual(self.client.post(self.url, {"email": "a@example.com"}).status_code, 404)
        self.assertEqual(len(mail.outbox), 0)

    @patch("user_profile.views.generate_slip_pdf", return_value=b"%PDF-1.4 fake")
    def test_sends_italian_email_with_pdf_attached(self, _generate):
        response = self.client.post(self.url, {"email": " altro@example.com "}, follow=True)

        self.assertRedirects(response, reverse("dashboard"))
        self.assertContains(response, "Bolla 7-2026 inviata a altro@example.com.")
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["altro@example.com"])
        self.assertEqual(message.from_email, "Tendresse <services@example.com>")
        self.assertEqual(message.subject, "Tendresse - Bolla di consegna n. 7/2026 del 01/12/2026")
        self.assertIn("in allegato trova la bolla di consegna n. 7/2026", message.body)
        self.assertEqual(
            message.attachments, [("Bolla_7-2026.pdf", b"%PDF-1.4 fake", "application/pdf")]
        )

    @patch("user_profile.views.generate_slip_pdf", return_value=b"%PDF-1.4 fake")
    def test_sent_addresses_are_remembered_and_suggested_most_recent_first(self, _generate):
        other = Recipient.objects.create(
            company_name="Altro Spa", address_line1="Via Po 2", city="Modena", postal_code="41121"
        )
        other_slip = Slip.objects.create(
            slip_number=8, slip_year=2026, date=date(2026, 12, 1), recipient=other, created_by=self.user
        )

        self.client.post(self.url, {"email": "Magazzino@Example.com"})
        self.client.post(self.url, {"email": "magazzino@example.com"})
        self.client.post(reverse("send_slip_email", kwargs={"pk": other_slip.pk}), {"email": "info@altro.example"})

        remembered = SlipEmailAddress.objects.get(recipient=self.slip.recipient)
        self.assertEqual((remembered.email, remembered.times_used), ("magazzino@example.com", 2))
        # A recipient that already has an address keeps it; one without gets the address used
        self.slip.recipient.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(self.slip.recipient.email, "cliente@example.com")
        self.assertEqual(other.email, "info@altro.example")

        suggestions = self.client.get(reverse("dashboard")).context["slip_email_suggestions"]
        self.assertEqual(
            suggestions["by_recipient"],
            {
                self.slip.recipient_id: ["magazzino@example.com", "cliente@example.com"],
                other.pk: ["info@altro.example"],
            },
        )
        self.assertEqual(
            suggestions["all"], ["cliente@example.com", "info@altro.example", "magazzino@example.com"]
        )

    @patch("user_profile.views.generate_slip_pdf", return_value=b"%PDF-1.4 fake")
    def test_failed_send_remembers_nothing(self, _generate):
        with patch("user_profile.views.EmailMessage.send", side_effect=OSError("smtp down")):
            response = self.client.post(self.url, {"email": "altro@example.com"}, follow=True)

        self.assertContains(response, "Errore nell&#x27;invio della bolla 7-2026")
        self.assertFalse(SlipEmailAddress.objects.exists())

    @patch("user_profile.views.generate_slip_pdf", return_value=b"%PDF-1.4 fake")
    def test_invalid_address_sends_nothing(self, generate):
        response = self.client.post(self.url, {"email": "non-una-mail"}, follow=True)

        self.assertContains(response, "Indirizzo email non valido")
        generate.assert_not_called()
        self.assertEqual(len(mail.outbox), 0)

    @patch("user_profile.views.generate_slip_pdf", return_value=None)
    def test_pdf_failure_sends_nothing(self, _generate):
        response = self.client.post(self.url, {"email": "altro@example.com"}, follow=True)

        self.assertContains(response, "Impossibile generare il PDF")
        self.assertEqual(len(mail.outbox), 0)

    def test_get_is_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
