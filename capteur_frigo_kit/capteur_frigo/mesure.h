// mesure.h — la logique pure du capteur : format JSON, heure ISO, file d'attente.
// Ce fichier n'utilise rien de propre à l'Arduino : il se compile aussi sur PC pour être testé.
#pragma once

#include <math.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <time.h>

// Une mesure prise par le capteur.
struct Mesure {
  uint32_t seq;   // numéro de la mesure : +1 à chaque mesure, jamais réutilisé
  uint32_t ts;    // heure UTC de la mesure (secondes depuis 1970) ; 0 si l'horloge n'était pas réglée
  uint32_t ms;    // millis() au moment de la mesure, pour la dater après coup quand ts vaut 0
  float tempC;    // température en °C
  float humPct;   // humidité relative en %
};

// Valeur retenue sur 1 à 3 lectures : la médiane de 3 (écarte une lecture aberrante),
// la moyenne de 2, ou la seule lecture disponible.
inline float valeurCentrale(const float v[], int n) {
  if (n >= 3) {
    float bas = v[0] < v[1] ? v[0] : v[1];
    float haut = v[0] < v[1] ? v[1] : v[0];
    float m = haut < v[2] ? haut : v[2];
    return bas > m ? bas : m;
  }
  if (n == 2) return (v[0] + v[1]) / 2.0f;
  return v[0];
}

// Écrit une heure UTC au format ISO 8601, par exemple 2026-10-30T12:40:00Z.
inline void heureIso(uint32_t ts, char *buf, size_t taille) {
  time_t t = (time_t)ts;
  struct tm utc;
  gmtime_r(&t, &utc);
  strftime(buf, taille, "%Y-%m-%dT%H:%M:%SZ", &utc);
}

// Heure UTC d'une mesure. Si l'horloge n'était pas encore réglée au moment de la mesure,
// on la retrouve à partir de l'heure actuelle et du temps écoulé depuis (millis).
// maintenant = 0 signifie que l'horloge n'est toujours pas réglée : le résultat vaut alors 0.
inline uint32_t horodatage(const Mesure &m, uint32_t maintenant, uint32_t msMaintenant) {
  if (m.ts != 0) return m.ts;
  if (maintenant == 0) return 0;
  return maintenant - (msMaintenant - m.ms) / 1000;
}

// Construit le JSON d'une mesure, au format du cahier des charges (section 5) :
// {"device_id":"LAB1-FRIGO01-T1","seq":12,"ts":"2026-10-30T12:40:00Z",
//  "temperature_c":5.42,"humidity_pct":47.0,"rssi_dbm":-61,"fw":"1.0.0"}
// ts = 0 donne "ts":null ; humidité inconnue (NAN, sonde sans humidité) donne "humidity_pct":null ;
// rssiDbm = 0 omet le champ (pas de Wi-Fi).
// Retourne la longueur écrite, ou -1 si buf est trop petit ou la température invalide
// (le JSON produit est donc toujours valide).
inline int mesureVersJson(char *buf, size_t taille, const char *deviceId,
                          const Mesure &m, uint32_t ts, int rssiDbm, const char *fw) {
  if (isnan(m.tempC) || isinf(m.tempC)) return -1;
  char champTs[32] = "null";
  if (ts != 0) {
    char iso[24];
    heureIso(ts, iso, sizeof iso);
    snprintf(champTs, sizeof champTs, "\"%s\"", iso);
  }
  char champHum[16] = "null";
  if (!isnan(m.humPct) && !isinf(m.humPct)) snprintf(champHum, sizeof champHum, "%.1f", (double)m.humPct);
  char champRssi[24] = "";
  if (rssiDbm != 0) snprintf(champRssi, sizeof champRssi, ",\"rssi_dbm\":%d", rssiDbm);

  int n = snprintf(buf, taille,
                   "{\"device_id\":\"%s\",\"seq\":%lu,\"ts\":%s,"
                   "\"temperature_c\":%.2f,\"humidity_pct\":%s%s,\"fw\":\"%s\"}",
                   deviceId, (unsigned long)m.seq, champTs,
                   (double)m.tempC, champHum, champRssi, fw);
  return (n < 0 || (size_t)n >= taille) ? -1 : n;
}

// File d'attente des mesures pas encore reçues par le serveur (tampon circulaire).
// Les plus anciennes partent en premier, pour que le serveur les reçoive dans l'ordre.
template <int N>
class FileMesures {
 public:
  // Ajoute une mesure à la fin. Si la file est pleine, la plus ancienne est perdue
  // pour faire de la place : la fonction retourne alors false.
  bool ajouter(const Mesure &m) {
    bool sansPerte = true;
    if (nb_ == N) {
      tete_ = (tete_ + 1) % N;
      nb_--;
      perdues_++;
      sansPerte = false;
    }
    tab_[(tete_ + nb_) % N] = m;
    nb_++;
    return sansPerte;
  }
  bool vide() const { return nb_ == 0; }
  int taille() const { return nb_; }
  uint32_t perdues() const { return perdues_; }
  const Mesure &premiere() const { return tab_[tete_]; }
  void retirerPremiere() {
    if (nb_ == 0) return;
    tete_ = (tete_ + 1) % N;
    nb_--;
  }

 private:
  Mesure tab_[N];
  int tete_ = 0;
  int nb_ = 0;
  uint32_t perdues_ = 0;
};
