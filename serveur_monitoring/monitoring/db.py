"""Base de données SQLite : connexion, création des tables, protections contre la modification."""
from __future__ import annotations

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


def creer_moteur(url: str) -> Engine:
    if not url.startswith("sqlite"):
        raise ValueError("Cette version utilise SQLite (BASE_DE_DONNEES=sqlite:///chemin/vers/fichier.db).")
    moteur = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

    @event.listens_for(moteur, "connect")
    def _a_la_connexion(connexion_dbapi, _):
        # SQLAlchemy gère lui-même les transactions (voir _au_debut) ; WAL permet de lire pendant une écriture.
        connexion_dbapi.isolation_level = None
        curseur = connexion_dbapi.cursor()
        curseur.execute("PRAGMA journal_mode=WAL")
        curseur.execute("PRAGMA foreign_keys=ON")
        curseur.execute("PRAGMA busy_timeout=30000")
        curseur.close()

    @event.listens_for(moteur, "begin")
    def _au_debut(connexion):
        # BEGIN IMMEDIATE : une seule transaction écrit à la fois, donc le journal d'audit reste une chaîne
        # unique même si plusieurs requêtes arrivent en même temps.
        connexion.exec_driver_sql("BEGIN IMMEDIATE")

    return moteur


def creer_fabrique_sessions(moteur: Engine) -> sessionmaker:
    return sessionmaker(bind=moteur, expire_on_commit=False)


# Mesures et journal d'audit : ajout seulement. Même un administrateur qui ouvre la base ne peut pas
# modifier ou supprimer une ligne sans d'abord retirer ces protections, ce qui casse la chaîne du journal.
DECLENCHEURS = [
    """CREATE TRIGGER IF NOT EXISTS mesures_sans_modification BEFORE UPDATE ON mesures
       BEGIN SELECT RAISE(ABORT, 'Les mesures ne peuvent pas etre modifiees.'); END""",
    """CREATE TRIGGER IF NOT EXISTS mesures_sans_suppression BEFORE DELETE ON mesures
       BEGIN SELECT RAISE(ABORT, 'Les mesures ne peuvent pas etre supprimees.'); END""",
    """CREATE TRIGGER IF NOT EXISTS journal_sans_modification BEFORE UPDATE ON journal_audit
       BEGIN SELECT RAISE(ABORT, 'Le journal d''audit ne peut pas etre modifie.'); END""",
    """CREATE TRIGGER IF NOT EXISTS journal_sans_suppression BEFORE DELETE ON journal_audit
       BEGIN SELECT RAISE(ABORT, 'Le journal d''audit ne peut pas etre supprime.'); END""",
]


# Colonnes ajoutées après la création de bases déjà en service : create_all ne modifie pas une table existante,
# elles sont donc ajoutées au démarrage (rien n'est effacé).
COLONNES_AJOUTEES = [
    ("utilisateurs", "whatsapp_numero", "VARCHAR(20) NOT NULL DEFAULT ''"),
    ("utilisateurs", "whatsapp_cle", "VARCHAR(32) NOT NULL DEFAULT ''"),
    ("utilisateurs", "appel_compte", "VARCHAR(64) NOT NULL DEFAULT ''"),
]


def ajouter_colonnes(connexion) -> list[str]:
    ajoutees = []
    for table, colonne, definition in COLONNES_AJOUTEES:
        existantes = {ligne[1] for ligne in connexion.exec_driver_sql(f"PRAGMA table_info({table})")}
        if existantes and colonne not in existantes:
            connexion.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {colonne} {definition}")
            ajoutees.append(f"{table}.{colonne}")
    return ajoutees


def initialiser_base(moteur: Engine) -> None:
    from . import modeles  # noqa: F401  (enregistre les tables)

    Base.metadata.create_all(moteur)
    with moteur.begin() as connexion:
        ajouter_colonnes(connexion)
        for ordre in DECLENCHEURS:
            connexion.exec_driver_sql(ordre)
