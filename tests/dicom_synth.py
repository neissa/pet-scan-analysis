"""Séries DICOM synthétiques (TEP et CT) écrites dans un dossier temporaire : aucune donnée réelle, aucune identité."""
import numpy as np
import pydicom
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid


def _save(path, ds, sop):
    ds.SOPClassUID, ds.SOPInstanceUID = sop, generate_uid()
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID, ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPClassUID, ds.SOPInstanceUID
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    if int(pydicom.__version__.split(".")[0]) >= 3:
        ds.save_as(path, enforce_file_format=True)
    else:
        ds.is_little_endian, ds.is_implicit_VR = True, False
        ds.save_as(path, write_like_original=False)


def _image(modality, series, pix, z, x0, y0, ps, slope, intercept, orientation):
    ds = Dataset()
    ds.Modality, ds.SeriesInstanceUID = modality, series
    ds.ImagePositionPatient = [x0, y0, z]
    ds.ImageOrientationPatient = list(orientation)
    ds.PixelSpacing = [ps[0], ps[1]]
    ds.Rows, ds.Columns = pix.shape
    ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, "MONOCHROME2"
    ds.BitsAllocated, ds.BitsStored, ds.HighBit = 16, 16, 15
    ds.PixelRepresentation = int(pix.dtype.kind == "i")
    ds.RescaleSlope, ds.RescaleIntercept = slope, intercept
    ds.PixelData = pix.tobytes()
    return ds


def write_pet(folder, raw, z, slopes=None, x0=0.0, y0=0.0, ps=(4.0, 4.0), weight=70.0, dose=370e6, half_life=6586.2,
              injected="100000", acquired="110000", units="BQML", decay="START", orientation=(1, 0, 0, 0, 1, 0)):
    """raw : (z, y, x) uint16 ; Bq/ml de la coupe k = raw[k] * slopes[k]. Coupes écrites dans l'ordre donné par z."""
    uid = generate_uid()
    for k, zk in enumerate(z):
        ds = _image("PT", uid, np.asarray(raw[k], np.uint16), zk, x0, y0, ps, 1.0 if slopes is None else slopes[k], 0, orientation)
        ds.Units, ds.PatientWeight, ds.AcquisitionTime = units, weight, acquired
        if decay is not None:
            ds.DecayCorrection = decay
        rp = Dataset()
        rp.RadiopharmaceuticalStartTime, rp.RadionuclideTotalDose, rp.RadionuclideHalfLife = injected, dose, half_life
        ds.RadiopharmaceuticalInformationSequence = [rp]
        _save(folder / f"pt{k:03d}", ds, "1.2.840.10008.5.1.4.1.1.128")


def write_ct(folder, hu, z, x0=0.0, y0=0.0, ps=(2.0, 2.0)):
    """hu : (z, y, x) en HU, stocké comme un vrai CT (pente 1, ordonnée -1024)."""
    uid = generate_uid()
    for k, zk in enumerate(z):
        pix = (np.asarray(hu[k]) + 1024).astype(np.int16)
        _save(folder / f"ct{k:03d}", _image("CT", uid, pix, zk, x0, y0, ps, 1.0, -1024, (1, 0, 0, 0, 1, 0)),
              "1.2.840.10008.5.1.4.1.1.2")
