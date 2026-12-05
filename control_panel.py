import math
from PyQt5.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
                            QGroupBox, QLabel, QSlider, QSpinBox, QRadioButton,
                            QButtonGroup, QPushButton, QMessageBox, QCheckBox,
                            QDoubleSpinBox, QLineEdit, QFileDialog)
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtGui import QKeySequence

from schemes import SCHEMES, DEFAULT_SCHEME, button_text, load_custom_schemes
from custom_layout_dialog import CustomLayoutDialog
from app_config import get_settings

class ControlPanel(QWidget):
    """UI panel for controls (windowing, ROI drawing, segments)"""
    # Define signals
    window_level_changed = pyqtSignal(int, int)  # window, level
    segment_changed = pyqtSignal(int)  # segment number
    roi_drawing_toggled = pyqtSignal(bool)  # drawing enabled
    clear_last_roi_requested = pyqtSignal()
    clear_all_rois_requested = pyqtSignal()
    export_rois_requested = pyqtSignal()
    import_rois_requested = pyqtSignal()
    import_horos_requested = pyqtSignal()
    export_horos_requested = pyqtSignal()
    show_stats_requested = pyqtSignal()
    export_summary_requested = pyqtSignal()
    fixed_size_changed = pyqtSignal(float)  # ROI diameter in mm (0 = draw by dragging)
    auto_export_changed = pyqtSignal(str)  # auto-export folder ('' = off)
    
    def __init__(self, parent, dicom_model, roi_manager, renderer):
        super().__init__(parent)
        self.dicom_model = dicom_model
        self.roi_manager = roi_manager
        self.renderer = renderer
    
    def setup_ui(self):
        """Set up UI components for controls"""
        self.layout = QVBoxLayout(self)
        
        # Window/Level controls with both sliders and input boxes
        self.wl_group = QGroupBox("Window/Level")
        self.wl_layout = QGridLayout()
        
        # Window controls
        self.window_label = QLabel("Window:")
        self.window_slider = QSlider(Qt.Horizontal)
        self.window_slider.setRange(1, 4000)
        self.window_slider.setValue(2000)
        self.window_slider.valueChanged.connect(self.on_window_slider_changed)
        
        self.window_input = QSpinBox()
        self.window_input.setRange(1, 4000)
        self.window_input.setValue(2000)
        self.window_input.editingFinished.connect(self.on_window_input_changed)
        
        # Level controls
        self.level_label = QLabel("Level:")
        self.level_slider = QSlider(Qt.Horizontal)
        self.level_slider.setRange(-2000, 2000)
        self.level_slider.setValue(0)
        self.level_slider.valueChanged.connect(self.on_level_slider_changed)
        
        self.level_input = QSpinBox()
        self.level_input.setRange(-2000, 2000)
        self.level_input.setValue(0)
        self.level_input.editingFinished.connect(self.on_level_input_changed)
        
        # Add widgets to grid layout
        self.wl_layout.addWidget(self.window_label, 0, 0)
        self.wl_layout.addWidget(self.window_slider, 0, 1)
        self.wl_layout.addWidget(self.window_input, 0, 2)
        self.wl_layout.addWidget(self.level_label, 1, 0)
        self.wl_layout.addWidget(self.level_slider, 1, 1)
        self.wl_layout.addWidget(self.level_input, 1, 2)
        
        self.wl_group.setLayout(self.wl_layout)
        self.layout.addWidget(self.wl_group)
        
        # Segmentation scheme selection
        self.scheme_group = QGroupBox("Segmentation Scheme")
        self.scheme_layout = QVBoxLayout()
        self.scheme_buttons = QButtonGroup()
        self.scheme_buttons.buttonClicked.connect(self.on_scheme_changed)
        self.scheme_radio_layout = QVBoxLayout()
        self.scheme_layout.addLayout(self.scheme_radio_layout)

        load_custom_schemes()
        self.rebuild_scheme_radios(DEFAULT_SCHEME)

        self.custom_layout_button = QPushButton("Custom Layout...")
        self.custom_layout_button.setToolTip("Create, edit or delete a layout with any number of numbered/named ROIs")
        self.custom_layout_button.clicked.connect(self.on_custom_layout)
        self.scheme_layout.addWidget(self.custom_layout_button)

        self.scheme_group.setLayout(self.scheme_layout)
        self.layout.addWidget(self.scheme_group)

        # Segment selection
        self.segment_group = QGroupBox("Liver Region")
        self.segment_layout = QGridLayout()
        self.segment_buttons = {}

        self.segment_group.setLayout(self.segment_layout)
        self.layout.addWidget(self.segment_group)

        self.roi_manager.set_segmentation_scheme(DEFAULT_SCHEME)
        self.build_segment_buttons(DEFAULT_SCHEME)
        
        # ROI Controls
        self.roi_group = QGroupBox("ROI Controls")
        self.roi_layout = QVBoxLayout()
        
        self.draw_roi_button = QPushButton("Draw ROI")
        self.draw_roi_button.setToolTip("Drag from the center to draw a circle; hold Shift to draw an ellipse (E)")
        self.draw_roi_button.setCheckable(True)
        self.draw_roi_button.toggled.connect(self.on_roi_drawing_toggled)

        # draw ROI shortcut ("e" key)
        self.draw_roi_button.setShortcut("e")

        self.import_rois_buton = QPushButton("Import ROIs")
        self.import_rois_buton.clicked.connect(self.on_import_rois)
        
        self.clear_last_roi_button = QPushButton("Clear Last ROI")
        self.clear_last_roi_button.clicked.connect(self.on_clear_last_roi)
        self.clear_last_roi_button.setShortcut(QKeySequence("Ctrl+z"))
        
        self.clear_all_rois_button = QPushButton("Clear All ROIs")
        self.clear_all_rois_button.clicked.connect(self.on_clear_all_rois)
        
        self.export_rois_button = QPushButton("Export ROIs")
        self.export_rois_button.clicked.connect(self.on_export_rois)
        self.export_rois_button.setShortcut(QKeySequence("Ctrl+s"))

        
        self.show_stats_button = QPushButton("Show ROI Statistics")
        self.show_stats_button.clicked.connect(self.on_show_stats)

        self.export_summary_button = QPushButton("Export Summary (1 row/series)")
        self.export_summary_button.clicked.connect(self.export_summary_requested.emit)

        # Horos/OsiriX .rois_series files for the current series
        self.import_horos_button = QPushButton("Import Horos...")
        self.import_horos_button.setToolTip("Load circle/oval ROIs from a Horos .rois_series file into the current "
                                            "series (Horos: ROI menu > Save ROIs of this series)")
        self.import_horos_button.clicked.connect(self.import_horos_requested.emit)
        self.export_horos_button = QPushButton("Export Horos...")
        self.export_horos_button.setToolTip("Save the current series' ROIs as a Horos .rois_series file "
                                            "(Horos: ROI menu > Load ROIs...)")
        self.export_horos_button.clicked.connect(self.export_horos_requested.emit)
        self.horos_layout = QHBoxLayout()
        self.horos_layout.addWidget(self.import_horos_button)
        self.horos_layout.addWidget(self.export_horos_button)

        # Reader initials recorded with each ROI
        self.reader_input = QLineEdit(get_settings().value("reader", ""))
        self.reader_input.setPlaceholderText("initials")
        self.reader_input.setMaximumWidth(120)
        self.reader_input.textChanged.connect(self.on_reader_changed)
        self.reader_layout = QHBoxLayout()
        self.reader_layout.addWidget(QLabel("Reader:"))
        self.reader_layout.addWidget(self.reader_input)
        self.reader_layout.addStretch()

        # Automatic per-exam export to a folder
        self.auto_export_checkbox = QCheckBox("Auto-export to folder")
        self.auto_export_checkbox.setToolTip("Write each exam's ROIs to <Patient>_<Exam>_<scheme>_ROIs.csv "
                                             "a few seconds after every change")
        self.auto_export_dir_button = QPushButton("Choose...")
        self.auto_export_dir_button.clicked.connect(self.choose_auto_export_dir)
        self.auto_export_dir = get_settings().value("auto_export_dir", "")
        self.auto_export_checkbox.setChecked(get_settings().value("auto_export_enabled", False, type=bool)
                                             and bool(self.auto_export_dir))
        self.auto_export_checkbox.toggled.connect(self.on_auto_export_toggled)
        self.auto_export_layout = QHBoxLayout()
        self.auto_export_layout.addWidget(self.auto_export_checkbox)
        self.auto_export_layout.addWidget(self.auto_export_dir_button)
        self.auto_export_label = QLabel()
        self.auto_export_label.setWordWrap(True)

        # Fixed-size ROIs: click to place a circle of the given diameter
        settings = get_settings()
        self.fixed_size_checkbox = QCheckBox("Fixed size")
        self.fixed_size_checkbox.setToolTip("Click on the image to place an ROI of this diameter")
        self.fixed_size_input = QDoubleSpinBox()
        self.fixed_size_input.setRange(1.0, 200.0)
        self.fixed_size_input.setSingleStep(1.0)
        self.fixed_size_input.setDecimals(1)
        self.fixed_size_input.setSuffix(" mm")
        self.fixed_size_input.setValue(float(settings.value("fixed_diameter_mm", 15.0)))
        self.fixed_size_area_label = QLabel()
        self.fixed_size_checkbox.setChecked(settings.value("fixed_size_enabled", False, type=bool))
        self.fixed_size_checkbox.toggled.connect(self.on_fixed_size_changed)
        self.fixed_size_input.valueChanged.connect(self.on_fixed_size_changed)

        self.fixed_size_layout = QHBoxLayout()
        self.fixed_size_layout.addWidget(self.fixed_size_checkbox)
        self.fixed_size_layout.addWidget(self.fixed_size_input)
        self.fixed_size_layout.addWidget(self.fixed_size_area_label)

        
        self.roi_layout.addWidget(self.draw_roi_button)
        self.roi_layout.addLayout(self.fixed_size_layout)
        self.roi_layout.addWidget(self.import_rois_buton)
        self.roi_layout.addWidget(self.clear_last_roi_button)
        self.roi_layout.addWidget(self.clear_all_rois_button)
        self.roi_layout.addWidget(self.export_rois_button)
        self.roi_layout.addWidget(self.show_stats_button)
        self.roi_layout.addWidget(self.export_summary_button)
        self.roi_layout.addLayout(self.horos_layout)
        self.roi_layout.addLayout(self.auto_export_layout)
        self.roi_layout.addWidget(self.auto_export_label)
        self.roi_layout.addLayout(self.reader_layout)
        
        self.roi_group.setLayout(self.roi_layout)
        self.layout.addWidget(self.roi_group)


    def on_fixed_size_changed(self, *args):
        """Remember and emit the fixed ROI size (0 when disabled)"""
        diameter = self.fixed_size_input.value()
        enabled = self.fixed_size_checkbox.isChecked()
        self.fixed_size_area_label.setText(f"({math.pi * (diameter / 20) ** 2:.2f} cm²)")
        self.fixed_size_input.setEnabled(enabled)

        settings = get_settings()
        settings.setValue("fixed_diameter_mm", diameter)
        settings.setValue("fixed_size_enabled", enabled)
        self.fixed_size_changed.emit(diameter if enabled else 0.0)

    def on_reader_changed(self, text):
        """Remember reader initials and record them with new ROIs"""
        self.roi_manager.reader = text.strip()
        get_settings().setValue("reader", text.strip())

    def choose_auto_export_dir(self):
        """Pick the auto-export folder (enables auto-export)"""
        directory = QFileDialog.getExistingDirectory(self, "Auto-export Folder", self.auto_export_dir)
        if directory:
            self.auto_export_dir = directory
            get_settings().setValue("auto_export_dir", directory)
            if self.auto_export_checkbox.isChecked():
                self.on_auto_export_toggled(True)
            else:
                self.auto_export_checkbox.setChecked(True)

    def on_auto_export_toggled(self, enabled=None):
        """Emit the auto-export folder ('' when disabled) and remember the setting"""
        if enabled is None:
            enabled = self.auto_export_checkbox.isChecked()
        if enabled and not self.auto_export_dir:
            self.choose_auto_export_dir()
            if not self.auto_export_dir:
                self.auto_export_checkbox.setChecked(False)
            return
        get_settings().setValue("auto_export_enabled", enabled)
        self.auto_export_label.setText(f"→ {self.auto_export_dir}" if enabled else "")
        self.auto_export_changed.emit(self.auto_export_dir if enabled else "")

    def on_import_rois(self):
        self.import_rois_requested.emit()

    def set_window_level_limits(self, window_max, level_min, level_max):
        """Set slider/input ranges for window and level"""
        for widget in (self.window_slider, self.window_input):
            widget.blockSignals(True)
            widget.setRange(1, window_max)
            widget.blockSignals(False)
        for widget in (self.level_slider, self.level_input):
            widget.blockSignals(True)
            widget.setRange(level_min, level_max)
            widget.blockSignals(False)

    def update_window_level(self, window, level):
        """Update window/level controls when changed from outside"""
        # Update inputs and sliders without triggering their signals
        self.window_input.blockSignals(True)
        self.window_slider.blockSignals(True)
        self.level_input.blockSignals(True)
        self.level_slider.blockSignals(True)
        
        self.window_input.setValue(window)
        self.window_slider.setValue(window)
        self.level_input.setValue(level)
        self.level_slider.setValue(level)
        
        self.window_input.blockSignals(False)
        self.window_slider.blockSignals(False)
        self.level_input.blockSignals(False)
        self.level_slider.blockSignals(False)
    
    def on_window_slider_changed(self):
        """Handle window slider value change"""
        window = self.window_slider.value()
        
        # Update input without triggering signals
        self.window_input.blockSignals(True)
        self.window_input.setValue(window)
        self.window_input.blockSignals(False)
        
        # Emit signal with new window/level values
        self.window_level_changed.emit(window, self.level_slider.value())
    
    def on_level_slider_changed(self):
        """Handle level slider value change"""
        level = self.level_slider.value()
        
        # Update input without triggering signals
        self.level_input.blockSignals(True)
        self.level_input.setValue(level)
        self.level_input.blockSignals(False)
        
        # Emit signal with new window/level values
        self.window_level_changed.emit(self.window_slider.value(), level)
    
    def on_window_input_changed(self):
        """Handle window input value change"""
        window = self.window_input.value()
        
        # Update slider without triggering signals
        self.window_slider.blockSignals(True)
        self.window_slider.setValue(window)
        self.window_slider.blockSignals(False)
        
        # Emit signal with new window/level values
        self.window_level_changed.emit(window, self.level_input.value())
    
    def on_level_input_changed(self):
        """Handle level input value change"""
        level = self.level_input.value()
        
        # Update slider without triggering signals
        self.level_slider.blockSignals(True)
        self.level_slider.setValue(level)
        self.level_slider.blockSignals(False)
        
        # Emit signal with new window/level values
        self.window_level_changed.emit(self.window_input.value(), level)
    
    def on_scheme_changed(self, button):
        """Handle segmentation scheme change"""
        scheme = list(SCHEMES)[self.scheme_buttons.id(button)]
        if scheme == self.roi_manager.segmentation_scheme:
            return

        # Changing scheme clears all ROIs; confirm first
        n_rois = len(self.roi_manager.rois)
        if n_rois and QMessageBox.question(
                self, "Change Segmentation Scheme",
                f"Changing the scheme will delete all {n_rois} ROIs in all series. Continue?") != QMessageBox.Yes:
            # Restore the radio button of the current scheme
            self.scheme_buttons.button(list(SCHEMES).index(self.roi_manager.segmentation_scheme)).setChecked(True)
            return

        # Segment buttons are rebuilt by on_manager_scheme_changed
        self.roi_manager.set_segmentation_scheme(scheme)

        # Select first segment
        self.on_segment_selected(1)

    def on_manager_scheme_changed(self, scheme):
        """Sync scheme radio buttons and segment buttons when the scheme changes (e.g. on ROI import)"""
        radio = self.scheme_buttons.button(list(SCHEMES).index(scheme))
        if radio is None or radio.text() != SCHEMES[scheme]["display_name"]:
            # Scheme list changed (custom layout added/removed)
            self.rebuild_scheme_radios(scheme)
        else:
            radio.setChecked(True)
        self.build_segment_buttons(scheme)

        # Keep a valid segment selected while drawing
        if self.draw_roi_button.isChecked():
            self.on_segment_selected(1)

    def rebuild_scheme_radios(self, checked_scheme=None):
        """(Re)create one radio button per scheme; button id is the scheme's index in SCHEMES"""
        for radio in self.scheme_buttons.buttons():
            self.scheme_buttons.removeButton(radio)
            self.scheme_radio_layout.removeWidget(radio)
            radio.deleteLater()

        checked_scheme = checked_scheme or self.roi_manager.segmentation_scheme
        for scheme_id, (scheme, scheme_def) in enumerate(SCHEMES.items()):
            radio = QRadioButton(scheme_def["display_name"])
            radio.setChecked(scheme == checked_scheme)
            self.scheme_buttons.addButton(radio, scheme_id)
            self.scheme_radio_layout.addWidget(radio)

    def on_custom_layout(self):
        """Open the custom layout editor"""
        CustomLayoutDialog(self, self.roi_manager).exec_()
        self.rebuild_scheme_radios()
        # Labels of the active custom layout may have been renamed
        self.build_segment_buttons(self.roi_manager.segmentation_scheme)
        self.update_segment_status()

    def build_segment_buttons(self, scheme):
        """Replace the segment buttons with those for the given scheme"""
        # Clear existing segment buttons
        for i in reversed(range(self.segment_layout.count())):
            old_button = self.segment_layout.takeAt(i).widget()
            # Drop the Ctrl+N shortcut now so it can't clash with the new buttons before deletion
            old_button.setShortcut(QKeySequence())
            old_button.deleteLater()

        self.segment_buttons = {}
        scheme_def = SCHEMES[scheme]

        for segment in range(1, len(scheme_def["labels"]) + 1):
            btn = QPushButton(button_text(scheme, segment))
            btn.setProperty("base_text", btn.text())
            btn.setCheckable(True)
            btn.clicked.connect(lambda checked, s=segment: self.on_segment_selected(s))

            # Create shortcut using the number key (1-9)
            if segment <= 9:
                btn.setShortcut(QKeySequence(f"Ctrl+{segment}"))

            self.segment_buttons[segment] = btn
            row, col = divmod(segment - 1, scheme_def["columns"])
            self.segment_layout.addWidget(btn, row, col)
    
    def update_segment_status(self):
        """Mark segment buttons whose ROI already exists in the current series"""
        done = {roi.segment for roi in self.roi_manager.rois
                if roi.series_path == self.dicom_model.current_series_path}
        for segment, button in self.segment_buttons.items():
            base_text = button.property("base_text")
            button.setText(f"{base_text} ✓" if segment in done else base_text)
    
    def on_segment_selected(self, segment):
        """Handle segment selection"""
        # Update UI
        for seg, button in self.segment_buttons.items():
            button.setChecked(seg == segment)
        
        # Emit signal with selected segment
        self.segment_changed.emit(segment)

        # if a segment is selected but ROI drawing is not enabled, enable it
        if not self.draw_roi_button.isChecked() and segment > 0:
            self.draw_roi_button.setChecked(True)
    
    def on_roi_drawing_toggled(self, enabled):
        """Handle ROI drawing toggle"""
        # Emit signal with drawing state
        self.roi_drawing_toggled.emit(enabled)

        # if turning on drawing for the first time, automatically check segment 1
        if enabled and self.roi_manager.current_segment == 0:
            self.on_segment_selected(1)

        # if turning off drawing, unselect all segments
        if not enabled:
            self.on_segment_selected(0)

    
    def on_clear_last_roi(self):
        """Handle clear last ROI button"""
        # Emit signal to clear last ROI
        self.clear_last_roi_requested.emit()
    
    def on_clear_all_rois(self):
        """Handle clear all ROIs button"""
        n_rois = len(self.roi_manager.rois)
        if n_rois and QMessageBox.question(
                self, "Clear All ROIs",
                f"Delete all {n_rois} ROIs in all series (including locked series)?") != QMessageBox.Yes:
            return
        
        # Emit signal to clear all ROIs
        self.clear_all_rois_requested.emit()
    
    def on_export_rois(self):
        """Handle export ROIs button"""
        # Emit signal to export ROIs
        self.export_rois_requested.emit()
    
    def on_show_stats(self):
        """Handle show statistics button"""
        # Emit signal to show statistics
        self.show_stats_requested.emit()