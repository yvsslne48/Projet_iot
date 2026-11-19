import logging

import telebot
from django.conf import settings
from django.core.mail import send_mail
from rest_framework import generics
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .models import Dht11
from .serializers import DHT11serialize

logger = logging.getLogger(__name__)


@api_view(['GET'])
def Dlist(request):
    all_data = Dht11.objects.all()
    data = DHT11serialize(all_data, many=True).data
    return Response({'data': data})


class Dhtviews(generics.CreateAPIView):

    queryset = Dht11.objects.all()
    serializer_class = DHT11serialize

    def perform_create(self, serializer):
        data = serializer.save()          # enregistre la mesure reçue
        temperature = data.temp           # dans ce projet, le champ du modèle s'appelle « temp »
        if temperature is not None and temperature > settings.SEUIL_ALERTE:
            message = f"Alerte ! Temperature = {temperature} °C"
            envoyer_email(message)
            envoyer_telegram(message)


def envoyer_email(message):
    """Envoie l'alerte par Gmail. Une erreur est notée dans la console sans bloquer Telegram."""
    try:
        send_mail(
            subject="Alerte Temperature",
            message=message,
            from_email=settings.EMAIL_EXPEDITEUR,
            recipient_list=settings.ALERTE_DESTINATAIRES,
            fail_silently=False,
        )
        logger.warning("Alerte envoyée par e-mail à %s", ", ".join(settings.ALERTE_DESTINATAIRES))
    except Exception as erreur:
        logger.error("Échec de l'envoi Gmail : %s", erreur)


def envoyer_telegram(message):
    """Envoie l'alerte sur Telegram. Une erreur est notée dans la console sans bloquer la mesure."""
    if not settings.TELEGRAM_TOKEN or not settings.TELEGRAM_CHAT_ID:
        logger.error("Telegram non configuré : remplissez TELEGRAM_TOKEN et TELEGRAM_CHAT_ID dans .env")
        return
    try:
        bot = telebot.TeleBot(settings.TELEGRAM_TOKEN)
        bot.send_message(settings.TELEGRAM_CHAT_ID, message)
        logger.warning("Alerte envoyée sur Telegram")
    except Exception as erreur:
        logger.error("Échec de l'envoi Telegram : %s", erreur)
