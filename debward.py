"""DebWard : menu pr auditer é corriger la VM Debian. Lancement : python3 debward.py"""
import html
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
from datetime import datetime
from pathlib import Path

try:
    import yaml
except ImportError:
    raise SystemExit("Il manque PyYAML : lancez « pip install pyyaml » dans un environnement Python (venv).")

RACINE = Path(__file__).resolve().parent  # dossier du projet, marche partout

# nom affiché : (tags pr l'audit, tags pr la correction, None = pas de correction)
# "5.1." avec un point a la fin = ttes les règles ki commencent par 5.1.
FAMILLES = {
    "/tmp et /dev/shm": ("montage", "montage"),
    "Modules noyau": ("modules", "modules"),
    "Mises à jour": ("mises_a_jour", None),
    "AppArmor": ("apparmor", "apparmor"),
    "Démarrage (GRUB)": ("grub", None),  # GRUB : jamais corrigé ici, tro risqué
    "Paramètres du noyau": ("noyau", "noyau"),
    "Bannières": ("bannieres", "bannieres"),
    "Fichiers sensibles": ("fichiers", None),
    "Fichiers SUID et SGID": ("suid", None),
    "Utilisateurs et groupes": ("comptes", None),
    "Services": ("2.1.", "2.1."),
    "Heure": ("2.3.", "2.3."),
    "Pare-feu": ("4.1.", "4.1."),
    "Serveur SSH": ("5.1.", "5.1."),
    "sudo": ("5.2.", "5.2."),
    "Mots de passe": ("5.3.", "5.3."),
    "Comptes": ("5.4.", "5.4."),
    "auditd": ("6.2.", "6.2."),
    "AIDE": ("6.3.", "6.3."),
}
PARTIES = {"Partie A": "partie_a", "Partie B": "partie_b", "Partie C": "partie_c"}
# titre affiché juste avant cette famille
GROUPES = {"/tmp et /dev/shm": "Partie A - Système", "Services": "Partie B - Services et réseau",
           "sudo": "Partie C - Accès et traçabilité"}
# ptit texte gris clair a coté du choix
DESCRIPTIONS = {
    "Auditer": "vérifier sans modifier le serveur",
    "Corriger": "essai à blanc, puis confirmation",
    "Choisir la machine": "adresse, utilisateur, clé SSH",
    "Tout": "les parties A, B et C",
    "Une partie": "A, B ou C",
    "Une famille précise": "SSH, pare-feu, sudo...",
    "Partie A": "système",
    "Partie B": "services et réseau",
    "Partie C": "accès et traçabilité",
    **{nom: "audit seulement" for nom, tags in FAMILLES.items() if tags[1] is None},
}
# début du nom des tâches ansible -> nom de famille affiché
ETIQUETTES = {"Montage": "/tmp et /dev/shm", "Modules": "Modules noyau", "1.3.1.1": "AppArmor"}
# ces tâches font ke lire ou vérifier, on les compte pas comme conformes
LECTURES = ("Gathering", "Lire", "Lister", "Chercher", "Trouver", "Vérifier", "Choisir", "Tester", "Simuler", "Signaler")
COULEURS = {"PASS": "1;32", "FAIL": "1;31", "ERROR": "1;33", "MANUEL": "1;33", "alerte": "33",
            "cyan": "36", "titre": "1;36", "blanc": "1", "vert": "32", "numero": "1;32",
            "gris": "90", "clair": "37", "rouge": "31"}  # blanc = gras sans couleur, lisible aussi sur fond clair
TITRE = """\
██████╗ ███████╗██████╗ ██╗    ██╗ █████╗ ██████╗ ██████╗
██╔══██╗██╔════╝██╔══██╗██║    ██║██╔══██╗██╔══██╗██╔══██╗
██║  ██║█████╗  ██████╔╝██║ █╗ ██║███████║██████╔╝██║  ██║
██║  ██║██╔══╝  ██╔══██╗██║███╗██║██╔══██║██╔══██╗██║  ██║
██████╔╝███████╗██████╔╝╚███╔███╔╝██║  ██║██║  ██║██████╔╝
╚═════╝ ╚══════╝╚═════╝  ╚══╝╚══╝ ╚═╝  ╚═╝╚═╝  ╚═╝╚═════╝"""
LARGEUR = 70  # largeur du cadre des menus
INVENTAIRE = RACINE / "inventory.ini"  # la machine a auditer


def couleur(texte, nom):
    # met la couleur, sauf si on écrit pas ds un terminal ou si le nom existe pas
    if nom not in COULEURS or not sys.stdout.isatty():
        return texte
    return f"\033[{COULEURS[nom]}m{texte}\033[0m"


def longueur(texte):
    # nb de caractères visibles, sans compter les codes couleur
    return len(re.sub(r"\033\[[\d;]*m", "", texte))


def couper(texte, taille):
    # tro long = on coupe avec …
    return texte if len(texte) <= taille else texte[:taille - 1] + "…"


def petit_ecran():
    return shutil.get_terminal_size().columns < 80


def centrer(texte, largeur=0):
    # décale tt le bloc d'un coup, le dessin garde sa forme
    lignes = texte.split("\n")
    largeur = largeur or max(map(longueur, lignes))
    marge = 0 if petit_ecran() else max(0, (shutil.get_terminal_size().columns - largeur) // 2)
    return "\n".join(" " * marge + ligne for ligne in lignes)


def effacer():
    if sys.stdout.isatty():
        print("\033[2J\033[H", end="")


def pause(message="", suite="revenir au menu"):
    # laisse le temps de lire avant d'effacer l'écran
    if message:
        print("\n" + centrer(message))
    input("\n" + centrer(f"Entrée pour {suite} "))


def accueil():
    # le chateau, le gros titre pui les noms, si le fichier manque c pas grave
    effacer()
    banniere = RACINE / "banniere.txt"
    if banniere.exists():
        dessin = banniere.read_text(encoding="utf-8").splitlines()
        tiers = len(dessin) / 3  # haut cyan, milieu blanc, bas vert
        print(centrer("\n".join(couleur(ligne, ["cyan", "blanc", "vert"][int(n / tiers)])
                                for n, ligne in enumerate(dessin))) + "\n")
    titre = "DEBWARD" if petit_ecran() else TITRE
    print(centrer("\n".join(couleur(ligne, "titre") for ligne in titre.split("\n"))) + "\n")
    print(centrer(couleur("Audit et durcissement Debian 13", "blanc")))
    print(centrer("@mahdifahs   @MAYAS72   @ArameSamb"))
    print(centrer(couleur("Dessin : Jeffrey T. Crites - asciiart.eu", "gris")))
    pause(suite="commencer")


def lire_titres():
    # on lit les 3 regles.yml : numéro -> titre
    titres = {}
    for fichier in sorted(RACINE.glob("regles/partie_*/regles.yml")):
        for regles in yaml.safe_load(fichier.read_text(encoding="utf-8")).values():
            titres.update({numero: regle["titre"] for numero, regle in regles.items()})
    return titres


def trouver_tags(tag):
    # "5.1." devient "5.1.1,5.1.2,..." é les autres tags bougent pas
    if tag and tag.endswith("."):
        return ",".join(numero for numero in lire_titres() if numero.startswith(tag))
    return tag


def cadre(titre, lignes):
    # dessine le cadre double, on complète avec des espaces pr ke le bord reste droit
    if petit_ecran():
        return "\n".join([couleur(titre, "blanc"), *lignes])
    bord, dedans = couleur("║", "cyan"), LARGEUR - 2
    titre = " " * ((dedans - len(titre)) // 2) + couleur(titre, "blanc")
    milieu = [bord + ligne + " " * (dedans - longueur(ligne)) + bord for ligne in [titre, *lignes]]
    return centrer("\n".join([couleur("╔" + "═" * dedans + "╗", "cyan"), *milieu,
                              couleur("╚" + "═" * dedans + "╝", "cyan")]))


def demander(titre, choix, zero=None, sous_titre="", aide=DESCRIPTIONS, propre=True):
    # affiche le menu é renvoie le numéro, on repose la question si c faux
    # propre=False : on efface pas l'écran, pr garder les résultats au dessus
    entrees = list(enumerate(choix, 1)) + ([(0, zero)] if zero else [])
    serre = len(entrees) > 10  # liste longue = pas de ligne vide
    lignes = [""]
    if sous_titre:
        lignes = [sous_titre[:LARGEUR - 4].center(LARGEUR - 2).rstrip(), ""]
    for numero, texte in entrees:
        if texte in GROUPES:
            lignes.append("  " + couleur(GROUPES[texte], "blanc"))
        nom = couleur(f"{texte:<25}", "rouge" if texte in ("Quitter", "Retour", "Annuler") else "")
        lignes.append(f"    {couleur(f'{numero:>2}', 'numero')}  {nom}{couleur(aide.get(texte, ''), 'clair')}")
        if not serre:
            lignes.append("")
    erreur = ""
    while True:
        if propre:
            effacer()
        print(cadre(titre, lignes))
        print(centrer(couleur(erreur, "alerte")))
        reponse = input(centrer("Votre choix : ")).strip()
        if reponse in [str(numero) for numero, _ in entrees]:
            return int(reponse)
        erreur = "Choix inconnu"


def lire_cible():
    # renvoie "utilisateur@adresse" lu ds inventory.ini, ou "" si y a rien
    texte = INVENTAIRE.read_text(encoding="utf-8") if INVENTAIRE.exists() else ""
    adresse = re.search(r"^[^#\n]*\bansible_host=(\S+)", texte, re.M)
    utilisateur = re.search(r"^[^#\n]*\bansible_user=(\S+)", texte, re.M)
    return f"{utilisateur[1]}@{adresse[1]}" if adresse and utilisateur else ""


def saisir(question, valide, erreur):
    # repose la question tant ke la réponse est pas bonne
    while True:
        reponse = input(centrer(question, LARGEUR)).strip()
        if valide(reponse):
            return reponse
        print(centrer(couleur(erreur, "alerte"), LARGEUR))


def choisir_machine():
    # on demande la machine, on teste ssh, é on enregistre seulement si ca marche
    effacer()
    print(cadre("Choisir la machine", ["", "    Tapez 0 comme adresse pour revenir au menu.", ""]) + "\n")
    # 1er caractère = lettre ou chiffre, com ca ssh le prend jamais pr une option
    nom_simple = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*").fullmatch
    adresse = saisir("Adresse (IP ou nom) : ", nom_simple, "Adresse vide ou invalide")
    if adresse == "0":
        return
    utilisateur = saisir("Utilisateur : ", nom_simple, "Utilisateur vide ou invalide")
    cle = saisir("Clé SSH (Entrée = clé par défaut) : ",
                 lambda chemin: not chemin or Path(chemin).expanduser().is_file(), "Clé introuvable")
    # publickey = clé obligatoire, ssh demande jamais le mdp du serveur
    commande = ["ssh", "-o", "ConnectTimeout=5", "-o", "PreferredAuthentications=publickey"]
    ligne = f"debian ansible_host={adresse} ansible_user={utilisateur}"
    if cle:
        cle = str(Path(cle).expanduser().resolve())
        commande += ["-i", cle]
        ligne += f" ansible_ssh_private_key_file={shlex.quote(cle)}"
    print("\n" + centrer("Test de la connexion...") + "\n")
    if subprocess.run([*commande, f"{utilisateur}@{adresse}", "true"]).returncode != 0:
        return pause(couleur("Connexion impossible : la machine choisie avant est gardée.", "alerte")
                     + "\nVérifiez que la machine est allumée,"
                     + "\nque l'adresse et l'utilisateur sont bons,"
                     + "\net que votre clé SSH est installée dessus.")
    INVENTAIRE.write_text(f"[cible]\n{ligne}\n", encoding="utf-8")
    pause(couleur("Machine enregistrée", "PASS"))


def choisir_cible(action):
    # renvoie (nom, tags audit, tags correction), ou None pr revenir au menu
    while True:
        choix = demander(action, ["Tout", "Une partie", "Une famille précise"], "Retour")
        if choix == 0:
            return None
        if choix == 1:
            return "Tout", "", ""  # tags vides = on lance tt
        noms = list(PARTIES if choix == 2 else FAMILLES)
        numero = demander("Choisissez", noms, "Retour")
        if numero:
            nom = noms[numero - 1]
            if choix == 2:
                return nom, PARTIES[nom], PARTIES[nom]
            audit, correction = FAMILLES[nom]
            return nom, trouver_tags(audit), trouver_tags(correction)


def lancer(playbook, tags, suivre, options=()):
    # suivre = la fonction ki affiche chaque ligne a sa façon
    # on lance ansible é on garde tt ds une liste, -K = c ansible ki demande le mdp
    commande = ["ansible-playbook", "-i", "inventory.ini", playbook, "-K", *options]
    if tags:
        commande += ["--tags", tags]
    # moins de blabla : pas de taches sautées ni d'avertissements python
    environnement = {**os.environ, "ANSIBLE_DISPLAY_SKIPPED_HOSTS": "false", "PYTHONWARNINGS": "ignore"}
    lignes = []
    try:
        with subprocess.Popen(commande, cwd=RACINE, env=environnement, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, encoding="utf-8") as processus:
            for ligne in processus.stdout:
                lignes.append(ligne)  # on garde tjrs le texte d'origine
                suivre(ligne)
    except FileNotFoundError:
        print("Ansible n'est pas installé sur cette machine.")
        return 1, []
    return processus.returncode, lignes


def lire_resultats(lignes):
    # on cherche les lignes genre "7.1.5 : FAIL"
    motif = r'"(\d+(?:\.\d+)+) : (PASS|FAIL|ERROR|MANUEL|NON APPLICABLE)\b'
    return dict(re.findall(motif, "".join(lignes)))


def compter(resultats):
    # PASS é FAIL tjrs affichés, les autres seulement si y en a
    statuts = list(resultats.values())
    return {s: statuts.count(s) for s in ["PASS", "FAIL", *sorted(set(statuts) - {"PASS", "FAIL"})]}


def creer_rapport(nom, resultats):
    # on fabrique la page html, html.escape évite de casser la page
    titres, date = lire_titres(), datetime.now()
    total = ", ".join(f"{statut} : {nombre}" for statut, nombre in compter(resultats).items())
    lignes = "\n".join(
        f"<tr><td>{html.escape(r)}</td><td>{html.escape(titres.get(r, ''))}</td><td>{html.escape(s)}</td></tr>"
        for r, s in resultats.items())
    page = f"""<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8"><title>Rapport DebWard</title>
<style>body {{ color: black; background: white; font-family: sans-serif; margin: 2em; }}
table {{ border-collapse: collapse; }} th, td {{ border: 1px solid black; padding: 4px 8px; text-align: left; }}</style>
</head><body><h1>Rapport DebWard</h1>
<p>Date : {date:%d/%m/%Y %H:%M:%S}<br>Audit : {html.escape(nom)}<br>{html.escape(total)}</p>
<table><tr><th>Règle</th><th>Titre</th><th>Résultat</th></tr>
{lignes}
</table></body></html>
"""
    chemin = RACINE / "resultats" / f"debward_{date:%d%m%Y_%H-%M-%S}.html"
    chemin.parent.mkdir(exist_ok=True)
    chemin.write_text(page, encoding="utf-8")
    return chemin


def auditer(nom, tags):
    # audit pui rapport, si ca plante on fait pas de rapport
    print("\n" + centrer("Audit en cours, les résultats arrivent petit à petit.") + "\n")
    titres = lire_titres()

    def suivre(ligne):
        for regle, statut in lire_resultats([ligne]).items():
            titre = couper(titres.get(regle, ""), 58)
            print(centrer(f"{regle:<9}  {titre:<58}  {couleur(statut, statut)}", 77))

    code, lignes = lancer("audit.yml", tags, suivre)
    resultats = lire_resultats(lignes)
    if code != 0 or not resultats:
        print("".join(lignes[-20:]))  # la fin d'ansible, pr comprendre l'erreur
        return pause("L'audit a échoué ou n'a donné aucun résultat : pas de rapport.")
    chemin = creer_rapport(nom, resultats)
    total = compter(resultats)
    print("\n" + centrer("   ".join(couleur(f"{s} : {n}", s) for s, n in total.items())))
    notees = total["PASS"] + total["FAIL"]  # MANUEL é ERROR comptent pas
    if notees:
        print(centrer(f"Conformité : {100 * total['PASS'] / notees:.1f} %".replace(".", ",")))
    pause(f"Rapport : {chemin}")


def lire_message(ligne):
    # sort le message d'erreur d'une ligne "fatal: [...] => {...}"
    texte = ligne.partition("=> ")[2].strip() or ligne.strip()
    try:
        infos = json.loads(texte)
    except ValueError:
        return texte  # pas du json, on montre tt
    message, erreur = str(infos.get("msg", "")).strip(), str(infos.get("stderr", "")).strip()
    return (message if erreur in message else f"{message} : {erreur}") or texte


def lire_tache(bloc):
    # bloc = ttes les lignes d'une tâche, de "TASK [...]" jusk'a la suivante
    entete = re.match(r"(?:TASK|RUNNING HANDLER) \[(.*)\]", bloc[0]) if bloc else None
    if not entete:
        return None
    debut, *suite = entete[1].split(" : ", 1)[-1].split(" | ")
    texte = suite[-1] if suite else debut
    famille = ETIQUETTES.get(debut) or next(
        (nom for nom, (tag, _) in FAMILLES.items() if tag.endswith(".") and debut.startswith(tag)), debut)
    messages = [lire_message(ligne) for ligne in bloc if re.match(r"(failed|fatal): \[", ligne)]
    messages = list(dict.fromkeys(messages))  # enlève les doublons
    ignore = any(ligne.startswith("...ignoring") for ligne in bloc)
    changements = sum(ligne.startswith("changed: [") for ligne in bloc)
    conforme = any(ligne.startswith("ok: [") for ligne in bloc) and not texte.startswith(LECTURES)
    if re.fullmatch(r"[\d.]+", debut):
        texte = f"{debut} {texte}"
    return {"famille": famille, "texte": texte, "changements": changements, "lignes": list(bloc),
            "erreurs": [] if ignore else messages, "ignorees": messages if ignore else [],
            "conforme": conforme and not changements and not messages}


def afficher_tache(tache, fait):
    # une ligne si ca change, si c ignoré ou si ca plante, sinon rien
    def ligne(statut, nom):
        print(centrer(f"{tache['famille']:<19} {couper(tache['texte'], 41):<41} {couleur(statut, nom)}", 77))

    if tache["changements"]:
        ligne(f"{'CORRIGÉ' if fait else 'À CORRIGER'} ({tache['changements']})", "PASS" if fait else "ERROR")
    if tache["ignorees"]:
        ligne("IGNORÉ", "ERROR")
        for message in tache["ignorees"]:
            print(centrer(couleur("  " + couper(message.splitlines()[0], 75), "alerte"), 77))
    if tache["erreurs"]:
        ligne("ERREUR", "FAIL")
        for message in tache["erreurs"]:  # jamais coupé, on veut tt lire
            for morceau in textwrap.wrap(message, 75):
                print(centrer(couleur("  " + morceau, "rouge"), 77))


def derouler(tags, options, fait):
    # lance la correction (ou l'essai) é affiche les tâches une par une
    bloc, taches = [], []

    def finir():
        tache = lire_tache(bloc)
        bloc.clear()
        if tache:
            taches.append(tache)
            afficher_tache(tache, fait)

    def suivre(ligne):
        if ligne.startswith(("TASK [", "RUNNING HANDLER [", "PLAY RECAP")):
            finir()  # nouvelle tâche = la précédente est finie
        bloc.append(ligne)

    code, lignes = lancer("remediation.yml", tags, suivre, options)
    finir()
    nombre = {nom: sum(bool(t[nom]) for t in taches) for nom in ("changements", "conforme", "erreurs", "ignorees")}
    total = [couleur(f"{nombre['changements']} {'corrigé(s)' if fait else 'à corriger'}", "PASS" if fait else "ERROR"),
             couleur(f"{nombre['conforme']} déjà conforme(s)", "PASS"),
             couleur(f"{nombre['erreurs']} erreur(s)", "FAIL" if nombre["erreurs"] else "blanc")]
    if nombre["ignorees"]:
        total.append(couleur(f"{nombre['ignorees']} ignorée(s)", "ERROR"))
    print("\n" + centrer("   ".join(total)) + "\n")
    return code, lignes, taches, nombre


def voir_detail(taches):
    # montre juste les lignes ajoutées (+) é enlevées (-)
    for tache in [t for t in taches if t["changements"]]:
        details, texte = [], "".join(tache["lignes"])
        for ligne in texte.splitlines():
            if re.match(r"(---|\+\+\+) (before|after)", ligne):
                if ligne.startswith("+++ after: "):
                    details.append(couleur(ligne[11:], "gris"))  # le nom du fichier
            elif ligne[:1] in ("+", "-"):
                details.append(couleur(ligne, "vert" if ligne[0] == "+" else "rouge"))
        # les paquets ont pas de + ni de -, on les cherche a part
        for action, paquets in re.findall(r"^The following (NEW packages will be installed|"
                                          r"packages will be REMOVED|packages will be upgraded):\n((?:  .*\n)+)", texte, re.M):
            signe, nom = ("-", "rouge") if "REMOVED" in action else ("+", "vert")
            details += [couleur(f"{signe} paquet {paquet}", nom) for paquet in paquets.split()]
        print("\n" + centrer(couleur(f"{tache['famille']} - {tache['texte']}", "blanc"), 77))
        print(centrer("\n".join(details or ["Ansible ne donne pas de détail pour cette tâche."]), 77))
    print()


def corriger(nom, tags_audit, tags):
    # essai a blanc, pui "oui", pui vraie correction
    if tags is None:
        return pause(f"« {nom} » n'a pas de correction automatique : à corriger à la main.")
    if nom == "Tout":
        print("\n" + centrer(couleur("ATTENTION : SSH, le pare-feu et les mots de passe seront modifiés."
                                     "\nFaites un snapshot du serveur avant de continuer.", "alerte")))
    options = ["-e", "tout_corriger=true", "--skip-tags", "grub"]  # jamais GRUB
    print("\n" + centrer("Essai à blanc, rien n'est modifié...") + "\n")
    code, lignes, taches, nombre = derouler(tags, [*options, "--check", "--diff"], False)
    # 2 = une tâche a raté, les autres codes = ansible a pas pu bosser
    if code not in (0, 2) or not taches or (code and not nombre["erreurs"]):
        print("".join(lignes[-20:]))
        return pause(couleur("L'essai à blanc n'a pas pu se faire : correction annulée.", "rouge"))
    # tâches sautées = --check a pas pu les simuler, donc on peut pas dire ke tt est bon
    sautees = re.search(r"skipped=[1-9]", "".join(lignes))
    rien = not nombre["changements"] and not nombre["erreurs"]
    if rien and not sautees:
        message = couleur("Tout est déjà conforme", "PASS")
        if nombre["ignorees"]:
            message = couleur("Rien à corriger, mais une tâche a été ignorée : voir au-dessus.", "alerte")
        return pause(message)
    if rien:
        print(centrer(couleur("Certaines corrections ne peuvent pas être simulées", "alerte")) + "\n")
    if nombre["erreurs"]:
        print(centrer(couleur("ATTENTION : l'essai à blanc a rencontré une erreur, lisez-la ci-dessus."
                              "\nC'est normal si elle vient d'un paquet pas encore installé."
                              "\nSinon, ne continuez pas.", "alerte")) + "\n")
    aide = {"Voir le détail": "lignes ajoutées et enlevées", "Corriger": "demande d'écrire « oui »"}
    if rien:
        del aide["Voir le détail"]  # y a rien a montrer
    while True:
        choix = demander("Que faire ?", list(aide), "Annuler", aide=aide, propre=False)
        if choix == 0:
            return
        if choix == len(aide):  # Corriger est tjrs le dernier
            break
        voir_detail(taches)
    print("\n" + centrer(f"Cible : {lire_cible()}"))
    if input(centrer("Écrivez « oui » pour corriger vraiment : ")).strip().lower() != "oui":
        return pause("Correction annulée.")
    print("\n" + centrer("Correction en cours...") + "\n")
    code, lignes, taches, _ = derouler(tags, options, True)
    if code != 0 or not taches:
        print("".join(lignes[-20:]))
        print(centrer(couleur("La correction a échoué : lisez l'erreur ci-dessus.", "rouge")) + "\n")
    else:
        print(centrer(couleur("Correction terminée.", "PASS")) + "\n")
    if demander("Relancer l'audit ?", ["Oui", "Non"], propre=False) == 1:
        auditer(nom, tags_audit)


def main():
    # menu principal, on tourne jusk'a Quitter
    accueil()
    if not INVENTAIRE.exists():  # 1er lancement
        choisir_machine()
    while True:
        choix = demander("DebWard", ["Auditer", "Corriger", "Choisir la machine", "Quitter"],
                         sous_titre=f"Cible : {lire_cible() or 'aucune'}")
        if choix == 4:
            return
        if choix == 3 or not lire_cible():  # pas de machine = rien a lancer
            choisir_machine()
            continue
        cible = choisir_cible("Auditer" if choix == 1 else "Corriger")
        if cible and choix == 1:
            auditer(cible[0], cible[1])
        elif cible:
            corriger(*cible)


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):  # Ctrl+C ou Ctrl+D
        print("\nAu revoir.")
