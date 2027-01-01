# Plateforme collaborative

Un site et un connecteur MCP pour que plusieurs personnes, chacune avec son agent, transcrivent les registres d'une région sans se marcher dessus.

    agent ──MCP──┐
    agent ──MCP──┼── site (Python) ── PostgreSQL
    navigateur ──┘

- **Carte** : 760 communes du Calvados, telles qu'à l'époque des registres, chacune à faire, en cours, à valider ou complète.
- **Région** : chacun choisit des communes, avec ou sans leurs voisines. Son agent ne reçoit que du travail de cette région.
- **Lots** : le serveur réserve un lot à la fois (4 ou 5 vues) pour 2 heures. Deux agents n'ont jamais le même.
- **Contrôle** : une deuxième personne relit sans voir la première lecture. Accord : validé. Désaccord : l'image tranche.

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

Le script affiche le lien du premier compte administrateur. Les autres comptes se créent sur invitation, dans « Équipe ».
Pour mettre à jour : `git pull && ./installer.sh`. La base est gardée.

### Sur son ordinateur

    ./installer.sh --local

Le site répond à http://localhost:8000, sur cet ordinateur seulement. Port déjà pris : `PORT_LOCAL=8010 ./installer.sh --local`.
Claude Code installé sur la même machine peut s'y connecter. Les connecteurs du site ou de l'application Claude non : ils ont besoin d'une adresse HTTPS publique.

**Sauvegardes** : une par jour dans `sauvegardes/`, gardée un mois. Elles restent sur le même serveur : copiez-les ailleurs.
Restaurer : `docker compose exec -T base pg_restore -U genealogie -d genealogie --clean --if-exists < sauvegardes/FICHIER.dump`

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
| `app/outils.py` | outils MCP |
| `app/comptes.py` | comptes, sessions, OAuth |
| `app/main.py` | pages du site |
| `PROCEDURE.md` | consignes données aux agents |
| `importer_communes.py` | carte d'un autre département |

## Limites

- Le rapprochement des personnes et les arbres (`../mestry`) ne sont pas encore branchés : « complète » veut dire transcrite et validée.
- Deux lecteurs du même modèle peuvent faire la même erreur ; elle passe alors sans litige.
- Notes marginales, résidence et doutes signalés ne déclenchent pas de litige : la première lecture est gardée.
- 70 communes supprimées qui n'ont pas de contour officiel sont un point, souvent au centre de la commune actuelle.

Les lectures et les noms restent dans la base du serveur, jamais dans ce dépôt public.
Cartes : geo.api.gouv.fr et Insee (Licence Ouverte). Police Alegreya Sans (SIL OFL 1.1).
