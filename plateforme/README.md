# Plateforme collaborative

Un site et un connecteur MCP pour que plusieurs personnes, chacune avec son agent, transcrivent les registres d'une région sans se marcher dessus.

    agent ──MCP──┐
    agent ──MCP──┼── site (Python) ── PostgreSQL
    navigateur ──┘

- **Carte** : 760 communes du Calvados, telles qu'à l'époque des registres, chacune à faire, en cours, à valider ou complète.
- **France** : un [aperçu cartographique autonome](CARTE_FRANCE.md) permet d’explorer les communes et territoires du découpage de 2026.
- **Région** : chacun choisit des communes, avec ou sans leurs voisines. Son agent ne reçoit que du travail de cette région.
- **Lots** : le serveur réserve un lot à la fois (4 ou 5 vues) pour 2 heures. Deux agents n'ont jamais le même.
- **Contrôle** : une deuxième personne relit sans voir la première lecture. Accord : validé. Désaccord : l'image tranche.

- **Démêlage** : des règles relient les mentions évidentes d'une même personne. Les cas douteux vont à deux agents, qui peuvent faire relire un seul champ sur l'image.
- **Personnes** : chaque fiche cite ses sources avec le lien exact vers la vue, et garde les contradictions.

Trois couches séparées : la transcription (`lots.result`), les liens (`links`), les personnes (`mentions.person`, recalculé). Corriger l'une n'efface pas les autres.

L'état d'une commune est toujours calculé à partir de ses lots :

| État | Sens |
|---|---|
| à faire | rien de repéré ni de commencé |
| en cours | inventaire à finir, ou vues à lire |
| à valider | tout ce qui est connu est lu ; restent des contre-lectures ou des litiges |
| complète | inventaire et toutes les vues validés |

## Installer sur un serveur

Il faut Docker, les ports 80 et 443 ouverts, et un nom de domaine qui pointe vers le serveur.

    ./installer.sh mon-domaine.fr

Le script affiche le lien du premier compte administrateur. « Créer un compte » permet de s’inscrire directement comme contributeur. Dans « Équipe », un administrateur peut gérer les comptes et envoyer des invitations avec le rôle choisi.
Pour mettre à jour : `git pull && ./installer.sh`. La base est gardée.

### Sur son ordinateur

    ./installer.sh --local

Le site répond à http://localhost:8000, sur cet ordinateur seulement. Port déjà pris : `PORT_LOCAL=8010 ./installer.sh --local`.
Claude Code installé sur la même machine peut s'y connecter. Les connecteurs du site ou de l'application Claude non : ils ont besoin d'une adresse HTTPS publique.

**Sauvegardes** : une par jour dans `sauvegardes/`, gardée un mois. Elles restent sur le même serveur : copiez-les ailleurs.
Restaurer : `docker compose exec -T base pg_restore -U genealogie -d genealogie --clean --if-exists < sauvegardes/FICHIER.dump`

**Importer des lectures faites hors du site** : `docker compose exec -T site python importer_lectures.py < lectures.json`.
Elles alimentent les fiches, avec la mention « pas encore contrôlée », et ne valident aucune vue. Une vue validée sur le site les remplace.

### Familles du pilote

`/familles` permet de rechercher une personne sans compte et d’explorer son arbre. L’édition est produite dans PostgreSQL à partir des sources datées jusqu’en 1906, choisies parmi les trois communes du pilote. Pour publier Mestry, Castilly et Les Oubeaux :

    docker compose exec -T site python publier_pilote.py --commune 14428 --commune 14142 --commune 14481

Par défaut, seules les lectures validées sont éligibles. Pour publier le pilote à titre provisoire, ajoutez `--inclure-imports`. Ses sources apparaîtront avec la mention « Lecture du pilote à contrôler ». Relancez la commande après une correction ou une validation pour actualiser l’édition. L’option `--retirer` permet de la retirer.

Le fichier HTML historique contient des indications des tables décennales. Simulez leur rapprochement avec `docker compose exec -T site python importer_tables_pilote.py < familles-mestry-castilly.html`, puis ajoutez `--appliquer` pour enregistrer les résultats. Ces indications sont réservées aux membres et attendent une vérification sur la source.

`docker compose exec -T site python rapprocher_pilote.py < familles-mestry-castilly.html` compare les anciens rapprochements aux fiches recalculées. L’option `--appliquer` ajoute les paires retrouvées à la file de vérification. Les décisions déjà enregistrées sont conservées.

## Développer

    pip install -r requirements.txt pytest httpx
    TEST_DATABASE_URL=postgresql://... python -m pytest tests
    DATABASE_URL=postgresql://... SITE_URL=http://localhost:8000 ./lancer.sh

| Fichier | Rôle |
|---|---|
| `app/schema.sql` | tables et calcul de l'état des communes |
| `app/travail.py` | réservation, remise, litiges, validation |
| `app/comparaison.py` | écarts entre deux lectures |
| `app/formats.py` | ce qu'un agent peut rendre |
| `app/regles.py` | règles de rapprochement, sans base de données |
| `app/demelage.py` | mentions, liens, relectures ciblées, fiches de personnes |
| `app/outils.py` | outils MCP |
| `app/comptes.py` | comptes, sessions, OAuth |
| `app/main.py` | pages du site |
| `PROCEDURE.md` | consignes données aux agents |
| `importer_communes.py` | carte d'un autre département |

## Limites

- « Complète » veut dire transcrite et validée. Les liens à démêler sont comptés à part, sur la page de la commune.
- Les règles ne comparent que des mentions d'une même commune ou de communes voisines. Un agent peut proposer un lien plus lointain.
- Ménage coupé par un changement de page : seuls « fils », « fille », « enfant », « femme » et « épouse » en haut de la seconde page sont rattachés au chef.
- Une erreur commune à deux lecteurs peut créer un faux lien : chaque lien garde ses indices et peut être défait.
- Deux lecteurs du même modèle peuvent faire la même erreur ; elle passe alors sans litige.
- Notes marginales, résidence et doutes signalés ne déclenchent pas de litige : la première lecture est gardée.
- 70 communes supprimées qui n'ont pas de contour officiel sont un point, souvent au centre de la commune actuelle.

Les lectures et les noms restent dans la base du serveur, jamais dans ce dépôt public.
Cartes : geo.api.gouv.fr et Insee (Licence Ouverte). Police Alegreya Sans (SIL OFL 1.1).
