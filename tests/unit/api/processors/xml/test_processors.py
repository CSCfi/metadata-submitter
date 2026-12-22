import uuid
from io import BytesIO
from pathlib import Path

import pytest

from metadata_backend.api.processors.exceptions import InvalidDocumentException
from metadata_backend.api.processors.models import ObjectIdentifier
from metadata_backend.api.processors.xml.bigpicture import BP_IMAGE_OBJECT_TYPE, BP_IMAGE_PATH, BP_IMAGE_SCHEMA
from metadata_backend.api.processors.xml.processors import XmlObjectProcessor
from metadata_backend.api.services.submission.bigpicture import BigpictureObjectSubmissionService
from tests.utils import bp_objects


def test_parse_xml_with_string():
    xml = "<root><a>1</a></root>"
    tree = XmlObjectProcessor.parse_xml(xml)
    assert tree.getroot().tag == "root"
    assert tree.getroot()[0].text == "1"


def test_parse_xml_with_bytes():
    xml = b"<root><a>1</a></root>"
    tree = XmlObjectProcessor.parse_xml(xml)
    assert tree.getroot().tag == "root"
    assert tree.getroot()[0].text == "1"


def test_parse_xml_with_file_path(tmp_path: Path):
    xml_file = tmp_path / "test.xml"
    xml_file.write_text("<root><a>1</a></root>", encoding="utf-8")

    tree = XmlObjectProcessor.parse_xml(xml_file)
    assert tree.getroot().tag == "root"
    assert tree.getroot()[0].text == "1"


def test_parse_xml_with_io_bytes():
    xml_io = BytesIO(b"<root><a>1</a></root>")
    tree = XmlObjectProcessor.parse_xml(xml_io)
    assert tree.getroot().tag == "root"
    assert tree.getroot()[0].text == "1"


# European letters, punctuation and symbols in windows-1252.
WINDOWS_1252_TEXT = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZÅÄÖŠŽabcdefghijklmnopqrstuvwxyzåäöšž"
    "ÀÁÂÃÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕØÙÚÛÜÝÞŸŒàáâãæçèéêëìíîïðñòóôõøùúûüýþÿßœ"
    "‘’“”–—…«»¿¡€£©®™°±×µ§½"
)
# European letters, punctuation and symbols in UTF-8, including letters that windows-1252 does not have.
UTF_8_TEXT = WINDOWS_1252_TEXT + "ẞĂĄĆČĎĐĘĚĞİĹĽŁŃŇŐŔŘŚŞȘŤȚŮŰŹŻăąćčďđęěğıĺľłńňőŕřśşșťțůűźż"
# European letters, punctuation and symbols in ISO-8859-1.
ISO_8859_1_TEXT = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZÅÄÖabcdefghijklmnopqrstuvwxyzåäö"
    "ÀÁÂÃÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕØÙÚÛÜÝÞàáâãæçèéêëìíîïðñòóôõøùúûüýþÿß"
    "«»¿¡£©®°±×µ§½"
)
# Not UTF-8, the default, so reading the text correctly shows that the declaration was followed.
FOLLOWED_DECLARED_ENCODING = "windows-1252"
# Encodings declared by XML that is already decoded into text, and so ignored.
IGNORED_DECLARED_ENCODINGS = ["UTF-8", "ISO-8859-1", "windows-1252", "UTF-16"]
# A Hangul syllable whose UTF-16BE bytes, C3 A4, are "ä" in UTF-8.
UTF_16BE_TEXT_ALSO_VALID_UTF_8 = "\uc3a4"


def _xml_document(text: str, declared_encoding: str | None = None) -> str:
    """An XML document with the text, declaring the encoding if one is given."""
    declaration = f'<?xml version="1.0" encoding="{declared_encoding}"?>' if declared_encoding else ""
    return f"{declaration}<root><a>{text}</a></root>"


@pytest.mark.parametrize("input_type", ["bytes", "path", "io"])
def test_parse_xml_reads_declared_encoding(tmp_path: Path, input_type):
    """Test that XML bytes, files and open files are read in the encoding the XML declares."""

    xml = _xml_document(WINDOWS_1252_TEXT, FOLLOWED_DECLARED_ENCODING).encode(FOLLOWED_DECLARED_ENCODING)
    if input_type == "bytes":
        source: bytes | Path | BytesIO = xml
    elif input_type == "path":
        source = tmp_path / "test.xml"
        source.write_bytes(xml)
    else:
        source = BytesIO(xml)

    assert XmlObjectProcessor.parse_xml(source).getroot()[0].text == WINDOWS_1252_TEXT


@pytest.mark.parametrize("ignored_encoding", IGNORED_DECLARED_ENCODINGS)
def test_parse_xml_ignores_declaration_of_text(ignored_encoding):
    """
    Test that XML passed as a Python string is read as the characters it is, whatever encoding it declares.

    A string is already decoded, so its declaration no longer describes it. Following the declaration would read the
    string's UTF-8 bytes in that encoding and corrupt them, for example "ä" as "Ã¤".
    """

    xml = _xml_document(WINDOWS_1252_TEXT, ignored_encoding)
    assert XmlObjectProcessor.parse_xml(xml).getroot()[0].text == WINDOWS_1252_TEXT


@pytest.mark.parametrize(
    ("encoding", "declared_encoding", "text"),
    [
        ("UTF-8", "UTF-8", UTF_8_TEXT),
        ("ISO-8859-1", "ISO-8859-1", ISO_8859_1_TEXT),
        ("windows-1252", "windows-1252", WINDOWS_1252_TEXT),
        ("UTF-16", "UTF-16", UTF_8_TEXT),
        # Big-endian UTF-16 without a byte order mark.
        ("UTF-16BE", "UTF-16", UTF_8_TEXT),
        # An encoding that the XML parser knows but Python does not. Python's KOI8-R encodes this text the same way.
        ("KOI8-R", "KOI8-RU", "Привет"),
        # A multi-byte encoding whose bytes, D0 A1, are also valid UTF-8, for the Cyrillic "С".
        ("GBK", "GBK", "小"),
        # Without a declaration. Python's "UTF-16" and "utf-8-sig" write a byte order mark.
        ("UTF-8", None, UTF_8_TEXT),
        ("utf-8-sig", None, UTF_8_TEXT),
        ("UTF-16", None, UTF_8_TEXT),
        # UTF-8 that wrongly declares another encoding.
        ("UTF-8", "ISO-8859-1", UTF_8_TEXT),
        ("UTF-8", "windows-1252", UTF_8_TEXT),
        ("UTF-8", "ISO-8859-2", UTF_8_TEXT),
        ("UTF-8", "US-ASCII", UTF_8_TEXT),
        # Names that the XML parser knows but Python does not.
        ("UTF-8", "ISO-LATIN-1", UTF_8_TEXT),
        ("UTF-8", "MS-ANSI", UTF_8_TEXT),
    ],
)
def test_parse_xml_reads_encoding(encoding, declared_encoding, text):
    """Test that XML bytes are read correctly in each encoding, and that elements keep their line numbers."""

    xml = _xml_document(text, declared_encoding).replace("<root>", "<!-- a\ncomment -->\n<root>\n\n")
    element = XmlObjectProcessor.parse_xml(xml.encode(encoding)).getroot()[0]
    assert element.text == text
    assert element.sourceline == 5


def test_parse_xml_reads_encoding_in_single_quotes():
    """Test that a declaration in single quotes, which XML also allows, is recognised."""

    xml = _xml_document(UTF_8_TEXT, "ISO-8859-1").replace('"', "'")
    assert XmlObjectProcessor.parse_xml(xml.encode("utf-8")).getroot()[0].text == UTF_8_TEXT


@pytest.mark.parametrize("declared_encoding", ["unknown", "a\0b"])
def test_parse_xml_refuses_invalid_declared_encoding(declared_encoding):
    """Test that XML that declares an unknown encoding, or a name with a null character, is refused."""

    with pytest.raises(InvalidDocumentException):
        XmlObjectProcessor.parse_xml(_xml_document(UTF_8_TEXT, declared_encoding).encode("utf-8"))


def test_parse_xml_refuses_non_utf8_without_declaration():
    """Test that XML that is not UTF-8 and declares no encoding is refused, rather than read by a guess."""

    with pytest.raises(InvalidDocumentException):
        XmlObjectProcessor.parse_xml(_xml_document(ISO_8859_1_TEXT).encode("latin-1"))


def test_parse_xml_reads_utf16_that_is_also_valid_utf8():
    """
    Test that UTF-16 XML whose bytes are also valid UTF-8 is read as UTF-16.

    Only XML that declares a single-byte encoding is checked for being UTF-8, and UTF-16 never matches that check.
    """

    xml = _xml_document(UTF_16BE_TEXT_ALSO_VALID_UTF_8, "UTF-16BE").encode("utf-16-be")
    assert XmlObjectProcessor.parse_xml(xml).getroot()[0].text == UTF_16BE_TEXT_ALSO_VALID_UTF_8


def test_write_xml_omits_declaration():
    """Test that XML is written, and so stored, without the declaration it was submitted with."""

    xml = _xml_document(ISO_8859_1_TEXT, "ISO-8859-1").encode("latin-1")
    written = XmlObjectProcessor.write_xml(XmlObjectProcessor.parse_xml(xml))
    assert written.startswith("<root>")
    assert ISO_8859_1_TEXT in written


async def test_object_name():
    """Test object name functionality."""
    objects, _ = bp_objects(is_update=False, is_fix=False)
    docs_processor, _, _ = BigpictureObjectSubmissionService._create_processor(objects)

    schema_type = BP_IMAGE_SCHEMA
    object_type = BP_IMAGE_OBJECT_TYPE
    root_path = BP_IMAGE_PATH

    # Check original image names.
    obj_processor = docs_processor.get_object_processor(schema_type=schema_type, root_path=root_path, name="1")
    assert obj_processor.get_xml_object_identifier().name == "1"
    obj_processor = docs_processor.get_object_processor(schema_type=schema_type, root_path=root_path, name="2")
    assert obj_processor.get_xml_object_identifier().name == "2"
    with pytest.raises(ValueError, match=f"Unknown '{schema_type}' path '{root_path}' name '3'."):
        docs_processor.get_object_processor(schema_type=schema_type, root_path=root_path, name="3")

    # Check if image names exist.
    identifier1 = ObjectIdentifier(schema_type=schema_type, object_type=object_type, root_path=root_path, name="1")
    identifier2 = ObjectIdentifier(schema_type=schema_type, object_type=object_type, root_path=root_path, name="2")
    unknown_identifier = ObjectIdentifier(
        schema_type=schema_type, object_type=object_type, root_path=root_path, name="3"
    )

    assert docs_processor.is_object_name(identifier1)
    assert docs_processor.is_object_name(identifier2)
    assert not docs_processor.is_object_name(unknown_identifier)

    # Update image names.
    identifier1.new_name = str(uuid.uuid4())
    identifier2.new_name = str(uuid.uuid4())
    docs_processor.set_object_name(identifier1)
    docs_processor.set_object_name(identifier2)

    # Check updated image names.
    obj_processor = docs_processor.get_object_processor(
        schema_type=schema_type, root_path=root_path, name=identifier1.new_name
    )
    assert obj_processor.get_xml_object_identifier().name == identifier1.new_name
    obj_processor = docs_processor.get_object_processor(
        schema_type=schema_type, root_path=root_path, name=identifier2.new_name
    )
    assert obj_processor.get_xml_object_identifier().name == identifier2.new_name

    # Check if updated image names exist.
    identifier1.name = identifier1.new_name
    identifier2.name = identifier1.new_name
    assert docs_processor.is_object_name(identifier1)
    assert docs_processor.is_object_name(identifier2)
