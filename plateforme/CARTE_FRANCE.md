# Aperçu de la carte de France

Depuis la racine du dépôt, générez un fichier HTML autonome avec Python 3.

```sh
python3 plateforme/preparer_carte_france.py /tmp/carte-france.html
```

Le dossier de sortie doit exister. Une connexion réseau est requise à la génération. Une fois généré, le fichier s’ouvre directement dans un navigateur et fonctionne hors ligne. Pour relancer la génération depuis les archives d’un même millésime déjà téléchargées, placez les deux fichiers ci-dessous dans un dossier et passez `--sources CHEMIN_DU_DOSSIER`.

- [Communes, arrondissements municipaux et autres zonages · 2026 · contours généralisés à 1000 m](https://contours-administratifs-files.data.gouv.fr/2026/geojson/communes-1000m.geojson.gz)
- [Départements et territoires · 2026 · contours généralisés à 1000 m](https://contours-administratifs-files.data.gouv.fr/2026/geojson/departements-1000m.geojson.gz)

Le fichier 2026 couvre 96 départements métropolitains et 13 territoires d’outre-mer, dont les cinq départements et régions d’outre-mer. Les 35 014 entrées représentent des communes, des arrondissements municipaux et certains zonages propres à l’outre-mer. L'aperçu garde les codes et contours actuels du millésime. Les contours généralisés conviennent à la découverte des territoires. [Source et licence ODbL 1.0 de data.gouv.fr](https://www.data.gouv.fr/datasets/contours-administratifs)

La vue d’ensemble ouvre les départements de métropole et les encarts donnent accès à l’outre-mer. Le menu et la recherche donnent accès aux mêmes lieux sans utiliser la carte. Depuis la vue nationale, la recherche porte sur toute la France. Une fois un territoire ouvert, elle porte sur ce territoire.

Les données sont indépendantes de la carte de travail du Calvados et de PostgreSQL. Pour rattacher des archives hors du pilote, il faut vérifier le code et le nom de la commune d’époque avec la cote du registre. Le COG fournit l’historique des couples code-libellé depuis 1943. Pour des sources plus anciennes, le rattachement reste à documenter localement. [Code officiel géographique de l’Insee](https://www.insee.fr/fr/information/8740222)
