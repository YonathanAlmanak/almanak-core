"""Commande Django pour synchroniser & transcrire les retours bêta depuis Alfred Linux.

Usage sur OVH :
  python manage.py revue_site_cli exporter [--statut ouvert|tous] [--sans-transcription]
  python manage.py revue_site_cli transcrire <id> --texte "..."  (ou stdin via --stdin)
"""

import json
import sys

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from territories.models import CommentaireSite
from territories.revue_site import exporter_markdown, racine_medias_revue


class Command(BaseCommand):
    help = "Exporte les retours bêta en JSON/Markdown ou importe une transcription vocale locale."

    def add_arguments(self, parser):
        sub = parser.add_subparsers(dest="action", required=True)

        p_exp = sub.add_parser("exporter", help="Exporte les retours bêta (JSON ou Markdown).")
        p_exp.add_argument("--statut", default="ouvert", choices=["ouvert", "resolu", "archive", "tous"])
        p_exp.add_argument("--sans-transcription", action="store_true")
        p_exp.add_argument("--format", default="json", choices=["json", "md"])

        p_tr = sub.add_parser("transcrire", help="Enregistre la transcription locale d'un retour vocal.")
        p_tr.add_argument("commentaire_id", type=int)
        p_tr.add_argument("--texte", default="")
        p_tr.add_argument("--stdin", action="store_true")

    def handle(self, *args, **options):
        action = options["action"]
        if action == "exporter":
            qs = CommentaireSite.objects.select_related("auteur").all()
            if options["statut"] != "tous":
                qs = qs.filter(statut=options["statut"])
            if options["sans_transcription"]:
                qs = qs.exclude(audio_relatif="").filter(transcription="")
            items = list(qs[:200])
            if options["format"] == "md":
                self.stdout.write(exporter_markdown(items))
                return
            racine = str(racine_medias_revue())
            payload = {
                "racine_medias": racine,
                "commentaires": [
                    {
                        "id": c.id,
                        "auteur": (c.auteur.first_name or "").strip() or c.auteur.username,
                        "domaine": c.domaine,
                        "chemin": c.chemin,
                        "selecteur": c.selecteur,
                        "extrait": c.extrait,
                        "viewport": c.viewport,
                        "categorie": c.categorie,
                        "categorie_label": c.get_categorie_display(),
                        "texte": c.texte,
                        "transcription": c.transcription,
                        "audio_relatif": c.audio_relatif,
                        "audio_duree_s": c.audio_duree_s,
                        "capture_relatif": c.capture_relatif,
                        "statut": c.statut,
                        "cree_le": timezone.localtime(c.cree_le).strftime("%Y-%m-%d %H:%M"),
                    }
                    for c in items
                ],
            }
            self.stdout.write(json.dumps(payload, ensure_ascii=False))
            return

        if action == "transcrire":
            cid = options["commentaire_id"]
            texte = sys.stdin.read().strip() if options["stdin"] else (options["texte"] or "").strip()
            if not texte:
                raise CommandError("Texte de transcription vide.")
            c = CommentaireSite.objects.filter(pk=cid).first()
            if not c:
                raise CommandError(f"CommentaireSite #{cid} introuvable.")
            c.transcription = texte[:5000]
            c.save(update_fields=["transcription", "modifie_le"])
            self.stdout.write(json.dumps({"ok": True, "id": c.id, "chars": len(c.transcription)}))
