# WGS_CoordConverter

WGS_CoordConverter est un plugin QGIS qui permet de convertir les coordonnées :
- Degrés Décimaux (DD) et Degrés Minutes Secondes (DMS)
- X/Y en TMCI-5.5 / ITRF2014 (par défaut)
- X/Y dans un SCR cible au choix

Lignes et polygones : export automatique des sommets numérotés (CSV) et de la couche avec ses sommets (GPKG, DXF) dans le SCR cible.

Entrée possible depuis un fichier CSV / Excel / ODS (DMS, DD ou projeté), avec polygone par parcelle relié dans l'ordre des numéros.

Saisie directe des points (collage depuis Excel) et traitement d'un dossier entier de fichiers, avec récapitulatif.

Surfaces en « ha a ca », gisements entre bornes, export KMZ pour Google Earth.

Points : export CSV, GPKG, DXF et KMZ dès qu'un dossier de sortie est choisi. Option « Exporter uniquement les champs de la conversion » (sans les champs d'origine de la couche).

## Auteur
- **World Geomatic Solution (Ouedraogo Salam)**
- Email : worldgeomaticsolutions@gmail.com
- Téléphone : +225 0574250158

## Licence
Ce plugin est distribué sous licence GNU GPL v3.
