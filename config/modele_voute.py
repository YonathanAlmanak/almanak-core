"""
Modèle de base d'une voûte Almanak (Yonathan, 30/11/26), tiré de la structure de la sienne.
Générique : aucun contenu personnel. Semé une seule fois, jamais par-dessus ce que la personne a écrit.
ALMA.md viendra plus tard.
"""


def _tete(type_, tags, jour):
    return f"---\ntype: {type_}\ntags: [{tags}]\ncreated: {jour}\nstatus: actif\n---\n\n"


def fichiers(nom, jour):
    return {
        "_Hub.md": _tete("hub", "hub, almanak", jour) + f"""# Voûte de {nom}

La vue d'ensemble : des liens, jamais le détail.

- [[INDEX]] : la table des matières, tenue à jour par Almanak
- [[_Contexte]] : comment la voûte est rangée
- [[CLAUDE]] : les règles pour l'IA qui t'aide
- [[SKILLS]] : ce que tu peux lui demander

## Mes projets

_À compléter._

## Mes casquettes

_À compléter._
""",
        "CLAUDE.md": _tete("regles-ia", "ia, règles, almanak", jour) + f"""# Règles pour l'IA dans la voûte de {nom}

## Qui je suis

_À compléter par {nom}. L'IA n'écrit jamais cette partie à sa place._

## Structure

- `1-Inbox/` : ce qui arrive, non trié
- `2-Projects/` : un sous-dossier par projet, avec un `_Hub.md` et un `CONTEXT.md`
- `3-Casquettes/` : les rôles récurrents, même structure
- `4-Resources/` : les références externes
- `5-Archives/` : ce qui est terminé ou en pause

Toujours lire le `_Contexte.md` d'un dossier avant d'y écrire.

## Règles

- **Une note = une idée.** Scinder une note qui en contient plusieurs.
- Chaque note a ses étiquettes en tête : `type`, `tags`, `created`, `status`.
- Chercher si le concept existe déjà : lier plutôt que dupliquer.
- Distinguer le confirmé (`actif`), l'hypothèse (`hypothèse`) et ce qui reste à trier (`à trier`).
- Ne jamais remplir un `CONTEXT.md` à la place de la personne : laisser « _À compléter._ ».
- Ne rien supprimer, publier ou envoyer sans son accord.
- Ne jamais demander ni écrire un mot de passe ou une clé.
- Poser une question quand le sens n'est pas clair.
""",
        "SKILLS.md": _tete("skills", "ia, skills, almanak", jour) + """# Ce que tu peux demander

- **Traiter l'inbox** : trier les notes de `1-Inbox/`, les scinder au besoin et proposer des liens.
- **Atomiser une note** : couper une note trop dense en une note hub et des notes simples.
- **Résumer un projet** : faire le point à partir de son `_Hub.md` et de ses notes.
- **Ingérer** : résumer un lien ou une transcription, et le relier à ce qui existe.
""",
    }
