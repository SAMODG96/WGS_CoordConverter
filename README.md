# WGS_CoordConverter

Plugin QGIS (3.22 à 4.x) de conversion de coordonnées, par World Geomatic Solution.

## Fonctions
- Degrés décimaux (DD) et degrés-minutes-secondes (DMS).
- X/Y en TMCI-5.5 / ITRF2014 (par défaut) et, en option, dans un SCR cible.
- Entrée : couche du projet, fichier CSV / Excel / ODS (DMS, DD ou projeté), saisie directe des points (collage depuis Excel) ou dossier entier de fichiers (avec récapitulatif CSV).
- Fichiers de points : polygone par parcelle, bornes reliées dans l'ordre des numéros.
- Lignes et polygones : sommets numérotés, distances et gisements (grades et degrés) entre bornes, surface (m², ha et « ha a ca ») et périmètre.
- Exports dans le dossier de sortie : CSV, GeoPackage, DXF et KMZ (Google Earth).
- Option « Exporter uniquement les champs de la conversion ».

## Installation
1. Dans QGIS : **Extensions → Installer/Gérer les extensions**, rechercher « WGS CoordConverter ».
2. Ou téléchargez le ZIP depuis [Releases](https://github.com/SAMODG96/WGS_CoordConverter/releases), puis **Extensions → Installer depuis un ZIP**.

## Auteur
World Geomatic Solution (Ouedraogo Salam)  
Email : worldgeomaticsolutions@gmail.com  
Téléphone : +225 0574250158

## Licence
GNU General Public License v3.0 (voir [LICENSE](LICENSE)).
