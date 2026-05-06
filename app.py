"""
Gestion Scolaire — Flask + SQLite (amitdb)

Schéma :
  - Enseignants    (id_prof, nom, prenom, matiere)
  - ProfNiveaux    (id_pn, id_prof, niveau)        — N niveaux/tags par prof
  - ProfGroupes    (id_pg, id_prof, nom_groupe)    — N groupes par prof
  - Eleves         (id_eleve, nom, prenom, niveau,
                    telephone1, telephone2, date_inscription,
                    date_paiement_suivant, montant_mensuel, reste)
  - Inscriptions   (id_inscription, id_eleve, id_prof, nom_groupe)
  - Paiements      (id_paiement, id_eleve, id_prof, eleve_nom, eleve_prenom,
                    eleve_niveau, prof_nom, prof_prenom, matiere,
                    date_paiement, montant, code_verif, mois_couvert)
  - Archives       (id_archive, id_eleve_origine, nom, prenom,
                    niveau_archive, telephone1, telephone2, date_archivage)
"""

import os
import io
import calendar
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import wraps

import sqlite3
from flask import (
    Flask, request, redirect, url_for, flash, render_template_string,
    send_file, session,
)
from werkzeug.security import generate_password_hash, check_password_hash

try:
    from reportlab.pdfgen import canvas
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    HAS_REPORTLAB = True
except ImportError:
    HAS_REPORTLAB = False


# =====================================================================
# CONFIGURATION
# =====================================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "amitdb")
LOGO_PATH = os.path.join(BASE_DIR, "Image1.jpg")
APP_NAME = "Descartes"

# Adaptateurs datetime pour SQLite
sqlite3.register_adapter(datetime, lambda d: d.strftime("%Y-%m-%d %H:%M:%S"))
sqlite3.register_converter(
    "DATETIME",
    lambda b: datetime.strptime(b.decode(), "%Y-%m-%d %H:%M:%S") if b else None,
)

MATIERES = (
    "Mathématiques", "Physique-Chimie", "SVT", "Arabe", "Français",
    "Anglais", "Histoire-Géo", "Philosophie", "Informatique",
)

NIVEAUX = ("Primaire", "1AC", "2AC", "3AC", "TC", "1Bac", "2Bac")

# Emploi du temps : jours, créneaux, couleurs.
JOURS = ("Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche")
COULEURS = (
    ("primary", "#0d6efd"),
    ("success", "#198754"),
    ("danger",  "#dc3545"),
    ("warning", "#b58900"),
    ("info",    "#0dcaf0"),
    ("purple",  "#6f42c1"),
    ("orange",  "#fd7e14"),
    ("teal",    "#20c997"),
)
COULEURS_MAP = dict(COULEURS)

# Code obligatoire pour valider un paiement.
PAYMENT_VERIF_CODE = "0000"

# =====================================================================
# AUTHENTIFICATION
# =====================================================================
# Identifiants par défaut : othmane / othmane.
# Pour personnaliser sans toucher au code, exporte les variables d'env :
#   DESCARTES_USER, DESCARTES_PASSWORD, DESCARTES_SECRET.
AUTH_USER = os.environ.get("DESCARTES_USER", "othmane")
_AUTH_PWD_RAW = os.environ.get("DESCARTES_PASSWORD", "othmane")
AUTH_PASSWORD_HASH = generate_password_hash(_AUTH_PWD_RAW)
del _AUTH_PWD_RAW  # ne pas garder le mot de passe en clair en mémoire.

# Clé de session : à fixer en env pour que les sessions survivent au redémarrage.
SECRET_KEY = os.environ.get("DESCARTES_SECRET") or secrets.token_hex(32)

# Anti-bruteforce : compteur en mémoire (IP -> (échecs, dernier_échec)).
LOGIN_ATTEMPTS = {}
LOGIN_MAX_ATTEMPTS = 5
LOGIN_LOCKOUT_SECS = 300  # 5 minutes

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.permanent_session_lifetime = timedelta(hours=4)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)


def login_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if not session.get("user"):
            return redirect(url_for("login", next=request.path))
        return view(*a, **kw)
    return wrapped


@app.before_request
def _enforce_login():
    open_endpoints = {"login", "logo", "static"}
    if request.endpoint in open_endpoints:
        return
    if not session.get("user"):
        return redirect(url_for("login", next=request.path))


@app.context_processor
def _inject_user():
    return {"current_user": session.get("user")}


# =====================================================================
# BASE DE DONNÉES
# =====================================================================

class _Row:
    """Ligne SQLite supportant l'accès par attribut (row.col), index (row[0]) et clé (row['col'])."""
    __slots__ = ("_d", "_v")
    def __init__(self, fields, values):
        object.__setattr__(self, "_d", dict(zip(fields, values)))
        object.__setattr__(self, "_v", values)
    def __getattr__(self, name):
        try:
            return self._d[name]
        except KeyError:
            raise AttributeError(name)
    def __getitem__(self, key):
        if isinstance(key, int):
            return self._v[key]
        return self._d[key]
    def __iter__(self):
        return iter(self._v)
    def __len__(self):
        return len(self._v)


def _row_factory(cursor, row):
    fields = [col[0] for col in cursor.description]
    return _Row(fields, row)


@contextmanager
def db_cursor():
    conn = sqlite3.connect(DB_PATH, detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = _row_factory
    cur = conn.cursor()
    try:
        yield cur, conn
    finally:
        cur.close()
        conn.close()


CREATE_ENSEIGNANTS_SQL = """
    CREATE TABLE Enseignants (
        id_prof INTEGER PRIMARY KEY,
        nom TEXT,
        prenom TEXT,
        matiere TEXT
    )
"""

CREATE_PROFNIVEAUX_SQL = """
    CREATE TABLE ProfNiveaux (
        id_pn INTEGER PRIMARY KEY,
        id_prof INTEGER,
        niveau TEXT
    )
"""

CREATE_PROFGROUPES_SQL = """
    CREATE TABLE ProfGroupes (
        id_pg INTEGER PRIMARY KEY,
        id_prof INTEGER,
        nom_groupe TEXT
    )
"""

CREATE_ELEVES_SQL = """
    CREATE TABLE Eleves (
        id_eleve INTEGER PRIMARY KEY,
        nom TEXT,
        prenom TEXT,
        niveau TEXT,
        telephone1 TEXT,
        telephone2 TEXT,
        date_inscription DATETIME,
        date_paiement_suivant DATETIME,
        montant_mensuel REAL,
        reste REAL
    )
"""

CREATE_INSCRIPTIONS_SQL = """
    CREATE TABLE Inscriptions (
        id_inscription INTEGER PRIMARY KEY,
        id_eleve INTEGER,
        id_prof INTEGER,
        nom_groupe TEXT
    )
"""

CREATE_PAIEMENTS_SQL = """
    CREATE TABLE Paiements (
        id_paiement INTEGER PRIMARY KEY,
        id_eleve INTEGER,
        id_prof INTEGER,
        eleve_nom TEXT,
        eleve_prenom TEXT,
        eleve_niveau TEXT,
        prof_nom TEXT,
        prof_prenom TEXT,
        matiere TEXT,
        date_paiement DATETIME,
        montant REAL,
        code_verif TEXT,
        mois_couvert TEXT
    )
"""

CREATE_ARCHIVES_SQL = """
    CREATE TABLE Archives (
        id_archive INTEGER PRIMARY KEY,
        id_eleve_origine INTEGER,
        nom TEXT,
        prenom TEXT,
        niveau_archive TEXT,
        telephone1 TEXT,
        telephone2 TEXT,
        date_archivage DATETIME
    )
"""

CREATE_EMPLOI_SQL = """
    CREATE TABLE EmploiDuTemps (
        id_seance INTEGER PRIMARY KEY,
        id_prof INTEGER,
        jour TEXT,
        heure_debut TEXT,
        heure_fin TEXT,
        couleur TEXT,
        nom_groupe TEXT
    )
"""


def _table_columns(cur, table):
    raw = cur.connection.execute(f"PRAGMA table_info({table})").fetchall()
    return {row[1].lower() for row in raw}


def _drop_if_exists(cur, table):
    cur.execute(f"DROP TABLE IF EXISTS {table}")


def init_db():
    with db_cursor() as (cur, conn):
        raw_tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        existing = {row[0].lower() for row in raw_tables}

        ENS_COLS = {"id_prof", "nom", "prenom", "matiere"}
        PN_COLS  = {"id_pn", "id_prof", "niveau"}
        PG_COLS  = {"id_pg", "id_prof", "nom_groupe"}
        ELE_COLS = {"id_eleve", "nom", "prenom", "niveau",
                    "telephone1", "telephone2",
                    "date_inscription", "date_paiement_suivant",
                    "montant_mensuel", "reste"}
        INS_COLS = {"id_inscription", "id_eleve", "id_prof", "nom_groupe"}
        PAI_COLS = {"id_paiement", "id_eleve", "id_prof",
                    "eleve_nom", "eleve_prenom", "eleve_niveau",
                    "prof_nom", "prof_prenom", "matiere",
                    "date_paiement", "montant",
                    "code_verif", "mois_couvert"}
        ARC_COLS = {"id_archive", "id_eleve_origine", "nom", "prenom",
                    "niveau_archive", "telephone1", "telephone2",
                    "date_archivage"}
        EMP_COLS = {"id_seance", "id_prof", "jour",
                    "heure_debut", "heure_fin",
                    "couleur", "nom_groupe"}

        def has_table(name):
            return name.lower() in existing

        def needs(name, expected):
            return (not has_table(name)) or \
                   (not expected.issubset(_table_columns(cur, name)))

        # Migration : si l'ancienne table Enseignants a une colonne niveau
        # (schéma précédent), on récupère les couples (id_prof, niveau) avant
        # de la reconstruire pour les ré-insérer dans ProfNiveaux.
        legacy_niveaux = []  # list[(id_prof, niveau)]
        if has_table("Enseignants"):
            ens_cols = _table_columns(cur, "Enseignants")
            if "niveau" in ens_cols and "id_prof" in ens_cols:
                cur.execute("SELECT id_prof, niveau FROM Enseignants WHERE niveau IS NOT NULL")
                for row in cur.fetchall():
                    if row.niveau:
                        legacy_niveaux.append((int(row.id_prof), row.niveau))

        rebuild_ens = needs("Enseignants", ENS_COLS) or \
                      (has_table("Enseignants") and
                       "niveau" in _table_columns(cur, "Enseignants"))
        rebuild_pn  = needs("ProfNiveaux", PN_COLS)
        rebuild_pg  = needs("ProfGroupes", PG_COLS)
        rebuild_ele = needs("Eleves", ELE_COLS)
        rebuild_ins = needs("Inscriptions", INS_COLS)
        rebuild_pai = needs("Paiements", PAI_COLS)
        rebuild_arc = needs("Archives", ARC_COLS)
        rebuild_emp = needs("EmploiDuTemps", EMP_COLS)

        # Tables maîtres modifiées → on casse les liaisons.
        if rebuild_ens or rebuild_ele:
            for dep in ("Inscriptions", "ProfGroupes", "ProfNiveaux",
                        "Lien_Eleve_Prof", "EmploiDuTemps"):
                if dep.lower() in existing:
                    _drop_if_exists(cur, dep)
                    existing.discard(dep.lower())
            rebuild_ins = True
            rebuild_pg = True
            rebuild_pn = True
            if rebuild_ens:
                rebuild_emp = True

        # Anciennes tables (schémas précédents) — supprimées si présentes.
        for legacy in ("Lien_Eleve_Prof", "Groupes"):
            if legacy.lower() in existing:
                _drop_if_exists(cur, legacy)

        if rebuild_ele:
            _drop_if_exists(cur, "Eleves")
            cur.execute(CREATE_ELEVES_SQL); conn.commit()

        if rebuild_ens:
            _drop_if_exists(cur, "Enseignants")
            cur.execute(CREATE_ENSEIGNANTS_SQL); conn.commit()

        if rebuild_pn:
            _drop_if_exists(cur, "ProfNiveaux")
            cur.execute(CREATE_PROFNIVEAUX_SQL); conn.commit()

        if rebuild_pg:
            _drop_if_exists(cur, "ProfGroupes")
            cur.execute(CREATE_PROFGROUPES_SQL); conn.commit()

        if rebuild_ins:
            _drop_if_exists(cur, "Inscriptions")
            cur.execute(CREATE_INSCRIPTIONS_SQL); conn.commit()

        if rebuild_pai:
            _drop_if_exists(cur, "Paiements")
            cur.execute(CREATE_PAIEMENTS_SQL); conn.commit()

        if rebuild_arc:
            _drop_if_exists(cur, "Archives")
            cur.execute(CREATE_ARCHIVES_SQL); conn.commit()

        if rebuild_emp:
            _drop_if_exists(cur, "EmploiDuTemps")
            cur.execute(CREATE_EMPLOI_SQL); conn.commit()

        # Ré-injection des anciens niveaux : seulement si les profs existent
        # toujours (i.e. Enseignants n'a pas été reconstruite, donc rien
        # à migrer puisque les id_prof ne survivent pas au DROP).
        if legacy_niveaux and not rebuild_ens:
            for id_prof, niveau in legacy_niveaux:
                cur.execute(
                    "INSERT INTO ProfNiveaux (id_prof, niveau) VALUES (?,?)",
                    (id_prof, niveau),
                )
            conn.commit()


# =====================================================================
# HELPERS
# =====================================================================

def parse_date(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return None


def parse_float(value):
    if value in (None, ""):
        return 0.0
    try:
        return float(value)
    except ValueError:
        return 0.0


def parse_int(value):
    if value in (None, ""):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def add_one_month(d):
    if d is None:
        return None
    base = d if isinstance(d, datetime) else datetime(d.year, d.month, d.day)
    year = base.year + (1 if base.month == 12 else 0)
    month = 1 if base.month == 12 else base.month + 1
    last_day = calendar.monthrange(year, month)[1]
    day = min(base.day, last_day)
    return base.replace(year=year, month=month, day=day)


def split_groupes(text):
    """Convertit une chaîne 'A, B, C' en liste ['A', 'B', 'C'] (sans doublons, vides)."""
    if not text:
        return []
    seen, out = set(), []
    for raw in text.replace(";", ",").split(","):
        v = raw.strip()
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def fetch_groupes_for_prof(cur, id_prof):
    cur.execute(
        "SELECT nom_groupe FROM ProfGroupes WHERE id_prof = ? ORDER BY nom_groupe",
        (id_prof,),
    )
    return [r.nom_groupe for r in cur.fetchall()]


def fetch_niveaux_for_prof(cur, id_prof):
    cur.execute(
        "SELECT niveau FROM ProfNiveaux WHERE id_prof = ? ORDER BY niveau",
        (id_prof,),
    )
    return [r.niveau for r in cur.fetchall()]


def filter_niveaux(values):
    """Garde seulement les niveaux valides (présents dans NIVEAUX), sans doublon."""
    seen, out = set(), []
    for v in values or ():
        v = (v or "").strip()
        if v in NIVEAUX and v not in seen:
            seen.add(v)
            out.append(v)
    return out


# =====================================================================
# TEMPLATES
# =====================================================================

BASE_TPL = r"""
<!doctype html>
<html lang="fr" data-bs-theme="dark">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{% block title %}Descartes{% endblock %}</title>
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css" rel="stylesheet">
  <link href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.1/font/bootstrap-icons.css" rel="stylesheet">
  <style>
    body { background:#000; color:#e9ecef; min-height:100vh; }
    .navbar { background:#0d1117 !important; border-bottom:1px solid #222; }
    .navbar-brand { font-weight:600; letter-spacing:.3px; }
    .card { background:#1a1a1a; border:1px solid #2a2a2a; border-radius:.75rem;
            box-shadow:0 2px 12px rgba(0,0,0,.5); }
    .card-header { background:#161616; border-bottom:1px solid #2a2a2a; }
    .table { --bs-table-bg: transparent; color:#e9ecef; }
    .table thead { background:#0d1117; }
    .table-warning { --bs-table-bg:#3a2e00 !important; --bs-table-color:#fff3cd !important; }
    .form-control, .form-select {
      background:#111; color:#e9ecef; border-color:#333;
    }
    .form-control:focus, .form-select:focus {
      background:#111; color:#fff; border-color:#0d6efd;
      box-shadow:0 0 0 .2rem rgba(13,110,253,.25);
    }
    .badge-mat { background:#0d6efd; }
    .badge-grp { background:#6c757d; }
    .badge-niv { background:#198754; }
    .dash-tile { transition: transform .15s; cursor:pointer; }
    .dash-tile:hover { transform: translateY(-3px); }
    .prof-list { max-height: 320px; overflow-y: auto; }
    .modal-content { background:#1a1a1a; color:#e9ecef; }
    a { color:#6ea8fe; }
    a:hover { color:#9ec5fe; }
    code { color:#7ef0a8; background:#000; padding:1px 4px; border-radius:3px; }
    @media print {
      body { background:#fff !important; color:#000 !important; }
      .no-print, .no-print * { display: none !important; }
      .card { background:#fff !important; color:#000 !important;
              box-shadow:none !important; border:1px solid #ccc !important; }
      .table { color:#000 !important; }
      .table thead { background:#eee !important; }
      a { color: inherit; text-decoration: none; }
    }
  </style>
</head>
<body>
  <nav class="navbar navbar-expand-lg mb-4 no-print">
    <div class="container">
      <a class="navbar-brand text-light d-flex align-items-center gap-2" href="{{ url_for('dashboard') }}">
        <img src="{{ url_for('logo') }}" alt="logo"
             style="height:32px;width:32px;border-radius:6px;object-fit:cover;">
        <span>Descartes</span>
      </a>
      <button class="navbar-toggler" type="button" data-bs-toggle="collapse" data-bs-target="#nav">
        <span class="navbar-toggler-icon"></span>
      </button>
      <div class="collapse navbar-collapse" id="nav">
        <ul class="navbar-nav ms-auto">
          <li class="nav-item">
            <a class="nav-link {% if active=='dash' %}active{% endif %}" href="{{ url_for('dashboard') }}">
              <i class="bi bi-speedometer2"></i> Dashboard
            </a>
          </li>
          <li class="nav-item">
            <a class="nav-link {% if active=='eleves' %}active{% endif %}" href="{{ url_for('liste_eleves') }}">
              <i class="bi bi-people"></i> Élèves
            </a>
          </li>
          <li class="nav-item">
            <a class="nav-link {% if active=='profs' %}active{% endif %}" href="{{ url_for('professeurs') }}">
              <i class="bi bi-person-badge"></i> Profs
            </a>
          </li>
          <li class="nav-item">
            <a class="nav-link {% if active=='paiements' %}active{% endif %}" href="{{ url_for('etat_paiements') }}">
              <i class="bi bi-cash-coin"></i> Paiements
            </a>
          </li>
          <li class="nav-item">
            <a class="nav-link {% if active=='emploi' %}active{% endif %}" href="{{ url_for('emploi_du_temps') }}">
              <i class="bi bi-calendar-week"></i> Emploi du temps
            </a>
          </li>
          <li class="nav-item">
            <a class="nav-link {% if active=='archives' %}active{% endif %}" href="{{ url_for('archives') }}">
              <i class="bi bi-archive"></i> Archives
            </a>
          </li>
          {% if current_user %}
          <li class="nav-item ms-lg-3 d-flex align-items-center">
            <span class="badge bg-success me-2">
              <i class="bi bi-person-fill"></i> {{ current_user }}
            </span>
            <a class="btn btn-sm btn-outline-danger" href="{{ url_for('logout') }}"
               title="Déconnexion">
              <i class="bi bi-box-arrow-right"></i>
            </a>
          </li>
          {% endif %}
        </ul>
      </div>
    </div>
  </nav>

  <main class="container pb-5">
    {% with msgs = get_flashed_messages(with_categories=true) %}
      {% for cat, msg in msgs %}
        <div class="alert alert-{{ cat }} alert-dismissible fade show no-print">
          {{ msg }}
          <button type="button" class="btn-close" data-bs-dismiss="alert"></button>
        </div>
      {% endfor %}
    {% endwith %}
    {% block content %}{% endblock %}
  </main>

  <script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/js/bootstrap.bundle.min.js"></script>
  <script>
  // Auto-soumission des formulaires marqués data-autosubmit.
  // Garde le bouton de filtre visible — l'auto-submit est juste un raccourci.
  (function () {
    var forms = document.querySelectorAll('form[data-autosubmit]');
    forms.forEach(function (form) {
      var t = null;
      function trigger(delay) {
        clearTimeout(t);
        t = setTimeout(function () { form.submit(); }, delay);
      }
      form.querySelectorAll('input, select').forEach(function (el) {
        var type = (el.type || '').toLowerCase();
        if (type === 'submit' || type === 'button' || type === 'hidden') return;
        if (el.tagName === 'SELECT'
            || type === 'checkbox' || type === 'radio'
            || type === 'date' || type === 'number') {
          el.addEventListener('change', function () { trigger(150); });
        } else {
          // Inputs texte : debounce 400 ms.
          el.addEventListener('input', function () { trigger(400); });
        }
      });
    });
  })();
  </script>
  {% block scripts %}{% endblock %}
</body>
</html>
"""

DASHBOARD_TPL = r"""
{% extends base %}
{% block title %}Dashboard{% endblock %}
{% block content %}
<h2 class="mb-4"><i class="bi bi-speedometer2"></i> Tableau de bord</h2>

<div class="row g-3 mb-4">
  <div class="col-md-3">
    <div class="card text-bg-primary"><div class="card-body">
      <h6 class="text-uppercase small">Élèves actifs</h6>
      <h2 class="mb-0">{{ nb_eleves }}</h2>
    </div></div>
  </div>
  <div class="col-md-3">
    <div class="card text-bg-success"><div class="card-body">
      <h6 class="text-uppercase small">Professeurs</h6>
      <h2 class="mb-0">{{ nb_profs }}</h2>
    </div></div>
  </div>
  <div class="col-md-3">
    <div class="card text-bg-info"><div class="card-body">
      <h6 class="text-uppercase small">Paiements</h6>
      <h2 class="mb-0">{{ nb_paiements }}</h2>
    </div></div>
  </div>
  <div class="col-md-3">
    <div class="card {% if nb_retard %}text-bg-danger{% else %}text-bg-secondary{% endif %}">
      <div class="card-body">
        <h6 class="text-uppercase small">Retardataires</h6>
        <h2 class="mb-0">{{ nb_retard }}</h2>
      </div>
    </div>
  </div>
</div>

<div class="row g-3">
  <div class="col-md-3">
    <a href="{{ url_for('professeurs') }}" class="card dash-tile text-decoration-none">
      <div class="card-body text-center py-4">
        <i class="bi bi-person-badge display-4 text-info"></i>
        <h5 class="mt-2">Professeurs</h5>
        <p class="text-muted small mb-0">Ajouter / modifier / lister</p>
      </div>
    </a>
  </div>
  <div class="col-md-3">
    <a href="{{ url_for('liste_eleves') }}" class="card dash-tile text-decoration-none">
      <div class="card-body text-center py-4">
        <i class="bi bi-people-fill display-4 text-primary"></i>
        <h5 class="mt-2">Élèves actifs</h5>
        <p class="text-muted small mb-0">Lister, filtrer, payer</p>
      </div>
    </a>
  </div>
  <div class="col-md-3">
    <a href="{{ url_for('etat_paiements') }}" class="card dash-tile text-decoration-none">
      <div class="card-body text-center py-4">
        <i class="bi bi-cash-coin display-4 text-success"></i>
        <h5 class="mt-2">État paiements</h5>
        <p class="text-muted small mb-0">Historique & reçus PDF</p>
      </div>
    </a>
  </div>
  <div class="col-md-3">
    <a href="{{ url_for('archives') }}" class="card dash-tile text-decoration-none">
      <div class="card-body text-center py-4">
        <i class="bi bi-archive-fill display-4 text-secondary"></i>
        <h5 class="mt-2">Archives</h5>
        <p class="text-muted small mb-0">Anciens élèves par niveau</p>
      </div>
    </a>
  </div>
  <div class="col-md-4">
    <a href="{{ url_for('ajouter_eleve') }}" class="card dash-tile text-decoration-none">
      <div class="card-body text-center py-4">
        <i class="bi bi-person-plus-fill display-4 text-success"></i>
        <h5 class="mt-2">Nouvel élève</h5>
        <p class="text-muted small mb-0">Inscription + reçu</p>
      </div>
    </a>
  </div>
  <div class="col-md-4">
    <a href="{{ url_for('quick_pay') }}" class="card dash-tile text-decoration-none">
      <div class="card-body text-center py-4">
        <i class="bi bi-lightning-charge-fill display-4 text-warning"></i>
        <h5 class="mt-2">Encaissement rapide</h5>
        <p class="text-muted small mb-0">Recherche + payer + reçu</p>
      </div>
    </a>
  </div>
  <div class="col-md-4">
    <a href="{{ url_for('liste_eleves', retard=1) }}" class="card dash-tile text-decoration-none">
      <div class="card-body text-center py-4">
        <i class="bi bi-exclamation-triangle-fill display-4 text-danger"></i>
        <h5 class="mt-2">Retardataires</h5>
        <p class="text-muted small mb-0">Liste filtrée + impression</p>
      </div>
    </a>
  </div>
  <div class="col-md-4">
    <a href="{{ url_for('emploi_du_temps') }}" class="card dash-tile text-decoration-none">
      <div class="card-body text-center py-4">
        <i class="bi bi-calendar-week display-4 text-info"></i>
        <h5 class="mt-2">Emploi du temps</h5>
        <p class="text-muted small mb-0">Gestion hebdomadaire</p>
      </div>
    </a>
  </div>
</div>
{% endblock %}
"""

PROFESSEURS_TPL = r"""
{% extends base %}
{% block title %}Professeurs{% endblock %}
{% block content %}
<div class="row g-4">
  <div class="col-lg-5">
    <div class="card">
      <div class="card-header text-bg-primary">
        <i class="bi bi-plus-circle"></i> Ajouter un enseignant
      </div>
      <div class="card-body">
        <form method="post">
          <div class="mb-3">
            <label class="form-label">Nom <span class="text-danger">*</span></label>
            <input type="text" name="nom" class="form-control" required>
          </div>
          <div class="mb-3">
            <label class="form-label">Prénom <span class="text-danger">*</span></label>
            <input type="text" name="prenom" class="form-control" required>
          </div>
          <div class="mb-3">
            <label class="form-label">Matière <span class="text-danger">*</span></label>
            <select name="matiere" class="form-select" required>
              <option value="">-- Choisir --</option>
              {% for m in matieres %}<option value="{{ m }}">{{ m }}</option>{% endfor %}
            </select>
          </div>
          <div class="mb-3">
            <label class="form-label">Niveaux scolaires <span class="text-danger">*</span></label>
            <div class="d-flex flex-wrap gap-2 p-2 rounded"
                 style="background:#111; border:1px solid #333;">
              {% for n in niveaux %}
                <div class="form-check">
                  <input class="form-check-input" type="checkbox"
                         name="niveaux" value="{{ n }}"
                         id="add-niv-{{ n }}">
                  <label class="form-check-label" for="add-niv-{{ n }}">{{ n }}</label>
                </div>
              {% endfor %}
            </div>
            <div class="form-text text-muted">Cochez tous les niveaux enseignés.</div>
          </div>
          <div class="mb-3">
            <label class="form-label">Groupes</label>
            <input type="text" name="groupes" class="form-control"
                   placeholder="ex: Groupe Alpha, Soutien Soir">
            <div class="form-text text-muted">
              Séparés par virgule. Vous pourrez en ajouter d'autres via Modifier.
            </div>
          </div>
          <button class="btn btn-primary w-100">
            <i class="bi bi-check-lg"></i> Enregistrer
          </button>
        </form>
      </div>
    </div>
  </div>

  <div class="col-lg-7">
    <div class="card">
      <div class="card-header fw-semibold">
        <i class="bi bi-list-ul"></i> Liste des enseignants
        <span class="badge bg-secondary float-end">{{ enseignants|length }}</span>
      </div>

      <div class="card-body py-2 border-bottom">
        <form method="get" class="row g-2 align-items-end" data-autosubmit>
          <div class="col-md-4">
            <label class="form-label small mb-1">Filtre niveau</label>
            <select name="niveau" class="form-select form-select-sm">
              <option value="">— Tous —</option>
              {% for n in niveaux %}
                <option value="{{ n }}" {% if n == filtre_niveau %}selected{% endif %}>{{ n }}</option>
              {% endfor %}
            </select>
          </div>
          <div class="col-md-4">
            <label class="form-label small mb-1">Filtre matière</label>
            <select name="matiere" class="form-select form-select-sm">
              <option value="">— Toutes —</option>
              {% for m in matieres %}
                <option value="{{ m }}" {% if m == filtre_matiere %}selected{% endif %}>{{ m }}</option>
              {% endfor %}
            </select>
          </div>
          <div class="col-md-4 d-flex gap-2">
            <button class="btn btn-primary btn-sm flex-grow-1">
              <i class="bi bi-funnel"></i> Filtrer
            </button>
            <a href="{{ url_for('professeurs') }}" class="btn btn-outline-secondary btn-sm">
              <i class="bi bi-x-circle"></i>
            </a>
          </div>
        </form>
      </div>

      <div class="table-responsive">
        <table class="table table-striped align-middle mb-0">
          <thead>
            <tr>
              <th>Nom</th><th>Prénom</th><th>Matière</th>
              <th>Niveaux</th><th>Groupes</th><th class="text-end">Actions</th>
            </tr>
          </thead>
          <tbody>
            {% for e in enseignants %}
            <tr>
              <td>{{ e.nom }}</td>
              <td>{{ e.prenom }}</td>
              <td><span class="badge badge-mat">{{ e.matiere }}</span></td>
              <td>
                {% for n in e.niveaux %}
                  <span class="badge badge-niv">{{ n }}</span>
                {% else %}
                  <span class="text-muted small">—</span>
                {% endfor %}
              </td>
              <td>
                {% for g in e.groupes %}
                  <span class="badge badge-grp">{{ g }}</span>
                {% else %}
                  <span class="text-muted small">—</span>
                {% endfor %}
              </td>
              <td class="text-end text-nowrap">
                <a class="btn btn-sm btn-outline-primary"
                   href="{{ url_for('modifier_professeur', id_prof=e.id_prof) }}"
                   title="Modifier">
                  <i class="bi bi-pencil"></i>
                </a>
                <form method="post" class="d-inline"
                      action="{{ url_for('supprimer_professeur', id_prof=e.id_prof) }}"
                      onsubmit="return confirm('Supprimer cet enseignant ?');">
                  <button class="btn btn-sm btn-outline-danger"><i class="bi bi-trash"></i></button>
                </form>
              </td>
            </tr>
            {% else %}
            <tr><td colspan="6" class="text-center text-muted py-4">Aucun enseignant</td></tr>
            {% endfor %}
          </tbody>
        </table>
      </div>
    </div>
  </div>
</div>
{% endblock %}
"""

PROF_MODIFIER_TPL = r"""
{% extends base %}
{% block title %}Modifier prof{% endblock %}
{% block content %}
<div class="card mx-auto" style="max-width: 720px;">
  <div class="card-header text-bg-primary">
    <i class="bi bi-pencil-square"></i>
    Modifier {{ prof.prenom }} {{ prof.nom }}
  </div>
  <div class="card-body">
    <form method="post">
      <div class="row g-3">
        <div class="col-md-6">
          <label class="form-label">Nom <span class="text-danger">*</span></label>
          <input type="text" name="nom" class="form-control" required value="{{ prof.nom }}">
        </div>
        <div class="col-md-6">
          <label class="form-label">Prénom <span class="text-danger">*</span></label>
          <input type="text" name="prenom" class="form-control" required value="{{ prof.prenom }}">
        </div>
        <div class="col-md-6">
          <label class="form-label">Matière <span class="text-danger">*</span></label>
          <select name="matiere" class="form-select" required>
            <option value="">-- Choisir --</option>
            {% for m in matieres %}
              <option value="{{ m }}" {% if m == prof.matiere %}selected{% endif %}>{{ m }}</option>
            {% endfor %}
          </select>
        </div>
        <div class="col-md-6">
          <label class="form-label">Niveaux scolaires <span class="text-danger">*</span></label>
          <div class="d-flex flex-wrap gap-2 p-2 rounded"
               style="background:#111; border:1px solid #333;">
            {% for n in niveaux %}
              <div class="form-check">
                <input class="form-check-input" type="checkbox"
                       name="niveaux" value="{{ n }}"
                       id="edit-niv-{{ n }}"
                       {% if n in niveaux_actuels %}checked{% endif %}>
                <label class="form-check-label" for="edit-niv-{{ n }}">{{ n }}</label>
              </div>
            {% endfor %}
          </div>
          <div class="form-text text-muted">Cochez tous les niveaux enseignés.</div>
        </div>
        <div class="col-12">
          <label class="form-label">Groupes</label>
          <textarea name="groupes" class="form-control" rows="3"
                    placeholder="Un groupe par ligne ou séparés par virgule">{{ groupes_text }}</textarea>
          <div class="form-text text-muted">
            Le même prof peut appartenir à plusieurs groupes —
            séparez par virgule (ou retour à la ligne). Liste actuelle :
            {% if groupes_actuels %}
              {% for g in groupes_actuels %}<span class="badge badge-grp">{{ g }}</span> {% endfor %}
            {% else %}
              <em>aucun</em>
            {% endif %}
          </div>
        </div>
      </div>

      <div class="mt-4 d-flex gap-2">
        <button class="btn btn-primary"><i class="bi bi-check-lg"></i> Enregistrer</button>
        <a href="{{ url_for('professeurs') }}" class="btn btn-secondary">
          <i class="bi bi-x-lg"></i> Annuler
        </a>
      </div>
    </form>
  </div>
</div>
{% endblock %}
"""

ELEVES_TPL = r"""
{% extends base %}
{% block title %}Élèves{% endblock %}
{% block content %}
<!-- Entête imprimée (visible uniquement à l'impression) -->
<div class="d-none d-print-block mb-3 pb-2"
     style="border-bottom:2px solid #000;">
  <div class="d-flex align-items-center gap-3">
    <img src="{{ url_for('logo') }}" alt="logo"
         style="height:60px;width:60px;object-fit:cover;border-radius:6px;">
    <div>
      <h2 class="m-0" style="color:#000;">{{ app_name }}</h2>
      <h4 class="m-0" style="color:#000;">
        {% if filtre_retard %}Liste des Retardataires{% else %}Liste des Élèves{% endif %}
      </h4>
      <small style="color:#000;">
        Imprimé le {{ date_now }}
        {% if filtre_niveau %} — Niveau : {{ filtre_niveau }}{% endif %}
        {% if filtre_matiere %} — Matière : {{ filtre_matiere }}{% endif %}
        {% if filtre_groupe %} — Groupe : {{ filtre_groupe }}{% endif %}
      </small>
    </div>
  </div>
</div>

<div class="d-flex justify-content-between align-items-center mb-3">
  <h3 class="mb-0">
    <i class="bi bi-people-fill"></i> Élèves
    <span class="badge bg-secondary">{{ eleves|length }}</span>
    {% if nb_retard > 0 %}
      <span class="badge bg-danger">{{ nb_retard }} en retard</span>
    {% endif %}
  </h3>
  <div class="d-flex gap-2 no-print">
    <button type="button" class="btn btn-outline-light" onclick="window.print();">
      <i class="bi bi-printer"></i> Imprimer Liste Retardataires
    </button>
    <a href="{{ url_for('ajouter_eleve') }}" class="btn btn-success">
      <i class="bi bi-plus-lg"></i> Ajouter un élève
    </a>
  </div>
</div>

<form method="get" class="card card-body mb-3 no-print" data-autosubmit>
  <div class="row g-2 align-items-end">
    <div class="col-md-3">
      <label class="form-label small mb-1">Recherche</label>
      <input type="text" name="q" value="{{ recherche }}" class="form-control"
             placeholder="Nom ou prénom...">
    </div>
    <div class="col-md-2">
      <label class="form-label small mb-1">Niveau</label>
      <select name="niveau" class="form-select">
        <option value="">— Tous —</option>
        {% for n in niveaux %}
          <option value="{{ n }}" {% if n == filtre_niveau %}selected{% endif %}>{{ n }}</option>
        {% endfor %}
      </select>
    </div>
    <div class="col-md-3">
      <label class="form-label small mb-1">Matière</label>
      <select name="matiere" class="form-select">
        <option value="">— Toutes —</option>
        {% for m in matieres %}
          <option value="{{ m }}" {% if m == filtre_matiere %}selected{% endif %}>{{ m }}</option>
        {% endfor %}
      </select>
    </div>
    <div class="col-md-2">
      <label class="form-label small mb-1">Professeur</label>
      <select name="prof" class="form-select">
        <option value="">— Tous —</option>
        {% for p in profs_filter %}
          <option value="{{ p.id_prof }}" {% if p.id_prof|string == filtre_prof %}selected{% endif %}>
            {{ p.prenom }} {{ p.nom }} ({{ p.matiere }}{% if p.niveaux %}, {{ p.niveaux|join(', ') }}{% endif %})
          </option>
        {% endfor %}
      </select>
    </div>
    <div class="col-md-2">
      <label class="form-label small mb-1">Groupe</label>
      <select name="groupe" class="form-select">
        <option value="">— Tous —</option>
        {% for g in groupes_all %}
          <option value="{{ g }}" {% if g == filtre_groupe %}selected{% endif %}>{{ g }}</option>
        {% endfor %}
      </select>
    </div>
    <div class="col-md-1">
      <div class="form-check mt-2">
        <input class="form-check-input" type="checkbox" name="retard" value="1"
               id="retard" {% if filtre_retard %}checked{% endif %}>
        <label class="form-check-label small" for="retard">Retard</label>
      </div>
    </div>
    <div class="col-12 d-flex gap-2">
      <button class="btn btn-primary"><i class="bi bi-funnel"></i> Filtrer</button>
      <a href="{{ url_for('liste_eleves') }}" class="btn btn-outline-secondary">
        <i class="bi bi-x-circle"></i> Réinitialiser
      </a>
    </div>
  </div>
</form>

<div class="card">
  <div class="table-responsive">
    <table class="table table-striped align-middle mb-0">
      <thead>
        <tr>
          <th>#</th><th>Nom</th><th>Prénom</th>
          <th>Niveau</th>
          <th>Inscriptions</th>
          <th class="no-print">Téléphones</th>
          <th>Inscription</th><th>Prochain paiement</th>
          <th class="no-print">Mensuel</th><th class="no-print">Reste</th>
          <th class="text-end no-print">Actions</th>
        </tr>
      </thead>
      <tbody>
        {% for e in eleves %}
        <tr {% if e.en_retard %}class="table-warning"{% endif %}>
          <td>
            {% if e.en_retard %}
              <i class="bi bi-exclamation-triangle-fill text-danger"></i>
            {% endif %}
            {{ loop.index }}
          </td>
          <td>{{ e.nom }}</td>
          <td>{{ e.prenom }}</td>
          <td><span class="badge badge-niv">{{ e.niveau or '-' }}</span></td>
          <td>
            {% if e.inscriptions %}
              {% for ins in e.inscriptions %}
                <div class="mb-1 small">
                  <span class="badge badge-mat">{{ ins.matiere }}</span>
                  — {{ ins.prenom }} {{ ins.nom }}
                  {% if ins.nom_groupe %}
                    <span class="badge badge-grp">{{ ins.nom_groupe }}</span>
                  {% endif %}
                  {% for n in ins.niveaux %}
                    <span class="badge badge-niv">{{ n }}</span>
                  {% endfor %}
                </div>
              {% endfor %}
            {% else %}
              <span class="text-muted small">Aucune inscription</span>
            {% endif %}
          </td>
          <td class="no-print"><small>
            {{ e.telephone1 or '' }}{% if e.telephone2 %}<br>{{ e.telephone2 }}{% endif %}
          </small></td>
          <td><small>{{ e.date_inscription.strftime('%Y-%m-%d') if e.date_inscription else '' }}</small></td>
          <td><small>
            {{ e.date_paiement_suivant.strftime('%Y-%m-%d') if e.date_paiement_suivant else '' }}
          </small></td>
          <td class="no-print">{{ '%.2f'|format(e.montant_mensuel or 0) }}</td>
          <td class="no-print">
            {% if (e.reste or 0) > 0 %}
              <span class="badge bg-danger">{{ '%.2f'|format(e.reste) }}</span>
            {% else %}
              <span class="badge bg-success">0.00</span>
            {% endif %}
          </td>
          <td class="text-nowrap text-end no-print">
            <a class="btn btn-sm btn-success" href="{{ url_for('payer', id_eleve=e.id_eleve) }}" title="Payer">
              <i class="bi bi-cash-coin"></i>
            </a>
            <a class="btn btn-sm btn-outline-primary"
               href="{{ url_for('modifier_eleve', id_eleve=e.id_eleve) }}" title="Modifier">
              <i class="bi bi-pencil"></i>
            </a>
            <button type="button" class="btn btn-sm btn-outline-danger"
                    onclick='openArchive({{ e.id_eleve }}, {{ (e.prenom ~ " " ~ e.nom)|tojson }})'
                    title="Archiver">
              <i class="bi bi-trash"></i>
            </button>
          </td>
        </tr>
        {% else %}
        <tr><td colspan="11" class="text-center text-muted py-4">Aucun élève</td></tr>
        {% endfor %}
      </tbody>
    </table>
  </div>
</div>

<!-- Modal d'archivage -->
<div class="modal fade no-print" id="archiveModal" tabindex="-1">
  <div class="modal-dialog">
    <form method="post" id="archiveForm">
      <div class="modal-content">
        <div class="modal-header text-bg-danger">
          <h5 class="modal-title"><i class="bi bi-archive"></i> Archiver l'élève</h5>
          <button type="button" class="btn-close btn-close-white" data-bs-dismiss="modal"></button>
        </div>
        <div class="modal-body">
          <p>Vous allez archiver <strong id="archiveStudentName"></strong>.</p>
          <p class="text-muted small mb-3">
            L'élève ne sera pas supprimé définitivement : il sera déplacé dans la
            table <em>Archives</em> avec son niveau scolaire pour traçabilité.
          </p>
          <label class="form-label">Niveau scolaire <span class="text-danger">*</span></label>
          <select name="niveau_archive" class="form-select" required>
            <option value="">-- Choisir --</option>
            {% for n in niveaux %}
              <option value="{{ n }}">{{ n }}</option>
            {% endfor %}
          </select>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-secondary" data-bs-dismiss="modal">Annuler</button>
          <button type="submit" class="btn btn-danger">
            <i class="bi bi-check-lg"></i> Confirmer l'archivage
          </button>
        </div>
      </div>
    </form>
  </div>
</div>
{% endblock %}
{% block scripts %}
<script>
function openArchive(id, name) {
  document.getElementById('archiveStudentName').textContent = name;
  document.getElementById('archiveForm').action = '/eleves/archiver/' + id;
  new bootstrap.Modal(document.getElementById('archiveModal')).show();
}
</script>
{% endblock %}
"""

FORM_ELEVE_TPL = r"""
{% extends base %}
{% block title %}{{ 'Modifier' if eleve else 'Ajouter' }} un élève{% endblock %}
{% block content %}
<div class="card">
  <div class="card-header text-bg-primary">
    <i class="bi {{ 'bi-pencil-square' if eleve else 'bi-person-plus' }}"></i>
    {{ 'Modifier' if eleve else 'Ajouter' }} un élève
  </div>
  <div class="card-body">
    <form method="post">
      <div class="row g-3">
        <div class="col-md-4">
          <label class="form-label">Nom <span class="text-danger">*</span></label>
          <input type="text" name="nom" class="form-control" required value="{{ eleve.nom if eleve else '' }}">
        </div>
        <div class="col-md-4">
          <label class="form-label">Prénom <span class="text-danger">*</span></label>
          <input type="text" name="prenom" class="form-control" required value="{{ eleve.prenom if eleve else '' }}">
        </div>
        <div class="col-md-4">
          <label class="form-label">Niveau scolaire <span class="text-danger">*</span></label>
          <select name="niveau" id="eleveNiveau" class="form-select" required>
            <option value="">-- Choisir --</option>
            {% for n in niveaux %}
              <option value="{{ n }}" {% if eleve and eleve.niveau == n %}selected{% endif %}>{{ n }}</option>
            {% endfor %}
          </select>
          <div class="form-text text-muted">
            Le choix du niveau filtre automatiquement les profs ci-dessous.
          </div>
        </div>

        <div class="col-md-6">
          <label class="form-label">Téléphone 1</label>
          <input type="text" name="telephone1" class="form-control"
                 value="{{ eleve.telephone1 or '' if eleve else '' }}">
        </div>
        <div class="col-md-6">
          <label class="form-label">Téléphone 2</label>
          <input type="text" name="telephone2" class="form-control"
                 value="{{ eleve.telephone2 or '' if eleve else '' }}">
        </div>

        <div class="col-md-3">
          <label class="form-label">Date d'inscription</label>
          <input type="date" name="date_inscription" class="form-control"
                 value="{{ eleve.date_inscription.strftime('%Y-%m-%d') if eleve and eleve.date_inscription else today }}">
          <div class="form-text text-muted">Auto = aujourd'hui</div>
        </div>
        <div class="col-md-3">
          <label class="form-label">Prochain paiement</label>
          <input type="date" name="date_paiement_suivant" class="form-control"
                 value="{{ eleve.date_paiement_suivant.strftime('%Y-%m-%d') if eleve and eleve.date_paiement_suivant else next_month }}">
          <div class="form-text text-muted">Auto = aujourd'hui + 1 mois</div>
        </div>
        <div class="col-md-3">
          <label class="form-label">Montant mensuel <span class="text-danger">*</span></label>
          <input type="number" step="50" min="50" name="montant_mensuel" class="form-control"
                 required
                 value="{{ eleve.montant_mensuel if eleve else '' }}">
          <div class="form-text text-muted">Obligatoire. Pas de 50.</div>
        </div>
        <div class="col-md-3">
          <label class="form-label">Reste à payer</label>
          <input type="number" step="0.01" name="reste" class="form-control"
                 value="{{ eleve.reste if eleve else 0 }}">
        </div>

        <div class="col-12">
          <label class="form-label fw-semibold">
            Inscriptions (un élève peut avoir plusieurs matières / profs)
          </label>
          <div class="card">
            <div class="card-body">
              <div class="form-text text-muted mb-2">
                La liste se filtre automatiquement selon le niveau scolaire
                de l'élève sélectionné ci-dessus.
              </div>

              <div class="prof-list" id="profList">
                {% if enseignants %}
                  <div class="row g-2">
                  {% for p in enseignants %}
                    <div class="col-md-6 prof-item"
                         data-niveaux="{{ ',' ~ (p.niveaux|join(',')) ~ ',' }}">
                      <div class="border rounded p-2"
                           style="border-color:#333 !important;">
                        <div class="form-check">
                          <input class="form-check-input prof-check" type="checkbox"
                                 name="profs" value="{{ p.id_prof }}"
                                 id="prof-{{ p.id_prof }}"
                                 data-prof="{{ p.id_prof }}"
                                 {% if p.id_prof in profs_lies %}checked{% endif %}>
                          <label class="form-check-label" for="prof-{{ p.id_prof }}">
                            <strong>{{ p.prenom }} {{ p.nom }}</strong>
                            <span class="badge badge-mat">{{ p.matiere }}</span>
                            {% for n in p.niveaux %}
                              <span class="badge badge-niv">{{ n }}</span>
                            {% endfor %}
                          </label>
                        </div>
                        {% if p.groupes %}
                          <div class="mt-2 ms-4">
                            <label class="form-label small mb-1 text-muted">
                              Groupe :
                            </label>
                            <select name="groupe_{{ p.id_prof }}"
                                    class="form-select form-select-sm prof-groupe">
                              <option value="">— Aucun —</option>
                              {% for g in p.groupes %}
                                <option value="{{ g }}"
                                  {% if groupe_par_prof.get(p.id_prof) == g %}selected{% endif %}>
                                  {{ g }}
                                </option>
                              {% endfor %}
                            </select>
                          </div>
                        {% else %}
                          <div class="mt-1 ms-4 text-muted small">
                            <em>Pas de groupe défini pour ce prof.</em>
                          </div>
                        {% endif %}
                      </div>
                    </div>
                  {% endfor %}
                  </div>
                {% else %}
                  <div class="text-muted">
                    Aucun enseignant — ajoutes-en d'abord depuis la page Professeurs.
                  </div>
                {% endif %}
              </div>
            </div>
          </div>
        </div>
      </div>

      <div class="mt-4 d-flex gap-2">
        <button class="btn btn-primary"><i class="bi bi-check-lg"></i> Enregistrer</button>
        <a href="{{ url_for('liste_eleves') }}" class="btn btn-secondary">
          <i class="bi bi-x-lg"></i> Annuler
        </a>
      </div>
    </form>
  </div>
</div>
{% endblock %}
{% block scripts %}
<script>
(function () {
  var eleveNiveau = document.getElementById('eleveNiveau');
  var items = document.querySelectorAll('.prof-item');
  if (!items.length) return;
  function apply() {
    var v = eleveNiveau ? eleveNiveau.value : '';
    items.forEach(function (el) {
      if (!v) {
        el.style.display = '';
        return;
      }
      var tags = el.getAttribute('data-niveaux') || '';
      el.style.display = tags.indexOf(',' + v + ',') >= 0 ? '' : 'none';
    });
  }
  if (eleveNiveau) eleveNiveau.addEventListener('change', apply);
  apply();
})();
</script>
{% endblock %}
"""

PAYER_TPL = r"""
{% extends base %}
{% block title %}Payer{% endblock %}
{% block content %}
<div class="card mx-auto" style="max-width: 720px;">
  <div class="card-header text-bg-success">
    <i class="bi bi-cash-coin"></i> Encaisser un paiement
  </div>
  <div class="card-body">
    <dl class="row mb-3">
      <dt class="col-sm-4">Nom</dt>
      <dd class="col-sm-8">{{ eleve.nom }}</dd>
      <dt class="col-sm-4">Prénom</dt>
      <dd class="col-sm-8">{{ eleve.prenom }}</dd>
      <dt class="col-sm-4">Tag (niveau)</dt>
      <dd class="col-sm-8"><span class="badge badge-niv">{{ eleve.niveau or '-' }}</span></dd>
      <dt class="col-sm-4">Téléphone</dt>
      <dd class="col-sm-8">
        {{ eleve.telephone1 or '-' }}
        {% if eleve.telephone2 %} / {{ eleve.telephone2 }}{% endif %}
      </dd>
      <dt class="col-sm-4">Mensuel théorique</dt>
      <dd class="col-sm-8">{{ '%.2f'|format(eleve.montant_mensuel or 0) }}</dd>
      <dt class="col-sm-4">Reste actuel</dt>
      <dd class="col-sm-8">
        {% if (eleve.reste or 0) > 0 %}
          <span class="badge bg-danger">{{ '%.2f'|format(eleve.reste) }}</span>
        {% else %}
          <span class="badge bg-success">0.00</span>
        {% endif %}
      </dd>
      <dt class="col-sm-4">Mois couvert (auto)</dt>
      <dd class="col-sm-8"><span class="badge bg-info">{{ mois_auto }}</span></dd>
    </dl>

    {% if not profs_dispo %}
      <div class="alert alert-warning">
        Aucun professeur n'est tagué pour le niveau
        <strong>{{ eleve.niveau or '?' }}</strong>. Ajoutez d'abord des
        enseignants depuis la page Professeurs.
      </div>
    {% else %}
    <form method="post">
      <div class="row g-3">
        <div class="col-12">
          <label class="form-label fw-semibold">
            Professeurs (niveau {{ eleve.niveau or '-' }}) <span class="text-danger">*</span>
          </label>
          <div class="form-text text-muted mb-2">
            Tous les profs taggués <strong>{{ eleve.niveau or '-' }}</strong>
            ({{ profs_dispo|length }}). Les profs déjà liés à l'élève sont
            <span class="badge bg-success">pré-cochés</span> avec leur groupe.
            Vous pouvez en cocher plusieurs.
          </div>
          <div class="card">
            <div class="card-body p-2">
              {% for p in profs_dispo %}
                <div class="py-2 px-2 border-bottom"
                     style="border-color:#2a2a2a !important;">
                  <div class="form-check">
                    <input class="form-check-input" type="checkbox" name="id_profs"
                           id="payprof-{{ p.id_prof }}" value="{{ p.id_prof }}"
                           {% if p.deja_inscrit %}checked{% endif %}>
                    <label class="form-check-label w-100" for="payprof-{{ p.id_prof }}">
                      <span class="badge badge-mat">{{ p.matiere }}</span>
                      <strong>{{ p.prenom }} {{ p.nom }}</strong>
                      {% if p.deja_inscrit %}
                        <span class="badge bg-success">Déjà inscrit</span>
                        {% if p.groupe_inscrit %}
                          <span class="badge badge-grp">{{ p.groupe_inscrit }}</span>
                        {% endif %}
                      {% else %}
                        <span class="badge bg-secondary">Non inscrit</span>
                      {% endif %}
                      {% for n in p.niveaux %}
                        <span class="badge badge-niv">{{ n }}</span>
                      {% endfor %}
                    </label>
                  </div>
                  {% if p.groupes %}
                    <div class="mt-2 ms-4">
                      <label class="form-label small mb-1 text-muted">
                        Groupe :
                      </label>
                      <select name="groupe_{{ p.id_prof }}"
                              class="form-select form-select-sm">
                        <option value="">— Aucun —</option>
                        {% for g in p.groupes %}
                          <option value="{{ g }}"
                            {% if p.groupe_inscrit == g %}selected{% endif %}>
                            {{ g }}
                          </option>
                        {% endfor %}
                      </select>
                    </div>
                  {% endif %}
                </div>
              {% endfor %}
            </div>
          </div>
        </div>
        <div class="col-12">
          <label class="form-label">Montant total encaissé (tous profs) <span class="text-danger">*</span></label>
          <input type="number" step="0.01" min="0" name="montant" class="form-control"
                 value="" required autofocus
                 placeholder="ex : {{ '%.2f'|format(eleve.montant_mensuel or 0) }}">
          <div class="form-text text-muted">
            Saisissez le <strong>total</strong> encaissé pour l'ensemble des
            profs cochés. Ce montant sera réparti équitablement entre eux.
          </div>
        </div>
        <div class="col-12">
          <label class="form-label">
            Code de vérification <span class="text-danger">*</span>
          </label>
          <input type="text" name="code_verif" class="form-control font-monospace"
                 required maxlength="10" autocomplete="off"
                 placeholder="Saisissez 0000 pour confirmer">
          <div class="form-text text-muted">
            Sécurité : tapez <code>0000</code> pour valider le paiement.
          </div>
        </div>
      </div>

      <div class="mt-4 d-flex gap-2">
        <button class="btn btn-success">
          <i class="bi bi-check-lg"></i> Confirmer & imprimer le reçu
        </button>
        <a href="{{ url_for('liste_eleves') }}" class="btn btn-secondary">
          <i class="bi bi-x-lg"></i> Annuler
        </a>
      </div>
    </form>
    {% endif %}
  </div>
</div>
{% endblock %}
"""

ETAT_PAIEMENTS_TPL = r"""
{% extends base %}
{% block title %}Paiements{% endblock %}
{% block content %}
<h3 class="mb-3">
  <i class="bi bi-cash-coin"></i> État des paiements
  <span class="badge bg-secondary">{{ paiements|length }}</span>
</h3>

<form method="get" class="card card-body mb-3 no-print" data-autosubmit>
  <div class="row g-2 align-items-end">
    <div class="col-md-4">
      <label class="form-label small mb-1">Recherche élève</label>
      <input type="text" name="q" value="{{ recherche }}" class="form-control"
             placeholder="Nom ou prénom...">
    </div>
    <div class="col-md-3">
      <label class="form-label small mb-1">Niveau</label>
      <select name="niveau" class="form-select">
        <option value="">— Tous —</option>
        {% for n in niveaux %}
          <option value="{{ n }}" {% if n == filtre_niveau %}selected{% endif %}>{{ n }}</option>
        {% endfor %}
      </select>
    </div>
    <div class="col-md-3">
      <label class="form-label small mb-1">Mois (YYYY-MM)</label>
      <input type="text" name="mois" value="{{ filtre_mois }}" class="form-control"
             placeholder="2025-01">
    </div>
    <div class="col-md-2 d-flex gap-2">
      <button class="btn btn-primary"><i class="bi bi-funnel"></i> Filtrer</button>
      <a href="{{ url_for('etat_paiements') }}" class="btn btn-outline-secondary">
        <i class="bi bi-x-circle"></i>
      </a>
    </div>
  </div>
</form>

<div class="card">
  <div class="table-responsive">
    <table class="table table-striped align-middle mb-0">
      <thead>
        <tr>
          <th>Date</th><th>Élève</th><th>Niveau</th>
          <th>Matières de l'élève</th>
          <th>Montant</th><th>Mois</th>
          <th class="text-end">Reçu</th>
        </tr>
      </thead>
      <tbody>
        {% for p in paiements %}
        <tr>
          <td>{{ p.date_paiement.strftime('%Y-%m-%d %H:%M') if p.date_paiement else '' }}</td>
          <td>{{ p.eleve_prenom }} {{ p.eleve_nom }}</td>
          <td><span class="badge badge-niv">{{ p.eleve_niveau or '-' }}</span></td>
          <td>
            {% set mats = matieres_par_eleve.get(p.id_eleve) %}
            {% if mats %}
              {% for m in mats %}
                <span class="badge badge-mat">{{ m }}</span>
              {% endfor %}
            {% else %}
              {# Élève archivé : on retombe sur le snapshot du paiement. #}
              <span class="badge badge-mat">{{ p.matiere or '-' }}</span>
              <small class="text-muted ms-1">(archivé)</small>
            {% endif %}
          </td>
          <td>{{ '%.2f'|format(p.montant or 0) }}</td>
          <td>{{ p.mois_couvert or '' }}</td>
          <td class="text-end">
            <a class="btn btn-sm btn-outline-primary"
               href="{{ url_for('recu_paiement', id_paiement=p.id_paiement) }}"
               target="_blank" title="Reçu PDF">
              <i class="bi bi-file-earmark-pdf"></i> PDF
            </a>
          </td>
        </tr>
        {% else %}
        <tr><td colspan="7" class="text-center text-muted py-4">Aucun paiement</td></tr>
        {% endfor %}
      </tbody>
    </table>
  </div>
</div>
{% endblock %}
"""

ARCHIVES_TPL = r"""
{% extends base %}
{% block title %}Archives{% endblock %}
{% block content %}
<h3 class="mb-3">
  <i class="bi bi-archive-fill"></i> Archives
  <span class="badge bg-secondary">{{ archives|length }}</span>
</h3>

<form method="get" class="card card-body mb-3" data-autosubmit>
  <div class="row g-2 align-items-end">
    <div class="col-md-4">
      <label class="form-label small mb-1">Filtrer par niveau scolaire</label>
      <select name="niveau" class="form-select">
        <option value="">— Tous les niveaux —</option>
        {% for n in niveaux %}
          <option value="{{ n }}" {% if n == filtre_niveau %}selected{% endif %}>{{ n }}</option>
        {% endfor %}
      </select>
    </div>
    <div class="col-md-4 d-flex gap-2">
      <button class="btn btn-primary"><i class="bi bi-funnel"></i> Filtrer</button>
      <a href="{{ url_for('archives') }}" class="btn btn-outline-secondary">
        <i class="bi bi-x-circle"></i> Réinit.
      </a>
    </div>
  </div>
</form>

<div class="card">
  <div class="table-responsive">
    <table class="table table-striped align-middle mb-0">
      <thead>
        <tr>
          <th>Nom complet</th>
          <th>Statut</th>
          <th>Téléphones</th>
          <th>Date archivage</th>
        </tr>
      </thead>
      <tbody>
        {% for a in archives %}
        <tr>
          <td>{{ a.prenom }} {{ a.nom }}</td>
          <td><span class="badge bg-secondary">Archivé - {{ a.niveau_archive or '?' }}</span></td>
          <td><small>
            {{ a.telephone1 or '' }}{% if a.telephone2 %}<br>{{ a.telephone2 }}{% endif %}
          </small></td>
          <td>{{ a.date_archivage.strftime('%Y-%m-%d %H:%M') if a.date_archivage else '' }}</td>
        </tr>
        {% else %}
        <tr><td colspan="4" class="text-center text-muted py-4">Aucun archive</td></tr>
        {% endfor %}
      </tbody>
    </table>
  </div>
</div>
{% endblock %}
"""


QUICK_PAY_TPL = r"""
{% extends base %}
{% block title %}Encaissement rapide{% endblock %}
{% block content %}
<h3 class="mb-3">
  <i class="bi bi-lightning-charge-fill text-warning"></i> Encaissement rapide
</h3>

<form method="get" class="card card-body mb-3" data-autosubmit>
  <div class="row g-2 align-items-end">
    <div class="col-md-3">
      <label class="form-label small mb-1">Niveau (tag)</label>
      <select name="niveau" class="form-select">
        <option value="">— Tous —</option>
        {% for n in niveaux %}
          <option value="{{ n }}" {% if n == filtre_niveau %}selected{% endif %}>{{ n }}</option>
        {% endfor %}
      </select>
    </div>
    <div class="col-md-3">
      <label class="form-label small mb-1">Nom</label>
      <input type="text" name="nom" value="{{ filtre_nom }}" class="form-control"
             placeholder="Nom de famille...">
    </div>
    <div class="col-md-3">
      <label class="form-label small mb-1">Prénom</label>
      <input type="text" name="prenom" value="{{ filtre_prenom }}" class="form-control"
             placeholder="Prénom...">
    </div>
    <div class="col-md-3 d-flex gap-2">
      <button class="btn btn-primary"><i class="bi bi-search"></i> Rechercher</button>
      <a href="{{ url_for('quick_pay') }}" class="btn btn-outline-secondary">
        <i class="bi bi-x-circle"></i>
      </a>
    </div>
  </div>
</form>

{% if eleves %}
  <div class="list-group">
    {% for e in eleves %}
      <a href="{{ url_for('payer', id_eleve=e.id_eleve) }}"
         class="list-group-item list-group-item-action d-flex justify-content-between align-items-center"
         style="background:#1a1a1a; color:#e9ecef; border-color:#2a2a2a;">
        <div>
          <strong>{{ e.prenom }} {{ e.nom }}</strong>
          <span class="badge badge-niv ms-2">{{ e.niveau or '-' }}</span>
          {% if e.en_retard %}
            <span class="badge bg-danger ms-1">Retard</span>
          {% endif %}
          {% if e.telephone1 %}
            <span class="text-muted small ms-2">
              <i class="bi bi-telephone"></i> {{ e.telephone1 }}
            </span>
          {% endif %}
        </div>
        <span>
          <small class="text-muted me-3">
            Mensuel : {{ '%.2f'|format(e.montant_mensuel or 0) }}
            · Reste : {{ '%.2f'|format(e.reste or 0) }}
          </small>
          <i class="bi bi-arrow-right-circle text-warning"></i>
        </span>
      </a>
    {% endfor %}
  </div>
{% else %}
  <div class="card card-body text-muted text-center py-4">
    {% if filtre_niveau or filtre_nom or filtre_prenom %}
      Aucun élève ne correspond aux filtres.
    {% else %}
      Choisissez un niveau ou tapez un nom/prénom pour commencer.
    {% endif %}
  </div>
{% endif %}
{% endblock %}
"""


EMPLOI_TPL = r"""
{% extends base %}
{% block title %}Emploi du temps{% endblock %}
{% block content %}
<!-- Entête imprimée -->
<div class="d-none d-print-block mb-3 pb-2"
     style="border-bottom:2px solid #000;">
  <div class="d-flex align-items-center gap-3">
    <img src="{{ url_for('logo') }}" alt="logo"
         style="height:60px;width:60px;object-fit:cover;border-radius:6px;">
    <div>
      <h2 class="m-0" style="color:#000;">{{ app_name }}</h2>
      <h4 class="m-0" style="color:#000;">
        Emploi du temps
        {% if prof_courant %}
          — {{ prof_courant.prenom }} {{ prof_courant.nom }} ({{ prof_courant.matiere }})
        {% endif %}
      </h4>
      <small style="color:#000;">Imprimé le {{ date_now }}</small>
    </div>
  </div>
</div>

<div class="d-flex justify-content-between align-items-center mb-3">
  <h3 class="mb-0">
    <i class="bi bi-calendar-week"></i> Gestion de l'emploi du temps de prof
    {% if prof_courant %}
      <span class="badge badge-mat ms-2">{{ prof_courant.matiere }}</span>
      <span class="badge bg-secondary">{{ nb_seances }} séances</span>
    {% endif %}
  </h3>
  <div class="d-flex gap-2 no-print">
    {% if prof_courant %}
    <button type="button" class="btn btn-outline-light" onclick="window.print();">
      <i class="bi bi-printer"></i> Imprimer
    </button>
    <button type="button" class="btn btn-success"
            data-bs-toggle="modal" data-bs-target="#addSeanceModal">
      <i class="bi bi-plus-lg"></i> Ajouter une séance
    </button>
    {% endif %}
  </div>
</div>

<!-- Filtre par prof (auto-submit + bouton) -->
<form method="get" class="card card-body mb-3 no-print" data-autosubmit>
  <div class="row g-2 align-items-end">
    <div class="col-md-8">
      <label class="form-label small mb-1">
        <i class="bi bi-funnel"></i> Filtrer par professeur
        <span class="text-danger">*</span>
      </label>
      <select name="prof" class="form-select" required>
        <option value="">— Choisir un professeur —</option>
        {% for p in profs %}
          <option value="{{ p.id_prof }}"
                  {% if prof_courant and prof_courant.id_prof == p.id_prof %}selected{% endif %}>
            {{ p.prenom }} {{ p.nom }} — {{ p.matiere }}
            {% if p.niveaux %}({{ p.niveaux|join(', ') }}){% endif %}
          </option>
        {% endfor %}
      </select>
    </div>
    <div class="col-md-4 d-flex gap-2">
      <button class="btn btn-primary"><i class="bi bi-funnel"></i> Filtrer</button>
      <a href="{{ url_for('emploi_du_temps') }}" class="btn btn-outline-secondary">
        <i class="bi bi-x-circle"></i>
      </a>
    </div>
  </div>
</form>

{% if not prof_courant %}
  <div class="card card-body text-center py-5">
    <i class="bi bi-arrow-up display-4 text-muted"></i>
    <h5 class="mt-3 text-muted">Choisissez un professeur ci-dessus</h5>
    <p class="text-muted mb-0">
      Sélectionnez un enseignant pour voir et gérer son emploi du temps.
    </p>
  </div>
{% else %}
  <div class="card no-print mb-3">
    <div class="card-body py-2">
      <small class="text-muted">
        <i class="bi bi-info-circle"></i>
        Vous gérez l'emploi du temps de
        <strong>{{ prof_courant.prenom }} {{ prof_courant.nom }}</strong>.
        Chaque séance est <strong>permanente</strong> et se répète chaque
        semaine. Vous pouvez ajouter <strong>plusieurs séances par jour</strong>
        et choisir librement les <strong>plages horaires</strong>
        (ex : 17:30 → 19:00).
      </small>
    </div>
  </div>

  <div class="card">
    <div class="table-responsive">
      <table class="table table-bordered align-middle mb-0"
             style="table-layout:fixed;">
        <thead>
          <tr>
            {% for j in jours %}
              <th class="text-center bg-dark text-light">{{ j }}</th>
            {% endfor %}
          </tr>
        </thead>
        <tbody>
          <tr>
            {% for j in jours %}
              <td style="vertical-align:top; min-height:200px;">
                {% set cell = seances_par_jour[j] %}
                {% if cell %}
                  {% for s in cell %}
                    <div class="p-2 mb-2 rounded text-white"
                         style="background:{{ s.couleur_hex }};font-size:.8rem;">
                      <div class="d-flex justify-content-between align-items-start">
                        <div class="flex-grow-1">
                          <div class="fw-bold mb-1">
                            <i class="bi bi-clock"></i>
                            {{ s.heure_debut }} – {{ s.heure_fin }}
                          </div>
                          <span class="badge bg-light text-dark">{{ s.matiere }}</span>
                          {% if s.nom_groupe %}
                            <span class="badge bg-dark">{{ s.nom_groupe }}</span>
                          {% endif %}
                        </div>
                        <form method="post"
                              action="{{ url_for('supprimer_seance', id_seance=s.id_seance) }}"
                              class="no-print d-inline"
                              onsubmit="return confirm('Supprimer cette séance ?');">
                          <input type="hidden" name="prof" value="{{ prof_courant.id_prof }}">
                          <button class="btn btn-sm btn-link text-white p-0 ms-1"
                                  title="Supprimer">
                            <i class="bi bi-x-circle"></i>
                          </button>
                        </form>
                      </div>
                    </div>
                  {% endfor %}
                {% else %}
                  <div class="text-muted text-center small py-3">—</div>
                {% endif %}
              </td>
            {% endfor %}
          </tr>
        </tbody>
      </table>
    </div>
  </div>

  <!-- Modal ajout séance (prof pré-rempli depuis le filtre) -->
  <div class="modal fade no-print" id="addSeanceModal" tabindex="-1">
    <div class="modal-dialog modal-lg">
      <form method="post" action="{{ url_for('ajouter_seance') }}">
        <div class="modal-content">
          <div class="modal-header text-bg-success">
            <h5 class="modal-title">
              <i class="bi bi-plus-circle"></i>
              Nouvelle séance pour {{ prof_courant.prenom }} {{ prof_courant.nom }}
            </h5>
            <button type="button" class="btn-close btn-close-white" data-bs-dismiss="modal"></button>
          </div>
          <div class="modal-body">
            <input type="hidden" name="id_prof" value="{{ prof_courant.id_prof }}">
            <div class="row g-3">
              <div class="col-md-12">
                <label class="form-label">Jour <span class="text-danger">*</span></label>
                <select name="jour" class="form-select" required>
                  {% for j in jours %}<option value="{{ j }}">{{ j }}</option>{% endfor %}
                </select>
              </div>
              <div class="col-md-6">
                <label class="form-label">Heure de début <span class="text-danger">*</span></label>
                <input type="time" name="heure_debut" class="form-control"
                       required value="08:00" step="300">
              </div>
              <div class="col-md-6">
                <label class="form-label">Heure de fin <span class="text-danger">*</span></label>
                <input type="time" name="heure_fin" class="form-control"
                       required value="10:00" step="300">
                <div class="form-text text-muted">
                  Plage libre, ex : 17:30 → 19:00.
                </div>
              </div>
              <div class="col-md-12">
                <label class="form-label">Couleur <span class="text-danger">*</span></label>
                <div class="d-flex flex-wrap gap-2 p-2 rounded"
                     style="background:#111; border:1px solid #333;">
                  {% for nom_c, hex_c in couleurs %}
                    <div class="form-check">
                      <input class="form-check-input" type="radio" name="couleur"
                             value="{{ nom_c }}" id="col-{{ nom_c }}"
                             {% if loop.first %}checked{% endif %}>
                      <label class="form-check-label" for="col-{{ nom_c }}">
                        <span class="badge"
                              style="background:{{ hex_c }};color:#fff;">{{ nom_c }}</span>
                      </label>
                    </div>
                  {% endfor %}
                </div>
              </div>
              <div class="col-12">
                <label class="form-label">Groupe (optionnel)</label>
                <select name="nom_groupe" class="form-select">
                  <option value="">— Aucun —</option>
                  {% for g in prof_courant.groupes %}
                    <option value="{{ g }}">{{ g }}</option>
                  {% endfor %}
                </select>
              </div>
            </div>
            <div class="alert alert-info mt-3 mb-0 small">
              <i class="bi bi-arrow-repeat"></i>
              Cette séance sera <strong>permanente</strong> et apparaîtra
              chaque semaine dans l'emploi du temps de ce prof.
            </div>
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-secondary" data-bs-dismiss="modal">Annuler</button>
            <button type="submit" class="btn btn-success">
              <i class="bi bi-check-lg"></i> Ajouter
            </button>
          </div>
        </div>
      </form>
    </div>
  </div>
{% endif %}
{% endblock %}
"""


LOGIN_TPL = r"""
<!doctype html>
<html lang="fr" data-bs-theme="dark">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Connexion — {{ app_name }}</title>
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.2/dist/css/bootstrap.min.css" rel="stylesheet">
  <link href="https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.1/font/bootstrap-icons.css" rel="stylesheet">
  <style>
    body { background:#000; color:#e9ecef; min-height:100vh;
           display:flex; align-items:center; justify-content:center; }
    .login-card { background:#1a1a1a; border:1px solid #2a2a2a;
                  border-radius:.75rem; box-shadow:0 4px 24px rgba(0,0,0,.6);
                  width:100%; max-width:420px; }
    .form-control { background:#111; color:#e9ecef; border-color:#333; }
    .form-control:focus { background:#111; color:#fff; border-color:#0d6efd;
                          box-shadow:0 0 0 .2rem rgba(13,110,253,.25); }
    .logo-wrap { display:flex; flex-direction:column; align-items:center;
                 gap:.5rem; padding:1.5rem 0 0.5rem; }
    .logo-wrap img { width:60px; height:60px; border-radius:8px;
                     object-fit:cover; }
  </style>
</head>
<body>
  <div class="login-card">
    <div class="logo-wrap">
      <img src="{{ url_for('logo') }}" alt="logo">
      <h3 class="m-0">{{ app_name }}</h3>
      <small class="text-muted">Authentification requise</small>
    </div>
    <div class="card-body p-4">
      {% with msgs = get_flashed_messages(with_categories=true) %}
        {% for cat, msg in msgs %}
          <div class="alert alert-{{ cat }} py-2">{{ msg }}</div>
        {% endfor %}
      {% endwith %}
      <form method="post" autocomplete="off">
        <input type="hidden" name="csrf" value="{{ csrf_token }}">
        <input type="hidden" name="next" value="{{ next_url or '' }}">
        <div class="mb-3">
          <label class="form-label">Utilisateur</label>
          <div class="input-group">
            <span class="input-group-text bg-dark border-secondary">
              <i class="bi bi-person"></i>
            </span>
            <input type="text" name="username" class="form-control"
                   required autofocus autocomplete="username">
          </div>
        </div>
        <div class="mb-3">
          <label class="form-label">Mot de passe</label>
          <div class="input-group">
            <span class="input-group-text bg-dark border-secondary">
              <i class="bi bi-lock"></i>
            </span>
            <input type="password" name="password" class="form-control"
                   required autocomplete="current-password">
          </div>
        </div>
        <button type="submit" class="btn btn-primary w-100">
          <i class="bi bi-box-arrow-in-right"></i> Se connecter
        </button>
      </form>
    </div>
  </div>
</body>
</html>
"""


def render(child_tpl, **ctx):
    base_tpl = app.jinja_env.from_string(BASE_TPL)
    ctx.setdefault("base", base_tpl)
    ctx.setdefault("matieres", MATIERES)
    ctx.setdefault("niveaux", NIVEAUX)
    ctx.setdefault("app_name", APP_NAME)
    ctx.setdefault("jours", JOURS)
    ctx.setdefault("couleurs", COULEURS)
    return render_template_string(child_tpl, **ctx)


# =====================================================================
# ROUTES
# =====================================================================

@app.route("/")
def index():
    return redirect(url_for("dashboard"))


@app.route("/logo")
def logo():
    if not os.path.exists(LOGO_PATH):
        return ("", 404)
    return send_file(LOGO_PATH, mimetype="image/jpeg")


@app.route("/login", methods=["GET", "POST"])
def login():
    ip = request.remote_addr or "unknown"
    now = datetime.now()
    fails, last_fail = LOGIN_ATTEMPTS.get(ip, (0, None))

    locked = (fails >= LOGIN_MAX_ATTEMPTS
              and last_fail is not None
              and (now - last_fail).total_seconds() < LOGIN_LOCKOUT_SECS)

    csrf_token = session.get("csrf_token")
    if not csrf_token:
        csrf_token = secrets.token_urlsafe(32)
        session["csrf_token"] = csrf_token

    next_url = request.args.get("next") or request.form.get("next") or ""

    if request.method == "POST":
        if locked:
            flash("Trop de tentatives échouées. Réessayez dans quelques minutes.",
                  "danger")
            return render_template_string(
                LOGIN_TPL,
                app_name=APP_NAME, csrf_token=csrf_token, next_url=next_url,
            )

        token = request.form.get("csrf", "")
        if not token or token != csrf_token:
            flash("Jeton CSRF invalide.", "danger")
            return render_template_string(
                LOGIN_TPL,
                app_name=APP_NAME, csrf_token=csrf_token, next_url=next_url,
            )

        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        ok = (username == AUTH_USER
              and check_password_hash(AUTH_PASSWORD_HASH, password))
        if ok:
            session.clear()
            session["user"] = username
            session.permanent = True
            session["csrf_token"] = secrets.token_urlsafe(32)
            LOGIN_ATTEMPTS.pop(ip, None)
            flash(f"Bienvenue, {username}.", "success")
            target = next_url if next_url and next_url.startswith("/") else url_for("dashboard")
            return redirect(target)

        LOGIN_ATTEMPTS[ip] = (fails + 1, now)
        remaining = max(0, LOGIN_MAX_ATTEMPTS - (fails + 1))
        if remaining > 0:
            flash(f"Identifiants invalides. {remaining} tentative(s) restante(s).",
                  "danger")
        else:
            flash("Trop de tentatives échouées. Compte verrouillé temporairement.",
                  "danger")

    return render_template_string(
        LOGIN_TPL,
        app_name=APP_NAME, csrf_token=csrf_token, next_url=next_url,
    )


@app.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    flash("Vous avez été déconnecté.", "info")
    return redirect(url_for("login"))


@app.route("/dashboard")
def dashboard():
    today = datetime.now()
    with db_cursor() as (cur, _):
        cur.execute("SELECT COUNT(*) FROM Eleves")
        nb_eleves = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM Enseignants")
        nb_profs = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM Paiements")
        nb_paiements = cur.fetchone()[0]
        cur.execute(
            "SELECT COUNT(*) FROM Eleves WHERE date_paiement_suivant < ?",
            (today,),
        )
        nb_retard = cur.fetchone()[0]

    return render(
        DASHBOARD_TPL,
        nb_eleves=nb_eleves, nb_profs=nb_profs,
        nb_paiements=nb_paiements, nb_retard=nb_retard,
        active="dash",
    )


# --- ENSEIGNANTS -----------------------------------------------------

@app.route("/professeurs", methods=["GET", "POST"])
def professeurs():
    if request.method == "POST":
        nom = request.form.get("nom", "").strip()
        prenom = request.form.get("prenom", "").strip()
        matiere = request.form.get("matiere", "").strip()
        niveaux_list = filter_niveaux(request.form.getlist("niveaux"))
        groupes_text = request.form.get("groupes", "").strip()
        groupes_list = split_groupes(groupes_text)

        if not (nom and prenom and matiere and niveaux_list):
            flash("Nom, prénom, matière et au moins un niveau sont obligatoires.", "danger")
        else:
            with db_cursor() as (cur, conn):
                cur.execute(
                    "INSERT INTO Enseignants (nom, prenom, matiere) VALUES (?,?,?)",
                    (nom, prenom, matiere),
                )
                new_id = cur.lastrowid
                for n in niveaux_list:
                    cur.execute(
                        "INSERT INTO ProfNiveaux (id_prof, niveau) VALUES (?,?)",
                        (new_id, n),
                    )
                for g in groupes_list:
                    cur.execute(
                        "INSERT INTO ProfGroupes (id_prof, nom_groupe) VALUES (?,?)",
                        (new_id, g),
                    )
                conn.commit()
            flash("Enseignant ajouté.", "success")
            return redirect(url_for("professeurs"))

    filtre_niveau = request.args.get("niveau", "").strip() or None
    filtre_matiere = request.args.get("matiere", "").strip() or None

    with db_cursor() as (cur, _):
        sql = "SELECT id_prof, nom, prenom, matiere FROM Enseignants "
        clauses, params = [], []
        if filtre_matiere:
            clauses.append("matiere = ?"); params.append(filtre_matiere)
        if filtre_niveau:
            clauses.append(
                "id_prof IN (SELECT id_prof FROM ProfNiveaux WHERE niveau = ?)"
            )
            params.append(filtre_niveau)
        if clauses:
            sql += "WHERE " + " AND ".join(clauses) + " "
        sql += "ORDER BY matiere, nom, prenom"
        cur.execute(sql, params)
        rows = cur.fetchall()

        enseignants = []
        for r in rows:
            niveaux = fetch_niveaux_for_prof(cur, r.id_prof)
            grps = fetch_groupes_for_prof(cur, r.id_prof)
            enseignants.append({
                "id_prof": r.id_prof, "nom": r.nom, "prenom": r.prenom,
                "matiere": r.matiere,
                "niveaux": niveaux,
                "groupes": grps,
            })

    return render(
        PROFESSEURS_TPL,
        enseignants=enseignants,
        filtre_niveau=filtre_niveau or "",
        filtre_matiere=filtre_matiere or "",
        active="profs",
    )


@app.route("/professeurs/modifier/<int:id_prof>", methods=["GET", "POST"])
def modifier_professeur(id_prof):
    if request.method == "POST":
        nom = request.form.get("nom", "").strip()
        prenom = request.form.get("prenom", "").strip()
        matiere = request.form.get("matiere", "").strip()
        niveaux_list = filter_niveaux(request.form.getlist("niveaux"))
        # textarea : virgules ou retours à la ligne
        groupes_raw = request.form.get("groupes", "").replace("\r", "").replace("\n", ",")
        groupes_list = split_groupes(groupes_raw)

        if not (nom and prenom and matiere and niveaux_list):
            flash("Nom, prénom, matière et au moins un niveau sont obligatoires.", "danger")
            return redirect(url_for("modifier_professeur", id_prof=id_prof))

        with db_cursor() as (cur, conn):
            cur.execute(
                "UPDATE Enseignants SET nom=?, prenom=?, matiere=? WHERE id_prof = ?",
                (nom, prenom, matiere, id_prof),
            )
            cur.execute("DELETE FROM ProfNiveaux WHERE id_prof = ?", (id_prof,))
            for n in niveaux_list:
                cur.execute(
                    "INSERT INTO ProfNiveaux (id_prof, niveau) VALUES (?,?)",
                    (id_prof, n),
                )
            cur.execute("DELETE FROM ProfGroupes WHERE id_prof = ?", (id_prof,))
            for g in groupes_list:
                cur.execute(
                    "INSERT INTO ProfGroupes (id_prof, nom_groupe) VALUES (?,?)",
                    (id_prof, g),
                )
            conn.commit()
        flash("Enseignant mis à jour.", "success")
        return redirect(url_for("professeurs"))

    with db_cursor() as (cur, _):
        cur.execute(
            "SELECT id_prof, nom, prenom, matiere FROM Enseignants WHERE id_prof = ?",
            (id_prof,),
        )
        prof = cur.fetchone()
        if not prof:
            flash("Enseignant introuvable.", "danger")
            return redirect(url_for("professeurs"))
        niveaux_actuels = fetch_niveaux_for_prof(cur, id_prof)
        groupes_actuels = fetch_groupes_for_prof(cur, id_prof)

    return render(
        PROF_MODIFIER_TPL,
        prof=prof,
        niveaux_actuels=niveaux_actuels,
        groupes_actuels=groupes_actuels,
        groupes_text=", ".join(groupes_actuels),
        active="profs",
    )


@app.route("/professeurs/supprimer/<int:id_prof>", methods=["POST"])
def supprimer_professeur(id_prof):
    with db_cursor() as (cur, conn):
        cur.execute("DELETE FROM Inscriptions WHERE id_prof = ?", (id_prof,))
        cur.execute("DELETE FROM ProfNiveaux WHERE id_prof = ?", (id_prof,))
        cur.execute("DELETE FROM ProfGroupes WHERE id_prof = ?", (id_prof,))
        cur.execute("DELETE FROM Enseignants WHERE id_prof = ?", (id_prof,))
        conn.commit()
    flash("Enseignant supprimé.", "info")
    return redirect(url_for("professeurs"))


# --- ÉLÈVES ----------------------------------------------------------

def _fetch_eleves_with_inscriptions(filters=None):
    f = filters or {}
    today = datetime.now()

    with db_cursor() as (cur, _):
        sql = (
            "SELECT id_eleve, nom, prenom, niveau, telephone1, telephone2, "
            "date_inscription, date_paiement_suivant, montant_mensuel, reste "
            "FROM Eleves "
        )
        clauses, params = [], []

        if f.get("q"):
            clauses.append("(nom LIKE ? OR prenom LIKE ?)")
            like = f"%{f['q']}%"
            params += [like, like]

        if f.get("niveau"):
            clauses.append("niveau = ?"); params.append(f["niveau"])

        if f.get("retard"):
            clauses.append("date_paiement_suivant < ?"); params.append(today)

        id_prof = f.get("id_prof")
        matiere = f.get("matiere")
        groupe = f.get("groupe")
        if id_prof:
            clauses.append(
                "id_eleve IN (SELECT id_eleve FROM Inscriptions WHERE id_prof = ?)"
            )
            params.append(id_prof)
        elif matiere:
            clauses.append(
                "id_eleve IN ("
                "SELECT i.id_eleve FROM Inscriptions AS i "
                "INNER JOIN Enseignants AS e ON e.id_prof = i.id_prof "
                "WHERE e.matiere = ?)"
            )
            params.append(matiere)

        if groupe:
            clauses.append(
                "id_eleve IN (SELECT id_eleve FROM Inscriptions WHERE nom_groupe = ?)"
            )
            params.append(groupe)

        if clauses:
            sql += "WHERE " + " AND ".join(clauses) + " "
        sql += "ORDER BY nom, prenom"

        cur.execute(sql, params)
        rows = cur.fetchall()

        eleves = []
        for r in rows:
            cur.execute(
                "SELECT e.id_prof, e.nom, e.prenom, e.matiere, i.nom_groupe "
                "FROM Inscriptions AS i "
                "INNER JOIN Enseignants AS e ON e.id_prof = i.id_prof "
                "WHERE i.id_eleve = ? "
                "ORDER BY e.matiere, e.nom",
                (r.id_eleve,),
            )
            ins_rows = cur.fetchall()
            inscriptions = []
            for ir in ins_rows:
                inscriptions.append({
                    "id_prof": ir.id_prof, "nom": ir.nom, "prenom": ir.prenom,
                    "matiere": ir.matiere, "nom_groupe": ir.nom_groupe,
                    "niveaux": fetch_niveaux_for_prof(cur, ir.id_prof),
                })
            en_retard = (r.date_paiement_suivant is not None
                         and r.date_paiement_suivant < today)
            eleves.append({
                "id_eleve": r.id_eleve,
                "nom": r.nom, "prenom": r.prenom, "niveau": r.niveau,
                "telephone1": r.telephone1, "telephone2": r.telephone2,
                "date_inscription": r.date_inscription,
                "date_paiement_suivant": r.date_paiement_suivant,
                "montant_mensuel": r.montant_mensuel, "reste": r.reste,
                "inscriptions": inscriptions,
                "en_retard": en_retard,
            })

        # Retardataires en haut, puis ordre alphabétique.
        eleves.sort(key=lambda e: (not e["en_retard"], e["nom"] or "", e["prenom"] or ""))
        return eleves


@app.route("/eleves")
def liste_eleves():
    filters = {
        "q": request.args.get("q", "").strip(),
        "id_prof": parse_int(request.args.get("prof")),
        "matiere": request.args.get("matiere", "").strip() or None,
        "niveau": request.args.get("niveau", "").strip() or None,
        "groupe": request.args.get("groupe", "").strip() or None,
        "retard": request.args.get("retard") == "1",
    }
    eleves = _fetch_eleves_with_inscriptions(filters)
    nb_retard = sum(1 for e in eleves if e["en_retard"])

    with db_cursor() as (cur, _):
        sql = "SELECT id_prof, nom, prenom, matiere FROM Enseignants "
        clauses, params = [], []
        if filters["matiere"]:
            clauses.append("matiere = ?"); params.append(filters["matiere"])
        if filters["niveau"]:
            clauses.append(
                "id_prof IN (SELECT id_prof FROM ProfNiveaux WHERE niveau = ?)"
            )
            params.append(filters["niveau"])
        if clauses:
            sql += "WHERE " + " AND ".join(clauses) + " "
        sql += "ORDER BY matiere, nom, prenom"
        cur.execute(sql, params)
        profs_rows = cur.fetchall()
        profs_filter = []
        for r in profs_rows:
            profs_filter.append({
                "id_prof": r.id_prof, "nom": r.nom, "prenom": r.prenom,
                "matiere": r.matiere,
                "niveaux": fetch_niveaux_for_prof(cur, r.id_prof),
            })

        cur.execute(
            "SELECT DISTINCT nom_groupe FROM ProfGroupes "
            "WHERE nom_groupe IS NOT NULL ORDER BY nom_groupe"
        )
        groupes_all = [r.nom_groupe for r in cur.fetchall() if r.nom_groupe]

    return render(
        ELEVES_TPL,
        eleves=eleves, nb_retard=nb_retard,
        recherche=filters["q"],
        filtre_prof=str(filters["id_prof"]) if filters["id_prof"] else "",
        filtre_matiere=filters["matiere"] or "",
        filtre_niveau=filters["niveau"] or "",
        filtre_groupe=filters["groupe"] or "",
        filtre_retard=filters["retard"],
        profs_filter=profs_filter,
        groupes_all=groupes_all,
        date_now=datetime.now().strftime("%Y-%m-%d %H:%M"),
        active="eleves",
    )


def _fetch_enseignants_with_tags(cur):
    """Liste des enseignants enrichie avec niveaux + groupes."""
    cur.execute(
        "SELECT id_prof, nom, prenom, matiere FROM Enseignants "
        "ORDER BY matiere, nom, prenom"
    )
    rows = cur.fetchall()
    out = []
    for r in rows:
        out.append({
            "id_prof": r.id_prof,
            "nom": r.nom, "prenom": r.prenom, "matiere": r.matiere,
            "niveaux": fetch_niveaux_for_prof(cur, r.id_prof),
            "groupes": fetch_groupes_for_prof(cur, r.id_prof),
        })
    return out


def _save_inscriptions(cur, id_eleve, profs_ids, groupe_par_prof):
    cur.execute("DELETE FROM Inscriptions WHERE id_eleve = ?", (id_eleve,))
    for pid in profs_ids:
        groupe = (groupe_par_prof.get(pid) or "").strip() or None
        cur.execute(
            "INSERT INTO Inscriptions (id_eleve, id_prof, nom_groupe) VALUES (?,?,?)",
            (id_eleve, pid, groupe),
        )


def _read_groupe_par_prof(form, profs_ids):
    out = {}
    for pid in profs_ids:
        v = form.get(f"groupe_{pid}", "").strip()
        if v:
            out[pid] = v
    return out


@app.route("/eleves/ajouter", methods=["GET", "POST"])
def ajouter_eleve():
    today = datetime.now()
    next_month = add_one_month(today)

    if request.method == "POST":
        nom = request.form.get("nom", "").strip()
        prenom = request.form.get("prenom", "").strip()
        niveau = request.form.get("niveau", "").strip()
        telephone1 = request.form.get("telephone1", "").strip()
        telephone2 = request.form.get("telephone2", "").strip()
        d_ins = parse_date(request.form.get("date_inscription")) or today
        d_pay = parse_date(request.form.get("date_paiement_suivant")) or add_one_month(d_ins)
        montant = parse_float(request.form.get("montant_mensuel"))
        reste = parse_float(request.form.get("reste"))
        profs_ids = [p for p in (parse_int(v) for v in request.form.getlist("profs"))
                     if p is not None]
        groupe_par_prof = _read_groupe_par_prof(request.form, profs_ids)

        if not (nom and prenom and niveau):
            flash("Nom, prénom et niveau sont obligatoires.", "danger")
        elif montant <= 0:
            flash("Le montant mensuel est obligatoire et doit être supérieur à 0.", "danger")
        else:
            with db_cursor() as (cur, conn):
                cur.execute(
                    "INSERT INTO Eleves (nom, prenom, niveau, telephone1, telephone2, "
                    "date_inscription, date_paiement_suivant, montant_mensuel, reste) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (nom, prenom, niveau, telephone1, telephone2,
                     d_ins, d_pay, montant, reste),
                )
                new_id = cur.lastrowid
                _save_inscriptions(cur, new_id, profs_ids, groupe_par_prof)

                # Crée un Paiement d'inscription pour chaque prof inscrit.
                mois_inscription = (d_ins or datetime.now()).strftime("%Y-%m")
                for pid in profs_ids:
                    cur.execute(
                        "SELECT id_prof, nom, prenom, matiere FROM Enseignants "
                        "WHERE id_prof = ?",
                        (pid,),
                    )
                    prof = cur.fetchone()
                    if not prof:
                        continue
                    cur.execute(
                        "INSERT INTO Paiements (id_eleve, id_prof, eleve_nom, eleve_prenom, "
                        "eleve_niveau, prof_nom, prof_prenom, matiere, "
                        "date_paiement, montant, code_verif, mois_couvert) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (new_id, pid, nom, prenom, niveau,
                         prof.nom, prof.prenom, prof.matiere,
                         d_ins or datetime.now(), montant,
                         "INSCRIPTION", mois_inscription),
                    )

                conn.commit()
            flash(
                f"Élève ajouté. {len(profs_ids)} paiement(s) d'inscription "
                "enregistré(s). Reçu d'inscription généré.",
                "success",
            )
            return redirect(url_for("recu_inscription", id_eleve=new_id))

    with db_cursor() as (cur, _):
        enseignants = _fetch_enseignants_with_tags(cur)

    return render(
        FORM_ELEVE_TPL,
        enseignants=enseignants, eleve=None, profs_lies=set(),
        groupe_par_prof={},
        today=today.strftime("%Y-%m-%d"),
        next_month=next_month.strftime("%Y-%m-%d"),
        active="eleves",
    )


@app.route("/eleves/modifier/<int:id_eleve>", methods=["GET", "POST"])
def modifier_eleve(id_eleve):
    if request.method == "POST":
        nom = request.form.get("nom", "").strip()
        prenom = request.form.get("prenom", "").strip()
        niveau = request.form.get("niveau", "").strip()
        telephone1 = request.form.get("telephone1", "").strip()
        telephone2 = request.form.get("telephone2", "").strip()
        d_ins = parse_date(request.form.get("date_inscription"))
        d_pay = parse_date(request.form.get("date_paiement_suivant"))
        montant = parse_float(request.form.get("montant_mensuel"))
        reste = parse_float(request.form.get("reste"))
        profs_ids = [p for p in (parse_int(v) for v in request.form.getlist("profs"))
                     if p is not None]
        groupe_par_prof = _read_groupe_par_prof(request.form, profs_ids)

        with db_cursor() as (cur, conn):
            cur.execute(
                "UPDATE Eleves SET nom=?, prenom=?, niveau=?, telephone1=?, telephone2=?, "
                "date_inscription=?, date_paiement_suivant=?, "
                "montant_mensuel=?, reste=? WHERE id_eleve=?",
                (nom, prenom, niveau, telephone1, telephone2,
                 d_ins, d_pay, montant, reste, id_eleve),
            )
            _save_inscriptions(cur, id_eleve, profs_ids, groupe_par_prof)
            conn.commit()
        flash("Élève mis à jour.", "success")
        return redirect(url_for("liste_eleves"))

    with db_cursor() as (cur, _):
        cur.execute(
            "SELECT id_eleve, nom, prenom, niveau, telephone1, telephone2, "
            "date_inscription, date_paiement_suivant, montant_mensuel, reste "
            "FROM Eleves WHERE id_eleve = ?",
            (id_eleve,),
        )
        eleve = cur.fetchone()
        if not eleve:
            flash("Élève introuvable.", "danger")
            return redirect(url_for("liste_eleves"))

        enseignants = _fetch_enseignants_with_tags(cur)

        cur.execute(
            "SELECT id_prof, nom_groupe FROM Inscriptions WHERE id_eleve = ?",
            (id_eleve,),
        )
        profs_lies = set()
        groupe_par_prof = {}
        for row in cur.fetchall():
            profs_lies.add(row.id_prof)
            if row.nom_groupe:
                groupe_par_prof[row.id_prof] = row.nom_groupe

    today = datetime.now()
    return render(
        FORM_ELEVE_TPL,
        enseignants=enseignants, eleve=eleve, profs_lies=profs_lies,
        groupe_par_prof=groupe_par_prof,
        today=today.strftime("%Y-%m-%d"),
        next_month=add_one_month(today).strftime("%Y-%m-%d"),
        active="eleves",
    )


@app.route("/eleves/archiver/<int:id_eleve>", methods=["POST"])
def archiver_eleve(id_eleve):
    """Archive l'élève avec son niveau scolaire (saisi via la modal)."""
    niveau = request.form.get("niveau_archive", "").strip()
    if not niveau:
        flash("Niveau scolaire requis pour l'archivage.", "danger")
        return redirect(url_for("liste_eleves"))

    with db_cursor() as (cur, conn):
        cur.execute(
            "SELECT id_eleve, nom, prenom, telephone1, telephone2 "
            "FROM Eleves WHERE id_eleve = ?",
            (id_eleve,),
        )
        e = cur.fetchone()
        if not e:
            flash("Élève introuvable.", "danger")
            return redirect(url_for("liste_eleves"))

        cur.execute(
            "INSERT INTO Archives (id_eleve_origine, nom, prenom, "
            "niveau_archive, telephone1, telephone2, date_archivage) "
            "VALUES (?,?,?,?,?,?,?)",
            (e.id_eleve, e.nom, e.prenom, niveau,
             e.telephone1, e.telephone2, datetime.now()),
        )
        cur.execute("DELETE FROM Inscriptions WHERE id_eleve = ?", (id_eleve,))
        cur.execute("DELETE FROM Eleves WHERE id_eleve = ?", (id_eleve,))
        # Paiements conservés (snapshots).
        conn.commit()
    flash(f"Élève archivé (Archivé - {niveau}).", "info")
    return redirect(url_for("liste_eleves"))


# --- PAIEMENTS -------------------------------------------------------

@app.route("/eleves/payer/<int:id_eleve>", methods=["GET", "POST"])
def payer(id_eleve):
    with db_cursor() as (cur, conn):
        cur.execute(
            "SELECT id_eleve, nom, prenom, niveau, telephone1, telephone2, "
            "montant_mensuel, reste, date_paiement_suivant "
            "FROM Eleves WHERE id_eleve = ?",
            (id_eleve,),
        )
        eleve = cur.fetchone()
        if not eleve:
            flash("Élève introuvable.", "danger")
            return redirect(url_for("liste_eleves"))

        # Inscriptions actuelles : id_prof -> nom_groupe
        cur.execute(
            "SELECT id_prof, nom_groupe FROM Inscriptions WHERE id_eleve = ?",
            (id_eleve,),
        )
        inscriptions_map = {}
        for row in cur.fetchall():
            inscriptions_map[row.id_prof] = row.nom_groupe

        # Tous les profs taggués sur le même niveau que l'élève.
        if eleve.niveau:
            cur.execute(
                "SELECT id_prof, nom, prenom, matiere FROM Enseignants "
                "WHERE id_prof IN (SELECT id_prof FROM ProfNiveaux WHERE niveau = ?) "
                "ORDER BY matiere, nom, prenom",
                (eleve.niveau,),
            )
            rows_match = cur.fetchall()
        else:
            rows_match = []

        profs_dispo = []
        seen_ids = set()
        for pr in rows_match:
            seen_ids.add(pr.id_prof)
            profs_dispo.append({
                "id_prof": pr.id_prof, "nom": pr.nom, "prenom": pr.prenom,
                "matiere": pr.matiere,
                "niveaux": fetch_niveaux_for_prof(cur, pr.id_prof),
                "groupes": fetch_groupes_for_prof(cur, pr.id_prof),
                "deja_inscrit": pr.id_prof in inscriptions_map,
                "groupe_inscrit": inscriptions_map.get(pr.id_prof),
            })

        # Profs déjà inscrits mais qui ne matchent plus le niveau (cas limite) :
        # on les ajoute quand même pour ne pas perdre leurs inscriptions.
        for id_prof_ins in inscriptions_map:
            if id_prof_ins in seen_ids:
                continue
            cur.execute(
                "SELECT id_prof, nom, prenom, matiere FROM Enseignants "
                "WHERE id_prof = ?",
                (id_prof_ins,),
            )
            pr = cur.fetchone()
            if pr:
                profs_dispo.append({
                    "id_prof": pr.id_prof, "nom": pr.nom, "prenom": pr.prenom,
                    "matiere": pr.matiere,
                    "niveaux": fetch_niveaux_for_prof(cur, pr.id_prof),
                    "groupes": fetch_groupes_for_prof(cur, pr.id_prof),
                    "deja_inscrit": True,
                    "groupe_inscrit": inscriptions_map.get(pr.id_prof),
                })

        # Mois couvert : mois de l'échéance courante (avant report).
        base_date = eleve.date_paiement_suivant or datetime.now()
        mois_auto = base_date.strftime("%Y-%m")

        if request.method == "POST":
            profs_ids = [p for p in (parse_int(v) for v in request.form.getlist("id_profs"))
                         if p is not None]
            montant_total = parse_float(request.form.get("montant"))
            code = request.form.get("code_verif", "").strip()

            if code != PAYMENT_VERIF_CODE:
                flash(f"Code de vérification incorrect. Tapez {PAYMENT_VERIF_CODE} pour valider.", "danger")
                return redirect(url_for("payer", id_eleve=id_eleve))
            if not profs_ids:
                flash("Veuillez cocher au moins un professeur.", "danger")
                return redirect(url_for("payer", id_eleve=id_eleve))

            # Le montant saisi est le TOTAL pour tous les profs cochés.
            # On le répartit équitablement (arrondi à 2 décimales).
            montant = round(montant_total / len(profs_ids), 2)

            new_pids = []
            for id_prof in profs_ids:
                cur.execute(
                    "SELECT id_prof, nom, prenom, matiere FROM Enseignants WHERE id_prof = ?",
                    (id_prof,),
                )
                prof = cur.fetchone()
                if not prof:
                    continue

                groupe_choisi = (request.form.get(f"groupe_{id_prof}", "").strip()
                                 or inscriptions_map.get(id_prof))

                cur.execute(
                    "INSERT INTO Paiements (id_eleve, id_prof, eleve_nom, eleve_prenom, "
                    "eleve_niveau, prof_nom, prof_prenom, matiere, "
                    "date_paiement, montant, code_verif, mois_couvert) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (id_eleve, id_prof, eleve.nom, eleve.prenom, eleve.niveau,
                     prof.nom, prof.prenom, prof.matiere,
                     datetime.now(), montant, code, mois_auto),
                )
                new_pids.append(cur.lastrowid)

                # Auto-inscription si le prof n'était pas encore lié.
                if id_prof not in inscriptions_map:
                    cur.execute(
                        "INSERT INTO Inscriptions (id_eleve, id_prof, nom_groupe) "
                        "VALUES (?,?,?)",
                        (id_eleve, id_prof, groupe_choisi),
                    )
                elif (groupe_choisi
                      and groupe_choisi != inscriptions_map.get(id_prof)):
                    cur.execute(
                        "UPDATE Inscriptions SET nom_groupe = ? "
                        "WHERE id_eleve = ? AND id_prof = ?",
                        (groupe_choisi, id_eleve, id_prof),
                    )

            nouvelle_date = add_one_month(base_date)
            cur.execute(
                "UPDATE Eleves SET date_paiement_suivant = ?, reste = 0 "
                "WHERE id_eleve = ?",
                (nouvelle_date, id_eleve),
            )
            conn.commit()

            flash(
                f"{len(new_pids)} paiement(s) validé(s) pour {mois_auto}. "
                f"Reçu(s) généré(s).",
                "success",
            )
            if len(new_pids) == 1:
                return redirect(url_for("recu_paiement", id_paiement=new_pids[0]))
            ids_str = ",".join(str(i) for i in new_pids)
            return redirect(url_for("recu_paiement_multi", ids=ids_str))

    return render(
        PAYER_TPL,
        eleve=eleve,
        profs_dispo=profs_dispo,
        mois_auto=mois_auto,
        active="eleves",
    )


@app.route("/quick_pay")
def quick_pay():
    filtre_niveau = request.args.get("niveau", "").strip() or None
    filtre_nom = request.args.get("nom", "").strip()
    filtre_prenom = request.args.get("prenom", "").strip()

    eleves = []
    if filtre_niveau or filtre_nom or filtre_prenom:
        today = datetime.now()
        with db_cursor() as (cur, _):
            sql = (
                "SELECT id_eleve, nom, prenom, niveau, telephone1, "
                "date_paiement_suivant, montant_mensuel, reste "
                "FROM Eleves "
            )
            clauses, params = [], []
            if filtre_niveau:
                clauses.append("niveau = ?"); params.append(filtre_niveau)
            if filtre_nom:
                clauses.append("nom LIKE ?"); params.append(f"%{filtre_nom}%")
            if filtre_prenom:
                clauses.append("prenom LIKE ?"); params.append(f"%{filtre_prenom}%")
            if clauses:
                sql += "WHERE " + " AND ".join(clauses) + " "
            sql += "ORDER BY nom, prenom"
            cur.execute(sql, params)
            for r in cur.fetchall():
                eleves.append({
                    "id_eleve": r.id_eleve,
                    "nom": r.nom, "prenom": r.prenom, "niveau": r.niveau,
                    "telephone1": r.telephone1,
                    "montant_mensuel": r.montant_mensuel, "reste": r.reste,
                    "en_retard": (r.date_paiement_suivant is not None
                                  and r.date_paiement_suivant < today),
                })

    return render(
        QUICK_PAY_TPL,
        eleves=eleves,
        filtre_niveau=filtre_niveau or "",
        filtre_nom=filtre_nom,
        filtre_prenom=filtre_prenom,
        active="dash",
    )


@app.route("/paiements")
def etat_paiements():
    recherche = request.args.get("q", "").strip()
    filtre_niveau = request.args.get("niveau", "").strip() or None
    filtre_mois = request.args.get("mois", "").strip() or None

    sql = (
        "SELECT id_paiement, id_eleve, eleve_nom, eleve_prenom, eleve_niveau, "
        "prof_nom, prof_prenom, matiere, "
        "date_paiement, montant, code_verif, mois_couvert "
        "FROM Paiements "
    )
    clauses, params = [], []
    if recherche:
        clauses.append("(eleve_nom LIKE ? OR eleve_prenom LIKE ?)")
        like = f"%{recherche}%"
        params += [like, like]
    if filtre_niveau:
        clauses.append("eleve_niveau = ?"); params.append(filtre_niveau)
    if filtre_mois:
        clauses.append("mois_couvert = ?"); params.append(filtre_mois)
    if clauses:
        sql += "WHERE " + " AND ".join(clauses) + " "
    sql += "ORDER BY date_paiement DESC"

    with db_cursor() as (cur, _):
        cur.execute(sql, params)
        paiements = cur.fetchall()

        # Toutes les matières en cours par élève (Inscriptions × Enseignants).
        cur.execute(
            "SELECT i.id_eleve, e.matiere "
            "FROM Inscriptions AS i "
            "INNER JOIN Enseignants AS e ON e.id_prof = i.id_prof"
        )
        matieres_par_eleve = {}
        for row in cur.fetchall():
            matieres_par_eleve.setdefault(row.id_eleve, []).append(row.matiere)

        # Dédoublonnage tout en gardant l'ordre.
        for k, lst in matieres_par_eleve.items():
            seen, out = set(), []
            for m in lst:
                if m and m not in seen:
                    seen.add(m); out.append(m)
            matieres_par_eleve[k] = out

    return render(
        ETAT_PAIEMENTS_TPL,
        paiements=paiements,
        matieres_par_eleve=matieres_par_eleve,
        recherche=recherche,
        filtre_niveau=filtre_niveau or "",
        filtre_mois=filtre_mois or "",
        active="paiements",
    )


@app.route("/eleves/recu_inscription/<int:id_eleve>")
def recu_inscription(id_eleve):
    """Reçu PDF d'inscription d'un élève (logo + nom de l'app)."""
    if not HAS_REPORTLAB:
        flash("Module 'reportlab' non installé. Lance : pip install reportlab", "warning")
        return redirect(url_for("liste_eleves"))

    with db_cursor() as (cur, _):
        cur.execute(
            "SELECT id_eleve, nom, prenom, niveau, telephone1, telephone2, "
            "date_inscription, date_paiement_suivant, montant_mensuel, reste "
            "FROM Eleves WHERE id_eleve = ?",
            (id_eleve,),
        )
        e = cur.fetchone()
        if not e:
            flash("Élève introuvable.", "danger")
            return redirect(url_for("liste_eleves"))

    buf = io.BytesIO()
    width = 80 * mm
    height = 140 * mm
    c = canvas.Canvas(buf, pagesize=(width, height))

    y = height - 8 * mm
    y = _draw_recu_header(c, width, y, "REÇU D'INSCRIPTION")

    def line(label, value):
        nonlocal y
        c.setFont("Helvetica-Bold", 8)
        c.drawString(5 * mm, y, f"{label} :")
        c.setFont("Helvetica", 8)
        c.drawRightString(width - 5 * mm, y, str(value))
        y -= 5 * mm

    eleve_full = f"{e.prenom or ''} {e.nom or ''}".strip()
    line("Date", datetime.now().strftime("%Y-%m-%d %H:%M"))
    line("Élève", eleve_full)
    line("Niveau", e.niveau or "-")
    if e.telephone1:
        line("Téléphone", e.telephone1)
    if e.date_inscription:
        line("Inscription", e.date_inscription.strftime("%Y-%m-%d"))
    if e.date_paiement_suivant:
        line("Prochain paiement", e.date_paiement_suivant.strftime("%Y-%m-%d"))
    line("Mensuel", f"{(e.montant_mensuel or 0):.2f}")

    y -= 3 * mm
    c.line(5 * mm, y, width - 5 * mm, y)
    y -= 5 * mm
    c.setFont("Helvetica-Oblique", 7)
    c.drawCentredString(width / 2, y, "Conserver ce reçu d'inscription.")

    c.showPage()
    c.save()
    buf.seek(0)
    return send_file(
        buf, as_attachment=False,
        download_name=f"inscription_{e.id_eleve}.pdf",
        mimetype="application/pdf",
    )


@app.route("/paiements/recu/<int:id_paiement>")
def recu_paiement(id_paiement):
    with db_cursor() as (cur, _):
        cur.execute(
            "SELECT id_paiement, eleve_nom, eleve_prenom, eleve_niveau, "
            "prof_nom, prof_prenom, matiere, "
            "date_paiement, montant, code_verif, mois_couvert "
            "FROM Paiements WHERE id_paiement = ?",
            (id_paiement,),
        )
        p = cur.fetchone()
    if not p:
        flash("Paiement introuvable.", "danger")
        return redirect(url_for("etat_paiements"))

    if not HAS_REPORTLAB:
        flash("Module 'reportlab' non installé. Lance : pip install reportlab", "warning")
        return redirect(url_for("etat_paiements"))

    buf = _build_recu_paiement_pdf(p)
    return send_file(
        buf, as_attachment=False,
        download_name=f"recu_{p.id_paiement}.pdf",
        mimetype="application/pdf",
    )


@app.route("/paiements/recu_multi/<ids>")
def recu_paiement_multi(ids):
    """Reçu UNIQUE consolidé : élève + liste des matières payées + total.
    Aucun nom de prof n'est imprimé."""
    if not HAS_REPORTLAB:
        flash("Module 'reportlab' non installé. Lance : pip install reportlab", "warning")
        return redirect(url_for("etat_paiements"))

    id_list = [int(x) for x in ids.split(",") if x.strip().isdigit()]
    if not id_list:
        return redirect(url_for("etat_paiements"))

    placeholders = ",".join("?" for _ in id_list)
    with db_cursor() as (cur, _):
        cur.execute(
            "SELECT id_paiement, eleve_nom, eleve_prenom, eleve_niveau, "
            "matiere, date_paiement, montant, mois_couvert "
            f"FROM Paiements WHERE id_paiement IN ({placeholders})",
            id_list,
        )
        paiements = cur.fetchall()

    if not paiements:
        flash("Paiements introuvables.", "danger")
        return redirect(url_for("etat_paiements"))

    # Tous les paiements consolidés correspondent au même élève / mois.
    p0 = paiements[0]
    eleve_full = f"{p0.eleve_prenom or ''} {p0.eleve_nom or ''}".strip()
    niveau = p0.eleve_niveau or "-"
    mois = p0.mois_couvert or "-"
    date_str = p0.date_paiement.strftime("%Y-%m-%d %H:%M") if p0.date_paiement else ""
    matieres = [(p.matiere or "-") for p in paiements]
    total = sum((p.montant or 0) for p in paiements)

    buf = io.BytesIO()
    width = 80 * mm
    height = max(180, 100 + 8 * len(matieres)) * mm
    c = canvas.Canvas(buf, pagesize=(width, height))

    y = height - 8 * mm
    y = _draw_recu_header(c, width, y, "REÇU DE PAIEMENT")

    def line(label, value):
        nonlocal y
        c.setFont("Helvetica-Bold", 8)
        c.drawString(5 * mm, y, f"{label} :")
        c.setFont("Helvetica", 8)
        c.drawRightString(width - 5 * mm, y, str(value))
        y -= 5 * mm

    line("Date", date_str)
    line("Élève", eleve_full)
    line("Niveau", niveau)
    line("Mois", mois)

    y -= 2 * mm
    c.line(5 * mm, y, width - 5 * mm, y)
    y -= 5 * mm
    c.setFont("Helvetica-Bold", 9)
    c.drawString(5 * mm, y, "Matières payées")
    y -= 5 * mm
    c.setFont("Helvetica", 8)
    for p in paiements:
        mat = p.matiere or "-"
        montant_str = f"{(p.montant or 0):.2f}"
        c.drawString(5 * mm, y, f"- {mat[:30]}")
        c.drawRightString(width - 5 * mm, y, montant_str)
        y -= 4.5 * mm

    y -= 2 * mm
    c.line(5 * mm, y, width - 5 * mm, y)
    y -= 5 * mm
    c.setFont("Helvetica-Bold", 10)
    c.drawString(5 * mm, y, "TOTAL")
    c.drawRightString(width - 5 * mm, y, f"{total:.2f}")
    y -= 6 * mm

    c.line(5 * mm, y, width - 5 * mm, y)
    y -= 5 * mm
    c.setFont("Helvetica-Oblique", 7)
    c.drawCentredString(width / 2, y, "Conserver ce reçu comme preuve de paiement.")

    c.showPage()
    c.save()
    buf.seek(0)
    return send_file(
        buf, as_attachment=False,
        download_name=f"recu_{'-'.join(str(i) for i in id_list)}.pdf",
        mimetype="application/pdf",
    )


def _draw_recu_header(c, width, y, title):
    """Dessine le logo + nom d'app + titre. Renvoie le nouveau y."""
    if os.path.exists(LOGO_PATH):
        try:
            img = ImageReader(LOGO_PATH)
            logo_size = 18 * mm
            c.drawImage(
                img,
                (width - logo_size) / 2, y - logo_size,
                width=logo_size, height=logo_size,
                preserveAspectRatio=True, mask='auto',
            )
            y -= logo_size + 2 * mm
        except Exception:
            pass
    c.setFont("Helvetica-Bold", 13)
    c.drawCentredString(width / 2, y, APP_NAME)
    y -= 6 * mm
    c.setFont("Helvetica-Bold", 10)
    c.drawCentredString(width / 2, y, title)
    y -= 4 * mm
    c.line(5 * mm, y, width - 5 * mm, y)
    y -= 5 * mm
    return y


def _build_recu_paiement_pdf(p):
    buf = io.BytesIO()
    width = 80 * mm
    height = 180 * mm
    c = canvas.Canvas(buf, pagesize=(width, height))

    y = height - 8 * mm
    y = _draw_recu_header(c, width, y, "REÇU DE PAIEMENT")

    def line(label, value):
        nonlocal y
        c.setFont("Helvetica-Bold", 8)
        c.drawString(5 * mm, y, f"{label} :")
        c.setFont("Helvetica", 8)
        c.drawRightString(width - 5 * mm, y, str(value))
        y -= 5 * mm

    date_str = p.date_paiement.strftime("%Y-%m-%d %H:%M") if p.date_paiement else ""
    eleve_full = f"{p.eleve_prenom or ''} {p.eleve_nom or ''}".strip()

    line("Date", date_str)
    line("Élève", eleve_full)
    line("Niveau", p.eleve_niveau or "-")
    line("Matière", p.matiere or "-")
    line("Mois", p.mois_couvert or "-")
    line("Montant", f"{(p.montant or 0):.2f}")

    y -= 2 * mm
    c.line(5 * mm, y, width - 5 * mm, y)
    y -= 6 * mm
    c.setFont("Helvetica-Oblique", 7)
    c.drawCentredString(width / 2, y, "Conserver ce reçu comme preuve de paiement.")

    c.showPage()
    c.save()
    buf.seek(0)
    return buf


# --- ARCHIVES --------------------------------------------------------

@app.route("/archives")
def archives():
    filtre_niveau = request.args.get("niveau", "").strip() or None

    with db_cursor() as (cur, _):
        sql = (
            "SELECT id_archive, id_eleve_origine, nom, prenom, "
            "niveau_archive, telephone1, telephone2, date_archivage "
            "FROM Archives "
        )
        params = []
        if filtre_niveau:
            sql += "WHERE niveau_archive = ? "
            params.append(filtre_niveau)
        sql += "ORDER BY date_archivage DESC"

        cur.execute(sql, params)
        archives_list = cur.fetchall()

    return render(
        ARCHIVES_TPL,
        archives=archives_list,
        filtre_niveau=filtre_niveau or "",
        active="archives",
    )


# --- EMPLOI DU TEMPS -------------------------------------------------

@app.route("/emploi")
def emploi_du_temps():
    """Emploi du temps filtré par prof (sélection obligatoire)."""
    id_prof_filter = parse_int(request.args.get("prof"))

    with db_cursor() as (cur, _):
        cur.execute(
            "SELECT id_prof, nom, prenom, matiere FROM Enseignants "
            "ORDER BY matiere, nom, prenom"
        )
        profs_rows = cur.fetchall()
        profs = []
        for r in profs_rows:
            profs.append({
                "id_prof": r.id_prof, "nom": r.nom, "prenom": r.prenom,
                "matiere": r.matiere,
                "niveaux": fetch_niveaux_for_prof(cur, r.id_prof),
                "groupes": fetch_groupes_for_prof(cur, r.id_prof),
            })

        prof_courant = None
        seances_rows = []
        if id_prof_filter:
            for p in profs:
                if p["id_prof"] == id_prof_filter:
                    prof_courant = p
                    break
            if prof_courant:
                cur.execute(
                    "SELECT id_seance, id_prof, jour, heure_debut, heure_fin, "
                    "couleur, nom_groupe "
                    "FROM EmploiDuTemps WHERE id_prof = ? "
                    "ORDER BY heure_debut",
                    (id_prof_filter,),
                )
                seances_rows = cur.fetchall()

    # Sessions groupées par jour, triées par heure_debut.
    seances_par_jour = {j: [] for j in JOURS}
    for s in seances_rows:
        if s.jour not in seances_par_jour:
            continue
        seances_par_jour[s.jour].append({
            "id_seance": s.id_seance,
            "matiere": prof_courant["matiere"] if prof_courant else "",
            "nom_groupe": s.nom_groupe,
            "heure_debut": s.heure_debut or "",
            "heure_fin": s.heure_fin or "",
            "couleur_hex": COULEURS_MAP.get(s.couleur, "#0d6efd"),
        })
    for j in seances_par_jour:
        seances_par_jour[j].sort(key=lambda x: x["heure_debut"])

    return render(
        EMPLOI_TPL,
        seances_par_jour=seances_par_jour,
        profs=profs,
        prof_courant=prof_courant,
        nb_seances=len(seances_rows),
        date_now=datetime.now().strftime("%Y-%m-%d %H:%M"),
        active="emploi",
    )


_TIME_RE = __import__("re").compile(r"^([01]\d|2[0-3]):[0-5]\d$")


@app.route("/emploi/ajouter", methods=["POST"])
def ajouter_seance():
    id_prof = parse_int(request.form.get("id_prof"))
    jour = request.form.get("jour", "").strip()
    heure_debut = request.form.get("heure_debut", "").strip()
    heure_fin = request.form.get("heure_fin", "").strip()
    couleur = request.form.get("couleur", "").strip() or "primary"
    nom_groupe = request.form.get("nom_groupe", "").strip() or None

    if not (id_prof and jour in JOURS):
        flash("Professeur ou jour invalide.", "danger")
        return redirect(url_for("emploi_du_temps", prof=id_prof) if id_prof
                        else url_for("emploi_du_temps"))

    if not (_TIME_RE.match(heure_debut) and _TIME_RE.match(heure_fin)):
        flash("Heures invalides (format HH:MM attendu).", "danger")
        return redirect(url_for("emploi_du_temps", prof=id_prof))

    if heure_fin <= heure_debut:
        flash("L'heure de fin doit être strictement après l'heure de début.", "danger")
        return redirect(url_for("emploi_du_temps", prof=id_prof))

    with db_cursor() as (cur, conn):
        cur.execute(
            "INSERT INTO EmploiDuTemps "
            "(id_prof, jour, heure_debut, heure_fin, couleur, nom_groupe) "
            "VALUES (?,?,?,?,?,?)",
            (id_prof, jour, heure_debut, heure_fin, couleur, nom_groupe),
        )
        conn.commit()

    flash(f"Séance ajoutée : {jour} {heure_debut}–{heure_fin}.", "success")
    return redirect(url_for("emploi_du_temps", prof=id_prof))


@app.route("/emploi/supprimer/<int:id_seance>", methods=["POST"])
def supprimer_seance(id_seance):
    id_prof_back = parse_int(request.form.get("prof"))
    with db_cursor() as (cur, conn):
        if not id_prof_back:
            cur.execute("SELECT id_prof FROM EmploiDuTemps WHERE id_seance = ?",
                        (id_seance,))
            row = cur.fetchone()
            if row:
                id_prof_back = row.id_prof
        cur.execute("DELETE FROM EmploiDuTemps WHERE id_seance = ?", (id_seance,))
        conn.commit()
    flash("Séance supprimée.", "info")
    if id_prof_back:
        return redirect(url_for("emploi_du_temps", prof=id_prof_back))
    return redirect(url_for("emploi_du_temps"))


# =====================================================================
# MAIN
# =====================================================================

# Initialise la DB au chargement du module — nécessaire pour gunicorn /
# tout serveur WSGI qui importe `app:app` sans exécuter le bloc __main__.
init_db()


if __name__ == "__main__":
    # Exécution locale uniquement : `python app.py`.
    # En production, utilisez gunicorn :   gunicorn -w 2 -b 0.0.0.0:$PORT app:app
    # ou waitress (Windows) :              waitress-serve --port=$PORT app:app
    port = int(os.environ.get("PORT", "5000"))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(host="0.0.0.0", port=port, debug=debug, use_reloader=debug)
