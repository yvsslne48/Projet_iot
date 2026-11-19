from rest_framework import serializers
from .models import Dht11

# Le capteur ESP8266 (capteur_frigo_kit) envoie {"temperature_c": 24.1, "humidity_pct": 54.0, ...} ;
# le TP envoie {"temp": 24.1, "hum": 54.0}. Les deux formats sont acceptés.
NOMS_DU_CAPTEUR = {'temperature_c': 'temp', 'humidity_pct': 'hum'}


class DHT11serialize(serializers.ModelSerializer):
    class Meta:
        model = Dht11
        fields = '__all__'
        # Sans température, la mesure est refusée (400) au lieu d'être enregistrée vide.
        extra_kwargs = {'temp': {'required': True, 'allow_null': False}}

    def to_internal_value(self, data):
        if hasattr(data, 'items'):
            donnees = dict(data.items())
            for nom_capteur, nom_tp in NOMS_DU_CAPTEUR.items():
                if nom_capteur in donnees and nom_tp not in donnees:
                    donnees[nom_tp] = donnees[nom_capteur]
            data = donnees
        return super().to_internal_value(data)
