"""Vérification du TP : 20 °C et 25 °C → rien ; 30 °C → un e-mail et un message Telegram."""
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings

from .models import Dht11

REGLAGES_TEST = dict(
    MAILERS={'default': {'BACKEND': 'django.core.mail.backends.locmem.EmailBackend'}},
    GMAIL_ADRESSE='labo@gmail.com',
    EMAIL_EXPEDITEUR='labo@gmail.com',
    ALERTE_DESTINATAIRES=['destinataire@gmail.com'],
    TELEGRAM_TOKEN='123:token-de-test',
    TELEGRAM_CHAT_ID='999',
)


@override_settings(**REGLAGES_TEST)
class AlertesTemperature(TestCase):

    def envoyer(self, temp):
        with mock.patch('DHT.api.telebot.TeleBot') as TeleBot:
            reponse = self.client.post('/api/post', {'temp': temp, 'hum': 50}, content_type='application/json')
        self.assertEqual(reponse.status_code, 201)
        return TeleBot

    def test_20_degres_aucune_alerte(self):
        TeleBot = self.envoyer(20)
        self.assertEqual(len(mail.outbox), 0)
        TeleBot.assert_not_called()

    def test_25_degres_aucune_alerte(self):
        TeleBot = self.envoyer(25)
        self.assertEqual(len(mail.outbox), 0)
        TeleBot.assert_not_called()

    def test_30_degres_email_et_telegram(self):
        TeleBot = self.envoyer(30)
        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.subject, 'Alerte Temperature')
        self.assertEqual(email.to, ['destinataire@gmail.com'])
        self.assertIn('30', email.body)
        TeleBot.assert_called_once_with('123:token-de-test')
        TeleBot.return_value.send_message.assert_called_once_with('999', 'Alerte ! Temperature = 30.0 °C')

    def test_chaque_mesure_au_dessus_de_25_envoie_une_nouvelle_alerte(self):
        self.envoyer(30)
        self.envoyer(31)
        self.assertEqual(len(mail.outbox), 2)

    def test_la_mesure_est_enregistree_meme_si_gmail_echoue(self):
        with mock.patch('DHT.api.send_mail', side_effect=OSError('SMTP injoignable')):
            TeleBot = self.envoyer(30)
        self.assertEqual(Dht11.objects.count(), 1)
        TeleBot.return_value.send_message.assert_called_once()  # Telegram part quand même
