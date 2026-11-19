"""Tables de la base. Toutes les heures sont en UTC sans fuseau."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base
from .temps import maintenant


class Site(Base):
    __tablename__ = "sites"
    id: Mapped[int] = mapped_column(primary_key=True)
    nom: Mapped[str] = mapped_column(String(128))
    ville: Mapped[str] = mapped_column(String(64), default="")


class Refrigerateur(Base):
    __tablename__ = "refrigerateurs"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"))
    nom: Mapped[str] = mapped_column(String(64), unique=True)
    emplacement: Mapped[str] = mapped_column(String(128), default="")
    t_min: Mapped[float] = mapped_column(Float, default=2.0)
    t_max: Mapped[float] = mapped_column(Float, default=8.0)
    vigilance_bas: Mapped[float] = mapped_column(Float, default=2.5)
    vigilance_haut: Mapped[float] = mapped_column(Float, default=7.5)
    virtuel: Mapped[bool] = mapped_column(Boolean, default=False)  # FRIGO-TEST pour la simulation
    actif: Mapped[bool] = mapped_column(Boolean, default=True)

    site: Mapped[Site] = relationship()
    sondes: Mapped[list["Sonde"]] = relationship(back_populates="refrigerateur")


class Sonde(Base):
    __tablename__ = "sondes"
    id: Mapped[int] = mapped_column(primary_key=True)
    refrigerateur_id: Mapped[int] = mapped_column(ForeignKey("refrigerateurs.id"))
    device_id: Mapped[str] = mapped_column(String(64), unique=True)
    jeton_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    modele: Mapped[str] = mapped_column(String(64), default="")
    certificat: Mapped[str] = mapped_column(String(128), default="")
    date_etalonnage: Mapped[datetime | None] = mapped_column(DateTime)
    echeance_etalonnage: Mapped[datetime | None] = mapped_column(DateTime)
    actif: Mapped[bool] = mapped_column(Boolean, default=True)
    derniere_reception: Mapped[datetime | None] = mapped_column(DateTime)
    dernier_rssi: Mapped[int | None] = mapped_column(Integer)
    dernier_fw: Mapped[str | None] = mapped_column(String(32))
    dernier_seq: Mapped[int | None] = mapped_column(Integer)
    nb_rejetees: Mapped[int] = mapped_column(Integer, default=0)

    refrigerateur: Mapped[Refrigerateur] = relationship(back_populates="sondes")


class EtatRefrigerateur(Base):
    """État courant du moteur d'alerte, un par réfrigérateur."""
    __tablename__ = "etats"
    refrigerateur_id: Mapped[int] = mapped_column(ForeignKey("refrigerateurs.id"), primary_key=True)
    etat: Mapped[str] = mapped_column(String(16), default="inconnu")  # normal, vigilance, hors_plage, inconnu
    compteur: Mapped[int] = mapped_column(Integer, default=0)
    excursion_id: Mapped[int | None] = mapped_column(ForeignKey("excursions.id"))
    dernier_normal_ts: Mapped[datetime | None] = mapped_column(DateTime)
    dernier_ts_traite: Mapped[datetime | None] = mapped_column(DateTime)
    derniere_temperature: Mapped[float | None] = mapped_column(Float)
    derniere_humidite: Mapped[float | None] = mapped_column(Float)


class Mesure(Base):
    """Une mesure reçue. Ajout seulement : jamais modifiée ni supprimée (déclencheurs SQLite)."""
    __tablename__ = "mesures"
    id: Mapped[int] = mapped_column(primary_key=True)
    sonde_id: Mapped[int | None] = mapped_column(ForeignKey("sondes.id"))
    refrigerateur_id: Mapped[int] = mapped_column(ForeignKey("refrigerateurs.id"))
    seq: Mapped[int] = mapped_column(Integer)
    ts_mesure: Mapped[datetime] = mapped_column(DateTime)
    ts_reception: Mapped[datetime] = mapped_column(DateTime)
    temperature_c: Mapped[float] = mapped_column(Float)
    humidite_pct: Mapped[float | None] = mapped_column(Float)
    rssi_dbm: Mapped[int | None] = mapped_column(Integer)
    fw: Mapped[str | None] = mapped_column(String(32))
    source: Mapped[str] = mapped_column(String(16), default="capteur")  # capteur, simulee, manuelle
    etat: Mapped[str] = mapped_column(String(16))  # normal, vigilance, hors_plage
    differee: Mapped[bool] = mapped_column(Boolean, default=False)
    hors_ordre: Mapped[bool] = mapped_column(Boolean, default=False)
    commentaire: Mapped[str] = mapped_column(Text, default="")
    saisie_par: Mapped[int | None] = mapped_column(ForeignKey("utilisateurs.id"))

    __table_args__ = (
        UniqueConstraint("sonde_id", "seq", "ts_mesure", name="uq_mesure_sonde_seq_ts"),
        Index("ix_mesures_frigo_ts", "refrigerateur_id", "ts_mesure"),
    )


class MesureRejetee(Base):
    """Mesure reçue d'un capteur authentifié mais invalide : gardée pour la traçabilité."""
    __tablename__ = "mesures_rejetees"
    id: Mapped[int] = mapped_column(primary_key=True)
    sonde_id: Mapped[int] = mapped_column(ForeignKey("sondes.id"))
    ts_reception: Mapped[datetime] = mapped_column(DateTime, default=maintenant)
    raison: Mapped[str] = mapped_column(Text)
    contenu: Mapped[str] = mapped_column(Text)


class Excursion(Base):
    """Une sortie de plage (type temperature) ou un silence du capteur (type muet)."""
    __tablename__ = "excursions"
    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(16))  # temperature, muet
    refrigerateur_id: Mapped[int] = mapped_column(ForeignKey("refrigerateurs.id"))
    sonde_id: Mapped[int | None] = mapped_column(ForeignKey("sondes.id"))
    debut: Mapped[datetime] = mapped_column(DateTime)
    fin: Mapped[datetime | None] = mapped_column(DateTime)
    derniere_mesure_ts: Mapped[datetime | None] = mapped_column(DateTime)
    t_min_obs: Mapped[float | None] = mapped_column(Float)
    t_max_obs: Mapped[float | None] = mapped_column(Float)
    compteur_max: Mapped[int] = mapped_column(Integer, default=0)
    niveau_max: Mapped[int] = mapped_column(Integer, default=0)  # plus haut niveau prévenu (1 à 3)
    premier_ack_le: Mapped[datetime | None] = mapped_column(DateTime)
    premier_ack_par: Mapped[int | None] = mapped_column(ForeignKey("utilisateurs.id"))
    alerte_8h_le: Mapped[datetime | None] = mapped_column(DateTime)
    critique_le: Mapped[datetime | None] = mapped_column(DateTime)
    derniere_relance_le: Mapped[datetime | None] = mapped_column(DateTime)
    test: Mapped[bool] = mapped_column(Boolean, default=False)

    refrigerateur: Mapped[Refrigerateur] = relationship()
    sonde: Mapped[Sonde | None] = relationship()
    ticket: Mapped["Ticket | None"] = relationship(back_populates="excursion", uselist=False)
    acquittements: Mapped[list["Acquittement"]] = relationship(back_populates="excursion",
                                                               order_by="Acquittement.ack_le")

    def extreme(self) -> float | None:
        """Valeur observée la plus éloignée de la plage : la plus chaude pour une excursion « trop chaud », la plus
        froide pour « trop froid ». On compare les écarts aux deux bornes, ce qui reste juste même si la plage du
        réfrigérateur a été modifiée pendant l'excursion."""
        haut, bas = self.t_max_obs, self.t_min_obs
        if haut is None or bas is None:
            return haut if haut is not None else bas
        frigo = self.refrigerateur
        return haut if haut - frigo.t_max >= frigo.t_min - bas else bas


class Ticket(Base):
    __tablename__ = "tickets"
    id: Mapped[int] = mapped_column(primary_key=True)
    numero: Mapped[str | None] = mapped_column(String(16), unique=True)
    type: Mapped[str] = mapped_column(String(16))  # excursion, capteur_muet, manuel
    refrigerateur_id: Mapped[int | None] = mapped_column(ForeignKey("refrigerateurs.id"))
    excursion_id: Mapped[int | None] = mapped_column(ForeignKey("excursions.id"), unique=True)
    statut: Mapped[str] = mapped_column(String(16), default="ouvert")
    priorite: Mapped[str] = mapped_column(String(16), default="normale")  # normale, haute, critique
    titre: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    cause: Mapped[str] = mapped_column(Text, default="")
    actions_immediates: Mapped[str] = mapped_column(Text, default="")
    impact_reactifs: Mapped[str] = mapped_column(String(16), default="a_evaluer")
    lots: Mapped[str] = mapped_column(Text, default="")
    action_corrective: Mapped[str] = mapped_column(Text, default="")
    responsable: Mapped[str] = mapped_column(String(128), default="")
    echeance: Mapped[datetime | None] = mapped_column(DateTime)
    cree_le: Mapped[datetime] = mapped_column(DateTime, default=maintenant)
    maj_le: Mapped[datetime] = mapped_column(DateTime, default=maintenant)
    resolu_le: Mapped[datetime | None] = mapped_column(DateTime)
    cloture_le: Mapped[datetime | None] = mapped_column(DateTime)
    cloture_par: Mapped[int | None] = mapped_column(ForeignKey("utilisateurs.id"))
    test: Mapped[bool] = mapped_column(Boolean, default=False)

    refrigerateur: Mapped[Refrigerateur | None] = relationship()
    excursion: Mapped[Excursion | None] = relationship(back_populates="ticket")
    commentaires: Mapped[list["TicketCommentaire"]] = relationship(order_by="TicketCommentaire.cree_le")


class TicketCommentaire(Base):
    __tablename__ = "tickets_commentaires"
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"))
    utilisateur_id: Mapped[int | None] = mapped_column(ForeignKey("utilisateurs.id"))
    auteur: Mapped[str] = mapped_column(String(128))
    texte: Mapped[str] = mapped_column(Text)
    cree_le: Mapped[datetime] = mapped_column(DateTime, default=maintenant)


class Utilisateur(Base):
    __tablename__ = "utilisateurs"
    id: Mapped[int] = mapped_column(primary_key=True)
    nom: Mapped[str] = mapped_column(String(128))
    email: Mapped[str] = mapped_column(String(128), unique=True)
    telephone: Mapped[str] = mapped_column(String(32), default="")
    mot_de_passe_hash: Mapped[str] = mapped_column(String(256))
    roles: Mapped[str] = mapped_column(String(64), default="")  # admin, qualite, auditeur (séparés par des virgules)
    niveau: Mapped[int | None] = mapped_column(Integer)  # 1, 2 ou 3 : niveau d'alerte
    ntfy_sujet: Mapped[str] = mapped_column(String(64), default="")
    telegram_chat_id: Mapped[str] = mapped_column(String(32), default="")
    telegram_code_hash: Mapped[str] = mapped_column(String(64), default="")
    telegram_code_expire: Mapped[datetime | None] = mapped_column(DateTime)
    # WhatsApp gratuit par CallMeBot : numéro de la personne (+212...) et clé reçue de CallMeBot
    whatsapp_numero: Mapped[str] = mapped_column(String(20), default="")
    whatsapp_cle: Mapped[str] = mapped_column(String(32), default="")
    # Appel d'alerte Telegram par CallMeBot (N2, N3) : @nom Telegram ou numéro de téléphone
    appel_compte: Mapped[str] = mapped_column(String(64), default="")
    alertes_email: Mapped[bool] = mapped_column(Boolean, default=False)
    actif: Mapped[bool] = mapped_column(Boolean, default=True)
    expire_le: Mapped[datetime | None] = mapped_column(DateTime)  # comptes temporaires (auditeur)
    cree_le: Mapped[datetime] = mapped_column(DateTime, default=maintenant)

    def a_role(self, role: str) -> bool:
        return role in {r.strip() for r in self.roles.split(",") if r.strip()}

    def est_valide(self, quand: datetime) -> bool:
        return self.actif and (self.expire_le is None or self.expire_le > quand)


class SessionUtilisateur(Base):
    __tablename__ = "sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    utilisateur_id: Mapped[int] = mapped_column(ForeignKey("utilisateurs.id"))
    jeton_hash: Mapped[str] = mapped_column(String(64), unique=True)
    cree_le: Mapped[datetime] = mapped_column(DateTime, default=maintenant)
    expire_le: Mapped[datetime] = mapped_column(DateTime)

    utilisateur: Mapped[Utilisateur] = relationship()


class Acquittement(Base):
    """ACK d'une personne sur une excursion. Le premier ACK arrête les rappels et l'escalade."""
    __tablename__ = "acquittements"
    id: Mapped[int] = mapped_column(primary_key=True)
    excursion_id: Mapped[int] = mapped_column(ForeignKey("excursions.id"))
    utilisateur_id: Mapped[int] = mapped_column(ForeignKey("utilisateurs.id"))
    canal: Mapped[str] = mapped_column(String(16))  # application, ntfy, telegram, email, lien
    ack_le: Mapped[datetime] = mapped_column(DateTime)
    message: Mapped[str | None] = mapped_column(Text)
    message_le: Mapped[datetime | None] = mapped_column(DateTime)

    excursion: Mapped[Excursion] = relationship(back_populates="acquittements")
    utilisateur: Mapped[Utilisateur] = relationship()

    __table_args__ = (UniqueConstraint("excursion_id", "utilisateur_id", name="uq_ack_excursion_utilisateur"),)


class Notification(Base):
    """File d'envoi : chaque message à envoyer, sur chaque canal, avec son statut."""
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    excursion_id: Mapped[int | None] = mapped_column(ForeignKey("excursions.id"))
    refrigerateur_id: Mapped[int | None] = mapped_column(ForeignKey("refrigerateurs.id"))
    utilisateur_id: Mapped[int] = mapped_column(ForeignKey("utilisateurs.id"))
    type: Mapped[str] = mapped_column(String(16))
    canal: Mapped[str] = mapped_column(String(16))  # ntfy, telegram, email, aucun
    niveau: Mapped[int | None] = mapped_column(Integer)
    titre: Mapped[str] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(Text)
    priorite: Mapped[int] = mapped_column(Integer, default=3)
    ackable: Mapped[bool] = mapped_column(Boolean, default=False)
    test: Mapped[bool] = mapped_column(Boolean, default=False)
    cree_le: Mapped[datetime] = mapped_column(DateTime, default=maintenant)
    # a_envoyer, envoye, echec, annule (ACK fait), remplace (message plus récent), abandonne (aucun canal)
    statut: Mapped[str] = mapped_column(String(16), default="a_envoyer")
    tentatives: Mapped[int] = mapped_column(Integer, default=0)
    prochain_essai: Mapped[datetime] = mapped_column(DateTime, default=maintenant)
    envoye_le: Mapped[datetime | None] = mapped_column(DateTime)
    erreur: Mapped[str | None] = mapped_column(Text)

    utilisateur: Mapped[Utilisateur] = relationship()

    __table_args__ = (Index("ix_notifications_a_envoyer", "statut", "prochain_essai"),)


class JournalAudit(Base):
    """Journal d'audit chaîné : chaque ligne contient l'empreinte de la précédente."""
    __tablename__ = "journal_audit"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime)
    utilisateur_id: Mapped[int | None] = mapped_column(ForeignKey("utilisateurs.id"))
    acteur: Mapped[str] = mapped_column(String(128))
    action: Mapped[str] = mapped_column(String(48))
    objet: Mapped[str | None] = mapped_column(String(128))
    details: Mapped[str | None] = mapped_column(Text)
    ip: Mapped[str | None] = mapped_column(String(64))
    hash_precedent: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


class Parametre(Base):
    __tablename__ = "parametres"
    cle: Mapped[str] = mapped_column(String(48), primary_key=True)
    valeur: Mapped[str] = mapped_column(Text)  # JSON
    modifie_par: Mapped[int | None] = mapped_column(ForeignKey("utilisateurs.id"))
    modifie_le: Mapped[datetime | None] = mapped_column(DateTime)
    motif: Mapped[str] = mapped_column(Text, default="")
