"""
Import des visages statiques de neovillage.org dans Django (migration unique).

Crée les comptes, profils et réponses Micro Ouvert pour les 11 réponses vidéo,
les 2 auteurs et les 2 portraits éditoriaux actuellement codés en dur dans
neovillage-site/accueil/visages.js.

    python manage.py import_visages                     # dry-run par défaut
    python manage.py import_visages --ecrire            # écrit dans la base
    python manage.py import_visages --ecrire --medias   # + copie les fichiers vidéo/image

Les médias (--medias) sont copiés depuis VISAGES_DIR vers MEDIA_ROOT/qdj/.
"""
import shutil
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.core.management.base import BaseCommand

from profiles.models import UserProfile, ReponseQDJ


REPONSES = [
    {"id": "yonathan-11", "username": "yonathan", "nom": "Yonathan",
     "village": "Sainte-Émélie-de-l'Énergie", "lat": 46.3175, "lon": -73.6458,
     "duree": "0:51", "q": "medaille",
     "citation": "Je remets une médaille à Louise Miller",
     "texte": "Quel voisin mérite une médaille ? J'aurais envie de donner une médaille à une voisine qui s'appelle Louise Miller, qui s'implique bénévolement à plusieurs aspects de notre communauté, entre autres celle d'une chorale de village qui dure depuis quelques années maintenant et qui fait beaucoup de bien à plusieurs personnes de se rassembler autour du chant. Et plus récemment, j'ai vu passer aussi qu'elle allait donner un atelier de fabrication de jouets Waldorf. Louise, elle est formée comme professeure Waldorf, et elle allait rassembler des gens, créer ces objets-là, puis les offrir aux enfants dans le cadre des festivités de Noël. Donc voilà, je remets une médaille à Louise Miller."},
    {"id": "pierre-8", "username": "pierre", "nom": "Pierre",
     "village": "Saint-Adrien", "lat": 45.783, "lon": -71.967,
     "duree": "1:00", "q": "ici",
     "citation": "On a moins d'espace pour la fuite",
     "texte": "Bonjour, je m'appelle Pierre Robichaud. J'habite dans le village de Saint-Adrien, à la limite de l'Estrie, le centre du Québec et Chaudière-Appalaches. On m'a demandé qu'est-ce qui me garde ici, dans mon village. Pour moi, c'est un choix d'enracinement. J'ai décidé de venir dans un lieu et de m'y installer parce que j'ai beaucoup voyagé et j'avais envie de développer des initiatives qui faisaient sens pour moi, puis de contribuer à un milieu, puis de voir ce qui se passe quand je reste assez longtemps quelque part, de voir un feedback sur mes actions, de pouvoir rencontrer des gens, développer des relations, des initiatives, puis aussi pour y fonder une famille, puis voir des enfants grandir dans un milieu qui est enrichissant, puis où les gens ont envie de s'y investir. Puis ce que je trouve intéressant de ce feedback-là qu'on reçoit des gens, c'est qu'on a moins d'espace pour la fuite. On reçoit un feedback sur nos actions, ça nous apprend à évoluer ensemble, puis je suis content de voir qu'on va pouvoir collaborer avec d'autres communautés."},
    {"id": "caroline-9", "username": "caroline_neuville", "nom": "Caroline",
     "village": "Neuville", "lat": 46.698, "lon": -71.582,
     "duree": "0:46", "q": "ici",
     "citation": "Je ne me sens pas incognito",
     "texte": "Qu'est-ce qui me garde dans mon village, en fait, c'est le calme. C'est le fleuve, beaucoup. La proximité avec des gens de cœur. Le fait que je ne me sens pas incognito. J'aime vraiment ça, moi, discuter avec mon épicier. J'aime ça connaître la personne auprès de qui je vais acheter mon café le matin. J'aime ça faire des sourires dans la rue, puis qu'on m'envoie la main. J'aime travailler aussi dans mon village. Ça, c'est vraiment un gros avantage. Je dîne à la maison. C'est formidable. J'aime les couleurs. J'aime le fait d'avoir l'impression que j'ai de l'espace aussi."},
    {"id": "caroline-10", "username": "caroline_roberval", "nom": "Caroline",
     "village": "Roberval", "lat": 48.519, "lon": -72.223,
     "duree": "0:39", "q": "ici",
     "citation": "Ce beau grand lac a été un grand conseiller, un grand sage",
     "texte": "Donc, je me trouve au bord de mon vieil ami, grand sage et conseiller, le lac Saint-Jean, à Robertval. Donc, je suis juste derrière l'hôpital. Je ne sais pas si on va le voir. On voit un bel arbre. L'hôpital de Robertval où je suis née. Donc, moi, j'ai les racines qui trentent dans ce beau grand lac. Et encore à ce jour, ça a été un grand conseiller, un grand sage. Donc, voilà, c'est ce qui m'amène ici, dans cette municipalité."},
    {"id": "grac-7", "username": "grac", "nom": "Grac",
     "village": "St-Gabriel de Brandon", "lat": 46.3, "lon": -73.3833,
     "duree": "0:56", "q": "ici",
     "citation": "C'est la première fois, d'ailleurs, que je suis enracinée quelque part aussi longtemps",
     "texte": "Alors, ben moi, qu'est-ce qui me garde dans mon village ? Dès le départ, ça a été les montagnes, dès le départ, ça a été le lac. Et après ça, quand j'ai choisi la maison que j'ai achetée, elle était à cinq minutes, vraiment, de tout, à pied. Je suis même à cinq minutes, et je lis en disant, moi, que je suis même à cinq minutes du salon funéraire. Alors, ben, voilà, c'est ça d'abord qui m'a amenée ici, puis qu'est-ce qui fait que je reste maintenant depuis huit ans ? C'est la première fois, d'ailleurs, que je suis enracinée quelque part aussi longtemps. Alors, de plus en plus, c'est la communauté, les humains que j'y croise, avec qui on discute de ce monde nouveau-là qu'on est en train de bâtir. J'ai pris grande joie à vous écouter, chacun de vous, messieurs. Et, ben, je trouvais que ça manquait justement de femmes pour partir dans cette belle aventure. Fait que moi, je suis très enthousiaste du projet."},
    {"id": "josef", "username": "josef", "nom": "Josef",
     "village": "Saint-Eustache", "lat": 45.565, "lon": -73.905,
     "duree": "0:57", "q": "ici",
     "citation": "On est eustachois par choix.",
     "texte": "Moi, ce qui me garde dans mon village, à Saint-Eustache, c'est le fait que j'ai bâti une vie où est-ce que je peux marcher, partout où je vais. J'habite dans un quartier où est-ce que j'ai tout proche de chez nous. Ça me prend un maximum 25 minutes de marcher, n'importe où dans le village, dans la ville. Et c'est vraiment, à Saint-Eustache, on a cette idéologie qui est on est eustachois par choix. Et j'ai choisi cette ville pour installer ma famille. Et j'ai choisi d'y rester maintenant que ma famille est grande, puis déménage de chez moi. Parce que mon épouse et moi, on adore cet espace, on adore l'énergie, on adore les fleurs. Dans le village, il y a un gros budget de fleurs, puis on trouve ça beau. On aime le vieillot, le côté ancien, qui, dans le vieux Saint-Eustache, on préserve ce qui est vrai. On préserve l'histoire de notre village. C'est pour ça qu'on est ici. C'est pour ça que moi, je suis là."},
    {"id": "steve", "username": "steve", "nom": "Steve",
     "village": "Nicolet", "lat": 46.225, "lon": -72.617,
     "duree": "0:58", "q": "ici",
     "citation": "Avant d'être un village géographique, c'est un village de cœur.",
     "texte": "Salut ! Donc, qu'est-ce qui me garde dans mon village ? En fait, mon village, il est grand. C'est un village qui est composé d'humains qui désirent faire société ensemble. Donc, avant d'être un village géographique, c'est un village de cœur. Un village où les humains décident de travailler ensemble, où les humains collaborent, où les humains se consultent, et puis font des échanges, et puis font la fête aussi, partagent une culture commune. Donc, c'est ce village-là que je me sens appelé à créer. Merci."},
    {"id": "pierre-luc", "username": "pierre_luc", "nom": "Pierre-Luc",
     "village": "Sherbrooke", "lat": 45.404, "lon": -71.893,
     "duree": "0:54", "q": "ici",
     "citation": "À chaque jour, je rencontre des personnes lumineuses.",
     "texte": "Qu'est-ce qui me garde ici, dans mon village, à Sherbrooke ? Ça fait un peu plus de deux ans que je suis ici, et à chaque jour, je rencontre des personnes lumineuses. À chaque jour, j'apprends l'existence d'un nouveau programme qui vient en aide aux personnes défavorisées. Et à chaque jour, je rencontre des gens de cœur qui s'impliquent, qui veulent faire une différence dans le monde. Et pendant la campagne électorale qui vient de se terminer, je faisais campagne pour Présence Québec, et j'ai rencontré des gens qui faisaient le chemin d'un changement intérieur. Parce qu'ils se disent que c'est la meilleure façon d'amener le changement qu'on veut voir dans le monde, ça commence en soi. Et qu'une fois qu'on va tous s'être connectés à notre cœur, c'est donc qu'on va pouvoir se rallier ensemble, puis s'élever tous ensemble, et construire le village que nos cœurs veulent voir."},
    {"id": "vincent", "username": "vincent", "nom": "Vincent",
     "village": "Sutton", "lat": 45.105, "lon": -72.616,
     "duree": "0:38", "q": "ici",
     "citation": "La proximité de la nature, l'échelle humaine.",
     "texte": "Moi, c'est vraiment... Je te dirais que pour moi, c'est la proximité de la nature, l'échelle humaine, toutes les fermes qu'il y a autour, le dynamisme culturel, la possibilité de juste sortir de la réalité de l'humain et aller dans la nature en tranquillité, être paisible, seul."},
    {"id": "fredo", "username": "fredo", "nom": "Frédo",
     "village": "Plateau Mont-Royal", "lat": 45.522, "lon": -73.581,
     "duree": "0:14", "q": "ici",
     "citation": "La montagne, les parcs, des amis… l'inertie.",
     "texte": "Alors, qu'est-ce qui me garde sur mon plateau ? La montagne, les parcs, des amis développeurs, l'inertie."},
    {"id": "yonathan", "username": "yonathan", "nom": "Yonathan",
     "village": "Sainte-Émélie-de-l'Énergie", "lat": 46.32, "lon": -73.64,
     "duree": "0:15", "q": "ici",
     "citation": "On évolue, ensemble.",
     "texte": "Donc, ben écoute, ce qui est meilleur dans mon village, c'est la communauté. C'est le fait qu'on s'en travaille. On évolue, ensemble."},
]

QUESTIONS = {
    "medaille": "Quel voisin mérite une médaille, et pourquoi ?",
    "ici": "Qu'est-ce qui te garde ici, dans ton village ?",
}

AUTEURS = [
    {"username": "colin", "nom": "Colin", "village": "St-Malachie",
     "lat": 46.537, "lon": -70.769,
     "bio_courte": "C'est un débat de société, provincial, qu'il faut, et non des prises de décision à la va-vite.",
     "lien_editorial": "/nouvelles/eolien-ecoutons-nous-dabord/"},
    {"username": "oli", "nom": "Oli", "village": "Lévis",
     "lat": 46.803, "lon": -71.178,
     "bio_courte": "Nous diversifions parfois nos placements sans nécessairement diversifier les mécanismes qui permettent d'y accéder.",
     "lien_editorial": "/nouvelles/diversifier-ses-dependances/"},
]

PORTRAITS = [
    {"username": "eric_senecal", "nom": "Éric", "village": "Sainte-Émélie-de-l'Énergie",
     "lat": 46.345, "lon": -73.70,
     "bio_courte": "Créer, rassembler, raconter en image."},
    {"username": "josef", "nom": "Joey", "village": "Saint-Eustache",
     "lat": 45.567, "lon": -73.900,
     "bio_courte": "Du 911 au silence intérieur."},
]


class Command(BaseCommand):
    help = "Importe les visages statiques de neovillage.org dans Django."

    def add_arguments(self, parser):
        parser.add_argument("--ecrire", action="store_true",
                            help="Écrit dans la base (dry-run par défaut).")
        parser.add_argument("--medias", action="store_true",
                            help="Copie aussi les fichiers vidéo/image vers MEDIA_ROOT.")
        parser.add_argument("--visages-dir", type=str,
                            default=r"C:\Users\jonat\neovillage-site\accueil\visages",
                            help="Dossier source des fichiers mp4/jpg.")

    def handle(self, *args, **opts):
        ecrire = opts["ecrire"]
        medias = opts["medias"]
        visages_dir = Path(opts["visages_dir"])
        mode = "ÉCRITURE" if ecrire else "DRY-RUN"
        self.stdout.write(self.style.NOTICE(f"Mode : {mode}\n"))

        # --- Profils (auteurs + portraits éditoriaux) ---
        for data in AUTEURS + PORTRAITS:
            user, profile, created = self._get_or_create_profile(data, ecrire)
            tag = "CRÉÉ" if created else "EXISTE"
            self.stdout.write(f"  [{tag}] {data['username']} — {data['village']}")

        # --- Réponses Micro Ouvert ---
        nb_created = nb_exists = 0
        for rep in REPONSES:
            user, profile, _ = self._get_or_create_profile(rep, ecrire)
            q_id = rep["q"]
            q_texte = QUESTIONS[q_id]
            exists = (
                ecrire
                and user.pk
                and ReponseQDJ.objects.filter(user=user, question_id=q_id).exists()
            )

            if exists:
                nb_exists += 1
                self.stdout.write(f"  [EXISTE] QDJ {rep['id']} ({rep['username']})")
                continue

            self.stdout.write(f"  [IMPORT] QDJ {rep['id']} ({rep['username']}) — {q_id}")
            if ecrire:
                ReponseQDJ.objects.create(
                    user=user,
                    question_id=q_id,
                    question_texte=q_texte,
                    corps=rep["texte"],
                    citation=rep["citation"],
                    publie=True,
                    consent_profil=True,
                    consent_accueil=True,
                )
            nb_created += 1

            if medias and ecrire:
                self._copy_media(visages_dir, rep["id"])

        self.stdout.write(self.style.SUCCESS(
            f"\n{nb_created} réponses importées, {nb_exists} déjà présentes."
        ))

    def _get_or_create_profile(self, data, ecrire):
        username = data["username"]
        if not ecrire:
            return User(username=username), UserProfile(), True
        try:
            user = User.objects.get(username=username)
            profile = user.profile
            created = False
            if not profile.lat and data.get("lat"):
                profile.lat = data["lat"]
                profile.lon = data["lon"]
                profile.save(update_fields=["lat", "lon"])
        except User.DoesNotExist:
            user = User.objects.create_user(
                username=username,
                first_name=data["nom"],
                is_active=False,
            )
            profile, _ = UserProfile.objects.get_or_create(user=user)
            profile.village = data["village"]
            profile.lat = data.get("lat")
            profile.lon = data.get("lon")
            profile.bio_courte = data.get("bio_courte", data.get("citation", ""))
            profile.onboarding_etape = 2
            profile.save()
            created = True
        return user, profile, created

    def _copy_media(self, source_dir, visage_id):
        media_root = Path(settings.MEDIA_ROOT)
        for ext, dest_dir in [(".mp4", "qdj/videos"), (".jpg", "qdj/thumbnails")]:
            src = source_dir / f"{visage_id}{ext}"
            if not src.exists():
                self.stdout.write(self.style.WARNING(f"    Absent : {src}"))
                continue
            dst = media_root / dest_dir / f"{visage_id}{ext}"
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            self.stdout.write(f"    Copié : {dst}")
