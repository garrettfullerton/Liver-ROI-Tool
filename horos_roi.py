"""Read and write Horos/OsiriX ROI files ('.rois_series').

Horos saves a series' ROIs (ROIs menu > Save ROIs of this series) with NSArchiver, Apple's legacy
"typedstream" binary format. The root object is nested arrays:

    [movie (4D frame)][image, in viewer order][ROI objects on that image]

Each ROI stores its shape in image pixel coordinates together with the pixel spacing and in-plane image
origin of the image it was drawn on. An oval ROI (type 9) is axis-aligned: its rect origin is the center
and its rect size holds the two semi-axes, so circles and ellipses are both ovals. Only ovals are converted;
other ROI types are reported back so the caller can say what was skipped.

This module has no Qt or DICOM-reader dependencies, so it can be tested on its own.
"""
import re
import struct
from dataclasses import dataclass, field

ROI_TYPE_OVAL = 9
ROI_TYPE_NAMES = {
    5: "line", 6: "rectangle", 8: "cross", 9: "oval", 10: "open polygon", 11: "closed polygon", 12: "angle",
    13: "text", 14: "arrow", 15: "pencil", 19: "point", 20: "brush", 24: "layer", 27: "dynamic angle",
    28: "curved", 29: "TAGT", 30: "ball", 31: "oval angle",
}
HOROS_EXTENSION = ".rois_series"

# Version written by Horos's ROI encodeWithCoder (ROIVERSION in ROI.m); the field order below matches it
ROI_CLASS_VERSION = 11

# Comment written on exported ROIs so a re-import recovers the scheme and segment number exactly
COMMENT_PREFIX = "Liver ROI Tool:"
_COMMENT_RE = re.compile(r"Liver ROI Tool:\s*(.+?)\s*#(\d+)\s*$")


class HorosFileError(ValueError):
    """The file is not a readable Horos ROI file"""


# --------------------------------------------------------------------------------------------------------
# typedstream (NSArchiver) encoding
#
# Format reference: Apple's typedstream implementation, as documented by the python-typedstream project.
# A stream is a header followed by "groups": a type-encoding string (e.g. b"@" for an object) and one value
# per type in it. Integers use a 1-byte "head" with tags for longer forms; strings, classes and objects are
# written once and referred to later by reference numbers.
# --------------------------------------------------------------------------------------------------------

_TAG_INTEGER_2 = -127
_TAG_INTEGER_4 = -126
_TAG_FLOATING_POINT = -125
_TAG_NEW = -124
_TAG_NIL = -123
_TAG_END_OF_OBJECT = -122
_FIRST_TAG, _LAST_TAG = -128, -111
_FIRST_REFERENCE_NUMBER = _LAST_TAG + 1  # reference number 0 is stored as this value

_SIGNATURES = {b"streamtyped": "<", b"typedstream": ">"}  # little / big endian
_STREAMER_VERSION = 4
_SYSTEM_VERSION = 1000  # used by every Mac OS X / macOS version


@dataclass(eq=False)
class ArchivedObject:
    """An object of a class without a Python equivalent: its class chain and the groups its encoder wrote"""
    class_chain: list  # [(class name, class version), ...] from the object's class up to its root class
    groups: list = field(default_factory=list)  # [(type encoding, [values]), ...] in encoding order

    @property
    def class_name(self):
        return self.class_chain[0][0]

    @property
    def class_version(self):
        return self.class_chain[0][1]


@dataclass(frozen=True)
class Typed:
    """A value written as an NSNumber of a specific C type ('f' float, 'd' double, 'i' int, 'c' char/BOOL)"""
    type_code: str
    value: object


def _split_encodings(encoding):
    """Split a type-encoding string such as b'@i{_NSPoint=ff}[4c]' into single-value encodings"""
    result, i = [], 0
    while i < len(encoding):
        start = i
        while encoding[i:i + 1] in (b"r", b"n", b"N", b"o", b"O", b"R", b"V"):  # type qualifiers
            i += 1
        if encoding[i:i + 1] in (b"{", b"[", b"("):
            depth = 0
            while True:
                char = encoding[i:i + 1]
                if not char:
                    raise HorosFileError(f"Unbalanced type encoding {encoding!r}")
                if char in (b"{", b"[", b"("):
                    depth += 1
                elif char in (b"}", b"]", b")"):
                    depth -= 1
                i += 1
                if depth == 0:
                    break
        else:
            i += 1
        result.append(encoding[start:i])
    return result


class TypedStreamReader:
    """Decode a typedstream into Python values.

    NSString -> str, NSNumber/NSValue -> int/float, NSArray -> list, NSData -> bytes, nil -> None;
    any other object -> ArchivedObject.
    """

    def __init__(self, data):
        self.data = data
        self.pos = 0
        self.strings = []  # shared string table (type encodings, class names, C string contents)
        self.objects = []  # shared object table (objects, classes and C strings, in order of appearance)
        self._read_header()

    def _read(self, count):
        if self.pos + count > len(self.data):
            raise HorosFileError("Unexpected end of file")
        chunk = self.data[self.pos:self.pos + count]
        self.pos += count
        return chunk

    def _head(self, head=None):
        return struct.unpack("b", self._read(1))[0] if head is None else head

    def _integer(self, head=None, signed=True):
        head = self._head(head)
        if not _FIRST_TAG <= head <= _LAST_TAG:
            return head if signed else head & 0xFF
        if head == _TAG_INTEGER_2:
            return struct.unpack(self.endian + ("h" if signed else "H"), self._read(2))[0]
        if head == _TAG_INTEGER_4:
            return struct.unpack(self.endian + ("i" if signed else "I"), self._read(4))[0]
        raise HorosFileError(f"Unexpected tag {head} where an integer was expected")

    def _reference(self, head):
        return self._integer(head) - _FIRST_REFERENCE_NUMBER

    def _real(self, fmt, head=None):
        head = self._head(head)
        if head == _TAG_FLOATING_POINT:
            return struct.unpack(self.endian + fmt, self._read(struct.calcsize(fmt)))[0]
        return float(self._integer(head))  # integral values may be stored as integers

    def _read_header(self):
        if len(self.data) < 2 + 11:
            raise HorosFileError("File is too short to be a Horos ROI file")
        version, signature_length = self.data[0], self.data[1]
        signature = self.data[2:2 + signature_length]
        if version != _STREAMER_VERSION or signature not in _SIGNATURES:
            raise HorosFileError("Not a Horos ROI file (no NSArchiver typedstream header)")
        self.endian = "<" if _SIGNATURES[signature] == "<" else ">"
        self.pos = 2 + signature_length
        self._integer(signed=False)  # system version

    def _unshared_string(self, head=None):
        head = self._head(head)
        if head == _TAG_NIL:
            return None
        return self._read(self._integer(head, signed=False))

    def _shared_string(self, head=None):
        head = self._head(head)
        if head == _TAG_NIL:
            return None
        if head == _TAG_NEW:
            string = self._unshared_string()
            self.strings.append(string)
            return string
        return self._lookup(self.strings, self._reference(head))

    @staticmethod
    def _lookup(table, index):
        if not 0 <= index < len(table):
            raise HorosFileError("Invalid back-reference")
        return table[index]

    def _c_string(self, head=None):
        head = self._head(head)
        if head == _TAG_NIL:
            return None
        if head == _TAG_NEW:
            string = self._shared_string()
            self.objects.append(string)
            return string
        return self._lookup(self.objects, self._reference(head))

    def _class(self, head=None):
        """Class chain [(name, version), ...]; classes are numbered in the object table as they appear"""
        head = self._head(head)
        chain = []
        while head == _TAG_NEW:
            name = self._shared_string().decode("latin-1")
            chain.append((name, self._integer()))
            self.objects.append(None)  # replaced below once the rest of the chain is known
            head = self._head()
        first_new = len(self.objects) - len(chain)
        if head != _TAG_NIL:
            superclass_chain = self._lookup(self.objects, self._reference(head))
            if not isinstance(superclass_chain, list):
                raise HorosFileError("Class reference does not point to a class")
            chain += superclass_chain
        # Each new class's table entry is the chain from that class upwards
        for offset in range(len(self.objects) - first_new):
            self.objects[first_new + offset] = chain[offset:]
        return chain

    def _object(self, head=None):
        head = self._head(head)
        if head == _TAG_NIL:
            return None
        if head != _TAG_NEW:
            return self._lookup(self.objects, self._reference(head))

        index = len(self.objects)  # the object is numbered before its class
        self.objects.append(None)
        obj = ArchivedObject(self._class())
        head = self._head()
        while head != _TAG_END_OF_OBJECT:
            obj.groups.append(self._group(head))
            head = self._head()
        value = _convert_known_object(obj)
        self.objects[index] = value
        return value

    def _value(self, encoding):
        code = encoding[:1]
        if code in (b"c", b"C", b"B"):
            return struct.unpack("b" if code == b"c" else "B", self._read(1))[0]
        if code in (b"s", b"i", b"l", b"q"):
            return self._integer()
        if code in (b"S", b"I", b"L", b"Q"):
            return self._integer(signed=False)
        if code == b"f":
            return self._real("f")
        if code == b"d":
            return self._real("d")
        if code == b"*":
            return self._c_string()
        if code in (b"%", b":"):
            return self._shared_string()
        if code == b"+":
            return self._unshared_string()
        if code == b"#":
            return self._class()
        if code == b"@":
            return self._object()
        if code == b"!":
            return None
        if code == b"[":
            match = re.fullmatch(rb"\[(\d+)(.+)\]", encoding, re.S)
            if not match:
                raise HorosFileError(f"Invalid array encoding {encoding!r}")
            length, element = int(match.group(1)), match.group(2)
            if element in (b"c", b"C"):
                return self._read(length)
            return [self._value(element) for _ in range(length)]
        if code == b"{":
            body = encoding[1:-1]
            fields = body.split(b"=", 1)[1] if b"=" in body else b""
            return [self._value(enc) for enc in _split_encodings(fields)]
        raise HorosFileError(f"Unsupported type encoding {encoding!r}")

    def _group(self, head=None):
        encoding = self._shared_string(head)
        if not encoding:
            raise HorosFileError("Missing type encoding")
        encodings = _split_encodings(encoding)
        return encoding, [self._value(enc) for enc in encodings]

    def read_root(self):
        """The first top-level value (NSArchiver writes the root object as one group)"""
        encoding, values = self._group()
        return values[0] if values else None


def _convert_known_object(obj):
    """Python value for common Foundation classes; other objects are returned unchanged"""
    name = obj.class_name
    values = [value for _, group_values in obj.groups for value in group_values]
    try:
        if name in ("NSString", "NSMutableString"):
            return values[0].decode("utf-8") if values and values[0] is not None else ""
        if name in ("NSNumber", "NSValue"):
            return values[1]
        if name in ("NSArray", "NSMutableArray"):
            return list(values[1:1 + values[0]])
        if name in ("NSData", "NSMutableData"):
            return bytes(values[1]) if len(values) > 1 else b""
    except (IndexError, TypeError, AttributeError, UnicodeDecodeError) as e:
        raise HorosFileError(f"Unreadable {name} object") from e
    return obj


class TypedStreamWriter:
    """Encode Python values as a little-endian typedstream (what NSArchiver writes on Intel/Apple silicon).

    str -> NSString, list -> NSMutableArray, Typed -> NSNumber, None -> nil, ArchivedObject -> its groups.
    """

    def __init__(self):
        self.out = bytearray(bytes([_STREAMER_VERSION, 11]) + b"streamtyped")
        self.strings = {}  # shared string -> index
        self.object_count = 0
        self.classes = {}  # class name -> object table index
        self._integer(_SYSTEM_VERSION)

    def _integer(self, value):
        if -128 <= value <= 127 and not _FIRST_TAG <= value <= _LAST_TAG:
            self.out += struct.pack("<b", value)
        elif -32768 <= value <= 32767:
            self.out += struct.pack("<bh", _TAG_INTEGER_2, value)
        else:
            self.out += struct.pack("<bi", _TAG_INTEGER_4, value)

    def _tag(self, tag):
        self.out += struct.pack("<b", tag)

    def _reference(self, index):
        self._integer(index + _FIRST_REFERENCE_NUMBER)

    def _unshared_string(self, data):
        self._integer(len(data))
        self.out += data

    def _shared_string(self, data):
        if data in self.strings:
            self._reference(self.strings[data])
            return
        self._tag(_TAG_NEW)
        self._unshared_string(data)
        self.strings[data] = len(self.strings)

    def _new_object_number(self):
        self.object_count += 1
        return self.object_count - 1

    def _c_string(self, data):
        # Always written literally (never as a back-reference); valid for every reader and keeps
        # class reference numbers independent of how a reader numbers C strings
        self._tag(_TAG_NEW)
        self._shared_string(data)
        self._new_object_number()

    def _class(self, chain):
        for name, version in chain:
            if name in self.classes:
                self._reference(self.classes[name])
                return
            self._tag(_TAG_NEW)
            self._shared_string(name.encode("latin-1"))
            self._integer(version)
            self.classes[name] = self._new_object_number()
        self._tag(_TAG_NIL)

    def _object(self, value):
        if value is None:
            self._tag(_TAG_NIL)
            return
        obj = _to_archived_object(value)
        self._tag(_TAG_NEW)
        self._new_object_number()
        self._class(obj.class_chain)
        for encoding, values in obj.groups:
            self.group(encoding, values)
        self._tag(_TAG_END_OF_OBJECT)

    def _value(self, encoding, value):
        code = encoding[:1]
        if code in (b"c", b"C", b"B"):
            self.out += struct.pack("<b" if code == b"c" else "<B", int(value))
        elif code in (b"s", b"i", b"l", b"q", b"S", b"I", b"L", b"Q"):
            self._integer(int(value))
        elif code in (b"f", b"d"):
            self._tag(_TAG_FLOATING_POINT)
            self.out += struct.pack("<" + code.decode(), float(value))
        elif code == b"*":
            self._c_string(value)
        elif code == b"+":
            self._unshared_string(value)
        elif code == b"@":
            self._object(value)
        else:
            raise ValueError(f"Cannot write type encoding {encoding!r}")

    def group(self, encoding, values):
        self._shared_string(encoding)
        for single, value in zip(_split_encodings(encoding), values):
            self._value(single, value)

    def getvalue(self):
        return bytes(self.out)


def _to_archived_object(value):
    if isinstance(value, ArchivedObject):
        return value
    if isinstance(value, str):
        return ArchivedObject([("NSString", 1), ("NSObject", 0)], [(b"+", [value.encode("utf-8")])])
    if isinstance(value, list):
        return ArchivedObject([("NSMutableArray", 0), ("NSArray", 0), ("NSObject", 0)],
                              [(b"i", [len(value)])] + [(b"@", [element]) for element in value])
    if isinstance(value, Typed):
        code = value.type_code.encode()
        return ArchivedObject([("NSNumber", 0), ("NSValue", 0), ("NSObject", 0)],
                              [(b"*", [code]), (code, [value.value])])
    raise TypeError(f"Cannot archive {type(value).__name__}")


def archive(root):
    """typedstream bytes for a root value (like NSArchiver archivedDataWithRootObject:)"""
    writer = TypedStreamWriter()
    writer.group(b"@", [root])
    return writer.getvalue()


def unarchive(data):
    """Root value of typedstream bytes (like NSUnarchiver unarchiveObjectWithData:)"""
    return TypedStreamReader(data).read_root()


# --------------------------------------------------------------------------------------------------------
# Horos ROI objects
# --------------------------------------------------------------------------------------------------------

_NUMBER_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|nan|inf", re.I)


def _numbers(text):
    return [float(v) for v in _NUMBER_RE.findall(text or "")]


@dataclass
class HorosROI:
    """One Horos ROI, in the pixel coordinates of the image it is on.

    For ovals, (center_x, center_y) is the center and (radius_x, radius_y) are the semi-axes along the image
    columns and rows. Pixel coordinates put the center of pixel (i, j) at (i, j).
    """
    image_index: int  # position of the image in the Horos viewer (see horos_image_order)
    roi_type: int
    name: str = ""
    comments: str = ""
    center_x: float = 0.0
    center_y: float = 0.0
    radius_x: float = 0.0
    radius_y: float = 0.0
    pixel_spacing_x: float = 0.0  # mm, along columns (DICOM PixelSpacing[1])
    pixel_spacing_y: float = 0.0  # mm, along rows (DICOM PixelSpacing[0])
    image_origin: tuple = (0.0, 0.0)  # ImagePositionPatient projected on the row/column directions (mm)
    color: tuple = (65535, 0, 0)  # 16-bit RGB
    movie_index: int = 0

    @property
    def type_name(self):
        return ROI_TYPE_NAMES.get(self.roi_type, f"type {self.roi_type}")

    @property
    def tool_tag(self):
        """(scheme, segment) recorded by this tool in the comments, or None"""
        match = _COMMENT_RE.search(self.comments or "")
        return (match.group(1), int(match.group(2))) if match else None


def tool_comment(scheme, segment):
    return f"{COMMENT_PREFIX} {scheme} #{segment}"


def _float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _roi_from_object(obj, image_index, movie_index):
    """HorosROI from a decoded ROI object (fields in the order of ROI encodeWithCoder)"""
    values = [group_values[0] if group_values else None for _, group_values in obj.groups]
    if len(values) < 14:
        raise HorosFileError("ROI object has too few fields")
    rect = _numbers(values[1])
    origin = _numbers(values[13])
    roi = HorosROI(image_index=image_index, movie_index=movie_index,
                   roi_type=int(_float(values[2], -1)),
                   name=values[10] if isinstance(values[10], str) else "",
                   comments=values[11] if isinstance(values[11], str) else "",
                   pixel_spacing_x=_float(values[12]),
                   image_origin=tuple(origin[:2]) if len(origin) >= 2 else (0.0, 0.0),
                   color=tuple(int(_float(v)) for v in values[7:10]))
    # Version 1 files have no separate row spacing
    roi.pixel_spacing_y = _float(values[14]) if obj.class_version >= 2 and len(values) > 14 else roi.pixel_spacing_x
    if len(rect) >= 4:
        roi.center_x, roi.center_y = rect[0], rect[1]
        roi.radius_x, roi.radius_y = abs(rect[2]), abs(rect[3])
    return roi


def read_rois_series(path_or_bytes):
    """Read a Horos '.rois_series' file.

    Returns (image_counts, rois): the number of images per movie, and a HorosROI for every ROI in the file
    (all types; only ovals carry a usable shape).
    """
    if isinstance(path_or_bytes, (bytes, bytearray)):
        data = bytes(path_or_bytes)
    else:
        with open(path_or_bytes, "rb") as f:
            data = f.read()
    try:
        movies = unarchive(data)
    except (struct.error, RecursionError) as e:
        raise HorosFileError(f"Corrupt Horos ROI file: {e}") from e

    if not isinstance(movies, list) or not all(isinstance(images, list) for images in movies):
        raise HorosFileError("Unexpected contents (not a list of per-image ROI lists)")

    image_counts, rois = [], []
    for movie_index, images in enumerate(movies):
        image_counts.append(len(images))
        for image_index, image_rois in enumerate(images):
            for obj in image_rois or []:
                if isinstance(obj, ArchivedObject) and obj.class_name == "ROI":
                    rois.append(_roi_from_object(obj, image_index, movie_index))
    return image_counts, rois


def _roi_object(roi):
    """ROI object with the fields Horos's ROI encodeWithCoder writes (version 11), for an oval"""
    f = lambda value: Typed("f", value)
    boolean = lambda value: Typed("c", int(bool(value)))
    fields = [
        [],  # points (unused for ovals)
        f"{{{{{roi.center_x!r}, {roi.center_y!r}}}, {{{roi.radius_x!r}, {roi.radius_y!r}}}}}",  # NSStringFromRect
        f(float(roi.roi_type)),
        f(0.0),  # needQuartz
        f(2.0),  # thickness
        f(0.0),  # fill
        f(1.0),  # opacity
        f(float(roi.color[0])), f(float(roi.color[1])), f(float(roi.color[2])),
        roi.name,
        roi.comments,
        f(roi.pixel_spacing_x),
        f"{{{roi.image_origin[0]!r}, {roi.image_origin[1]!r}}}",  # NSStringFromPoint
        f(roi.pixel_spacing_y),
        [],  # zPositions
        f(0.0), f(0.0),  # text box offset
        Typed("i", 0), boolean(False),  # calcium threshold / scoring display
        Typed("d", 0.0),  # groupID
        None, None, None, None, None,  # text box lines (Horos regenerates them)
        boolean(False), boolean(False), None, boolean(True),  # layer opacity, colorize, color; display text
        boolean(False),  # canResizeLayer
        boolean(True), boolean(False),  # selectable, locked
        boolean(False),  # isAliased
        boolean(False), boolean(False),  # isSpline, hasIsSpline
    ]
    return ArchivedObject([("ROI", ROI_CLASS_VERSION), ("NSObject", 0)], [(b"@", [value]) for value in fields])


def write_rois_series(path, image_count, rois):
    """Write ovals to a Horos '.rois_series' file with one movie of image_count images.

    Each roi's image_index must be its image's position in the Horos viewer (see horos_image_order).
    """
    images = [[] for _ in range(image_count)]
    for roi in rois:
        if roi.roi_type != ROI_TYPE_OVAL:
            raise ValueError("Only oval ROIs can be written")
        images[roi.image_index].append(_roi_object(roi))
    data = archive([images])
    with open(path, "wb") as f:
        f.write(data)


def horos_image_order(datasets):
    """Indices of datasets in Horos's default viewer order: InstanceNumber, then SliceLocation.

    (Horos's 'sortSeriesBySliceLocation' preference or a flipped series changes this order; ROIs would then
    land on mirrored slices.)
    """
    def number(ds, name):
        try:
            return float(getattr(ds, name, 0) or 0)
        except (TypeError, ValueError):
            return 0.0
    return sorted(range(len(datasets)),
                  key=lambda i: (number(datasets[i], "InstanceNumber"), number(datasets[i], "SliceLocation")))
