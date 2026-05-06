"""
Descartes — version Streamlit (pour Streamlit Cloud).

Réutilise toute la couche DB de `app.py` (db_cursor, helpers, constantes).
Importer `app` ne lance PAS le serveur Flask (le bloc __main__ ne s'exécute
qu'avec `python app.py`), mais déclenche `init_db()` au chargement.

⚠ Streamlit Cloud : le système de fichiers est éphémère, donc le fichier
`amitdb` est REINITIALISÉ à chaque redémarrage du conteneur. Pour persister
les données, héberge plutôt sur PythonAnywhere ou ajoute un stockage externe
(PostgreSQL, S3...).
"""
import io
import os
from datetime import datetime

import streamlit as st
from werkzeug.security import check_password_hash

# Import depuis app.py — déclenche init_db() automatiquement.
from app import (
    db_cursor, MATIERES, NIVEAUX, JOURS, COULEURS, COULEURS_MAP,
    PAYMENT_VERIF_CODE, AUTH_USER, AUTH_PASSWORD_HASH, APP_NAME, LOGO_PATH,
    parse_float, parse_int, add_one_month, split_groupes, filter_niveaux,
    fetch_groupes_for_prof, fetch_niveaux_for_prof,
    _build_recu_paiement_pdf, _draw_recu_header, HAS_REPORTLAB,
)

st.set_page_config(page_title=APP_NAME, page_icon="📚", layout="wide")


# =====================================================================
# AUTHENTIFICATION
# =====================================================================

def login_screen():
    col_l, col_c, col_r = st.columns([1, 2, 1])
    with col_c:
        if os.path.exists(LOGO_PATH):
            st.image(LOGO_PATH, width=80)
        st.title(APP_NAME)
        st.caption("Authentification requise")
        with st.form("login_form"):
            u = st.text_input("Utilisateur")
            p = st.text_input("Mot de passe", type="password")
            ok = st.form_submit_button("Se connecter", use_container_width=True)
        if ok:
            if u == AUTH_USER and check_password_hash(AUTH_PASSWORD_HASH, p):
                st.session_state.user = u
                st.rerun()
            else:
                st.error("Identifiants invalides.")


if "user" not in st.session_state:
    login_screen()
    st.stop()


# =====================================================================
# SIDEBAR
# =====================================================================

with st.sidebar:
    if os.path.exists(LOGO_PATH):
        st.image(LOGO_PATH, width=64)
    st.title(APP_NAME)
    st.caption(f"Connecté : **{st.session_state.user}**")
    page = st.radio(
        "Navigation",
        ["📊 Tableau de bord", "👨‍🏫 Professeurs", "👨‍🎓 Élèves",
         "💵 Encaissement", "🧾 Paiements", "📅 Emploi du temps",
         "📦 Archives"],
        label_visibility="collapsed",
    )
    st.divider()
    if st.button("🚪 Déconnexion", use_container_width=True):
        st.session_state.clear()
        st.rerun()


# =====================================================================
# DASHBOARD
# =====================================================================

if page.endswith("Tableau de bord"):
    st.header("📊 Tableau de bord")
    today = datetime.now()
    with db_cursor() as (cur, _):
        cur.execute("SELECT COUNT(*) FROM Eleves"); nb_eleves = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM Enseignants"); nb_profs = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM Paiements"); nb_pay = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM Eleves WHERE date_paiement_suivant < ?", (today,))
        nb_retard = cur.fetchone()[0]
        cur.execute("SELECT COALESCE(SUM(montant),0) FROM Paiements")
        total_encaisse = cur.fetchone()[0]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("👨‍🎓 Élèves actifs", nb_eleves)
    c2.metric("👨‍🏫 Professeurs", nb_profs)
    c3.metric("🧾 Paiements", nb_pay)
    c4.metric("⚠️ Retardataires", nb_retard, delta_color="inverse")
    st.metric("💰 Total encaissé (toutes périodes)", f"{total_encaisse:.2f}")


# =====================================================================
# PROFESSEURS
# =====================================================================

elif page.endswith("Professeurs"):
    st.header("👨‍🏫 Professeurs")
    tab_list, tab_add = st.tabs(["📋 Liste", "➕ Ajouter"])

    with tab_list:
        with db_cursor() as (cur, _):
            cur.execute("SELECT id_prof, nom, prenom, matiere FROM Enseignants "
                        "ORDER BY matiere, nom, prenom")
            profs = []
            for r in cur.fetchall():
                profs.append({
                    "ID": r.id_prof, "Nom": r.nom, "Prénom": r.prenom,
                    "Matière": r.matiere,
                    "Niveaux": ", ".join(fetch_niveaux_for_prof(cur, r.id_prof)),
                    "Groupes": ", ".join(fetch_groupes_for_prof(cur, r.id_prof)) or "—",
                })
        if profs:
            st.dataframe(profs, use_container_width=True, hide_index=True)
            with st.expander("✏️ Modifier / Supprimer un prof"):
                sel = st.selectbox(
                    "Choisir le prof",
                    [p["ID"] for p in profs],
                    format_func=lambda i: next(
                        f"#{p['ID']} — {p['Prénom']} {p['Nom']} ({p['Matière']})"
                        for p in profs if p['ID'] == i
                    ),
                )
                with db_cursor() as (cur, _):
                    cur.execute("SELECT nom, prenom, matiere FROM Enseignants WHERE id_prof=?", (sel,))
                    cur_p = cur.fetchone()
                    cur_niv = fetch_niveaux_for_prof(cur, sel)
                    cur_grp = fetch_groupes_for_prof(cur, sel)

                with st.form("edit_prof"):
                    nom = st.text_input("Nom", value=cur_p.nom)
                    prenom = st.text_input("Prénom", value=cur_p.prenom)
                    matiere = st.selectbox(
                        "Matière", MATIERES,
                        index=MATIERES.index(cur_p.matiere) if cur_p.matiere in MATIERES else 0,
                    )
                    niveaux = st.multiselect("Niveaux", NIVEAUX, default=cur_niv)
                    groupes_txt = st.text_input("Groupes (virgule)", value=", ".join(cur_grp))
                    c1, c2 = st.columns(2)
                    save = c1.form_submit_button("💾 Enregistrer", use_container_width=True)
                    delete = c2.form_submit_button("🗑️ Supprimer", use_container_width=True)

                if save and nom and prenom and matiere and niveaux:
                    with db_cursor() as (cur, conn):
                        cur.execute("UPDATE Enseignants SET nom=?, prenom=?, matiere=? WHERE id_prof=?",
                                    (nom, prenom, matiere, sel))
                        cur.execute("DELETE FROM ProfNiveaux WHERE id_prof=?", (sel,))
                        for n in niveaux:
                            cur.execute("INSERT INTO ProfNiveaux (id_prof, niveau) VALUES (?,?)", (sel, n))
                        cur.execute("DELETE FROM ProfGroupes WHERE id_prof=?", (sel,))
                        for g in split_groupes(groupes_txt):
                            cur.execute("INSERT INTO ProfGroupes (id_prof, nom_groupe) VALUES (?,?)", (sel, g))
                        conn.commit()
                    st.success("Prof mis à jour."); st.rerun()
                if delete:
                    with db_cursor() as (cur, conn):
                        for q in ("DELETE FROM Inscriptions WHERE id_prof=?",
                                  "DELETE FROM ProfNiveaux WHERE id_prof=?",
                                  "DELETE FROM ProfGroupes WHERE id_prof=?",
                                  "DELETE FROM EmploiDuTemps WHERE id_prof=?",
                                  "DELETE FROM Enseignants WHERE id_prof=?"):
                            cur.execute(q, (sel,))
                        conn.commit()
                    st.success("Prof supprimé."); st.rerun()
        else:
            st.info("Aucun prof. Ajoute-en via l'onglet « Ajouter ».")

    with tab_add:
        with st.form("add_prof"):
            nom = st.text_input("Nom *")
            prenom = st.text_input("Prénom *")
            matiere = st.selectbox("Matière *", MATIERES)
            niveaux = st.multiselect("Niveaux *", NIVEAUX)
            groupes = st.text_input("Groupes (séparés par virgule)")
            ok = st.form_submit_button("Ajouter", use_container_width=True)
        if ok:
            if not (nom and prenom and matiere and niveaux):
                st.error("Nom, prénom, matière et au moins un niveau sont obligatoires.")
            else:
                with db_cursor() as (cur, conn):
                    cur.execute("INSERT INTO Enseignants (nom, prenom, matiere) VALUES (?,?,?)",
                                (nom, prenom, matiere))
                    pid = cur.lastrowid
                    for n in niveaux:
                        cur.execute("INSERT INTO ProfNiveaux (id_prof, niveau) VALUES (?,?)", (pid, n))
                    for g in split_groupes(groupes):
                        cur.execute("INSERT INTO ProfGroupes (id_prof, nom_groupe) VALUES (?,?)", (pid, g))
                    conn.commit()
                st.success(f"Prof #{pid} ajouté."); st.rerun()


# =====================================================================
# ÉLÈVES
# =====================================================================

elif page.endswith("Élèves"):
    st.header("👨‍🎓 Élèves")
    tab_list, tab_add = st.tabs(["📋 Liste", "➕ Ajouter"])

    with tab_list:
        col_f1, col_f2, col_f3 = st.columns(3)
        f_q = col_f1.text_input("🔎 Recherche (nom/prénom)")
        f_niv = col_f2.selectbox("Niveau", ["— Tous —"] + list(NIVEAUX))
        f_retard = col_f3.checkbox("Retardataires uniquement")

        sql = ("SELECT id_eleve, nom, prenom, niveau, telephone1, "
               "date_inscription, date_paiement_suivant, montant_mensuel, reste "
               "FROM Eleves WHERE 1=1 ")
        params = []
        if f_q:
            sql += "AND (nom LIKE ? OR prenom LIKE ?) "
            params += [f"%{f_q}%", f"%{f_q}%"]
        if f_niv != "— Tous —":
            sql += "AND niveau=? "; params.append(f_niv)
        if f_retard:
            sql += "AND date_paiement_suivant < ? "; params.append(datetime.now())
        sql += "ORDER BY nom, prenom"

        with db_cursor() as (cur, _):
            cur.execute(sql, params)
            rows = cur.fetchall()

        data = []
        for r in rows:
            data.append({
                "ID": r.id_eleve, "Nom": r.nom, "Prénom": r.prenom,
                "Niveau": r.niveau, "Tél.": r.telephone1 or "",
                "Inscription": r.date_inscription.strftime("%Y-%m-%d") if r.date_inscription else "",
                "Prochain paiement": r.date_paiement_suivant.strftime("%Y-%m-%d") if r.date_paiement_suivant else "",
                "Mensuel": float(r.montant_mensuel or 0),
                "Reste": float(r.reste or 0),
            })
        st.dataframe(data, use_container_width=True, hide_index=True)
        st.caption(f"{len(data)} élève(s)")

        if data:
            with st.expander("✏️ Modifier / Archiver un élève"):
                sel_id = st.selectbox(
                    "Choisir", [d["ID"] for d in data],
                    format_func=lambda i: next(
                        f"#{d['ID']} — {d['Prénom']} {d['Nom']} ({d['Niveau']})"
                        for d in data if d["ID"] == i
                    ),
                )
                with db_cursor() as (cur, _):
                    cur.execute("SELECT * FROM Eleves WHERE id_eleve=?", (sel_id,))
                    e = cur.fetchone()
                with st.form("edit_eleve"):
                    nom = st.text_input("Nom", value=e.nom)
                    prenom = st.text_input("Prénom", value=e.prenom)
                    niveau = st.selectbox(
                        "Niveau", NIVEAUX,
                        index=NIVEAUX.index(e.niveau) if e.niveau in NIVEAUX else 0,
                    )
                    tel1 = st.text_input("Téléphone 1", value=e.telephone1 or "")
                    tel2 = st.text_input("Téléphone 2", value=e.telephone2 or "")
                    montant = st.number_input("Montant mensuel *", min_value=0.0, step=50.0,
                                              value=float(e.montant_mensuel or 0))
                    reste = st.number_input("Reste", min_value=0.0, step=10.0,
                                            value=float(e.reste or 0))
                    c1, c2 = st.columns(2)
                    save = c1.form_submit_button("💾 Enregistrer", use_container_width=True)
                    arc = c2.form_submit_button("📦 Archiver", use_container_width=True)
                if save:
                    if montant <= 0:
                        st.error("Montant mensuel obligatoire (> 0).")
                    else:
                        with db_cursor() as (cur, conn):
                            cur.execute(
                                "UPDATE Eleves SET nom=?, prenom=?, niveau=?, telephone1=?, "
                                "telephone2=?, montant_mensuel=?, reste=? WHERE id_eleve=?",
                                (nom, prenom, niveau, tel1, tel2, montant, reste, sel_id),
                            )
                            conn.commit()
                        st.success("Élève mis à jour."); st.rerun()
                if arc:
                    with db_cursor() as (cur, conn):
                        cur.execute(
                            "INSERT INTO Archives (id_eleve_origine, nom, prenom, niveau_archive, "
                            "telephone1, telephone2, date_archivage) VALUES (?,?,?,?,?,?,?)",
                            (e.id_eleve, e.nom, e.prenom, e.niveau, e.telephone1, e.telephone2,
                             datetime.now()),
                        )
                        cur.execute("DELETE FROM Inscriptions WHERE id_eleve=?", (sel_id,))
                        cur.execute("DELETE FROM Eleves WHERE id_eleve=?", (sel_id,))
                        conn.commit()
                    st.success("Élève archivé."); st.rerun()

    with tab_add:
        today = datetime.now()
        with db_cursor() as (cur, _):
            cur.execute("SELECT id_prof, nom, prenom, matiere FROM Enseignants ORDER BY nom")
            all_profs = [(r.id_prof, f"{r.prenom} {r.nom} ({r.matiere})")
                         for r in cur.fetchall()]

        with st.form("add_eleve"):
            c1, c2, c3 = st.columns(3)
            nom = c1.text_input("Nom *")
            prenom = c2.text_input("Prénom *")
            niveau = c3.selectbox("Niveau *", NIVEAUX)
            c4, c5 = st.columns(2)
            tel1 = c4.text_input("Téléphone 1")
            tel2 = c5.text_input("Téléphone 2")
            c6, c7, c8 = st.columns(3)
            d_ins = c6.date_input("Inscription", value=today.date())
            d_pay = c7.date_input("Prochain paiement", value=add_one_month(today).date())
            montant = c8.number_input("Montant mensuel *", min_value=0.0, step=50.0, value=0.0)
            sel_profs = st.multiselect(
                "Profs (inscriptions)",
                [p[0] for p in all_profs],
                format_func=lambda i: dict(all_profs).get(i, str(i)),
            )
            ok = st.form_submit_button("Ajouter", use_container_width=True)
        if ok:
            if not (nom and prenom and niveau):
                st.error("Nom, prénom et niveau sont obligatoires.")
            elif montant <= 0:
                st.error("Montant mensuel obligatoire (> 0).")
            else:
                with db_cursor() as (cur, conn):
                    cur.execute(
                        "INSERT INTO Eleves (nom, prenom, niveau, telephone1, telephone2, "
                        "date_inscription, date_paiement_suivant, montant_mensuel, reste) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (nom, prenom, niveau, tel1, tel2,
                         datetime.combine(d_ins, datetime.min.time()),
                         datetime.combine(d_pay, datetime.min.time()),
                         montant, 0.0),
                    )
                    eid = cur.lastrowid
                    for pid in sel_profs:
                        cur.execute("INSERT INTO Inscriptions (id_eleve, id_prof, nom_groupe) "
                                    "VALUES (?,?,?)", (eid, pid, None))
                    conn.commit()
                st.success(f"Élève #{eid} ajouté."); st.rerun()


# =====================================================================
# ENCAISSEMENT
# =====================================================================

elif page.endswith("Encaissement"):
    st.header("💵 Encaissement")
    with db_cursor() as (cur, _):
        cur.execute("SELECT id_eleve, nom, prenom, niveau, montant_mensuel, reste, "
                    "date_paiement_suivant FROM Eleves ORDER BY nom, prenom")
        eleves = cur.fetchall()
    if not eleves:
        st.info("Aucun élève."); st.stop()

    sel = st.selectbox(
        "Élève",
        [e.id_eleve for e in eleves],
        format_func=lambda i: next(
            f"{e.prenom} {e.nom} — {e.niveau} (mensuel {e.montant_mensuel or 0:.0f})"
            for e in eleves if e.id_eleve == i
        ),
    )
    eleve = next(e for e in eleves if e.id_eleve == sel)

    with db_cursor() as (cur, _):
        cur.execute(
            "SELECT e.id_prof, e.nom, e.prenom, e.matiere, i.nom_groupe "
            "FROM Inscriptions i JOIN Enseignants e ON e.id_prof=i.id_prof "
            "WHERE i.id_eleve=?", (sel,),
        )
        profs_inscrits = cur.fetchall()

    if not profs_inscrits:
        st.warning("Aucun prof inscrit pour cet élève. Inscris-le via la page Élèves.")
        st.stop()

    st.write(f"**Niveau** : {eleve.niveau} — **Mensuel** : {eleve.montant_mensuel or 0:.2f}")

    with st.form("payer"):
        sel_profs = st.multiselect(
            "Profs à payer",
            [p.id_prof for p in profs_inscrits],
            default=[p.id_prof for p in profs_inscrits],
            format_func=lambda i: next(
                f"{p.prenom} {p.nom} — {p.matiere}"
                for p in profs_inscrits if p.id_prof == i
            ),
        )
        montant_total = st.number_input(
            "Montant total encaissé (tous profs) *",
            min_value=0.0, step=50.0, value=float(eleve.montant_mensuel or 0),
        )
        st.caption("Le total sera réparti équitablement entre les profs cochés.")
        code = st.text_input(
            "Code de vérification *", type="password",
            help=f"Tapez {PAYMENT_VERIF_CODE} pour valider.",
        )
        ok = st.form_submit_button("✅ Confirmer le paiement", use_container_width=True)

    if ok:
        if code != PAYMENT_VERIF_CODE:
            st.error(f"Code de vérification incorrect. Tapez {PAYMENT_VERIF_CODE}.")
        elif not sel_profs:
            st.error("Coche au moins un prof.")
        elif montant_total <= 0:
            st.error("Montant total invalide.")
        else:
            part = round(montant_total / len(sel_profs), 2)
            base = eleve.date_paiement_suivant or datetime.now()
            mois = base.strftime("%Y-%m")
            new_pids = []
            with db_cursor() as (cur, conn):
                for pid in sel_profs:
                    cur.execute("SELECT nom, prenom, matiere FROM Enseignants WHERE id_prof=?", (pid,))
                    pr = cur.fetchone()
                    cur.execute(
                        "INSERT INTO Paiements (id_eleve, id_prof, eleve_nom, eleve_prenom, "
                        "eleve_niveau, prof_nom, prof_prenom, matiere, date_paiement, "
                        "montant, code_verif, mois_couvert) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (sel, pid, eleve.nom, eleve.prenom, eleve.niveau,
                         pr.nom, pr.prenom, pr.matiere, datetime.now(), part, code, mois),
                    )
                    new_pids.append(cur.lastrowid)
                cur.execute("UPDATE Eleves SET date_paiement_suivant=?, reste=0 WHERE id_eleve=?",
                            (add_one_month(base), sel))
                conn.commit()
            st.success(f"{len(new_pids)} paiement(s) enregistré(s) pour {mois}. "
                       f"Chaque prof : {part:.2f}.")
            # PDF reçu
            if HAS_REPORTLAB and len(new_pids) == 1:
                with db_cursor() as (cur, _):
                    cur.execute("SELECT * FROM Paiements WHERE id_paiement=?", (new_pids[0],))
                    p = cur.fetchone()
                buf = _build_recu_paiement_pdf(p)
                st.download_button("📥 Télécharger le reçu PDF", buf,
                                   file_name=f"recu_{p.id_paiement}.pdf",
                                   mime="application/pdf")


# =====================================================================
# PAIEMENTS
# =====================================================================

elif page.endswith("Paiements"):
    st.header("🧾 Paiements")
    col1, col2, col3 = st.columns(3)
    f_q = col1.text_input("Recherche élève")
    f_niv = col2.selectbox("Niveau", ["— Tous —"] + list(NIVEAUX), key="pn")
    f_mois = col3.text_input("Mois (YYYY-MM)")

    sql = ("SELECT id_paiement, eleve_nom, eleve_prenom, eleve_niveau, matiere, "
           "date_paiement, montant, mois_couvert FROM Paiements WHERE 1=1 ")
    params = []
    if f_q:
        sql += "AND (eleve_nom LIKE ? OR eleve_prenom LIKE ?) "
        params += [f"%{f_q}%", f"%{f_q}%"]
    if f_niv != "— Tous —":
        sql += "AND eleve_niveau=? "; params.append(f_niv)
    if f_mois:
        sql += "AND mois_couvert=? "; params.append(f_mois)
    sql += "ORDER BY date_paiement DESC"

    with db_cursor() as (cur, _):
        cur.execute(sql, params); rows = cur.fetchall()

    total = sum(r.montant or 0 for r in rows)
    st.metric("💰 Total filtré", f"{total:.2f}")
    data = [{
        "ID": r.id_paiement, "Élève": f"{r.eleve_prenom} {r.eleve_nom}",
        "Niveau": r.eleve_niveau, "Matière": r.matiere,
        "Date": r.date_paiement.strftime("%Y-%m-%d %H:%M") if r.date_paiement else "",
        "Mois": r.mois_couvert, "Montant": float(r.montant or 0),
    } for r in rows]
    st.dataframe(data, use_container_width=True, hide_index=True)

    if HAS_REPORTLAB and rows:
        sel = st.selectbox("Télécharger un reçu PDF",
                           [r.id_paiement for r in rows],
                           format_func=lambda i: f"#{i}")
        with db_cursor() as (cur, _):
            cur.execute("SELECT * FROM Paiements WHERE id_paiement=?", (sel,))
            p = cur.fetchone()
        buf = _build_recu_paiement_pdf(p)
        st.download_button("📥 Reçu PDF", buf, file_name=f"recu_{sel}.pdf",
                           mime="application/pdf")


# =====================================================================
# EMPLOI DU TEMPS
# =====================================================================

elif page.endswith("Emploi du temps"):
    st.header("📅 Emploi du temps")
    with db_cursor() as (cur, _):
        cur.execute("SELECT id_prof, nom, prenom, matiere FROM Enseignants "
                    "ORDER BY matiere, nom")
        profs = cur.fetchall()
    if not profs:
        st.info("Aucun prof.")
        st.stop()

    sel_prof = st.selectbox(
        "Prof", [p.id_prof for p in profs],
        format_func=lambda i: next(
            f"{p.prenom} {p.nom} — {p.matiere}" for p in profs if p.id_prof == i
        ),
    )
    prof = next(p for p in profs if p.id_prof == sel_prof)

    with db_cursor() as (cur, _):
        cur.execute("SELECT id_seance, jour, heure_debut, heure_fin, couleur, nom_groupe "
                    "FROM EmploiDuTemps WHERE id_prof=? ORDER BY heure_debut", (sel_prof,))
        seances = cur.fetchall()

    cols = st.columns(len(JOURS))
    for col, jour in zip(cols, JOURS):
        col.markdown(f"**{jour}**")
        for s in seances:
            if s.jour != jour:
                continue
            color = COULEURS_MAP.get(s.couleur, "#0d6efd")
            col.markdown(
                f"<div style='background:{color};color:#fff;padding:6px;"
                f"margin-bottom:4px;border-radius:4px;font-size:.85rem;'>"
                f"⏰ {s.heure_debut} – {s.heure_fin}<br>"
                f"📚 {prof.matiere}"
                + (f"<br>👥 {s.nom_groupe}" if s.nom_groupe else "")
                + "</div>",
                unsafe_allow_html=True,
            )
            if col.button("🗑️", key=f"del_{s.id_seance}"):
                with db_cursor() as (cur, conn):
                    cur.execute("DELETE FROM EmploiDuTemps WHERE id_seance=?", (s.id_seance,))
                    conn.commit()
                st.rerun()

    st.divider()
    with st.expander("➕ Ajouter une séance"):
        with st.form("add_seance"):
            c1, c2, c3 = st.columns(3)
            jour = c1.selectbox("Jour", JOURS)
            h_deb = c2.time_input("Heure début")
            h_fin = c3.time_input("Heure fin")
            c4, c5 = st.columns(2)
            couleur = c4.selectbox("Couleur", [c[0] for c in COULEURS])
            with db_cursor() as (cur, _):
                grps = fetch_groupes_for_prof(cur, sel_prof)
            groupe = c5.selectbox("Groupe", ["— Aucun —"] + grps)
            ok = st.form_submit_button("Ajouter", use_container_width=True)
        if ok:
            hd = h_deb.strftime("%H:%M"); hf = h_fin.strftime("%H:%M")
            if hf <= hd:
                st.error("Heure de fin doit être après l'heure de début.")
            else:
                with db_cursor() as (cur, conn):
                    cur.execute(
                        "INSERT INTO EmploiDuTemps (id_prof, jour, heure_debut, heure_fin, "
                        "couleur, nom_groupe) VALUES (?,?,?,?,?,?)",
                        (sel_prof, jour, hd, hf, couleur,
                         groupe if groupe != "— Aucun —" else None),
                    )
                    conn.commit()
                st.success(f"Séance {jour} {hd}–{hf} ajoutée."); st.rerun()


# =====================================================================
# ARCHIVES
# =====================================================================

elif page.endswith("Archives"):
    st.header("📦 Archives")
    f_niv = st.selectbox("Filtre niveau", ["— Tous —"] + list(NIVEAUX), key="an")
    sql = "SELECT * FROM Archives "
    params = []
    if f_niv != "— Tous —":
        sql += "WHERE niveau_archive=? "; params.append(f_niv)
    sql += "ORDER BY date_archivage DESC"

    with db_cursor() as (cur, _):
        cur.execute(sql, params); rows = cur.fetchall()

    if not rows:
        st.info("Aucune archive.")
    else:
        data = [{
            "ID": r.id_archive, "Nom": r.nom, "Prénom": r.prenom,
            "Niveau archivé": r.niveau_archive, "Tél.": r.telephone1 or "",
            "Date archivage": r.date_archivage.strftime("%Y-%m-%d") if r.date_archivage else "",
        } for r in rows]
        st.dataframe(data, use_container_width=True, hide_index=True)
        st.caption(f"{len(rows)} archive(s)")
