# Recherche d'adresses hors ligne — France

Index de recherche de l'application TribuCap pour trouver une destination sans connexion,
fabriqués chaque mois (workflow `.github/workflows/build.yml`, script `build_search_index.py`).

Chaque [Release](../../releases) contient trois niveaux, téléchargeables séparément :

| Fichiers | Contenu | Source |
|---|---|---|
| `communes.sqlite.partNN.gz` | communes, rues et lieux-dits | Base Adresse Nationale |
| `lieux.sqlite.partNN.gz` | commerces, services et équipements nommés | OpenStreetMap |
| `numeros.sqlite.partNN.gz` | numéros de chaque rue (exige `communes` de la même version) | Base Adresse Nationale |

`manifest.json` donne, pour chaque niveau, la taille et l'empreinte SHA-256 de la base et de
chaque partie compressée (à décompresser et concaténer dans l'ordre), ainsi que la date des
données. Les deux dernières versions sont gardées.

Bases SQLite : table `entries` (nom, commune, code postal, catégorie, position, importance) et
index plein texte FTS4 sans contenu `search` sur un texte normalisé (minuscules ASCII, sans
accents ni mots vides, abréviations courantes ajoutées) ; `numeros` : numéros de chaque rue
(libellé, écart de position en millionièmes de degré par rapport à la rue).

## Licences

- Adresses : [Base Adresse Nationale](https://adresse.data.gouv.fr), Licence Ouverte 2.0
  (Etalab).
- Lieux : © contributeurs [OpenStreetMap](https://www.openstreetmap.org/copyright), licence
  [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) ; la base des lieux est une base
  de données dérivée, diffusée sous la même licence.
- Scripts : licence MIT.
