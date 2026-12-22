"""Infos patient/examen lues dans les en-têtes DICOM de la série PET.
Affichage local uniquement : jamais écrites sur disque ni journalisées."""
from pathlib import Path

import petscan
from petscan import _header, _scan, _seconds, injection_time, inside, pet_series, recon_of, sul_info

AGE_UNITS = {"Y": "ans", "M": "mois", "W": "sem.", "D": "j"}
SEX = {"M": "Homme", "F": "Femme", "O": "Autre"}


def _date(s):  # YYYYMMDD -> JJ/MM/AAAA
    return f"{s[6:8]}/{s[4:6]}/{s[:4]}" if len(s) >= 8 and s[:8].isdigit() else s


def _time(s):  # HHMMSS[.ffffff] -> HH:MM:SS
    s = s.split(".")[0].ljust(6, "0")
    return f"{s[:2]}:{s[2:4]}:{s[4:6]}"


def _name(s):  # Famille^Prénom -> Prénom FAMILLE
    parts = s.split("^")
    given = parts[1].title() if len(parts) > 1 else ""
    return " ".join(p for p in (given, parts[0].upper()) if p)


def patient_info(headers, acq_min=None):
    """headers : en-têtes pydicom de la série PET. Retourne {libellé: texte} ; les champs absents sont omis."""
    if not headers:
        return {}
    h = headers[0]
    g = lambda ds, k: str(ds.get(k, "") or "").strip()
    rp = (h.get("RadiopharmaceuticalInformationSequence") or [None])[0]
    info = {}

    def put(label, value):
        if value:
            info[label] = value

    put("Nom", _name(g(h, "PatientName")))
    put("Identifiant", g(h, "PatientID"))
    put("Naissance", _date(g(h, "PatientBirthDate")))
    put("Sexe", SEX.get(g(h, "PatientSex"), g(h, "PatientSex")))
    age = g(h, "PatientAge")
    put("Âge", f"{int(age[:-1])} {AGE_UNITS.get(age[-1], age[-1])}" if age[:-1].isdigit() else age)
    put("Poids", f"{float(g(h, 'PatientWeight')):g} kg" if g(h, "PatientWeight") else "")
    put("Taille", f"{float(g(h, 'PatientSize')):.2f} m" if g(h, "PatientSize") else "")
    put("Date de l'examen", _date(g(h, "StudyDate")))
    put("Heure de l'examen", _time(g(h, "StudyTime")) if g(h, "StudyTime") else "")
    put("Étude", g(h, "StudyDescription"))
    put("Série", g(h, "SeriesDescription"))
    put("Reconstruction", g(h, "ReconstructionMethod"))
    if rp is not None:
        put("Radiopharmaceutique", g(rp, "Radiopharmaceutical"))
        put("Activité injectée", f"{float(g(rp, 'RadionuclideTotalDose')) / 1e6:.0f} MBq" if g(rp, "RadionuclideTotalDose") else "")
        inj = injection_time(rp)
        put("Heure d'injection", _time(inj) if inj else "")
        acq = [acq_min] if acq_min else [g(s, "AcquisitionTime") for s in headers if g(s, "AcquisitionTime")]
        if inj and acq:  # temps d'incorporation = début d'acquisition - injection
            put("Incorporation", f"{((min(_seconds(a) for a in acq) - _seconds(inj)) % 86400) / 60:.0f} min")
    put("Établissement", g(h, "InstitutionName"))
    put("Médecin demandeur", _name(g(h, "ReferringPhysicianName")))
    put("Machine", " ".join(x for x in (g(h, "Manufacturer"), g(h, "ManufacturerModelName")) if x))
    return info


def read_patient_info(folder):
    """Infos de la série PET analysée (même règle que `load_suv` : `pet_series`) ; {} s'il n'y en a pas."""
    series = _scan(folder, "PT")
    return patient_info([h for _, h in pet_series(series)]) if series else {}


def pet_files_of(folder):
    """{file, acq} de la plus grande série PET : son premier fichier (relatif au dossier) et l'heure d'acquisition la plus précoce.
    Suffisant pour relire patient et SUL sans parcourir tout le dossier ; ni nom ni identité."""
    series = _scan(folder, "PT")
    if not series:
        return {}
    hs = pet_series(series)
    acq = [str(h.get("AcquisitionTime", "") or "").strip() for _, h in hs]
    acq = [a for a in acq if a]
    return {"file": Path(hs[0][0]).relative_to(folder).as_posix(), "acq": min(acq, key=_seconds) if acq else "",
            "recon": recon_of(hs) if petscan.pet_pref() else ""}  # reconstruction choisie sur cet appareil : reprise par une tablette sans réglage


def read_patient_sul(folder, pet):
    """(infos patient, `sul_info`) d'après un seul fichier PET (`pet_files_of`) : ~0,01 s au lieu de ~5 s à froid ; None si le fichier
    manque (dossier modifié : relire alors tout le dossier) ou si son chemin, lu dans le cache, sort du dossier."""
    if not pet or not pet.get("file"):
        return None
    p = inside(folder, pet["file"])
    h = p and _header(p)
    if h is None:
        return None
    return patient_info([h], pet.get("acq")), sul_info(h.get("PatientWeight"), h.get("PatientSize"), h.get("PatientSex"))


def read_sul(folder):
    """`petscan.sul_info` d'après poids, taille et sexe des en-têtes de la plus grande série PET (repli SUV poids s'ils manquent)."""
    series = _scan(folder, "PT")
    h = pet_series(series)[0][1] if series else {}
    return sul_info(h.get("PatientWeight"), h.get("PatientSize"), h.get("PatientSex"))
