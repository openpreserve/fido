import os
import zipfile
from html import escape
from io import BytesIO, StringIO

import pytest
from defusedxml import ElementTree as ET

from fido.fido import Fido
from fido.package import OlePackage, Package, ZipPackage

TEST_DATA_BAD_PACKAGES = os.path.normpath(
    os.path.join(__file__, "..", "test_data/hard_packages")
)


# None of these files should be identified as packages?
@pytest.mark.parametrize(
    "filename", ["bad.zip", "worse.zip", "unicode.zip", "foo.zip", "foo.tar"]
)
def test_bad_zip(filename):
    p = ZipPackage(os.path.join(TEST_DATA_BAD_PACKAGES, filename), {})
    r = p.detect_formats()
    assert isinstance(r, list) and len(r) == 0


def test_zip_detect_formats_positive_match(tmp_path):
    zip_path = tmp_path / "sample.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("content/file.bin", b"abcdef")

    signatures = {
        "content/file.bin": {
            "fmt/1": [{"signature": b"abc"}],
            "fmt/2": [{"signature": b"xyz"}],
        }
    }
    package = ZipPackage(str(zip_path), signatures)

    assert package.detect_formats() == ["fmt/1"]


def test_zip_detect_formats_missing_path(tmp_path):
    zip_path = tmp_path / "sample.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("other/file.bin", b"abcdef")

    signatures = {
        "content/file.bin": {
            "fmt/1": [{"signature": b"abc"}],
        }
    }
    package = ZipPackage(str(zip_path), signatures)

    assert package.detect_formats() == []


def test_package_process_matches_all_matching_signatures():
    package = Package()
    signatures = [{"signature": b"abc"}, {"signature": b"def"}, {"signature": b"xxx"}]

    matches = package._process_matches(b"abcdef", "fmt/1", signatures)

    assert matches == ["fmt/1", "fmt/1"]


def test_package_process_puid_map_aggregates_results():
    package = Package()
    puid_map = {
        "fmt/1": [{"signature": b"abc"}],
        "fmt/2": [{"signature": b"def"}],
    }

    matches = package._process_puid_map(b"abcdef", puid_map)

    assert matches == ["fmt/1", "fmt/2"]


def test_ole_detect_formats_positive(monkeypatch):
    class DummyOle:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def listdir(self):
            return [["Root", "Object"]]

        def openstream(self, _filepath):
            return BytesIO(b"abcdef")

    monkeypatch.setattr("fido.package.olefile.OleFileIO", lambda _ole: DummyOle())

    signatures = {"Root/Object": {"fmt/1": [{"signature": b"abc"}], "fmt/2": [{"signature": b"xyz"}]}}
    package = OlePackage("dummy.ole", signatures)

    assert package.detect_formats() == ["fmt/1"]


def test_ole_detect_formats_handles_ioerror(monkeypatch):
    monkeypatch.setattr("fido.package.olefile.OleFileIO", lambda _ole: (_ for _ in ()).throw(IOError("boom")))

    package = OlePackage("dummy.ole", {})

    assert package.detect_formats() == []


def _container_signatures(*sequences):
    """Build a container signature document with one OLE2 signature per sequence."""
    signatures = mappings = ""
    for number, sequence in enumerate(sequences, 1):
        signatures += (
            f'<ContainerSignature Id="{number}" ContainerType="OLE2"><Files><File><Path>Header</Path>'
            "<BinarySignatures><InternalSignatureCollection><InternalSignature><ByteSequence><SubSequence>"
            f"<Sequence>{escape(sequence)}</Sequence>"
            "</SubSequence></ByteSequence></InternalSignature></InternalSignatureCollection></BinarySignatures>"
            "</File></Files></ContainerSignature>"
        )
        mappings += f'<FileFormatMapping signatureId="{number}" Puid="fmt/{number}"/>'
    return ET.parse(
        StringIO(
            "<ContainerSignatureMapping>"
            f"<ContainerSignatures>{signatures}</ContainerSignatures>"
            f"<FileFormatMappings>{mappings}</FileFormatMappings>"
            "</ContainerSignatureMapping>"
        )
    )


def test_uncompilable_container_signature_is_skipped_and_reported_once(capsys):
    fido = Fido(quiet=True, format_files=[])
    document = _container_signatures("'ab' (00|01) 'cd'", "'abc'")

    for _ in range(2):
        signatures = fido.extract_signatures(document, signature_type="OLE2")
        assert Package()._process_puid_map(b"abcdef", signatures["Header"]) == ["fmt/2"]

    errors = capsys.readouterr().err.splitlines()
    assert len(errors) == 1
    assert errors[0].startswith("FIDO: Skipping container signature 1 for fmt/1: ")


# Shipped container signatures whose sequences the converter does not support yet.
UNSUPPORTED_SHIPPED_SIGNATURES = {"3120"}  # fmt/125, see issue 278


def test_only_known_shipped_container_signatures_are_skipped():
    fido = Fido(quiet=True)
    document = ET.parse(os.path.join(fido.conf_dir, fido.containersignature_file))

    for signature_type in ("ZIP", "OLE2"):
        # Signatures without a byte sequence only check that a path exists, and are not extracted.
        expected = {
            element.attrib["Id"]
            for element in document.getroot().iter("ContainerSignature")
            if element.attrib["ContainerType"] == signature_type
            and element.find("Files/File/BinarySignatures") is not None
        }
        extracted = {
            signature["id"]
            for puid_map in fido.extract_signatures(document, signature_type=signature_type).values()
            for signatures in puid_map.values()
            for signature in signatures
        }
        assert expected
        assert extracted == expected - UNSUPPORTED_SHIPPED_SIGNATURES
    assert fido.skipped_container_signatures == UNSUPPORTED_SHIPPED_SIGNATURES
