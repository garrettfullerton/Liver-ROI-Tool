"""Tests for Horos .rois_series reading/writing and circular/elliptical ROIs.

Run from the repository root:  python -m unittest discover tests
(Qt runs headless; no display is needed.)
"""
import os
import struct
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.uid import ExplicitVRLittleEndian, generate_uid
from PyQt5.QtWidgets import QApplication

import horos_roi
from horos_roi import (HorosROI, ROI_TYPE_OVAL, archive, unarchive, read_rois_series, write_rois_series,
                       horos_image_order, tool_comment)
from roi_geometry import ellipse_mask, compute_roi_stats

HEADER = b"\x04\x0bstreamtyped\x81\xe8\x03"


class TypedStreamTests(unittest.TestCase):
    def test_string_matches_nsarchiver_layout(self):
        # NSArchiver output for the NSString @"hello"
        expected = (HEADER + b"\x84\x01@" + b"\x84\x84\x84\x08NSString\x01" + b"\x84\x84\x08NSObject\x00\x85"
                    + b"\x84\x01+\x05hello" + b"\x86")
        self.assertEqual(archive("hello"), expected)
        self.assertEqual(unarchive(expected), "hello")

    def test_reader_follows_object_and_class_references(self):
        # NSArray holding the same NSString twice; the second element is a back-reference (object #3),
        # and NSString's superclass is a reference to the NSObject class (object #2)
        data = (HEADER + b"\x84\x01@" + b"\x84\x84\x84\x07NSArray\x00\x84\x84\x08NSObject\x00\x85"
                + b"\x84\x01i\x02"
                + b"\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+\x02hi\x86"
                + b"\x92\x95" + b"\x86")
        self.assertEqual(unarchive(data), ["hi", "hi"])

    def test_numbers(self):
        values = [horos_roi.Typed("f", 1.5), horos_roi.Typed("d", -2.25), horos_roi.Typed("i", 70000),
                  horos_roi.Typed("c", 1), horos_roi.Typed("i", -120)]
        self.assertEqual(unarchive(archive(values)), [1.5, -2.25, 70000, 1, -120])

    def test_integral_floats_stored_as_integers_are_read(self):
        data = bytearray(archive([horos_roi.Typed("f", 0.5)]))
        tagged = struct.pack("<bf", -125, 0.5)
        data[data.index(tagged):data.index(tagged) + len(tagged)] = b"\x03"  # the integer 3
        self.assertEqual(unarchive(bytes(data)), [3.0])

    def test_rejects_other_files(self):
        with self.assertRaises(horos_roi.HorosFileError):
            read_rois_series(b"bplist00not a typedstream")
        with self.assertRaises(horos_roi.HorosFileError):
            read_rois_series(HEADER + b"\x84\x01@\x84")  # truncated


class RoisSeriesFileTests(unittest.TestCase):
    def test_round_trip(self):
        rois = [
            HorosROI(image_index=1, roi_type=ROI_TYPE_OVAL, name="Segment 4a", comments=tool_comment("9-segment", 4),
                     center_x=120.5, center_y=88.25, radius_x=10.0, radius_y=6.5, pixel_spacing_x=0.78125,
                     pixel_spacing_y=0.78125, image_origin=(-187.5, -150.25), color=(65535, 0, 0)),
            HorosROI(image_index=1, roi_type=ROI_TYPE_OVAL, name="Segment 5", center_x=300, center_y=200,
                     radius_x=12, radius_y=12, pixel_spacing_x=0.78125, pixel_spacing_y=0.78125,
                     image_origin=(-187.5, -150.25)),
            HorosROI(image_index=4, roi_type=ROI_TYPE_OVAL, name="Ünïcode", center_x=30, center_y=20,
                     radius_x=1, radius_y=2, pixel_spacing_x=1, pixel_spacing_y=2, image_origin=(0, 0)),
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "test.rois_series")
            write_rois_series(path, 5, rois)
            counts, back = read_rois_series(path)
        self.assertEqual(counts, [5])
        self.assertEqual(back, rois)
        self.assertEqual(back[0].tool_tag, ("9-segment", 4))
        self.assertIsNone(back[1].tool_tag)

    def test_roi_object_has_version_11_fields(self):
        roi = HorosROI(image_index=0, roi_type=ROI_TYPE_OVAL, center_x=1, center_y=2, radius_x=3, radius_y=4)
        obj = unarchive(archive([[[horos_roi._roi_object(roi)]]]))[0][0][0]
        self.assertEqual(obj.class_chain, [("ROI", 11), ("NSObject", 0)])
        # Fields written by Horos's ROI encodeWithCoder (version 11) for a non-brush, non-layer ROI
        self.assertEqual(len(obj.groups), 36)
        self.assertEqual(obj.groups[1][1][0], "{{1, 2}, {3, 4}}")
        self.assertEqual(obj.groups[2][1][0], 9.0)

    def test_other_roi_types_are_reported(self):
        roi = HorosROI(image_index=0, roi_type=ROI_TYPE_OVAL)
        obj = horos_roi._roi_object(roi)
        obj.groups[2] = (b"@", [horos_roi.Typed("f", 11.0)])  # closed polygon
        counts, back = read_rois_series(archive([[[obj]]]))
        self.assertEqual(back[0].type_name, "closed polygon")

    def test_horos_image_order(self):
        datasets = [Dataset() for _ in range(3)]
        for ds, number in zip(datasets, (3, 1, 2)):
            ds.InstanceNumber = number
        self.assertEqual(horos_image_order(datasets), [1, 2, 0])


class EllipseStatsTests(unittest.TestCase):
    def test_circle_mask_unchanged(self):
        # Same expression as before ellipses were supported
        y, x = np.ogrid[:64, :64]
        for radius in (0.5, 3.0, 5.0, 9.6, 12.25):
            old = (x - 30) ** 2 + (y - 31) ** 2 <= radius ** 2
            np.testing.assert_array_equal(ellipse_mask((64, 64), 30, 31, radius, radius), old)

    def test_ellipse_area_and_pixels(self):
        ds = Dataset()
        ds.PixelSpacing = [0.5, 1.0]  # row spacing 0.5, column spacing 1.0
        pixels = np.ones((200, 200))
        stats = compute_roi_stats(ds, pixels, 0.5, 0.5, 40, 10)
        self.assertAlmostEqual(stats['area_mm2'], np.pi * 40 * 1.0 * 10 * 0.5)
        self.assertAlmostEqual(stats['size_px'], np.pi * 40 * 10, delta=0.02 * np.pi * 400)
        mask = ellipse_mask((200, 200), 100, 100, 40, 10)
        self.assertTrue(mask[100, 139] and not mask[100, 141])  # along x: semi-axis 40
        self.assertTrue(mask[109, 100] and not mask[111, 100])  # along y: semi-axis 10


def make_series(directory, n_slices=4, rows=64, columns=80, spacing=(1.0, 1.0), origin=(-40.0, -30.0),
                instance_numbers=None, series_uid=None, study_uid="1.2.3"):
    """Write a synthetic axial MR series; pixel value = 100 + 10 * row + column + 1000 * slice position"""
    os.makedirs(directory, exist_ok=True)
    series_uid = series_uid or generate_uid()
    for i in range(n_slices):
        ds = Dataset()
        ds.file_meta = FileMetaDataset()
        ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
        ds.file_meta.MediaStorageSOPClassUID = "1.2.840.10008.5.1.4.1.1.4"
        ds.file_meta.MediaStorageSOPInstanceUID = generate_uid()
        ds.SOPClassUID = ds.file_meta.MediaStorageSOPClassUID
        ds.SOPInstanceUID = ds.file_meta.MediaStorageSOPInstanceUID
        ds.Modality = "MR"
        ds.PatientID = "P1"
        ds.StudyID = "1"
        ds.StudyInstanceUID = study_uid
        ds.SeriesInstanceUID = series_uid
        ds.SeriesNumber = 5
        ds.SeriesDescription = "test"
        ds.InstanceNumber = instance_numbers[i] if instance_numbers else i + 1
        ds.ImageOrientationPatient = [1, 0, 0, 0, 1, 0]
        ds.ImagePositionPatient = [origin[0], origin[1], 10.0 * i]
        ds.SliceLocation = 10.0 * i
        ds.SliceThickness = 5
        ds.PixelSpacing = list(spacing)
        ds.Rows, ds.Columns = rows, columns
        ds.SamplesPerPixel = 1
        ds.PhotometricInterpretation = "MONOCHROME2"
        ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 16, 15, 0
        r, c = np.mgrid[:rows, :columns]
        ds.PixelData = (100 + 10 * r + c + 1000 * i).astype(np.uint16).tobytes()
        ds.save_as(os.path.join(directory, f"im{i:03d}.dcm"), enforce_file_format=True)
    return directory


class ManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from dicom_series_model import DicomSeriesModel
        from roi_manager import ROIManager
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        # Instance numbers not monotonic with position: this app orders slices by position (slice index
        # 0..3 = InstanceNumber 2, 1, 4, 3) while Horos orders images by InstanceNumber
        self.series = make_series(os.path.join(self.root, "s1"), instance_numbers=[2, 1, 4, 3])
        self.model = DicomSeriesModel()
        self.model.load_directory(self.root)
        self.model.load_series(self.series)
        self.manager = ROIManager(self.model)
        self.messages = []
        self.manager.message.connect(lambda text, error: self.messages.append((text, error)))

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, segment, slice_idx, cx, cy, rx, ry=None, series=None):
        roi = self.manager.create_roi(series or self.series, slice_idx, segment, cx, cy, rx, ry)
        self.assertTrue(self.manager.add_roi(roi))
        return roi

    def test_export_import_round_trip(self):
        circle = self.add(1, 0, 0.5, 0.5, 6)
        ellipse = self.add(5, 2, 0.3, 0.6, 10, 4)
        path = os.path.join(self.root, "out.rois_series")
        self.assertTrue(self.manager.export_horos(filename=path))

        counts, horos = read_rois_series(path)
        self.assertEqual(counts, [4])
        by_name = {r.name: r for r in horos}
        self.assertEqual(set(by_name), {"Segment 1", "Segment 4b"})  # segments 1 and 5 of the 9-segment scheme
        # Slice 0 (InstanceNumber 2) is Horos image 1; slice 2 (InstanceNumber 4) is Horos image 3
        self.assertEqual(by_name["Segment 1"].image_index, 1)
        self.assertEqual(by_name["Segment 4b"].image_index, 3)
        self.assertEqual((by_name["Segment 4b"].center_x, by_name["Segment 4b"].center_y), (0.3 * 80, 0.6 * 64))
        self.assertEqual((by_name["Segment 4b"].radius_x, by_name["Segment 4b"].radius_y), (10, 4))
        self.assertEqual(by_name["Segment 1"].image_origin, (-40.0, -30.0))

        self.manager.clear_all_rois()
        self.assertTrue(self.manager.import_horos(filename=path))
        imported = {roi.segment: roi for roi in self.manager.rois}
        for original in (circle, ellipse):
            roi = imported[original.segment]
            self.assertEqual(roi.slice_idx, original.slice_idx)
            for a, b in zip(roi.geometry, original.geometry):
                self.assertAlmostEqual(a, b, places=5)
            self.assertEqual(roi.size_px, original.size_px)
            self.assertAlmostEqual(roi.mean_val, original.mean_val)
        self.assertTrue(imported[1].is_circle)
        self.assertEqual(imported[5].shape, "ellipse")

    def test_import_foreign_horos_file(self):
        # A file saved by Horos: names only, spacing/origin of a different field of view; one polygon
        foreign = [
            HorosROI(image_index=0, roi_type=ROI_TYPE_OVAL, name="segment 7", center_x=20, center_y=10,
                     radius_x=8, radius_y=8, pixel_spacing_x=2.0, pixel_spacing_y=2.0, image_origin=(-60.0, -50.0)),
            HorosROI(image_index=1, roi_type=ROI_TYPE_OVAL, name="Unnamed", center_x=5, center_y=5,
                     radius_x=2, radius_y=2, pixel_spacing_x=1.0, pixel_spacing_y=1.0, image_origin=(-40.0, -30.0)),
        ]
        path = os.path.join(self.root, "foreign.rois_series")
        write_rois_series(path, 4, foreign)

        from unittest import mock
        from PyQt5.QtWidgets import QMessageBox
        # 'Unnamed' doesn't match a 9-segment label: choose "Import 1 Matching ROIs"
        with mock.patch.object(QMessageBox, "exec_", lambda box: box.setProperty("x", 1)), \
                mock.patch.object(QMessageBox, "clickedButton",
                                  lambda box: next(b for b in box.buttons() if b.text().startswith("Import"))):
            self.assertTrue(self.manager.import_horos(filename=path))
        self.assertEqual(len(self.manager.rois), 1)
        roi = self.manager.rois[0]
        self.assertEqual((roi.segment_label, roi.slice_idx), ("7", 1))  # Horos image 0 = InstanceNumber 1
        # Center (20, 10) px at 2 mm from origin (-60, -50) = (-20, -30) mm = pixel (20, 0) here; radius 16 px
        self.assertAlmostEqual(roi.center_x * 80, 20)
        self.assertAlmostEqual(roi.center_y * 64, 0)
        self.assertEqual((roi.radius_x_px, roi.radius_y_px), (16, 16))
        self.assertIn("name not in scheme", self.messages[-1][0])

    def test_csv_round_trip_keeps_ellipse(self):
        ellipse = self.add(2, 1, 0.4, 0.5, 12, 5)
        path = os.path.join(self.root, "rois.csv")
        self.manager.write_csv(path)
        self.manager.clear_all_rois()
        self.assertTrue(self.manager.import_rois(path, mode="replace"))
        roi = self.manager.rois[0]
        self.assertEqual((roi.radius_x_px, roi.radius_y_px), (12, 5))
        self.assertEqual(roi.size_px, ellipse.size_px)

    def test_copy_keeps_physical_ellipse_size(self):
        target = make_series(os.path.join(self.root, "s2"), spacing=(0.5, 0.5), rows=128, columns=160,
                             study_uid="1.2.3")
        self.model.load_directory(self.root)
        self.add(3, 1, 0.5, 0.5, 10, 4)
        result = self.manager.copy_rois_from_series(self.series, target)
        self.assertEqual(result['copied'], 1, result)
        copied = next(roi for roi in self.manager.rois if roi.series_path == target)
        self.assertAlmostEqual(copied.radius_x_px, 20)
        self.assertAlmostEqual(copied.radius_y_px, 8)
        self.assertAlmostEqual(copied.area_mm2, np.pi * 10 * 4)


if __name__ == "__main__":
    unittest.main()
