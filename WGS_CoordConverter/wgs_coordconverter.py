# -*- coding: utf-8 -*-
"""WGS CoordConverter : DD -> DMS et reprojection optionnelle vers un SCR cible.

Compatible QGIS 3.22+ (Qt5) et QGIS 4 (Qt6).
"""
import csv
import math
import os
import re
import zipfile

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (QAction, QDialog, QVBoxLayout, QHBoxLayout, QLabel,
                                 QComboBox, QCheckBox, QDialogButtonBox, QWidget,
                                 QProgressDialog, QMessageBox, QTableWidget, QTableWidgetItem,
                                 QHeaderView, QPushButton, QApplication)
from qgis.PyQt.QtGui import QIcon, QKeySequence
from qgis.core import (Qgis, QgsProject, QgsVectorLayer, QgsCoordinateReferenceSystem,
                       QgsCoordinateTransform, QgsWkbTypes, QgsField, QgsFields, QgsFeature,
                       QgsFeatureRequest, QgsGeometry, QgsPointXY, QgsVectorFileWriter, QgsMessageLog, QgsSettings,
                       QgsVectorDataProvider, QgsMemoryProviderUtils)
from qgis.gui import QgsProjectionSelectionWidget, QgsFileWidget

from . import lecture_fichier

PLUGIN_MENU = "&WGS CoordConverter"
PLUGIN_TITLE = "WGS - Convertisseur de Coordonnées"
LOG_TAG = "WGS CoordConverter"
SETTINGS_KEY = "WGS_CoordConverter/"

# --- Formatting options ---
DD_LENGTH = 24
DD_PRECISION = 10   # 10 chiffres après la virgule
DMS_LENGTH = 64
XY_LENGTH = 24
XY_PRECISION = 3
DMS_DECIMALS_DEFAULT = 2


# TMCI-5.5 / ITRF2014 (époque 2010.0) : projection nationale de Côte d'Ivoire,
# calculée par défaut (champs x_tmci / y_tmci).
TMCI_PROJ = ("+proj=tmerc +lat_0=0 +lon_0=-5.5 +k=0.9996 +x_0=500000 +y_0=0 "
             "+ellps=GRS80 +units=m +no_defs +type=crs")


TMCI_WKT_NAME = "TMCI-5.5 / ITRF2014 (epoque 2010.0)"  # sans accent : nom écrit dans le GPKG
_TMCI_CRS = None


def tmci_crs():
    """SCR TMCI-5.5, nommé (sinon il apparaît « unknown » dans le GPKG et dans QGIS)."""
    global _TMCI_CRS
    if _TMCI_CRS is None or not _TMCI_CRS.isValid():
        crs = QgsCoordinateReferenceSystem.fromProj(TMCI_PROJ)
        variants = getattr(Qgis, "CrsWktVariant", None)
        variant = (variants.Wkt2_2019Simplified if variants is not None
                   else QgsCoordinateReferenceSystem.WKT2_2019_SIMPLIFIED)
        wkt = crs.toWkt(variant)
        if wkt.startswith('PROJCRS["unknown"'):
            named = QgsCoordinateReferenceSystem.fromWkt(
                wkt.replace('PROJCRS["unknown"', f'PROJCRS["{TMCI_WKT_NAME}"', 1))
            if named.isValid():
                crs = named
        _TMCI_CRS = crs
    return QgsCoordinateReferenceSystem(_TMCI_CRS)



POINT_CENTROID = "centroid"
POINT_ON_SURFACE = "surface"


# ---------------------------------------------------------------------------
# Compatibilité Qt5 / Qt6 et QGIS 3 / QGIS 4
# ---------------------------------------------------------------------------
def _enum(scope, scoped_name, member):
    """Renvoie Scope.ScopedName.Member (Qt6) ou Scope.Member (Qt5)."""
    holder = getattr(scope, scoped_name, None)
    if holder is not None and hasattr(holder, member):
        return getattr(holder, member)
    return getattr(scope, member)


WINDOW_MODAL = _enum(Qt, "WindowModality", "WindowModal")
ACCEPT_ROLE = _enum(QDialogButtonBox, "ButtonRole", "AcceptRole")
REJECT_ROLE = _enum(QDialogButtonBox, "ButtonRole", "RejectRole")
FILE_DIR = _enum(QgsFileWidget, "StorageMode", "GetDirectory")
FILE_OPEN = _enum(QgsFileWidget, "StorageMode", "GetFile")
GPKG_NEW_FILE = _enum(QgsVectorFileWriter, "ActionOnExistingFile", "CreateOrOverwriteFile")
GPKG_ADD_LAYER = _enum(QgsVectorFileWriter, "ActionOnExistingFile", "CreateOrOverwriteLayer")
MSG_WARNING = _enum(Qgis, "MessageLevel", "Warning")
MSG_INFO = _enum(Qgis, "MessageLevel", "Info")
WRITER_NO_ERROR = _enum(QgsVectorFileWriter, "WriterError", "NoError")
KEY_PASTE = _enum(QKeySequence, "StandardKey", "Paste")
KEY_DELETE = _enum(Qt, "Key", "Key_Delete")
KEY_BACKSPACE = _enum(Qt, "Key", "Key_Backspace")
HEADER_STRETCH = _enum(QHeaderView, "ResizeMode", "Stretch")

if Qgis.QGIS_VERSION_INT >= 33800:
    from qgis.PyQt.QtCore import QMetaType
    T_DOUBLE = QMetaType.Type.Double
    T_STRING = QMetaType.Type.QString
    T_INT = QMetaType.Type.Int
    T_LONG = QMetaType.Type.LongLong
else:  # QGIS < 3.38 : QgsField attend un QVariant.Type
    from qgis.PyQt.QtCore import QVariant
    T_DOUBLE = QVariant.Double
    T_STRING = QVariant.String
    T_INT = QVariant.Int
    T_LONG = QVariant.LongLong

if hasattr(Qgis, "GeometryType"):  # QGIS >= 3.30
    GEOM_POINT = Qgis.GeometryType.Point
    GEOM_LINE = Qgis.GeometryType.Line
    GEOM_POLYGON = Qgis.GeometryType.Polygon
else:
    GEOM_POINT = QgsWkbTypes.PointGeometry
    GEOM_LINE = QgsWkbTypes.LineGeometry
    GEOM_POLYGON = QgsWkbTypes.PolygonGeometry

_CAPS = getattr(Qgis, "VectorProviderCapability", QgsVectorDataProvider)
CAP_CHANGE_ATTR = getattr(_CAPS, "ChangeAttributeValues")
CAP_ADD_ATTR = getattr(_CAPS, "AddAttributes")


def exec_dialog(dlg):
    return dlg.exec() if hasattr(dlg, "exec") else dlg.exec_()


# ---------------------------------------------------------------------------
# Conversion
# ---------------------------------------------------------------------------
def dd_to_dms(dd, is_lat, decimals=DMS_DECIMALS_DEFAULT):
    """Degrés décimaux -> DMS. L'arrondi des secondes est reporté sur les
    minutes et les degrés (jamais 60.00" ni 60')."""
    if dd is None:
        return ""
    decimals = max(0, min(5, int(decimals)))
    if is_lat:
        hemi = "N" if dd >= 0 else "S"
    else:
        hemi = "E" if dd >= 0 else "W"
    # Travail en unités entières de 10^-decimals seconde : arrondi unique, sans report à 60.
    scale = 10 ** decimals
    total = int(round(abs(dd) * 3600.0 * scale))
    deg, rest = divmod(total, 3600 * scale)
    minute, sec_units = divmod(rest, 60 * scale)
    deg_fmt = f"{deg:02d}" if is_lat else f"{deg:03d}"
    if decimals:
        sec_int, sec_frac = divmod(sec_units, scale)
        sec_str = f"{sec_int:02d}.{sec_frac:0{decimals}d}"
    else:
        sec_str = f"{sec_units:02d}"
    return f"{deg_fmt}°{minute:02d}'{sec_str}\"{hemi}"


def geometry_to_point(geom, mode=POINT_CENTROID):
    """Point représentatif d'une géométrie (QgsPointXY) ou None."""
    if geom is None or geom.isNull() or geom.isEmpty():
        return None
    if geom.type() == GEOM_POINT:
        if geom.isMultipart():
            pts = geom.asMultiPoint()
            return pts[0] if pts else None
        return geom.asPoint()
    rep = geom.pointOnSurface() if mode == POINT_ON_SURFACE else geom.centroid()
    if rep is None or rep.isNull() or rep.isEmpty():
        return None
    return rep.asPoint()


def output_field_specs(use_target, use_tmci=False):
    specs = [("lon_dd", T_DOUBLE, DD_LENGTH, DD_PRECISION),
             ("lat_dd", T_DOUBLE, DD_LENGTH, DD_PRECISION),
             ("lon_dms", T_STRING, DMS_LENGTH, 0),
             ("lat_dms", T_STRING, DMS_LENGTH, 0)]
    if use_tmci:
        specs += [("x_tmci", T_DOUBLE, XY_LENGTH, XY_PRECISION),
                  ("y_tmci", T_DOUBLE, XY_LENGTH, XY_PRECISION)]
    if use_target:
        specs += [("x_proj", T_DOUBLE, XY_LENGTH, XY_PRECISION),
                  ("y_proj", T_DOUBLE, XY_LENGTH, XY_PRECISION)]
    return specs


def compute_values(pt, tf_wgs, tf_tgt, decimals, tf_tmci=None):
    """Renvoie {nom_champ: valeur} pour un point dans le SCR d'origine."""
    pt_wgs = tf_wgs.transform(pt)
    lon_dd, lat_dd = float(pt_wgs.x()), float(pt_wgs.y())
    vals = {"lon_dd": lon_dd, "lat_dd": lat_dd,
            "lon_dms": dd_to_dms(lon_dd, False, decimals),
            "lat_dms": dd_to_dms(lat_dd, True, decimals)}
    if tf_tmci is not None:
        pt_tmci = tf_tmci.transform(pt)
        vals["x_tmci"] = float(pt_tmci.x())
        vals["y_tmci"] = float(pt_tmci.y())
    if tf_tgt is not None:
        pt_tgt = tf_tgt.transform(pt)
        vals["x_proj"] = float(pt_tgt.x())
        vals["y_proj"] = float(pt_tgt.y())
    return vals


def can_edit_in_place(layer, use_target, use_tmci=False):
    """Vrai si la couche accepte l'ajout des champs manquants et la modification des valeurs."""
    if layer.readOnly():
        return False
    prov = layer.dataProvider()
    if prov is None:
        return False
    caps = prov.capabilities()
    if not (caps & CAP_CHANGE_ATTR):
        return False
    missing = [n for n, *_ in output_field_specs(use_target, use_tmci) if layer.fields().indexOf(n) == -1]
    if missing and not (caps & CAP_ADD_ATTR):
        return False
    return True


class _NullFeedback:
    """Progression/annulation par défaut (tests, scripts)."""
    def set_total(self, total): pass
    def set_progress(self, i): pass
    def canceled(self): return False


def _request(layer, selected_only):
    req = QgsFeatureRequest()
    if selected_only:
        req.setFilterFids(layer.selectedFeatureIds())
    return req


def convert_in_place(layer, tf_wgs, tf_tgt, decimals=DMS_DECIMALS_DEFAULT,
                     point_mode=POINT_CENTROID, selected_only=False, feedback=None, tf_tmci=None):
    """Écrit les champs dans la couche. Renvoie un dict de résultat.

    - Couche déjà en édition : les modifications restent dans le tampon d'édition
      (rien n'est enregistré ni annulé à la place de l'utilisateur).
    - Couche non éditée : édition ouverte, puis enregistrée à la fin.
    - Annulation : seules les modifications du plugin sont retirées.
    """
    fb = feedback or _NullFeedback()
    was_editing = layer.isEditable()
    if not was_editing and not layer.startEditing():
        raise RuntimeError("Impossible de passer la couche en édition.")

    layer.beginEditCommand("WGS CoordConverter")
    idx = {}
    for name, vtype, length, prec in output_field_specs(tf_tgt is not None, tf_tmci is not None):
        i = layer.fields().indexOf(name)
        if i == -1:
            if not layer.addAttribute(QgsField(name, vtype, "", length, prec)):
                layer.destroyEditCommand()
                if not was_editing:
                    layer.rollBack()
                raise RuntimeError(f"Impossible d'ajouter le champ {name}")
            i = layer.fields().indexOf(name)
        idx[name] = i

    ids = layer.selectedFeatureIds() if selected_only else None
    total = len(ids) if selected_only else layer.featureCount()
    fb.set_total(total)
    updated = skipped = failed = 0
    canceled = False
    for n, f in enumerate(layer.getFeatures(_request(layer, selected_only)), start=1):
        if fb.canceled():
            canceled = True
            break
        pt = geometry_to_point(f.geometry(), point_mode)
        if pt is None:
            skipped += 1
        else:
            try:
                vals = compute_values(pt, tf_wgs, tf_tgt, decimals, tf_tmci)
                for name, val in vals.items():
                    layer.changeAttributeValue(f.id(), idx[name], val)
                updated += 1
            except Exception as e:  # QgsCsException, etc.
                failed += 1
                QgsMessageLog.logMessage(f"Échec sur l'entité {f.id()} : {e}", LOG_TAG, MSG_WARNING)
        if n % 50 == 0:
            fb.set_progress(n)
    fb.set_progress(total)

    if canceled:
        layer.destroyEditCommand()
        if not was_editing:
            layer.rollBack()
        return {"status": "canceled", "updated": 0, "skipped": skipped, "failed": failed}

    layer.endEditCommand()
    if was_editing:
        return {"status": "pending", "updated": updated, "skipped": skipped, "failed": failed}
    if updated == 0:
        layer.rollBack()
        return {"status": "nothing", "updated": 0, "skipped": skipped, "failed": failed}
    if not layer.commitChanges():
        errors = "; ".join(layer.commitErrors())
        layer.rollBack()
        raise RuntimeError(f"Échec de l'enregistrement : {errors}")
    return {"status": "saved", "updated": updated, "skipped": skipped, "failed": failed}


def convert_to_new_layer(layer, src_crs, tf_wgs, tf_tgt, decimals=DMS_DECIMALS_DEFAULT,
                         point_mode=POINT_CENTROID, selected_only=False, feedback=None, tf_tmci=None):
    """Crée une couche mémoire (géométrie Z/M et SCR conservés, entités sans
    géométrie gardées). Renvoie (couche ou None si annulé, résultat)."""
    fb = feedback or _NullFeedback()
    fields = QgsFields(layer.fields())
    for name, vtype, length, prec in output_field_specs(tf_tgt is not None, tf_tmci is not None):
        if fields.indexOf(name) == -1:
            fields.append(QgsField(name, vtype, "", length, prec))

    new_layer = QgsMemoryProviderUtils.createMemoryLayer(
        f"{layer.name()}_CoordConv", fields, layer.wkbType(), src_crs)
    idx = {name: fields.indexOf(name) for name, *_ in output_field_specs(tf_tgt is not None, tf_tmci is not None)}
    n_src = layer.fields().count()

    ids = layer.selectedFeatureIds() if selected_only else None
    total = len(ids) if selected_only else layer.featureCount()
    fb.set_total(total)
    new_feats = []
    updated = skipped = failed = 0
    for n, f in enumerate(layer.getFeatures(_request(layer, selected_only)), start=1):
        if fb.canceled():
            return None, {"status": "canceled", "updated": 0, "skipped": skipped, "failed": failed}
        attrs = list(f.attributes())[:n_src]
        attrs += [None] * (fields.count() - len(attrs))
        geom = f.geometry()
        pt = geometry_to_point(geom, point_mode)
        if pt is None:
            skipped += 1
        else:
            try:
                for name, val in compute_values(pt, tf_wgs, tf_tgt, decimals, tf_tmci).items():
                    attrs[idx[name]] = val
                updated += 1
            except Exception as e:
                failed += 1
                QgsMessageLog.logMessage(f"Échec sur l'entité {f.id()} : {e}", LOG_TAG, MSG_WARNING)
        nf = QgsFeature(fields)
        if geom is not None and not geom.isNull():
            nf.setGeometry(QgsGeometry(geom))
        nf.setAttributes(attrs)
        new_feats.append(nf)
        if n % 50 == 0:
            fb.set_progress(n)
    fb.set_progress(total)

    prov = new_layer.dataProvider()
    # addFeatures s'arrête au premier refus : on insère une par une si le lot échoue.
    ok = prov.addFeatures(new_feats)[0] if new_feats else True
    if not ok:
        new_layer = QgsMemoryProviderUtils.createMemoryLayer(
            f"{layer.name()}_CoordConv", fields, layer.wkbType(), src_crs)
        prov = new_layer.dataProvider()
        for nf in new_feats:
            if not prov.addFeature(nf):
                failed += 1
    new_layer.updateExtents()
    return new_layer, {"status": "created", "updated": updated, "skipped": skipped, "failed": failed}


# ---------------------------------------------------------------------------
# Sommets des lignes et polygones, couche reprojetée, exports CSV / DXF
# ---------------------------------------------------------------------------
VERTEX_FIELDS = [("id_entite", T_LONG), ("partie", T_INT), ("anneau", T_INT), ("num_sommet", T_INT)]
DXF_LAYER_CONTOUR = "CONTOUR"
DXF_LAYER_POINTS = "SOMMETS"
DXF_LAYER_LABELS = "NUM_SOMMETS"
DXF_LAYER_PARCELS = "PARCELLES"
DXF_TEXT_HEIGHT_DEFAULT = 1.0


def is_line_or_polygon(layer):
    return QgsWkbTypes.geometryType(layer.wkbType()) in (GEOM_LINE, GEOM_POLYGON)


def iter_vertices(geom):
    """Parcourt les sommets d'une géométrie : (partie, anneau, numéro, QgsPoint).
    Le dernier sommet d'un anneau fermé (répétition du premier) est ignoré ;
    la numérotation continue sur toutes les parties de l'entité (1, 2, 3…)."""
    if geom is None or geom.isNull() or geom.isEmpty():
        return
    num = 0
    for ip, part in enumerate(geom.constGet().coordinateSequence(), start=1):
        for ir, ring in enumerate(part, start=1):
            pts = list(ring)
            if len(pts) > 1 and pts[0].x() == pts[-1].x() and pts[0].y() == pts[-1].y():
                pts = pts[:-1]
            for pt in pts:
                num += 1
                yield ip, ir, num, pt


def iter_rings(geom):
    """Parcourt les anneaux / lignes : (liste de QgsPoint, fermé ?)."""
    if geom is None or geom.isNull() or geom.isEmpty():
        return
    closed_type = QgsWkbTypes.geometryType(geom.wkbType()) == GEOM_POLYGON
    for part in geom.constGet().coordinateSequence():
        for ring in part:
            pts = list(ring)
            if len(pts) < 2:
                continue
            closed = closed_type or (pts[0].x() == pts[-1].x() and pts[0].y() == pts[-1].y())
            if closed and pts[0].x() == pts[-1].x() and pts[0].y() == pts[-1].y():
                pts = pts[:-1]
            yield pts, closed


def extract_vertices(layer, src_crs, tf_wgs, tf_tgt, decimals=DMS_DECIMALS_DEFAULT,
                     selected_only=False, feedback=None, tf_tmci=None, tf_dist=None, labels=None):
    """Couche de points des sommets (SCR d'origine), avec les attributs de
    l'entité, son identifiant, la partie, l'anneau, le numéro du sommet et les
    coordonnées DD / DMS / TMCI / SCR cible. Renvoie (couche ou None, résultat)."""
    fb = feedback or _NullFeedback()
    has_z = QgsWkbTypes.hasZ(layer.wkbType())
    # Les attributs de l'entité sont recopiés sur chacun de ses sommets, sauf la clé
    # primaire (fid d'un GeoPackage…) : répétée, elle serait refusée à l'écriture.
    # Le lien avec l'entité est gardé par le champ id_entite.
    src_fields = layer.fields()
    pk = set(layer.dataProvider().pkAttributeIndexes()) if layer.dataProvider() else set()
    keep = [i for i in range(src_fields.count())
            if i not in pk and src_fields.at(i).name().lower() not in ("fid", "ogc_fid")]
    fields = QgsFields()
    for i in keep:
        fields.append(src_fields.at(i))
    extra = list(VERTEX_FIELDS)
    if labels:
        extra.insert(0, ("borne", T_STRING))
    if has_z:
        extra.append(("z", T_DOUBLE))
    if tf_dist is not None:
        extra.append(("dist_suiv", T_DOUBLE))
        extra.append(("gisement_gr", T_DOUBLE))
        extra.append(("gisement_dms", T_STRING))
    for name, vtype in extra:
        if fields.indexOf(name) == -1:
            fields.append(QgsField(name, vtype))
    specs = output_field_specs(tf_tgt is not None, tf_tmci is not None)
    for name, vtype, length, prec in specs:
        if fields.indexOf(name) == -1:
            fields.append(QgsField(name, vtype, "", length, prec))
    idx = {name: fields.indexOf(name) for name in [n for n, _ in extra] + [n for n, *_ in specs]}

    if hasattr(Qgis, "WkbType"):  # QGIS >= 3.30
        wkb = Qgis.WkbType.PointZ if has_z else Qgis.WkbType.Point
    else:
        wkb = QgsWkbTypes.PointZ if has_z else QgsWkbTypes.Point
    out = QgsMemoryProviderUtils.createMemoryLayer(f"{layer.name()}_sommets", fields, wkb, src_crs)
    total = layer.selectedFeatureCount() if selected_only else layer.featureCount()
    fb.set_total(total)
    feats = []
    failed = 0
    for n, f in enumerate(layer.getFeatures(_request(layer, selected_only)), start=1):
        if fb.canceled():
            return None, {"status": "canceled", "vertices": 0, "failed": failed}
        src_attrs = f.attributes()
        base = [src_attrs[i] for i in keep]
        verts = list(iter_vertices(f.geometry()))
        dists = vertex_distances(f.geometry(), verts, tf_dist) if tf_dist is not None else {}
        names = (labels or {}).get(f.id(), [])
        for ip, ir, num, pt in verts:
            attrs = base + [None] * (fields.count() - len(base))
            if labels:
                attrs[idx["borne"]] = names[num - 1] if num - 1 < len(names) else str(num)
            if num in dists:
                d, ggr, gdms = dists[num]
                attrs[idx["dist_suiv"]] = d
                attrs[idx["gisement_gr"]] = ggr
                attrs[idx["gisement_dms"]] = gdms
            attrs[idx["id_entite"]] = f.id()
            attrs[idx["partie"]] = ip
            attrs[idx["anneau"]] = ir
            attrs[idx["num_sommet"]] = num
            if has_z:
                attrs[idx["z"]] = float(pt.z())
            try:
                for name, val in compute_values(QgsPointXY(pt.x(), pt.y()), tf_wgs, tf_tgt,
                                                decimals, tf_tmci).items():
                    attrs[idx[name]] = val
            except Exception as e:
                failed += 1
                QgsMessageLog.logMessage(f"Échec sur un sommet de l'entité {f.id()} : {e}", LOG_TAG, MSG_WARNING)
            nf = QgsFeature(fields)
            nf.setGeometry(QgsGeometry(pt.clone()))
            nf.setAttributes(attrs)
            feats.append(nf)
        if n % 50 == 0:
            fb.set_progress(n)
    fb.set_progress(total)
    if feats:
        out.dataProvider().addFeatures(feats)
    out.updateExtents()
    return out, {"status": "created", "vertices": len(feats), "failed": failed}


def angle_dms(deg):
    """Angle en degrés → 123°45'06" (secondes arrondies, sans 60")."""
    total = int(round(deg * 3600.0)) % (360 * 3600)
    d, rest = divmod(total, 3600)
    mnt, sec = divmod(rest, 60)
    return f"{d:03d}°{mnt:02d}'{sec:02d}\""


def gisement(p1, p2):
    """Gisement de p1 vers p2 (depuis le nord du quadrillage, sens horaire) :
    (grades, texte en degrés). None si les points sont confondus."""
    dx, dy = p2.x() - p1.x(), p2.y() - p1.y()
    if dx == 0 and dy == 0:
        return None
    rad = math.atan2(dx, dy) % (2 * math.pi)
    return round(rad * 200.0 / math.pi, 4), angle_dms(math.degrees(rad))


def vertex_distances(geom, verts, tf_dist):
    """Distance (SCR de tf_dist, en mètres pour un SCR projeté) et gisement de chaque
    sommet vers le suivant du même anneau ; le dernier sommet d'un anneau fermé est
    relié au premier. Renvoie {numéro du sommet: (distance, gisement en grades,
    gisement en degrés)}."""
    closed = [c for _pts, c in iter_rings(geom)]
    groups, order = {}, []
    for ip, ir, num, pt in verts:
        key = (ip, ir)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append((num, pt))
    out = {}
    for k, key in enumerate(order):
        items = groups[key]
        try:
            xy = [tf_dist.transform(QgsPointXY(p.x(), p.y())) for _n, p in items]
        except Exception as e:
            QgsMessageLog.logMessage(f"Distances non calculées pour un anneau : {e}", LOG_TAG, MSG_WARNING)
            continue
        ring_closed = closed[k] if k < len(closed) else False
        for i, (num, _p) in enumerate(items):
            j = i + 1
            if j == len(items):
                if not ring_closed or len(items) < 2:
                    continue
                j = 0
            g = gisement(xy[i], xy[j])
            out[num] = (round(xy[i].distance(xy[j]), 3), g[0] if g else None, g[1] if g else None)
    return out


def fr_num(value, decimals):
    """Nombre à la française : 312 596,60."""
    if value is None:
        return "?"
    return f"{value:,.{decimals}f}".replace(",", "\u202f").replace(".", ",")


def natural_key(text):
    """Clé de tri « naturel » : B2 avant B10, 2 avant 10."""
    t = str(text if text is not None else "").strip()
    m = re.search(r"\d+(?:[.,]\d+)?", t)
    num = float(m.group(0).replace(",", ".")) if m else float("inf")
    return (num, t.lower())


NO_PARCEL = "(sans parcelle)"


def polygons_from_points(points_layer, order_field, name, group_field=None):
    """Relie les points en polygones fermés, un par parcelle (valeur du champ
    group_field ; une seule parcelle nommée « name » sans ce champ), dans l'ordre
    du champ des numéros (tri naturel) ou, sans lui, dans l'ordre des lignes.
    Renvoie (couche ou None, noms des bornes par entité,
    [(parcelle, nb_bornes, valide)], [(parcelle, nb_points)] des parcelles de
    moins de 3 points)."""
    fields_in = points_layer.fields()
    fi = fields_in.indexOf(order_field) if order_field else -1
    gi = fields_in.indexOf(group_field) if group_field else -1
    groups, first_seen = {}, []
    for k, f in enumerate(points_layer.getFeatures()):
        g = f.geometry()
        if g is None or g.isNull() or g.isEmpty():
            continue
        attrs = f.attributes()
        if gi >= 0:
            gv = attrs[gi]
            key = str(gv).strip() if gv not in (None, "") and str(gv).strip() else NO_PARCEL
        else:
            key = name
        if key not in groups:
            groups[key] = []
            first_seen.append(key)
        label = str(attrs[fi]) if fi >= 0 and attrs[fi] not in (None, "") else str(len(groups[key]) + 1)
        sort_key = natural_key(label) if fi >= 0 else (k, "")
        groups[key].append((sort_key, k, label, g.asPoint()))

    fields = QgsFields()
    fields.append(QgsField("parcelle", T_STRING))
    fields.append(QgsField("nb_bornes", T_INT))
    wkb = Qgis.WkbType.Polygon if hasattr(Qgis, "WkbType") else QgsWkbTypes.Polygon
    keys = sorted(first_seen, key=natural_key) if gi >= 0 else first_seen
    feats, names_by_feat, summary, too_few = [], [], [], []
    for key in keys:
        pts = groups[key]
        if len(pts) < 3:
            too_few.append((key, len(pts)))
            continue
        pts.sort(key=lambda t: (t[0], t[1]))
        ring = [QgsPointXY(p.x(), p.y()) for *_x, p in pts]
        geom = QgsGeometry.fromPolygonXY([ring + [ring[0]]])
        f = QgsFeature(fields)
        f.setGeometry(geom)
        f.setAttributes([key, len(pts)])
        feats.append(f)
        names_by_feat.append([t[2] for t in pts])
        summary.append((key, len(pts), geom.isGeosValid()))
    if not feats:
        return None, {}, summary, too_few
    lyr = QgsMemoryProviderUtils.createMemoryLayer(name, fields, wkb, points_layer.crs())
    lyr.dataProvider().addFeatures(feats)
    lyr.updateExtents()
    # identifiants attribués par la couche, dans l'ordre d'ajout
    labels = {f.id(): names for f, names in zip(lyr.getFeatures(), names_by_feat)}
    return lyr, labels, summary, too_few


def polygon_from_points(points_layer, order_field, name):
    """Une seule parcelle : (couche ou None, noms des bornes, nb de bornes, valide ?)."""
    lyr, labels, summary, too_few = polygons_from_points(points_layer, order_field, name)
    if lyr is None:
        return None, {}, too_few[0][1] if too_few else 0, False
    return lyr, labels, summary[0][1], summary[0][2]


def contenance(m2):
    """Surface au format foncier : 312 596,6 m² → « 31 ha 25 a 97 ca »."""
    if m2 is None:
        return None
    total = int(round(m2))
    ha, rest = divmod(total, 10000)
    a, ca = divmod(rest, 100)
    return f"{ha} ha {a:02d} a {ca:02d} ca"


def add_measures(geo_layer):
    """Ajoute surface (m², ha, « ha a ca ») et périmètre aux polygones, longueur aux
    lignes, calculés dans le SCR de la couche (projeté : mètres)."""
    is_poly = QgsWkbTypes.geometryType(geo_layer.wkbType()) == GEOM_POLYGON
    specs = ([("surface_m2", T_DOUBLE, 2), ("surface_ha", T_DOUBLE, 4), ("contenance", T_STRING, 0),
              ("perimetre_m", T_DOUBLE, 2)] if is_poly else [("longueur_m", T_DOUBLE, 2)])
    prov = geo_layer.dataProvider()
    missing = [QgsField(n, t, "", 20 if t == T_DOUBLE else 32, d) for n, t, d in specs
               if geo_layer.fields().indexOf(n) == -1]
    if missing:
        prov.addAttributes(missing)
        geo_layer.updateFields()
    idx = {n: geo_layer.fields().indexOf(n) for n, _t, _d in specs}
    changes = {}
    for f in geo_layer.getFeatures():
        g = f.geometry()
        if g is None or g.isNull():
            continue
        if is_poly:
            a = g.area()
            changes[f.id()] = {idx["surface_m2"]: round(a, 2), idx["surface_ha"]: round(a / 10000.0, 4),
                               idx["contenance"]: contenance(a),
                               idx["perimetre_m"]: round(g.constGet().perimeter(), 2)}
        else:
            changes[f.id()] = {idx["longueur_m"]: round(g.length(), 2)}
    if changes:
        prov.changeAttributeValues(changes)
    return geo_layer


def reproject_layer(layer, tf_out, out_crs, suffix, selected_only=False, feedback=None):
    """Copie de la couche (lignes / polygones) avec les géométries reprojetées."""
    fb = feedback or _NullFeedback()
    fields = QgsFields(layer.fields())
    out = QgsMemoryProviderUtils.createMemoryLayer(f"{layer.name()}_{suffix}", fields,
                                                   layer.wkbType(), out_crs)
    total = layer.selectedFeatureCount() if selected_only else layer.featureCount()
    fb.set_total(total)
    feats = []
    failed = 0
    for n, f in enumerate(layer.getFeatures(_request(layer, selected_only)), start=1):
        if fb.canceled():
            return None, {"status": "canceled", "features": 0, "failed": failed}
        nf = QgsFeature(fields)
        nf.setAttributes(f.attributes())
        g = f.geometry()
        if g is not None and not g.isNull():
            g = QgsGeometry(g)
            try:
                g.transform(tf_out)
                nf.setGeometry(g)
            except Exception as e:
                failed += 1
                QgsMessageLog.logMessage(f"Reprojection impossible pour l'entité {f.id()} : {e}", LOG_TAG, MSG_WARNING)
        feats.append(nf)
        if n % 50 == 0:
            fb.set_progress(n)
    fb.set_progress(total)
    if feats:
        out.dataProvider().addFeatures(feats)
    out.updateExtents()
    return out, {"status": "created", "features": len(feats), "failed": failed}


def export_vertices_csv(vertex_layer, path):
    """CSV des sommets : séparateur point-virgule, UTF-8 avec BOM (lisible par Excel)."""
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = "CSV"
    opts.fileEncoding = "UTF-8"
    opts.layerOptions = ["SEPARATOR=SEMICOLON", "WRITE_BOM=YES"]
    res = QgsVectorFileWriter.writeAsVectorFormatV3(
        vertex_layer, path, QgsProject.instance().transformContext(), opts)
    if res[0] != WRITER_NO_ERROR:
        raise RuntimeError(f"Écriture du CSV impossible : {res[1]}")
    return path


def _fmt(v):
    return f"{v:.6f}".rstrip("0").rstrip(".") if isinstance(v, float) else str(v)


def _write_dxf_r12(path, polylines, points, titles=()):
    """DXF R12 minimal (sans dépendance) : POLYLINE / POINT / TEXT."""
    out = ["0", "SECTION", "2", "HEADER", "9", "$ACADVER", "1", "AC1009", "0", "ENDSEC",
           "0", "SECTION", "2", "TABLES", "0", "TABLE", "2", "LAYER", "70", "4"]
    for name, color in ((DXF_LAYER_CONTOUR, 7), (DXF_LAYER_POINTS, 1), (DXF_LAYER_LABELS, 5),
                        (DXF_LAYER_PARCELS, 3)):
        out += ["0", "LAYER", "2", name, "70", "0", "62", str(color), "6", "CONTINUOUS"]
    out += ["0", "ENDTAB", "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES"]
    for pts, closed in polylines:
        out += ["0", "POLYLINE", "8", DXF_LAYER_CONTOUR, "66", "1", "70", "1" if closed else "0"]
        for x, y in pts:
            out += ["0", "VERTEX", "8", DXF_LAYER_CONTOUR, "10", _fmt(x), "20", _fmt(y), "30", "0"]
        out += ["0", "SEQEND", "8", DXF_LAYER_CONTOUR]
    for x, y, z, label, h in points:
        out += ["0", "POINT", "8", DXF_LAYER_POINTS, "10", _fmt(x), "20", _fmt(y), "30", _fmt(z)]
        out += ["0", "TEXT", "8", DXF_LAYER_LABELS, "10", _fmt(x + h * 0.5), "20", _fmt(y + h * 0.5),
                "30", "0", "40", _fmt(h), "1", label]
    for x, y, label, h in titles:
        out += ["0", "TEXT", "8", DXF_LAYER_PARCELS, "10", _fmt(x), "20", _fmt(y), "30", "0",
                "40", _fmt(h), "1", label]
    out += ["0", "ENDSEC", "0", "EOF"]
    with open(path, "w", encoding="cp1252", errors="replace", newline="\r\n") as fh:
        fh.write("\n".join(out) + "\n")


def export_dxf(layer, tf_out, path, text_height=DXF_TEXT_HEIGHT_DEFAULT, selected_only=False,
               feedback=None, labels=None, parcel_titles=True):
    """DXF dans le SCR de sortie : contours (calque CONTOUR), sommets (SOMMETS)
    et numéros des sommets (NUM_SOMMETS). Utilise ezdxf s'il est disponible."""
    fb = feedback or _NullFeedback()
    polylines, points, titles = [], [], []
    parcel_idx = layer.fields().indexOf("parcelle") if parcel_titles else -1
    total = layer.selectedFeatureCount() if selected_only else layer.featureCount()
    fb.set_total(total)
    for n, f in enumerate(layer.getFeatures(_request(layer, selected_only)), start=1):
        if fb.canceled():
            return None
        g = f.geometry()
        if g is None or g.isNull() or g.isEmpty():
            continue
        g = QgsGeometry(g)
        try:
            g.transform(tf_out)
        except Exception as e:
            QgsMessageLog.logMessage(f"Reprojection impossible pour l'entité {f.id()} : {e}", LOG_TAG, MSG_WARNING)
            continue
        for pts, closed in iter_rings(g):
            polylines.append(([(p.x(), p.y()) for p in pts], closed))
        names = (labels or {}).get(f.id(), [])
        if parcel_idx >= 0 and f.attributes()[parcel_idx] not in (None, ""):
            c = g.pointOnSurface().asPoint()
            titles.append((c.x(), c.y(), str(f.attributes()[parcel_idx]), text_height * 2))
        for _ip, _ir, num, p in iter_vertices(g):
            z = p.z() if p.is3D() else 0.0
            label = names[num - 1] if num - 1 < len(names) else str(num)
            points.append((p.x(), p.y(), 0.0 if z != z else z, label, text_height))
        if n % 50 == 0:
            fb.set_progress(n)
    fb.set_progress(total)
    try:
        import ezdxf
    except ImportError:
        ezdxf = None
    if ezdxf is None:
        _write_dxf_r12(path, polylines, points, titles)
        return path
    doc = ezdxf.new("R2010")
    for name, color in ((DXF_LAYER_CONTOUR, 7), (DXF_LAYER_POINTS, 1), (DXF_LAYER_LABELS, 5),
                        (DXF_LAYER_PARCELS, 3)):
        if name not in doc.layers:
            doc.layers.add(name, color=color)
    msp = doc.modelspace()
    for pts, closed in polylines:
        msp.add_lwpolyline(pts, close=closed, dxfattribs={"layer": DXF_LAYER_CONTOUR})
    for x, y, z, label, h in points:
        msp.add_point((x, y, z), dxfattribs={"layer": DXF_LAYER_POINTS})
        msp.add_text(label, dxfattribs={"layer": DXF_LAYER_LABELS, "height": h,
                                        "insert": (x + h * 0.5, y + h * 0.5)})
    for x, y, label, h in titles:
        msp.add_text(label, dxfattribs={"layer": DXF_LAYER_PARCELS, "height": h, "insert": (x, y)})
    doc.saveas(path)
    return path


# ---------------------------------------------------------------------------
# KMZ (Google Earth)
# ---------------------------------------------------------------------------
KMZ_DESC_FIELDS = (("parcelle", "Parcelle", 0), ("borne", "Borne", 0), ("surface_m2", "Surface (m²)", 2),
                   ("contenance", "Contenance", 0), ("perimetre_m", "Périmètre (m)", 2),
                   ("longueur_m", "Longueur (m)", 2), ("lat_dms", "Latitude", 0), ("lon_dms", "Longitude", 0),
                   ("x_tmci", "X TMCI-5.5", 3), ("y_tmci", "Y TMCI-5.5", 3), ("x_proj", "X SCR cible", 3),
                   ("y_proj", "Y SCR cible", 3), ("dist_suiv", "Distance au suivant (m)", 3),
                   ("gisement_gr", "Gisement (gr)", 4), ("gisement_dms", "Gisement (°)", 0))

_KML_STYLES = """<Style id="contour"><LineStyle><color>ff0000ff</color><width>2</width></LineStyle>
<PolyStyle><color>330000ff</color></PolyStyle></Style>
<Style id="borne"><IconStyle><scale>0.7</scale><Icon>
<href>https://maps.google.com/mapfiles/kml/shapes/placemark_circle.png</href></Icon></IconStyle>
<LabelStyle><scale>0.8</scale></LabelStyle></Style>"""


def _xml_escape(text):
    """Échappe &, < et > pour le KML."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _is_null(v):
    return v is None or (hasattr(v, "isNull") and v.isNull()) or str(v) == "NULL" or v == ""


def _kml_coords(points):
    return " ".join(f"{p.x():.9f},{p.y():.9f},0" for p in points)


def _kml_geometry(geom):
    """Géométrie (en WGS 84) → KML ; chaîne vide si non gérée."""
    gt = QgsWkbTypes.geometryType(geom.wkbType())
    multi = geom.isMultipart()
    parts = []
    if gt == GEOM_POINT:
        for pt in (geom.asMultiPoint() if multi else [geom.asPoint()]):
            parts.append(f"<Point><coordinates>{_kml_coords([pt])}</coordinates></Point>")
    elif gt == GEOM_LINE:
        for line in (geom.asMultiPolyline() if multi else [geom.asPolyline()]):
            parts.append("<LineString><tessellate>1</tessellate><coordinates>"
                         f"{_kml_coords(line)}</coordinates></LineString>")
    elif gt == GEOM_POLYGON:
        for poly in (geom.asMultiPolygon() if multi else [geom.asPolygon()]):
            if not poly:
                continue
            txt = ("<Polygon><tessellate>1</tessellate><outerBoundaryIs><LinearRing><coordinates>"
                   f"{_kml_coords(poly[0])}</coordinates></LinearRing></outerBoundaryIs>")
            for ring in poly[1:]:
                txt += ("<innerBoundaryIs><LinearRing><coordinates>"
                        f"{_kml_coords(ring)}</coordinates></LinearRing></innerBoundaryIs>")
            parts.append(txt + "</Polygon>")
    if len(parts) == 1:
        return parts[0]
    return "<MultiGeometry>" + "".join(parts) + "</MultiGeometry>" if parts else ""


def _kml_description(f, names):
    rows = []
    attrs = dict(zip(names, f.attributes()))
    for key, label, dec in KMZ_DESC_FIELDS:
        v = attrs.get(key)
        if _is_null(v):
            continue
        txt = fr_num(v, dec) if isinstance(v, float) and dec else str(v)
        rows.append(f"<tr><td><b>{_xml_escape(label)}</b></td><td>{_xml_escape(txt)}</td></tr>")
    return "<table>" + "".join(rows) + "</table>" if rows else ""


def export_kmz(path, title, groups):
    """Fichier KMZ (Google Earth) en WGS 84. groups : liste de
    (nom du dossier, couche, style « contour » ou « borne », fonction nom(entité))."""
    ctx = QgsProject.instance().transformContext()
    wgs = QgsCoordinateReferenceSystem("EPSG:4326")
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
           f"<name>{_xml_escape(title)}</name>", _KML_STYLES]
    for folder_name, layer, style, name_fn in groups:
        tf = QgsCoordinateTransform(layer.crs(), wgs, ctx)
        names = layer.fields().names()
        out.append(f"<Folder><name>{_xml_escape(folder_name)}</name>")
        for f in layer.getFeatures():
            g = f.geometry()
            if g is None or g.isNull() or g.isEmpty():
                continue
            g = QgsGeometry(g)
            try:
                g.transform(tf)
            except Exception as e:
                QgsMessageLog.logMessage(f"KMZ : entité {f.id()} non reprojetée ({e})", LOG_TAG, MSG_WARNING)
                continue
            kg = _kml_geometry(g)
            if not kg:
                continue
            desc = _kml_description(f, names)
            out.append(f"<Placemark><name>{_xml_escape(str(name_fn(f)))}</name>"
                       + (f"<description><![CDATA[{desc}]]></description>" if desc else "")
                       + f"<styleUrl>#{style}</styleUrl>{kg}</Placemark>")
        out.append("</Folder>")
    out.append("</Document></kml>")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("doc.kml", "\n".join(out))
    return path


def _feature_name(f, keys, default):
    names = f.fields().names()
    for k in keys:
        if k in names and not _is_null(f[k]):
            return f[k]
    return default


def _safe_name(name):
    bad = '<>:"/\\|?*'
    out = "".join("_" if c in bad or ord(c) < 32 else c for c in name).strip(" .")
    return out or "couche"


def output_base(folder, layer_name, crs_label, exts=("_sommets.csv", ".gpkg", ".dxf", ".kmz")):
    """Chemin de base libre dans le dossier : jamais d'écrasement d'un fichier
    existant (suffixe _2, _3… si besoin)."""
    base = os.path.join(folder, f"{_safe_name(layer_name)}_{crs_label}")
    cand, k = base, 1
    while any(os.path.exists(cand + ext) for ext in exts):
        k += 1
        cand = f"{base}_{k}"
    return cand


def write_gpkg_layer(layer, path, layer_name, new_file):
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = "GPKG"
    opts.fileEncoding = "UTF-8"
    opts.layerName = layer_name
    opts.actionOnExistingFile = GPKG_NEW_FILE if new_file else GPKG_ADD_LAYER
    res = QgsVectorFileWriter.writeAsVectorFormatV3(
        layer, path, QgsProject.instance().transformContext(), opts)
    if res[0] != WRITER_NO_ERROR:
        raise RuntimeError(f"Écriture du GeoPackage impossible ({layer_name}) : {res[1]}")


def export_line_polygon(layer, folder, src_crs, out_crs, crs_label, tf_wgs, tf_tgt, tf_tmci,
                        decimals=DMS_DECIMALS_DEFAULT, selected_only=False, feedback=None,
                        text_height=DXF_TEXT_HEIGHT_DEFAULT, labels=None, only_conv=False):
    """Sorties automatiques d'une couche de lignes / polygones, dans le dossier :
    - <nom>_<SCR>_sommets.csv : sommets numérotés avec toutes les coordonnées ;
    - <nom>_<SCR>.gpkg : couches « <nom> » (géométries) et « <nom>_sommets »,
      toutes deux reprojetées dans le SCR de sortie ;
    - <nom>_<SCR>.dxf : contours, sommets et numéros dans le SCR de sortie ;
    - <nom>_<SCR>.kmz : contours et sommets pour Google Earth.
    Renvoie None si annulé, sinon un dict (chemins, nombres, noms de couches)."""
    ctx = QgsProject.instance().transformContext()
    tf_out = QgsCoordinateTransform(src_crs, out_crs, ctx)
    base = output_base(folder, layer.name(), crs_label)
    csv_path, gpkg_path, dxf_path = base + "_sommets.csv", base + ".gpkg", base + ".dxf"
    kmz_path = base + ".kmz"

    def cleanup():
        # Pas de fichiers à moitié écrits (erreur ou annulation) : on retire ceux de cette exécution.
        for path in (csv_path, gpkg_path, gpkg_path + "-wal", gpkg_path + "-shm", dxf_path, kmz_path):
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError as e:
                QgsMessageLog.logMessage(f"Suppression impossible : {path} ({e})", LOG_TAG, MSG_WARNING)

    try:
        res = _export_line_polygon(layer, src_crs, out_crs, crs_label, tf_wgs, tf_tgt, tf_tmci,
                                   decimals, selected_only, feedback, text_height, tf_out,
                                   csv_path, gpkg_path, dxf_path, labels, only_conv, kmz_path)
    except Exception:
        cleanup()
        raise
    if res is None:
        cleanup()
    return res


def _export_line_polygon(layer, src_crs, out_crs, crs_label, tf_wgs, tf_tgt, tf_tmci, decimals,
                         selected_only, feedback, text_height, tf_out, csv_path, gpkg_path, dxf_path,
                         labels=None, only_conv=False, kmz_path=None):
    ctx = QgsProject.instance().transformContext()
    vlayer, vres = extract_vertices(layer, src_crs, tf_wgs, tf_tgt, decimals, selected_only,
                                    feedback, tf_tmci, tf_dist=tf_out, labels=labels)
    if vlayer is None:
        return None
    export_vertices_csv(only_conversion_fields(vlayer) if only_conv else vlayer, csv_path)

    geo, gres = reproject_layer(layer, tf_out, out_crs, crs_label, selected_only, feedback)
    if geo is None:
        return None
    add_measures(geo)
    vtx_out, _ = reproject_layer(vlayer, QgsCoordinateTransform(src_crs, out_crs, ctx), out_crs,
                                 crs_label, False, feedback)
    if vtx_out is None:
        return None
    name = _safe_name(layer.name())
    write_gpkg_layer(only_conversion_fields(geo) if only_conv else geo, gpkg_path, name, True)
    write_gpkg_layer(only_conversion_fields(vtx_out) if only_conv else vtx_out, gpkg_path,
                     name + "_sommets", False)

    if export_dxf(layer, tf_out, dxf_path, text_height, selected_only, feedback, labels) is None:
        return None
    if kmz_path:
        export_kmz(kmz_path, name, [
            ("Contours", geo, "contour", lambda f: _feature_name(f, ("parcelle",), f"{name} {f.id()}")),
            ("Sommets", vtx_out, "borne", lambda f: _feature_name(f, ("borne", "num_sommet"), ""))])
    measures = [dict(zip(f.fields().names(), f.attributes())) for f in geo.getFeatures()]
    return {"csv": csv_path, "gpkg": gpkg_path, "dxf": dxf_path, "kmz": kmz_path, "measures": measures,
            "gpkg_layers": [name, name + "_sommets"],
            "vertices": vres["vertices"], "features": gres["features"],
            "failed": vres["failed"] + gres["failed"]}


# Champs produits par le plugin (gardés avec l'option « uniquement les champs de la conversion »)
CONVERSION_FIELDS = ("lon_dd", "lat_dd", "lon_dms", "lat_dms", "x_tmci", "y_tmci", "x_proj", "y_proj",
                     "borne", "num_sommet", "id_entite", "partie", "anneau", "z", "dist_suiv",
                     "gisement_gr", "gisement_dms", "surface_m2", "surface_ha", "contenance",
                     "perimetre_m", "longueur_m", "parcelle", "nb_bornes")


def only_conversion_fields(layer):
    """Copie (mémoire) de la couche réduite aux champs de la conversion : les champs
    d'origine de la couche sont retirés ; géométrie et SCR sont gardés."""
    src = layer.fields()
    keep = [i for i in range(src.count()) if src.at(i).name() in CONVERSION_FIELDS]
    fields = QgsFields()
    for i in keep:
        fields.append(src.at(i))
    out = QgsMemoryProviderUtils.createMemoryLayer(layer.name(), fields, layer.wkbType(), layer.crs())
    feats = []
    for f in layer.getFeatures():
        nf = QgsFeature(fields)
        if f.hasGeometry():
            nf.setGeometry(QgsGeometry(f.geometry()))
        attrs = f.attributes()
        nf.setAttributes([attrs[i] for i in keep])
        feats.append(nf)
    if feats:
        out.dataProvider().addFeatures(feats)
    out.updateExtents()
    return out


def _remove_files(paths):
    for path in paths:
        for extra in ("", "-wal", "-shm"):
            try:
                if os.path.exists(path + extra):
                    os.remove(path + extra)
            except OSError as e:
                QgsMessageLog.logMessage(f"Suppression impossible : {path} ({e})", LOG_TAG, MSG_WARNING)


def export_points(layer, folder, out_crs, crs_label, label_field=None, only_conv=False,
                  selected_only=False, feedback=None, text_height=DXF_TEXT_HEIGHT_DEFAULT):
    """Exporte une couche de points dans le dossier :
    - <nom>_<SCR>_points.csv : attributs (coordonnées DD / DMS / TMCI / SCR cible) ;
    - <nom>_<SCR>_points.gpkg : couche « <nom>_points » reprojetée dans le SCR de sortie ;
    - <nom>_<SCR>_points.dxf : points et leur nom (champ label_field) dans le SCR de sortie ;
    - <nom>_<SCR>_points.kmz : points et leur nom pour Google Earth.
    Renvoie None si annulé, sinon un dict (chemins, nombre, nom de la couche GPKG)."""
    ctx = QgsProject.instance().transformContext()
    tf_out = QgsCoordinateTransform(layer.crs(), out_crs, ctx)
    base = output_base(folder, layer.name(), crs_label,
                       exts=("_points.csv", "_points.gpkg", "_points.dxf", "_points.kmz")) + "_points"
    paths = (base + ".csv", base + ".gpkg", base + ".dxf", base + ".kmz")
    try:
        if selected_only:
            req = _request(layer, True)
            src = QgsMemoryProviderUtils.createMemoryLayer(layer.name(), layer.fields(),
                                                           layer.wkbType(), layer.crs())
            src.dataProvider().addFeatures([QgsFeature(f) for f in layer.getFeatures(req)])
        else:
            src = layer
        li = src.fields().indexOf(label_field) if label_field else -1
        labels = {}
        if li >= 0:
            for f in src.getFeatures():
                v = f.attributes()[li]
                if v not in (None, "") and str(v) != "NULL":
                    labels[f.id()] = [str(v)]
        table = only_conversion_fields(src) if only_conv else src
        export_vertices_csv(table, paths[0])
        out, _r = reproject_layer(table, tf_out, out_crs, crs_label, False, feedback)
        if out is None:
            _remove_files(paths)
            return None
        gname = _safe_name(layer.name()) + "_points"
        write_gpkg_layer(out, paths[1], gname, True)
        if export_dxf(src, tf_out, paths[2], text_height, False, feedback, labels,
                      parcel_titles=False) is None:
            _remove_files(paths)
            return None
        export_kmz(paths[3], gname, [("Points", src, "borne",
                                      lambda f: labels.get(f.id(), [f.id()])[0])])
    except Exception:
        _remove_files(paths)
        raise
    return {"csv": paths[0], "gpkg": paths[1], "dxf": paths[2], "kmz": paths[3], "gpkg_layer": gname,
            "count": src.featureCount()}


def points_layer_from_table(name, names, rows, ix, iy, crs):
    """Couche de points (mémoire) construite à partir d'un tableau : toutes les
    colonnes sont gardées (texte), la géométrie vient des colonnes X / longitude (ix)
    et Y / latitude (iy). Les lignes illisibles sont gardées sans géométrie.
    Renvoie (couche, nb_points, nb_illisibles, nature)."""
    pts, nature = lecture_fichier.decode_points(names, rows, ix, iy)
    fields = QgsFields()
    for n in names:
        fields.append(QgsField(n, T_STRING))
    wkb = Qgis.WkbType.Point if hasattr(Qgis, "WkbType") else QgsWkbTypes.Point
    lyr = QgsMemoryProviderUtils.createMemoryLayer(name, fields, wkb, crs)
    feats, bad = [], 0
    for row, pt in zip(rows, pts):
        f = QgsFeature(fields)
        f.setAttributes(list(row))
        if pt is None:
            bad += 1
        else:
            f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(pt[0], pt[1])))
        feats.append(f)
    if feats:
        lyr.dataProvider().addFeatures(feats)
    lyr.updateExtents()
    return lyr, len(feats) - bad, bad, nature


def points_layer_from_file(path, ix, iy, crs, names=None, rows=None):
    """Comme points_layer_from_table, à partir d'un fichier CSV / Excel."""
    if names is None or rows is None:
        names, rows = lecture_fichier.read_table(path)
    return points_layer_from_table(os.path.splitext(os.path.basename(path))[0], names, rows, ix, iy, crs)


def nature_error(nature, crs):
    """Message si la nature des coordonnées ne correspond pas au SCR d'origine, sinon None."""
    if nature == "geographique" and not crs.isGeographic():
        return ("Les coordonnées du fichier sont en degrés : choisissez un SCR d'origine "
                "géographique (WGS 84).")
    if nature == "projete" and crs.isGeographic():
        return ("Les coordonnées du fichier sont projetées (mètres) : choisissez le SCR "
                "d'origine correspondant.")
    return None


class _CancelOnly:
    """Transmet seulement l'annulation (progression gérée par l'appelant)."""
    def __init__(self, feedback):
        self.fb = feedback or _NullFeedback()

    def set_total(self, total): pass
    def set_progress(self, i): pass

    def canceled(self):
        return self.fb.canceled()


def process_point_table(name, names, rows, ix, iy, src_crs, out_crs, out_label, tgt_crs=None,
                        use_tmci=True, folder=None, order_field=None, group_field=None,
                        only_conv=False, feedback=None):
    """Chaîne complète pour un tableau de points (fichier, saisie) :
    conversion des coordonnées, puis
    - avec un dossier : points en CSV / GPKG / DXF / KMZ, polygones (un par parcelle)
      en CSV des sommets / GPKG / DXF / KMZ ;
    - sans dossier : couches temporaires (points convertis, polygones mesurés).
    Lève ValueError si rien n'est lisible ou si le SCR d'origine ne convient pas.
    Renvoie None si annulé, sinon un dict."""
    layer, n_ok, n_bad, nature = points_layer_from_table(name, names, rows, ix, iy, src_crs)
    if n_ok == 0:
        raise ValueError("Aucune coordonnée lisible dans les colonnes choisies.")
    err = nature_error(nature, src_crs)
    if err:
        raise ValueError(err)
    ctx = QgsProject.instance().transformContext()
    tf_wgs = QgsCoordinateTransform(src_crs, QgsCoordinateReferenceSystem("EPSG:4326"), ctx)
    tf_tgt = QgsCoordinateTransform(src_crs, tgt_crs, ctx) if tgt_crs is not None else None
    tf_tmci = QgsCoordinateTransform(src_crs, tmci_crs(), ctx) if use_tmci else None
    res = convert_in_place(layer, tf_wgs, tf_tgt, DMS_DECIMALS_DEFAULT, POINT_CENTROID, False,
                           feedback, tf_tmci)
    if res["status"] == "canceled":
        return None
    if group_field and group_field == order_field:
        group_field = None
    out = {"layer": layer, "n_ok": n_ok, "n_bad": n_bad, "nature": nature, "points": None,
           "poly": None, "poly_layer": None, "summary": [], "too_few": [], "grouped": bool(group_field)}
    if folder:
        pout = export_points(layer, folder, out_crs, out_label, order_field, only_conv, False, feedback)
        if pout is None:
            return None
        out["points"] = pout
    poly, labels, summary, too_few = polygons_from_points(layer, order_field, name, group_field)
    out["summary"], out["too_few"] = summary, too_few
    if poly is not None:
        if folder:
            pres = export_line_polygon(poly, folder, src_crs, out_crs, out_label, tf_wgs, tf_tgt, tf_tmci,
                                       DMS_DECIMALS_DEFAULT, False, feedback, labels=labels,
                                       only_conv=only_conv)
            if pres is None:
                return None
        else:
            geo, _r = reproject_layer(poly, QgsCoordinateTransform(src_crs, out_crs, ctx), out_crs,
                                      out_label, False, feedback)
            if geo is None:
                return None
            add_measures(geo)
            pres = {"measures": [dict(zip(f.fields().names(), f.attributes())) for f in geo.getFeatures()]}
            out["poly_layer"] = geo
        out["poly"] = pres
    return out


OUTPUT_FILE_ENDINGS = ("_points.csv", "_sommets.csv")


def list_input_files(in_dir):
    """Fichiers de points d'un dossier (CSV, TXT, Excel, ODS), sans les sorties du plugin."""
    if not in_dir or not os.path.isdir(in_dir):
        return []
    exts = lecture_fichier.CSV_EXTENSIONS + lecture_fichier.SHEET_EXTENSIONS
    out = []
    for fn in sorted(os.listdir(in_dir), key=natural_key):
        low = fn.lower()
        path = os.path.join(in_dir, fn)
        if (not os.path.isfile(path) or fn.startswith((".", "~$")) or not low.endswith(exts)
                or low.endswith(OUTPUT_FILE_ENDINGS) or low.startswith("recapitulatif")):
            continue
        out.append(path)
    return out


def process_folder(in_dir, folder, src_crs, out_crs, out_label, tgt_crs=None, use_tmci=True,
                   only_conv=False, feedback=None):
    """Traite chaque fichier de points du dossier : colonnes devinées (X / Y, numéro,
    parcelle) ; fichier en degrés → WGS 84, fichier projeté → SCR d'origine choisi.
    Renvoie ([(chemin, résultat ou None, raison ou None)], annulé ?)."""
    fb = feedback or _NullFeedback()
    files = list_input_files(in_dir)
    staged = hasattr(fb, "slot")  # barre unique : une tranche par fichier
    if not staged:
        fb.set_total(len(files))
    inner = fb if staged else _CancelOnly(fb)
    results = []
    n = max(len(files), 1)
    for k, path in enumerate(files):
        if fb.canceled():
            return results, True
        if staged:
            fb.slot(k / n, (k + 1) / n, STAGES_TABLE_FOLDER)
        name = os.path.splitext(os.path.basename(path))[0]
        try:
            names, rows = lecture_fichier.read_table(path)
            ix, iy, iname = lecture_fichier.guess_columns(names)
            if ix is None or iy is None:
                raise ValueError("colonnes de coordonnées non reconnues")
            _pts, nature = lecture_fichier.decode_points(names, rows, ix, iy)
            if nature == "geographique":
                crs = src_crs if src_crs.isGeographic() else QgsCoordinateReferenceSystem("EPSG:4326")
            elif src_crs.isGeographic():
                raise ValueError("coordonnées projetées : choisissez leur SCR d'origine")
            else:
                crs = src_crs
            iparc = lecture_fichier.guess_parcel_column(names, exclude=(ix, iy, iname))
            res = process_point_table(name, names, rows, ix, iy, crs, out_crs, out_label, tgt_crs, use_tmci,
                                      folder, names[iname] if iname is not None else None,
                                      names[iparc] if iparc is not None else None, only_conv, inner)
            if res is None:
                return results, True
            results.append((path, res, None))
        except Exception as e:
            results.append((path, None, str(e)))
        if not staged:
            fb.set_progress(k + 1)
    return results, False


def _fr_csv(v, dec):
    return "" if v is None else f"{v:.{dec}f}".replace(".", ",")


def write_recap(folder, results, crs_label):
    """Récapitulatif du traitement d'un dossier (CSV « ; », lisible par Excel)."""
    path = unique_path(folder, f"recapitulatif_{crs_label}", ".csv")
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["fichier", "statut", "points", "lignes_illisibles", "parcelle", "bornes",
                    "surface_m2", "contenance", "perimetre_m", "remarque"])
        for path_in, res, reason in results:
            fn = os.path.basename(path_in)
            if res is None:
                w.writerow([fn, "ignoré", "", "", "", "", "", "", "", reason])
                continue
            meas = (res["poly"] or {}).get("measures", [])
            if not meas:
                w.writerow([fn, "traité", res["n_ok"], res["n_bad"], "", "", "", "", "",
                            "aucun polygone (moins de 3 points)"])
            for (key, nb, valid), mm in zip(res["summary"], meas):
                w.writerow([fn, "traité", res["n_ok"], res["n_bad"], key, nb,
                            _fr_csv(mm.get("surface_m2"), 2), mm.get("contenance") or "",
                            _fr_csv(mm.get("perimetre_m"), 2), "" if valid else "contour croisé"])
            for key, n in res["too_few"]:
                w.writerow([fn, "traité", res["n_ok"], res["n_bad"], key, n, "", "", "",
                            "moins de 3 points"])
    return path


def unique_path(folder, name, ext):
    path = os.path.join(folder, _safe_name(name) + ext)
    k = 1
    while os.path.exists(path):
        k += 1
        path = os.path.join(folder, f"{_safe_name(name)}_{k}{ext}")
    return path


# ---------------------------------------------------------------------------
# Interface
# ---------------------------------------------------------------------------
class _ProgressFeedback:
    """Une seule barre pour tout le traitement. Chaque étape (appel de set_total)
    occupe une part égale de la tranche [lo, hi] de la barre ; la barre n'avance
    que vers l'avant et n'atteint la fin qu'à la fermeture."""
    STEPS = 1000

    def __init__(self, dlg, stages=1):
        self.dlg = dlg
        dlg.setRange(0, self.STEPS)
        self.best = 0
        self.slot(0.0, 1.0, stages)

    def slot(self, lo, hi, stages):
        """Nouvelle tranche de la barre (par exemple un fichier d'un dossier)."""
        self.lo, self.hi, self.stages, self.k, self.total = lo, hi, max(stages, 1), 0, 1
        self._show(lo)

    def _show(self, frac):
        v = min(int(self.STEPS * frac), self.STEPS - 1)
        if v > self.best:
            self.best = v
            self.dlg.setValue(v)

    def set_total(self, total):
        self.k += 1
        self.total = max(total, 1)
        self.set_progress(0)

    def set_progress(self, i):
        done = min((max(self.k, 1) - 1 + min(i / self.total, 1.0)) / self.stages, 1.0)
        self._show(self.lo + (self.hi - self.lo) * done)

    def canceled(self):
        return self.dlg.wasCanceled()


# Nombre d'étapes (appels de set_total) de chaque chaîne, pour répartir la barre
STAGES_POINTS_EXPORT = 2      # reprojection + DXF
STAGES_LINE_POLYGON = 4       # sommets + reprojections (2) + DXF
STAGES_TABLE_FOLDER = 1 + STAGES_POINTS_EXPORT + STAGES_LINE_POLYGON
STAGES_TABLE_MEMORY = 2       # conversion + reprojection


class PointsTable(QTableWidget):
    """Saisie directe des points ; Ctrl+V colle un tableau copié depuis Excel."""
    HEADERS = ("Parcelle", "Point", "Longitude_X", "Latitude_Y")
    TITLES = ("Parcelle", "Point", "Longitude / X", "Latitude / Y")

    def __init__(self, parent=None):
        super().__init__(8, 4, parent)
        self.setHorizontalHeaderLabels(list(self.TITLES))
        self.horizontalHeader().setSectionResizeMode(HEADER_STRETCH)
        self.setToolTip("Degrés (06°39'46,50\" ou 6,6629) ou mètres. Ouest et sud : signe - "
                        "ou lettre O / W / S (ex. 5°12'30,10\" O). Ctrl+V colle depuis Excel.")
        self.setMinimumHeight(190)

    def keyPressEvent(self, event):
        if event.matches(KEY_PASTE):
            self.paste_text(QApplication.clipboard().text())
            return
        if event.key() in (KEY_DELETE, KEY_BACKSPACE) and self.selectedItems():
            for it in self.selectedItems():
                it.setText("")
            return
        super().keyPressEvent(event)

    def paste_text(self, text):
        r0, c0 = max(self.currentRow(), 0), max(self.currentColumn(), 0)
        lines = [ln for ln in (text or "").splitlines() if ln.strip()]
        for i, line in enumerate(lines):
            cells = line.split("\t") if "\t" in line else line.split(";") if ";" in line else [line]
            r = r0 + i
            if r >= self.rowCount():
                self.setRowCount(r + 1)
            for j, v in enumerate(cells):
                if c0 + j >= self.columnCount():
                    break
                self.setItem(r, c0 + j, QTableWidgetItem(v.strip()))

    def add_rows(self, n=5):
        self.setRowCount(self.rowCount() + n)

    def rows(self):
        """Lignes remplies (au moins X ou Y), en texte."""
        out = []
        for r in range(self.rowCount()):
            vals = [(self.item(r, c).text().strip() if self.item(r, c) else "") for c in range(4)]
            if vals[2] or vals[3]:
                out.append(vals)
        return out


class CoordConverterDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(PLUGIN_TITLE)
        self.setMinimumWidth(620)
        self.settings = QgsSettings()

        layout = QVBoxLayout(self)

        rowe = QHBoxLayout()
        rowe.addWidget(QLabel("Entrée :"))
        self.combo_input = QComboBox()
        self.combo_input.addItem("Couche du projet", "couche")
        self.combo_input.addItem("Fichier (CSV, Excel…)", "fichier")
        self.combo_input.addItem("Saisie des points", "saisie")
        self.combo_input.addItem("Dossier de fichiers", "dossier")
        rowe.addWidget(self.combo_input, 1)
        layout.addLayout(rowe)

        self.w_layer = QWidget()
        row = QHBoxLayout(self.w_layer)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel("Couche :"))
        self.layer_combo = QComboBox()
        row.addWidget(self.layer_combo, 1)
        layout.addWidget(self.w_layer)

        self.w_file = QWidget()
        vf = QVBoxLayout(self.w_file)
        vf.setContentsMargins(0, 0, 0, 0)
        rowf = QHBoxLayout()
        rowf.addWidget(QLabel("Fichier :"))
        self.file_in = QgsFileWidget()
        self.file_in.setStorageMode(FILE_OPEN)
        self.file_in.setFilter(lecture_fichier.FILE_FILTER)
        rowf.addWidget(self.file_in, 1)
        vf.addLayout(rowf)
        rowc = QHBoxLayout()
        rowc.addWidget(QLabel("Longitude / X :"))
        self.combo_x = QComboBox()
        rowc.addWidget(self.combo_x, 1)
        rowc.addWidget(QLabel("Latitude / Y :"))
        self.combo_y = QComboBox()
        rowc.addWidget(self.combo_y, 1)
        vf.addLayout(rowc)
        rown = QHBoxLayout()
        rown.addWidget(QLabel("Numéro des points :"))
        self.combo_num = QComboBox()
        rown.addWidget(self.combo_num, 1)
        rown.addWidget(QLabel("Parcelle :"))
        self.combo_parcel = QComboBox()
        rown.addWidget(self.combo_parcel, 1)
        vf.addLayout(rown)
        layout.addWidget(self.w_file)
        self._table = None

        self.w_manual = QWidget()
        vm = QVBoxLayout(self.w_manual)
        vm.setContentsMargins(0, 0, 0, 0)
        self.points_table = PointsTable()
        vm.addWidget(self.points_table)
        rowm = QHBoxLayout()
        self.btn_add_rows = QPushButton("Ajouter des lignes")
        self.btn_clear = QPushButton("Vider")
        rowm.addWidget(self.btn_add_rows)
        rowm.addWidget(self.btn_clear)
        rowm.addStretch(1)
        vm.addLayout(rowm)
        self.btn_add_rows.clicked.connect(lambda: self.points_table.add_rows(5))
        self.btn_clear.clicked.connect(self.points_table.clearContents)
        layout.addWidget(self.w_manual)

        self.w_dir = QWidget()
        rdi = QHBoxLayout(self.w_dir)
        rdi.setContentsMargins(0, 0, 0, 0)
        rdi.addWidget(QLabel("Dossier des fichiers :"))
        self.dir_in = QgsFileWidget()
        self.dir_in.setStorageMode(FILE_DIR)
        rdi.addWidget(self.dir_in, 1)
        layout.addWidget(self.w_dir)

        self.chk_selected = QCheckBox("Entités sélectionnées uniquement")
        layout.addWidget(self.chk_selected)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("SCR d'origine :"))
        self.src_crs = QgsProjectionSelectionWidget()
        row2.addWidget(self.src_crs, 1)
        layout.addLayout(row2)

        self.chk_tmci = QCheckBox("Calculer X/Y en TMCI-5.5")
        layout.addWidget(self.chk_tmci)

        self.chk_target = QCheckBox("Reprojeter vers un SCR cible")
        layout.addWidget(self.chk_target)

        row3 = QHBoxLayout()
        row3.addWidget(QLabel("SCR cible :"))
        self.tgt_crs = QgsProjectionSelectionWidget()
        row3.addWidget(self.tgt_crs, 1)
        layout.addLayout(row3)
        self.chk_target.toggled.connect(self.tgt_crs.setEnabled)

        # --- Lignes et polygones : dossier de sortie (obligatoire) ---
        rowd = QHBoxLayout()
        self.lbl_folder = QLabel("Dossier de sortie :")
        rowd.addWidget(self.lbl_folder)
        self.folder_out = QgsFileWidget()
        self.folder_out.setStorageMode(FILE_DIR)
        rowd.addWidget(self.folder_out, 1)
        layout.addLayout(rowd)
        self.chk_only_conv = QCheckBox("Exporter uniquement les champs de la conversion")
        layout.addWidget(self.chk_only_conv)

        btns = QDialogButtonBox()
        self.btn_run = btns.addButton("Exécuter", ACCEPT_ROLE)
        self.btn_close = btns.addButton("Fermer", REJECT_ROLE)
        layout.addWidget(btns)
        self.btn_run.clicked.connect(self.on_run)
        self.btn_close.clicked.connect(self.reject)


        self._load_settings()
        self.populate_layers()
        self.combo_input.currentIndexChanged.connect(self._input_changed)
        self.file_in.fileChanged.connect(self._file_changed)
        self._input_changed()

    # --- Réglages mémorisés -------------------------------------------------
    def _load_settings(self):
        s = self.settings
        tgt = s.value(SETTINGS_KEY + "target_crs", "", type=str)
        if tgt:
            crs = (QgsCoordinateReferenceSystem.fromWkt(tgt) if "[" in tgt
                   else QgsCoordinateReferenceSystem(tgt))
            if crs.isValid():
                self.tgt_crs.setCrs(crs)
        use_target = s.value(SETTINGS_KEY + "use_target", False, type=bool)
        self.chk_target.setChecked(use_target)
        self.tgt_crs.setEnabled(use_target)
        self.chk_tmci.setChecked(s.value(SETTINGS_KEY + "use_tmci", True, type=bool))
        self.chk_selected.setChecked(s.value(SETTINGS_KEY + "selected_only", False, type=bool))
        self.folder_out.setFilePath(s.value(SETTINGS_KEY + "output_folder", "", type=str))
        self.chk_only_conv.setChecked(s.value(SETTINGS_KEY + "only_conversion", False, type=bool))
        self.dir_in.setFilePath(s.value(SETTINGS_KEY + "input_folder", "", type=str))
        i = self.combo_input.findData(s.value(SETTINGS_KEY + "input", "couche", type=str))
        self.combo_input.setCurrentIndex(max(i, 0))

    def _save_settings(self):
        s = self.settings
        s.setValue(SETTINGS_KEY + "use_target", self.chk_target.isChecked())
        crs = self.tgt_crs.crs()
        if crs.isValid():
            s.setValue(SETTINGS_KEY + "target_crs", crs.authid() or crs.toWkt())
        s.setValue(SETTINGS_KEY + "use_tmci", self.chk_tmci.isChecked())
        s.setValue(SETTINGS_KEY + "selected_only", self.chk_selected.isChecked())
        s.setValue(SETTINGS_KEY + "output_folder", self.folder_out.filePath())
        s.setValue(SETTINGS_KEY + "input", self.combo_input.currentData())
        s.setValue(SETTINGS_KEY + "only_conversion", self.chk_only_conv.isChecked())
        s.setValue(SETTINGS_KEY + "input_folder", self.dir_in.filePath())

    def output_crs(self):
        """SCR des sorties lignes / polygones : le SCR cible s'il est coché, sinon TMCI-5.5."""
        if self.chk_target.isChecked() and self.tgt_crs.crs().isValid():
            crs = self.tgt_crs.crs()
            return crs, (crs.authid() or "SCR_cible").replace(":", "_"), crs.authid() or crs.description()
        return tmci_crs(), "TMCI", "TMCI-5.5"

    def input_mode(self):
        return self.combo_input.currentData() or "couche"

    def is_file_mode(self):
        return self.input_mode() == "fichier"

    def _update_folder_state(self):
        """Dossier de sortie : toujours disponible (obligatoire pour un fichier, un
        dossier, une ligne ou un polygone ; facultatif pour des points et la saisie)."""
        self.lbl_folder.setEnabled(True)
        self.folder_out.setEnabled(True)

    def _input_changed(self, *_):
        mode = self.input_mode()
        self.w_layer.setVisible(mode == "couche")
        self.chk_selected.setVisible(mode == "couche")
        self.w_file.setVisible(mode == "fichier")
        self.w_manual.setVisible(mode == "saisie")
        self.w_dir.setVisible(mode == "dossier")
        if mode == "fichier":
            self._file_changed()
        elif mode == "couche":
            self._layer_changed(self.layer_combo.currentIndex())
        self._update_folder_state()
        self.adjustSize()

    def _file_changed(self, *_):
        """Lit le fichier choisi, propose les colonnes et le SCR d'origine."""
        path = self.file_in.filePath().strip()
        self._table = None
        self.combo_x.clear()
        self.combo_y.clear()
        self.combo_num.clear()
        self.combo_num.addItem("(ordre des lignes)", None)
        self.combo_parcel.clear()
        self.combo_parcel.addItem("(une seule parcelle)", None)
        if not path or not os.path.isfile(path):
            return
        try:
            names, rows = lecture_fichier.read_table(path)
        except Exception as e:
            QMessageBox.warning(self, PLUGIN_TITLE, f"Lecture du fichier impossible : {e}")
            return
        self._table = (path, names, rows)
        self.combo_x.addItems(names)
        self.combo_y.addItems(names)
        for n in names:
            self.combo_num.addItem(n, n)
            self.combo_parcel.addItem(n, n)
        ix, iy, iname = lecture_fichier.guess_columns(names)
        if iname is not None:
            self.combo_num.setCurrentIndex(iname + 1)
        iparc = lecture_fichier.guess_parcel_column(names, exclude=(ix, iy, iname))
        if iparc is not None:
            self.combo_parcel.setCurrentIndex(iparc + 1)
        if ix is not None:
            self.combo_x.setCurrentIndex(ix)
        if iy is not None:
            self.combo_y.setCurrentIndex(iy)
        if ix is not None and iy is not None:
            _pts, nature = lecture_fichier.decode_points(names, rows, ix, iy)
            if nature == "geographique" and not self.src_crs.crs().isGeographic():
                self.src_crs.setCrs(QgsCoordinateReferenceSystem("EPSG:4326"))

    # --- Couches --------------------------------------------------------------
    def populate_layers(self):
        self.layers = [lyr for lyr in QgsProject.instance().mapLayers().values()
                       if isinstance(lyr, QgsVectorLayer) and lyr.isValid()]
        self.layer_combo.clear()
        for lyr in self.layers:
            self.layer_combo.addItem(lyr.name())
        self.layer_combo.currentIndexChanged.connect(self._layer_changed)
        if self.layers:
            self.layer_combo.setCurrentIndex(0)
            self._layer_changed(0)

    def _layer_changed(self, idx):
        if 0 <= idx < len(self.layers):
            lyr = self.layers[idx]
            self.src_crs.setCrs(lyr.crs())
            n_sel = lyr.selectedFeatureCount()
            self.chk_selected.setText(f"Entités sélectionnées uniquement ({n_sel})")
            self._update_folder_state()

    # --- Exécution ------------------------------------------------------------
    def _file_table(self):
        """(nom, en-têtes, lignes, ix, iy, champ numéro, champ parcelle) du fichier ;
        None (message affiché) si impossible."""
        path = self.file_in.filePath().strip()
        if not path or not os.path.isfile(path):
            QMessageBox.warning(self, PLUGIN_TITLE, "Choisissez le fichier d'entrée.")
            return None
        if self._table is None or self._table[0] != path:
            self._file_changed()
            if self._table is None:
                return None
        _p, names, rows = self._table
        ix, iy = self.combo_x.currentIndex(), self.combo_y.currentIndex()
        if ix < 0 or iy < 0 or ix == iy:
            QMessageBox.warning(self, PLUGIN_TITLE, "Choisissez deux colonnes différentes pour la "
                                                    "longitude / X et la latitude / Y.")
            return None
        name = os.path.splitext(os.path.basename(path))[0]
        return name, names, rows, ix, iy, self.combo_num.currentData(), self.combo_parcel.currentData()

    def _manual_table(self):
        rows = self.points_table.rows()
        if not rows:
            QMessageBox.warning(self, PLUGIN_TITLE, "Saisissez au moins un point (longitude / X et latitude / Y).")
            return None
        names = list(PointsTable.HEADERS)
        group = names[0] if any(r[0] for r in rows) else None
        order = names[1] if any(r[1] for r in rows) else None
        return "Saisie", names, rows, 2, 3, order, group

    def _check_folder(self, required):
        folder = self.folder_out.filePath().strip()
        if required and not folder:
            QMessageBox.warning(self, PLUGIN_TITLE, "Choisissez le dossier de sortie.")
            return None
        if folder and not os.path.isdir(folder):
            QMessageBox.warning(self, PLUGIN_TITLE, f"Le dossier de sortie n'existe pas :\n{folder}")
            return None
        return folder

    def _target_crs(self):
        """SCR cible (None s'il n'est pas coché) ; False s'il n'est pas valide."""
        if not self.chk_target.isChecked():
            return None
        crs = self.tgt_crs.crs()
        if not crs.isValid():
            QMessageBox.critical(self, PLUGIN_TITLE, "Le SCR cible n'est pas valide.")
            return False
        return crs

    def _progress(self, stages):
        """Une seule fenêtre de progression pour tout le traitement."""
        prog = QProgressDialog("Export en cours…", "Annuler", 0, _ProgressFeedback.STEPS, self)
        prog.setWindowTitle(PLUGIN_TITLE)
        prog.setWindowModality(WINDOW_MODAL)
        prog.setMinimumDuration(0)
        prog.show()
        return prog, _ProgressFeedback(prog, stages)

    def _done(self, prog, head, notes=()):
        """Message final unique et court ; seules les remarques utiles sont ajoutées."""
        prog.close()
        notes = [n for n in notes if n]
        QMessageBox.information(self, PLUGIN_TITLE, head + ("\n\n" + "\n".join(notes) if notes else ""))

    @staticmethod
    def _table_notes(out):
        notes = []
        if out["n_bad"]:
            notes.append(f"{out['n_bad']} ligne(s) sans coordonnées lisibles.")
        if out["poly"] is None:
            notes.append("Polygone non créé : il faut au moins 3 points par parcelle.")
        crossed = [k for k, _n, valid in out["summary"] if not valid]
        if crossed:
            notes.append("Contour croisé, vérifiez l'ordre des numéros : " + ", ".join(crossed))
        if out["too_few"]:
            notes.append("Moins de 3 points, parcelle non créée : "
                         + ", ".join(f"{k} ({n})" for k, n in out["too_few"]))
        return notes

    def _add_gpkg_layer(self, path, lname, label):
        QgsProject.instance().addMapLayer(QgsVectorLayer(f"{path}|layername={lname}", f"{lname} ({label})", "ogr"))

    def _run_table(self, mode, src_crs):
        """Fichier ou saisie directe."""
        t = self._file_table() if mode == "fichier" else self._manual_table()
        if t is None:
            return
        name, names, rows, ix, iy, order, group = t
        pts, nature = lecture_fichier.decode_points(names, rows, ix, iy)
        if not any(pts):
            QMessageBox.warning(self, PLUGIN_TITLE, "Aucune coordonnée lisible dans les colonnes choisies.")
            return
        if mode == "saisie" and nature == "geographique" and not src_crs.isGeographic():
            src_crs = QgsCoordinateReferenceSystem("EPSG:4326")
            self.src_crs.setCrs(src_crs)
        err = nature_error(nature, src_crs)
        if err:
            QMessageBox.warning(self, PLUGIN_TITLE, err)
            return
        folder = self._check_folder(mode == "fichier")
        if folder is None:
            return
        tgt = self._target_crs()
        if tgt is False:
            return
        out_crs, out_label, _n = self.output_crs()
        self._save_settings()
        prog, fb = self._progress(STAGES_TABLE_FOLDER if folder else STAGES_TABLE_MEMORY)
        try:
            out = process_point_table(name, names, rows, ix, iy, src_crs, out_crs, out_label, tgt,
                                      self.chk_tmci.isChecked(), folder or None, order, group,
                                      self.chk_only_conv.isChecked(), fb)
        except Exception as e:
            prog.close()
            QMessageBox.critical(self, PLUGIN_TITLE, f"Erreur : {e}")
            return
        if out is None:
            return self._canceled(prog)
        pout = out["points"]
        if pout:
            self._add_gpkg_layer(pout["gpkg"], pout["gpkg_layer"], out_label)
        else:
            QgsProject.instance().addMapLayer(out["layer"])
        if out["poly"] is not None:
            if out["poly_layer"] is not None:
                QgsProject.instance().addMapLayer(out["poly_layer"])
            else:
                for lname in out["poly"]["gpkg_layers"]:
                    self._add_gpkg_layer(out["poly"]["gpkg"], lname, out_label)
        head = ("Exporté avec succès." if pout else
                "Converti avec succès : couches temporaires ajoutées au projet.")
        self._done(prog, head, self._table_notes(out))

    def _run_folder(self, src_crs):
        in_dir = self.dir_in.filePath().strip()
        if not in_dir or not os.path.isdir(in_dir):
            QMessageBox.warning(self, PLUGIN_TITLE, "Choisissez le dossier des fichiers à traiter.")
            return
        files = list_input_files(in_dir)
        if not files:
            QMessageBox.warning(self, PLUGIN_TITLE, "Aucun fichier CSV, TXT, Excel ou ODS dans ce dossier.")
            return
        folder = self._check_folder(True)
        if folder is None:
            return
        tgt = self._target_crs()
        if tgt is False:
            return
        out_crs, out_label, _n = self.output_crs()
        self._save_settings()
        prog, fb = self._progress(STAGES_TABLE_FOLDER)
        try:
            results, canceled = process_folder(in_dir, folder, src_crs, out_crs, out_label, tgt,
                                               self.chk_tmci.isChecked(), self.chk_only_conv.isChecked(), fb)
            recap = write_recap(folder, results, out_label) if results else None
        except Exception as e:
            prog.close()
            QMessageBox.critical(self, PLUGIN_TITLE, f"Erreur : {e}")
            return
        done = [r_ for _p, r_, _e in results if r_ is not None]
        skipped = [(p_, e_) for p_, r_, e_ in results if r_ is None]
        notes = []
        if canceled:
            notes.append("Annulé : les fichiers restants n'ont pas été traités.")
        if skipped:
            notes.append("Ignoré(s) : " + ", ".join(f"{os.path.basename(p_)} ({e_})" for p_, e_ in skipped[:10])
                         + (f" et {len(skipped) - 10} autre(s)" if len(skipped) > 10 else ""))
        if recap and (skipped or any(self._table_notes(r_) for r_ in done)):
            notes.append(f"Détail : {os.path.basename(recap)}")
        self._done(prog, f"{len(done)} fichier(s) exporté(s) avec succès.", notes)

    def on_run(self):
        src_crs = self.src_crs.crs()
        mode = self.input_mode()
        if not src_crs.isValid() and mode in ("saisie", "dossier"):
            # Pas de SCR choisi : degrés WGS 84 (un fichier projeté sera signalé)
            src_crs = QgsCoordinateReferenceSystem("EPSG:4326")
            self.src_crs.setCrs(src_crs)
        if not src_crs.isValid():
            QMessageBox.critical(self, PLUGIN_TITLE, "Le SCR d'origine n'est pas valide.")
            return
        if mode in ("fichier", "saisie"):
            return self._run_table(mode, src_crs)
        if mode == "dossier":
            return self._run_folder(src_crs)
        idx = self.layer_combo.currentIndex()
        if idx < 0 or idx >= len(self.layers):
            QMessageBox.warning(self, PLUGIN_TITLE, "Veuillez choisir une couche.")
            return
        layer = self.layers[idx]
        selected_only = self.chk_selected.isChecked()
        if selected_only and layer.selectedFeatureCount() == 0:
            QMessageBox.warning(self, PLUGIN_TITLE, "Aucune entité n'est sélectionnée dans cette couche.")
            return

        ctx = QgsProject.instance().transformContext()
        tf_wgs = QgsCoordinateTransform(src_crs, QgsCoordinateReferenceSystem("EPSG:4326"), ctx)
        tgt = self._target_crs()
        if tgt is False:
            return
        tf_tgt = QgsCoordinateTransform(src_crs, tgt, ctx) if tgt is not None else None
        tf_tmci = QgsCoordinateTransform(src_crs, tmci_crs(), ctx) if self.chk_tmci.isChecked() else None

        lines_poly = is_line_or_polygon(layer)
        folder = self.folder_out.filePath().strip()
        if lines_poly and not folder:
            QMessageBox.warning(self, PLUGIN_TITLE,
                                "Couche de lignes ou de polygones : choisissez le dossier de sortie "
                                "(CSV, GPKG, DXF et KMZ des sommets).")
            return
        folder = self._check_folder(False)
        if folder is None:
            return
        only_conv = self.chk_only_conv.isChecked()
        out_crs, out_label, _name = self.output_crs()

        self._save_settings()
        decimals = DMS_DECIMALS_DEFAULT
        msgs = []
        stages = 1 + (STAGES_LINE_POLYGON if lines_poly else STAGES_POINTS_EXPORT if folder else 0)
        prog, fb = self._progress(stages)
        try:
            # 1. Coordonnées de chaque entité
            if can_edit_in_place(layer, tf_tgt is not None, tf_tmci is not None):
                res = convert_in_place(layer, tf_wgs, tf_tgt, decimals, POINT_CENTROID, selected_only, fb, tf_tmci)
                new_layer = None
            else:
                new_layer, res = convert_to_new_layer(layer, src_crs, tf_wgs, tf_tgt, decimals,
                                                      POINT_CENTROID, selected_only, fb, tf_tmci)
            if res["status"] == "canceled":
                return self._canceled(prog)
            msgs.extend(self._main_notes(layer, res, new_layer))
            exported = False
            # Couche de points + dossier choisi : export CSV / GPKG / DXF / KMZ
            if folder and not lines_poly:
                src_pts = new_layer if new_layer is not None else layer
                label_i = lecture_fichier.guess_columns(src_pts.fields().names())[2]
                label_field = src_pts.fields().at(label_i).name() if label_i is not None else None
                pout = export_points(src_pts, folder, out_crs, out_label, label_field, only_conv,
                                     selected_only and new_layer is None, fb)
                if pout is None:
                    return self._canceled(prog)
                exported = True

            # 2. Lignes / polygones : sorties automatiques
            if lines_poly:
                out = export_line_polygon(layer, folder, src_crs, out_crs, out_label, tf_wgs, tf_tgt,
                                          tf_tmci, decimals, selected_only, fb, only_conv=only_conv)
                if out is None:
                    return self._canceled(prog)
                for lname in out["gpkg_layers"]:
                    self._add_gpkg_layer(out["gpkg"], lname, out_label)
                if out["failed"]:
                    msgs.append(f"{out['failed']} élément(s) en échec (voir le journal « {LOG_TAG} »).")
                exported = True
            if res["status"] == "nothing":
                head = "Aucune entité à convertir."
            else:
                head = "Exporté avec succès." if exported else "Converti avec succès."
        except Exception as e:
            prog.close()
            QMessageBox.critical(self, PLUGIN_TITLE, "\n\n".join(msgs + [f"Erreur : {e}"]))
            return
        self._done(prog, head, msgs)

    def _canceled(self, prog, msgs=()):
        prog.close()
        QMessageBox.information(self, PLUGIN_TITLE, "Annulé : l'étape en cours n'a laissé aucune modification.")

    @staticmethod
    def _main_notes(layer, res, new_layer):
        """Remarques utiles seulement (couche restée en édition, nouvelle couche, échecs)."""
        notes = []
        if res.get("failed"):
            notes.append(f"{res['failed']} entité(s) en échec (voir le journal « {LOG_TAG} »).")
        if res["status"] == "pending":
            notes.append(f"La couche « {layer.name()} » était en mode édition : pensez à l'enregistrer.")
        elif res["status"] == "created":
            QgsProject.instance().addMapLayer(new_layer)
            notes.append(f"Couche d'origine non modifiable : nouvelle couche « {new_layer.name()} » créée.")
        return notes


class WGSCoordConverterPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None

    def initGui(self):
        icon_path = os.path.join(os.path.dirname(__file__), "icon.svg")
        self.action = QAction(QIcon(icon_path), PLUGIN_TITLE, self.iface.mainWindow())
        self.action.setToolTip("Convertir DD → DMS et calculer X/Y projetés")
        self.action.triggered.connect(self.run)
        self.iface.addPluginToMenu(PLUGIN_MENU, self.action)
        self.iface.addToolBarIcon(self.action)

    def unload(self):
        if self.action:
            self.iface.removePluginMenu(PLUGIN_MENU, self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action = None

    def run(self):
        dlg = CoordConverterDialog(self.iface.mainWindow())
        exec_dialog(dlg)
