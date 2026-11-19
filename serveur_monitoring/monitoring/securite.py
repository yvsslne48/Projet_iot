"""Mots de passe, jetons de session, jetons de capteur, liens d'ACK signés, contrôle des droits."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from .modeles import SessionUtilisateur, Sonde, Utilisateur
from .temps import maintenant

DUREE_SESSION = timedelta(hours=12)
DUREE_LIEN_ACK = timedelta(days=7)


def _b64(octets: bytes) -> str:
    return base64.urlsafe_b64encode(octets).rstrip(b"=").decode("ascii")


def _de_b64(texte: str) -> bytes:
    return base64.urlsafe_b64decode(texte + "=" * (-len(texte) % 4))


# ---------- Mots de passe (scrypt, dans la bibliothèque standard) ----------

def hacher_mot_de_passe(mot_de_passe: str) -> str:
    sel = secrets.token_bytes(16)
    empreinte = hashlib.scrypt(mot_de_passe.encode("utf-8"), salt=sel, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${_b64(sel)}${_b64(empreinte)}"


def verifier_mot_de_passe(mot_de_passe: str, stocke: str) -> bool:
    try:
        methode, sel, empreinte = stocke.split("$")
        if methode != "scrypt":
            return False
        calcule = hashlib.scrypt(mot_de_passe.encode("utf-8"), salt=_de_b64(sel), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(calcule, _de_b64(empreinte))
    except (ValueError, TypeError):
        return False


# ---------- Jetons aléatoires (sessions, capteurs) : seule leur empreinte est stockée ----------

def nouveau_jeton() -> str:
    return secrets.token_urlsafe(32)


def empreinte_jeton(jeton: str) -> str:
    return hashlib.sha256(jeton.encode("utf-8")).hexdigest()


# ---------- Liens d'ACK signés (notifications ntfy et e-mail) ----------

def creer_jeton_ack(cle: bytes, excursion_id: int, utilisateur_id: int, expire: datetime) -> str:
    epoch = int(expire.replace(tzinfo=timezone.utc).timestamp())  # expire est en UTC sans fuseau
    charge = f"{excursion_id}:{utilisateur_id}:{epoch}".encode("ascii")
    signature = hmac.new(cle, charge, hashlib.sha256).digest()[:16]
    return f"{_b64(charge)}.{_b64(signature)}"


def lire_jeton_ack(cle: bytes, jeton: str, quand: datetime) -> tuple[int, int] | None:
    """Retourne (excursion_id, utilisateur_id) si le lien est authentique et pas expiré, sinon None."""
    try:
        partie_charge, partie_signature = jeton.split(".")
        charge = _de_b64(partie_charge)
        attendue = hmac.new(cle, charge, hashlib.sha256).digest()[:16]
        if not hmac.compare_digest(attendue, _de_b64(partie_signature)):
            return None
        excursion_id, utilisateur_id, expire = (int(x) for x in charge.decode("ascii").split(":"))
    except (ValueError, UnicodeDecodeError):
        return None
    if datetime.fromtimestamp(expire, timezone.utc).replace(tzinfo=None) < quand:
        return None
    return excursion_id, utilisateur_id


# ---------- Protection contre les essais de mots de passe ----------

class LimiteurConnexions:
    """Après 5 échecs pour un même e-mail, refuse les essais pendant 5 minutes."""

    def __init__(self, essais: int = 5, blocage_s: int = 300):
        self.essais, self.blocage_s = essais, blocage_s
        self._echecs: dict[str, tuple[int, float]] = {}
        self._verrou = threading.Lock()

    def bloque(self, cle: str) -> bool:
        with self._verrou:
            nombre, depuis = self._echecs.get(cle, (0, 0.0))
            if nombre >= self.essais and time.monotonic() - depuis < self.blocage_s:
                return True
            if nombre >= self.essais:
                self._echecs.pop(cle, None)
            return False

    def echec(self, cle: str) -> None:
        with self._verrou:
            nombre, _ = self._echecs.get(cle, (0, 0.0))
            self._echecs[cle] = (nombre + 1, time.monotonic())

    def succes(self, cle: str) -> None:
        with self._verrou:
            self._echecs.pop(cle, None)


# ---------- Dépendances FastAPI ----------

def session_db(request: Request):
    db: Session = request.app.state.fabrique_sessions()
    try:
        yield db
    finally:
        db.close()


def _jeton_bearer(authorization: str | None) -> str | None:
    if authorization and authorization.lower().startswith("bearer "):
        jeton = authorization[7:].strip()
        return jeton or None
    return None


schema_bearer = HTTPBearer(auto_error=False, scheme_name="Jeton de session",
                           description="Jeton retourné par POST /api/v1/auth/connexion")


def utilisateur_courant(identifiants: HTTPAuthorizationCredentials | None = Depends(schema_bearer),
                        db: Session = Depends(session_db)) -> Utilisateur:
    jeton = identifiants.credentials.strip() if identifiants else None
    if not jeton:
        raise HTTPException(401, "Connexion requise.", headers={"WWW-Authenticate": "Bearer"})
    session = db.scalar(select(SessionUtilisateur).where(SessionUtilisateur.jeton_hash == empreinte_jeton(jeton)))
    quand = maintenant()
    if session is None or session.expire_le < quand or not session.utilisateur.est_valide(quand):
        raise HTTPException(401, "Session expirée : reconnectez-vous.", headers={"WWW-Authenticate": "Bearer"})
    return session.utilisateur


def peut_acquitter(u: Utilisateur) -> bool:
    return u.niveau is not None or u.a_role("admin") or u.a_role("qualite")


def peut_cloturer(u: Utilisateur) -> bool:
    return (u.niveau or 0) >= 2 or u.a_role("qualite")


def exiger_admin(u: Utilisateur = Depends(utilisateur_courant)) -> Utilisateur:
    if not u.a_role("admin"):
        raise HTTPException(403, "Réservé à l'administrateur.")
    return u


def exiger_operateur(u: Utilisateur = Depends(utilisateur_courant)) -> Utilisateur:
    """Toute personne qui peut agir sur les alertes et les tickets (pas l'auditeur)."""
    if not peut_acquitter(u):
        raise HTTPException(403, "Action réservée aux opérateurs (N1, N2, N3), à la qualité et à l'administrateur.")
    return u


def exiger_lecture_audit(u: Utilisateur = Depends(utilisateur_courant)) -> Utilisateur:
    if not (u.a_role("admin") or u.a_role("qualite") or u.a_role("auditeur") or (u.niveau or 0) >= 3):
        raise HTTPException(403, "Réservé à l'administrateur, à la qualité, à la direction et aux auditeurs.")
    return u


def sonde_authentifiee(db: Session, authorization: str | None) -> Sonde:
    jeton = _jeton_bearer(authorization)
    if not jeton:
        raise HTTPException(401, "Jeton du capteur manquant (en-tête Authorization: Bearer ...).")
    sonde = db.scalar(select(Sonde).where(Sonde.jeton_hash == empreinte_jeton(jeton)))
    if sonde is None or not sonde.actif or not sonde.refrigerateur.actif:
        raise HTTPException(401, "Jeton du capteur inconnu ou désactivé.")
    return sonde


def adresse_client(request: Request) -> str | None:
    return request.client.host if request.client else None
