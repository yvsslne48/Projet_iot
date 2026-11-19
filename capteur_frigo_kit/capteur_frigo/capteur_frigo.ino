/*
  capteur_frigo.ino — capteur de température du réfrigérateur à réactifs (kit de test)

  Carte   : NodeMCU 1.0 (ESP-12E, ESP8266)
  Capteur : module DHT11 — DATA sur D5, VCC sur 3V3, GND sur GND

  Ce que fait le programme :
  - toutes les 20 min (30 s en mode test), il lit la température et l'humidité ;
  - il met la mesure en JSON, au format du cahier des charges (section 5) ;
  - il l'envoie au serveur en HTTP ou HTTPS (POST /api/v1/mesures, réponse 201 attendue) ;
  - si l'envoi échoue, la mesure attend en mémoire et repart plus tard avec son heure d'origine ;
  - la dernière mesure se lit aussi dans un navigateur : http://<IP du capteur>/mesure et /etat.

  Les réglages (Wi-Fi, serveur, mode test) sont dans l'onglet config.h.
  Bibliothèque à installer : « DHT sensor library » d'Adafruit (avec « Adafruit Unified Sensor »).
*/

#include <ESP8266WiFi.h>
#include <ESP8266HTTPClient.h>
#include <WiFiClientSecureBearSSL.h>
#include <ESP8266WebServer.h>
#include <ESP8266mDNS.h>
#include <LittleFS.h>
#include <DHT.h>
#include <time.h>
#include <memory>

#include "config.h"
#include "certificat.h"
#include "mesure.h"

#define VERSION_FW "1.0.0"

#if MODE_TEST
const uint32_t INTERVALLE_MESURE_S = 30;       // mode test : une mesure toutes les 30 s
#else
const uint32_t INTERVALLE_MESURE_S = 20 * 60;  // mode normal : une mesure toutes les 20 min
#endif
const uint32_t REESSAI_LECTURE_S = 30;         // lecture ratée : nouvel essai 30 s plus tard
const uint32_t REESSAI_ENVOI_S = 60;           // envoi raté : nouvel essai 60 s plus tard
const uint32_t RECONNEXION_WIFI_S = 5 * 60;    // Wi-Fi perdu : relancer la connexion toutes les 5 min
const int ENVOIS_PAR_TOUR = 10;                // rattrapage par paquets, pour rester réactif
const time_t HEURE_MINIMALE = 1700000000;      // avant novembre 2023 : horloge pas encore réglée
const int TAILLE_FILE = 216;                   // 216 mesures = 72 h à 20 min

DHT dht(BROCHE_DHT, TYPE_DHT);
ESP8266WebServer serveurWeb(80);
FileMesures<TAILLE_FILE> fileAttente;
BearSSL::X509List *racines = nullptr;          // chargées au premier envoi HTTPS

// État du capteur
uint32_t dernierSeq = 0;          // dernier numéro de mesure attribué (gardé en mémoire flash)
bool flashOk = false;
bool mdnsOk = false;
Mesure derniereMesure;
bool aUneMesure = false;
uint32_t derniereMesureMs = 0;
uint32_t attenteMesureMs = 0;     // 0 : la première mesure est prise tout de suite
bool envoiEnPause = false;
uint32_t debutPauseMs = 0;
uint32_t derniereTentativeWifiMs = 0;
int dernierCodeEnvoi = 0;
uint32_t dernierSeqEnvoye = 0;
uint32_t erreursCapteur = 0;

// ---------- Outils ----------

bool heureValide() { return time(nullptr) > HEURE_MINIMALE; }

// Heure UTC actuelle en secondes, ou 0 si l'horloge n'est pas encore réglée par Internet.
uint32_t heureActuelle() { return heureValide() ? (uint32_t)time(nullptr) : 0; }

void clignoter(int fois) {
  for (int i = 0; i < fois; i++) {
    digitalWrite(LED_BUILTIN, LOW);  // la petite LED bleue de la carte s'allume au niveau bas
    delay(60);
    digitalWrite(LED_BUILTIN, HIGH);
    delay(140);
  }
}

// ---------- Numérotation des mesures ----------

void chargerSeq() {
  flashOk = LittleFS.begin();
  if (!flashOk) {
    Serial.println(F("[SEQ] Mémoire flash indisponible : la numérotation repartira de 1 à chaque démarrage."));
    return;
  }
  File f = LittleFS.open("/seq.txt", "r");
  if (f) {
    dernierSeq = (uint32_t)f.readStringUntil('\n').toInt();
    f.close();
  }
  Serial.printf("[SEQ] Dernière mesure numérotée : %lu\n", (unsigned long)dernierSeq);
}

// Donne le numéro suivant et l'enregistre AVANT de l'utiliser :
// après une coupure de courant, un numéro n'est jamais réutilisé.
uint32_t nouveauSeq() {
  dernierSeq++;
  if (flashOk) {
    File f = LittleFS.open("/seq.txt", "w");
    if (f) {
      f.println((unsigned long)dernierSeq);
      f.close();
    }
  }
  return dernierSeq;
}

// ---------- Lecture du capteur ----------

// Lit le DHT11 jusqu'à 5 fois (il accepte une lecture toutes les 2 s au plus) et garde
// la valeur centrale de 3 lectures valides. Retourne false si aucune lecture n'a marché.
bool lireCapteur(float &tempC, float &humPct) {
  float t[3], h[3];
  int n = 0;
  for (int essai = 0; essai < 5 && n < 3; essai++) {
    if (essai > 0) delay(2100);
    float tt = dht.readTemperature();
    float hh = dht.readHumidity();
    if (isnan(tt) || isnan(hh) || tt < -40 || tt > 80 || hh < 0 || hh > 100) continue;
    t[n] = tt;
    h[n] = hh;
    n++;
  }
  if (n == 0) return false;
  tempC = valeurCentrale(t, n);
  humPct = valeurCentrale(h, n);
  return true;
}

bool prendreMesure() {
  float t, h;
  if (!lireCapteur(t, h)) {
    erreursCapteur++;
    Serial.println(F("[CAPTEUR] Lecture impossible. Vérifiez les fils : DATA sur D5, VCC sur 3V3, GND sur GND."));
    clignoter(3);
    return false;
  }
  Mesure m;
  m.seq = nouveauSeq();
  m.ts = heureActuelle();
  m.ms = millis();
  m.tempC = t;
  m.humPct = h;
  derniereMesure = m;
  aUneMesure = true;
  if (!fileAttente.ajouter(m)) {
    Serial.println(F("[FILE] File pleine : la plus ancienne mesure non envoyée a été perdue."));
  }
  Serial.printf("[MESURE] n°%lu : %.2f °C, %.0f %% d'humidité (en attente d'envoi : %d)\n",
                (unsigned long)m.seq, t, h, fileAttente.taille());
  return true;
}

// ---------- Envoi au serveur ----------

bool estHttps() { return strncmp(SERVEUR_URL, "https://", 8) == 0; }

// Envoie une mesure. Retourne le code HTTP (201 attendu) ou un code d'erreur négatif.
int envoyerUne(const Mesure &m) {
  char json[256];
  uint32_t ts = horodatage(m, heureActuelle(), millis());
  if (mesureVersJson(json, sizeof json, DEVICE_ID, m, ts, WiFi.RSSI(), VERSION_FW) < 0) return -100;
  Serial.printf("[ENVOI] %s\n", json);

  std::unique_ptr<WiFiClient> client;
  BearSSL::WiFiClientSecure *securise = nullptr;
  if (estHttps()) {
    securise = new BearSSL::WiFiClientSecure();
#if VERIFIER_CERTIFICAT
    if (racines == nullptr) racines = new BearSSL::X509List(CERTIFICATS_RACINES);
    securise->setTrustAnchors(racines);
    securise->setX509Time(time(nullptr));  // les dates du certificat sont vérifiées avec l'heure NTP
#else
    securise->setInsecure();
#endif
    client.reset(securise);
  } else {
    client.reset(new WiFiClient());
  }

  HTTPClient http;
  http.setTimeout(10000);
  if (!http.begin(*client, SERVEUR_URL)) return -101;
  http.addHeader("Content-Type", "application/json");
  http.addHeader("Authorization", "Bearer " JETON_CAPTEUR);
  int code = http.POST((uint8_t *)json, strlen(json));
  if (code > 0 && !(code >= 200 && code < 300) && code != 409) {
    Serial.printf("[ENVOI] Réponse du serveur : %s\n", http.getString().c_str());
  }
  if (code < 0 && securise != nullptr) {
    char erreur[96];
    if (securise->getLastSSLError(erreur, sizeof erreur) != 0) {
      Serial.printf("[ENVOI] Erreur HTTPS : %s (voir certificat.h)\n", erreur);
    }
  }
  http.end();
  return code;
}

void afficherEchec(int code) {
  if (code == 401 || code == 403) {
    Serial.println(F("[ENVOI] Jeton refusé : JETON_CAPTEUR (config.h) doit être identique à celui du serveur."));
  } else if (code == -101) {
    Serial.println(F("[ENVOI] SERVEUR_URL invalide : elle doit commencer par http:// ou https://"));
  } else if (code < 0) {
    Serial.printf("[ENVOI] Échec : %s. Le serveur est-il lancé, et SERVEUR_URL est-elle juste ?\n",
                  HTTPClient::errorToString(code).c_str());
  } else {
    Serial.printf("[ENVOI] Échec : code HTTP %d.\n", code);
  }
  Serial.printf("[ENVOI] Nouvel essai dans %lu s (%d mesure(s) en attente).\n",
                (unsigned long)REESSAI_ENVOI_S, fileAttente.taille());
}

// Envoie les mesures en attente, de la plus ancienne à la plus récente.
void envoyerFile() {
  if (fileAttente.vide() || WiFi.status() != WL_CONNECTED || !heureValide()) return;
  if (envoiEnPause && millis() - debutPauseMs < REESSAI_ENVOI_S * 1000UL) return;
  envoiEnPause = false;

  for (int i = 0; i < ENVOIS_PAR_TOUR && !fileAttente.vide(); i++) {
    const Mesure &m = fileAttente.premiere();
    int code = envoyerUne(m);
    dernierCodeEnvoi = code;
    // 2xx = enregistrée ; 409 = déjà reçue. Dans les deux cas, le serveur a la mesure.
    if ((code >= 200 && code < 300) || code == 409) {
      Serial.printf("[ENVOI] Mesure n°%lu reçue par le serveur (code %d).\n", (unsigned long)m.seq, code);
      dernierSeqEnvoye = m.seq;
      fileAttente.retirerPremiere();
      clignoter(1);
    } else if (code == -100) {
      // Mesure impossible à mettre en JSON : la retirer, sinon elle bloquerait toutes les suivantes.
      Serial.printf("[ENVOI] Mesure n°%lu invalide, retirée de la file.\n", (unsigned long)m.seq);
      fileAttente.retirerPremiere();
    } else {
      afficherEchec(code);
      envoiEnPause = true;
      debutPauseMs = millis();
      return;
    }
  }
}

// ---------- Wi-Fi et heure ----------

void gererWifi() {
  static bool etaitConnecte = false;
  bool connecte = WiFi.status() == WL_CONNECTED;

  if (connecte && !etaitConnecte) {
    Serial.printf("[WIFI] Connecté (signal %d dBm). Dernière mesure en JSON : http://%s/mesure\n",
                  WiFi.RSSI(), WiFi.localIP().toString().c_str());
    if (!mdnsOk && MDNS.begin(NOM_HOTE)) {
      mdnsOk = true;
      MDNS.addService("http", "tcp", 80);
      Serial.printf("[WIFI] Aussi joignable par son nom : http://%s.local/mesure\n", NOM_HOTE);
    }
    envoiEnPause = false;  // la connexion revient : envoyer tout de suite ce qui attend
  } else if (!connecte && etaitConnecte) {
    Serial.println(F("[WIFI] Connexion perdue. Les mesures sont gardées en mémoire."));
    derniereTentativeWifiMs = millis();
  } else if (!connecte && millis() - derniereTentativeWifiMs >= RECONNEXION_WIFI_S * 1000UL) {
    derniereTentativeWifiMs = millis();
    Serial.println(F("[WIFI] Nouvelle tentative de connexion..."));
    WiFi.begin(WIFI_SSID, WIFI_MOT_DE_PASSE);
  }
  etaitConnecte = connecte;
}

void signalerHeure() {
  static bool annoncee = false;
  if (annoncee || !heureValide()) return;
  annoncee = true;
  char iso[24];
  heureIso((uint32_t)time(nullptr), iso, sizeof iso);
  Serial.printf("[HEURE] Horloge réglée par Internet : %s (UTC)\n", iso);
}

// ---------- Pages web du capteur (lecture en JSON depuis un navigateur) ----------

void entetesJson() {
  serveurWeb.sendHeader("Access-Control-Allow-Origin", "*");
  serveurWeb.sendHeader("Cache-Control", "no-store");
}

void pageAccueil() {
  serveurWeb.send(200, "text/plain; charset=utf-8",
                  "Capteur " DEVICE_ID " (firmware " VERSION_FW ")\n"
                  "/mesure : dernière mesure en JSON\n"
                  "/etat   : état du capteur en JSON\n");
}

void pageMesure() {
  entetesJson();
  if (!aUneMesure) {
    serveurWeb.send(503, "application/json", "{\"erreur\":\"pas encore de mesure\"}");
    return;
  }
  char json[256];
  int rssi = WiFi.status() == WL_CONNECTED ? WiFi.RSSI() : 0;
  if (mesureVersJson(json, sizeof json, DEVICE_ID, derniereMesure,
                     horodatage(derniereMesure, heureActuelle(), millis()), rssi, VERSION_FW) < 0) {
    serveurWeb.send(500, "application/json", "{\"erreur\":\"mesure invalide\"}");
    return;
  }
  serveurWeb.send(200, "application/json", json);
}

void pageEtat() {
  entetesJson();
  char champHeure[32] = "null";
  if (heureValide()) {
    char iso[24];
    heureIso((uint32_t)time(nullptr), iso, sizeof iso);
    snprintf(champHeure, sizeof champHeure, "\"%s\"", iso);
  }
  bool connecte = WiFi.status() == WL_CONNECTED;
  char json[512];
  snprintf(json, sizeof json,
           "{\"device_id\":\"%s\",\"fw\":\"%s\",\"mode_test\":%s,\"intervalle_s\":%lu,"
           "\"uptime_s\":%lu,\"wifi_connecte\":%s,\"ip\":\"%s\",\"rssi_dbm\":%d,"
           "\"heure_utc\":%s,\"en_attente\":%d,\"perdues\":%lu,\"dernier_seq\":%lu,"
           "\"dernier_seq_envoye\":%lu,\"dernier_code_envoi\":%d,\"erreurs_capteur\":%lu}",
           DEVICE_ID, VERSION_FW, MODE_TEST ? "true" : "false", (unsigned long)INTERVALLE_MESURE_S,
           (unsigned long)(micros64() / 1000000ULL), connecte ? "true" : "false",
           WiFi.localIP().toString().c_str(), connecte ? (int)WiFi.RSSI() : 0,
           champHeure, fileAttente.taille(), (unsigned long)fileAttente.perdues(),
           (unsigned long)dernierSeq, (unsigned long)dernierSeqEnvoye, dernierCodeEnvoi,
           (unsigned long)erreursCapteur);
  serveurWeb.send(200, "application/json", json);
}

// ---------- Démarrage et boucle ----------

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println();
  Serial.println(F("=== Capteur frigo, firmware " VERSION_FW " ==="));
  Serial.printf("Identifiant : %s\nServeur     : %s\nMesure      : toutes les %lu s\n",
                DEVICE_ID, SERVEUR_URL, (unsigned long)INTERVALLE_MESURE_S);
  if (MODE_TEST) {
    Serial.println(F("!!! MODE TEST : mettre MODE_TEST à 0 dans config.h avant d'installer le capteur."));
  }
  if (strcmp(WIFI_SSID, "NOM_DU_WIFI") == 0) {
    Serial.println(F("!!! Renseignez WIFI_SSID et WIFI_MOT_DE_PASSE dans config.h, puis téléversez à nouveau."));
  }

  pinMode(LED_BUILTIN, OUTPUT);
  digitalWrite(LED_BUILTIN, HIGH);
  dht.begin();
  chargerSeq();

  WiFi.persistent(false);  // n'écrit pas le mot de passe dans la flash à chaque démarrage
  WiFi.mode(WIFI_STA);
  WiFi.hostname(NOM_HOTE);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_MOT_DE_PASSE);
  configTime(0, 0, "pool.ntp.org", "time.google.com", "time.cloudflare.com");  // heure UTC

  Serial.printf("[WIFI] Connexion à « %s »", WIFI_SSID);
  uint32_t debut = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - debut < 20000) {
    delay(500);
    Serial.print('.');
  }
  Serial.println();
  if (WiFi.status() == WL_CONNECTED) {
    debut = millis();
    while (!heureValide() && millis() - debut < 10000) delay(200);  // attendre l'heure NTP
  } else {
    Serial.println(F("[WIFI] Pas encore connecté : les mesures sont gardées en mémoire en attendant."));
  }
  derniereTentativeWifiMs = millis();

  serveurWeb.on("/", pageAccueil);
  serveurWeb.on("/mesure", pageMesure);
  serveurWeb.on("/etat", pageEtat);
  serveurWeb.onNotFound([]() { serveurWeb.send(404, "text/plain", "Page inconnue : essayez /mesure ou /etat"); });
  serveurWeb.begin();

  delay(1000);  // le DHT11 demande au moins 1 s après la mise sous tension
}

void loop() {
  serveurWeb.handleClient();
  if (mdnsOk) MDNS.update();
  gererWifi();
  signalerHeure();

  if (millis() - derniereMesureMs >= attenteMesureMs) {
    derniereMesureMs = millis();
    bool ok = prendreMesure();
    attenteMesureMs = (ok ? INTERVALLE_MESURE_S : REESSAI_LECTURE_S) * 1000UL;
  }

  envoyerFile();
}
