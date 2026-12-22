"Submission documents for unit, integration and performance tests."

import io
import json
import os
import re
import uuid
from base64 import b64decode, b64encode
from pathlib import Path
from typing import Any, Callable

from crypt4gh.keys.c4gh import generate

from metadata_backend.api.json import to_json
from metadata_backend.api.models.submission import Submission
from metadata_backend.api.processors.models import ObjectIdentifier
from metadata_backend.api.processors.xml.bigpicture import (
    BP_ANNOTATION_OBJECT_TYPE,
    BP_ANNOTATION_PATH,
    BP_ANNOTATION_SCHEMA,
    BP_ANNOTATION_TASK_OBJECT_TYPE,
    BP_ANNOTATION_TASK_PATH,
    BP_ANNOTATION_TASK_SCHEMA,
    BP_ANNOTATOR_OBJECT_TYPE,
    BP_ANNOTATOR_PATH,
    BP_ANNOTATOR_SCHEMA,
    BP_DATASET_OBJECT_TYPE,
    BP_DATASET_PATH,
    BP_DATASET_SCHEMA,
    BP_IMAGE_OBJECT_TYPE,
    BP_IMAGE_PATH,
    BP_IMAGE_SCHEMA,
    BP_LANDING_PAGE_OBJECT_TYPE,
    BP_LANDING_PAGE_PATH,
    BP_LANDING_PAGE_SCHEMA,
    BP_OBSERVATION_OBJECT_TYPE,
    BP_OBSERVATION_PATH,
    BP_OBSERVATION_SCHEMA,
    BP_OBSERVER_OBJECT_TYPE,
    BP_OBSERVER_PATH,
    BP_OBSERVER_SCHEMA,
    BP_ONTOLOGY_OBJECT_TYPE,
    BP_ONTOLOGY_PATH,
    BP_ONTOLOGY_SCHEMA,
    BP_ORGANISATION_OBJECT_TYPE,
    BP_ORGANISATION_PATH,
    BP_ORGANISATION_SCHEMA,
    BP_POLICY_OBJECT_TYPE,
    BP_POLICY_PATH,
    BP_POLICY_SCHEMA,
    BP_REMS_OBJECT_TYPE,
    BP_REMS_PATH,
    BP_REMS_SCHEMA,
    BP_SAMPLE_BIOLOGICAL_BEING_OBJECT_TYPE,
    BP_SAMPLE_BIOLOGICAL_BEING_PATH,
    BP_SAMPLE_BLOCK_OBJECT_TYPE,
    BP_SAMPLE_BLOCK_PATH,
    BP_SAMPLE_CASE_OBJECT_TYPE,
    BP_SAMPLE_CASE_PATH,
    BP_SAMPLE_SCHEMA,
    BP_SAMPLE_SLIDE_OBJECT_TYPE,
    BP_SAMPLE_SLIDE_PATH,
    BP_SAMPLE_SPECIMEN_OBJECT_TYPE,
    BP_SAMPLE_SPECIMEN_PATH,
    BP_STAINING_OBJECT_TYPE,
    BP_STAINING_PATH,
    BP_STAINING_SCHEMA,
    BigpictureVersion,
)
from metadata_backend.api.processors.xml.processors import XmlDocumentsProcessor
from metadata_backend.api.services.submission.bigpicture import BigpictureObjectSubmissionService
from metadata_backend.api.services.submission.submission import ObjectSubmission

DATACITE_XML = "datacite.xml"

TEST_FILES_ROOT = Path(__file__).parent / "test_files"

SD_SUBMISSION_DIR = TEST_FILES_ROOT / "submission"
SD_SUBMISSION = TEST_FILES_ROOT / "submission" / "submission.json"

BP_SUBMISSION_2_DIR = TEST_FILES_ROOT / "xml" / "bigpicture" / "2.0"
BP_SUBMISSION_3_DIR = TEST_FILES_ROOT / "xml" / "bigpicture" / "3.0"
BP_UPDATE_2_DIR = BP_SUBMISSION_2_DIR / "update"
BP_UPDATE_3_DIR = BP_SUBMISSION_3_DIR / "update"
BP_FIX_2_DIR = BP_SUBMISSION_2_DIR / "fix"
BP_FIX_3_DIR = BP_SUBMISSION_3_DIR / "fix"

BP_IMAGE_1_FILE = "IMAGES/IMAGE_1/test.dcm"
BP_IMAGE_2_FILE = "IMAGES/IMAGE_2/test2.dcm"
BP_ANNOTATION_1_FILE = "ANNOTATIONS/test.geojson"
BP_ANNOTATION_2_FILE = "ANNOTATIONS/test2.geojson"
BP_ANNOTATION_TASK_FILE = "ANNOTATION_TASKS/task.pdf"
BP_ONTOLOGY_FILE = "ONTOLOGIES/ontology.json"

TEST_KEYS_DIR = TEST_FILES_ROOT / "keys"

BigpictureObjectNames = dict[str, dict[str, dict[str, str]]]


# The type of dataset in the policy XML test files, and the value that makes it non-clinical.
_BP_CLINICAL_POLICY = "Clinical / Anonymized"
_BP_NON_CLINICAL_POLICY = "Non-Clinical / Obscured"


def bp_objects(
    is_update: bool,
    is_fix: bool = False,
    version: BigpictureVersion = BigpictureVersion.V2_0,
    *,
    is_datacite: bool = False,
    is_clinical: bool = True,
) -> tuple[list[ObjectSubmission], dict[str, Path]]:
    """Get BP XML test files.

    :param is_update: If true then updated XML files are used.
    :param is_fix: If true then fixable XML files are used.
    :param version: The Bigpicture metadata version of the XML files.
    :param is_datacite: If true then the ObjectSubmission list includes the Datacite XML file.
    :param is_clinical: If false then the policy is changed from clinical to non-clinical.
    :return: ObjectSubmission list, and list of file names and paths.
    """

    submission_dir, update_dir, fix_dir = {
        BigpictureVersion.V2_0: (BP_SUBMISSION_2_DIR, BP_UPDATE_2_DIR, BP_FIX_2_DIR),
        BigpictureVersion.V3_0: (BP_SUBMISSION_3_DIR, BP_UPDATE_3_DIR, BP_FIX_3_DIR),
    }[version]

    def xml_files(xml_dir: Path) -> dict[str, Path]:
        xml_files_ = {p.name: p for p in xml_dir.glob("*") if p.is_file()}
        assert xml_files_, f"No XML files in {xml_dir}"
        return xml_files_

    files = xml_files(submission_dir)
    if is_update:
        # Use update files.
        files.update(xml_files(update_dir))
    if is_fix:
        # Use fixable files.
        files.update(xml_files(fix_dir))

    # The Datacite XML is included only if requested.
    objects: list[ObjectSubmission] = []
    for name, file in files.items():
        if is_datacite or name != DATACITE_XML:
            document = file.read_text(encoding="utf-8")
            if not is_clinical and name == "policy.xml":
                assert _BP_CLINICAL_POLICY in document, f"Expected '{_BP_CLINICAL_POLICY}' in {file}"
                document = document.replace(_BP_CLINICAL_POLICY, _BP_NON_CLINICAL_POLICY)
            objects.append(ObjectSubmission(filename=file.name, document=document.encode()))

    return objects, files


def bp_objects_with_dataset_id(
    dataset_id: str, version: BigpictureVersion = BigpictureVersion.V2_0, *, is_datacite: bool = False
) -> list[ObjectSubmission]:
    """Get BP XML test files with the dataset accession.

    :param dataset_id: The dataset accession.
    :param version: The Bigpicture metadata version of the XML files.
    :param is_datacite: If true then the Datacite XML file is included.
    :return: ObjectSubmission list.
    """
    objects, _ = bp_objects(is_update=False, version=version, is_datacite=is_datacite)
    return [
        ObjectSubmission(
            filename=o.filename,
            document=o.document.replace(
                b'<DATASET alias="1">', f'<DATASET alias="1" accession="{dataset_id}">'.encode()
            ),
        )
        if o.filename == "dataset.xml"
        else o
        for o in objects
    ]


def bp_objects_without_landing_page(objects: list[ObjectSubmission]) -> list[ObjectSubmission]:
    """Remove the landing page XML, and the dataset's reference to it (version 3.0), from BP XML test files.

    :param objects: The BP XML test files.
    :return: ObjectSubmission list without the landing page.
    """
    return [
        ObjectSubmission(
            filename=o.filename,
            document=re.sub(rb"\s*<LANDING_PAGE_REF [^>]*/>", b"", o.document)
            if o.filename == "dataset.xml"
            else o.document,
        )
        for o in objects
        if o.filename != "landing_page.xml"
    ]


def _bp_submission_documents(
    *,
    object_names: BigpictureObjectNames | None = None,
    is_update: bool = False,
    is_fix: bool = False,
    is_datacite: bool = False,
    is_landing_page: bool = True,
    is_clinical: bool = True,
    processor_callback: Callable[[XmlDocumentsProcessor], None] | None = None,
    version: BigpictureVersion = BigpictureVersion.V2_0,
) -> tuple[BigpictureObjectNames, dict[str, io.BytesIO]]:
    """Read BP XML test files, assign unique object names while preserving provided object names.

    The original object names in the XML files are suffixed with an underscore and a generated
    UUID4 when assigning new object names.

    :param object_names: Use the provided object names instead of generating a new ones
    :param is_update: If true then updated XML files are used.
    :param is_fix: If true then fixable XML files are used.
    :param is_datacite: If true then returns the Datacite XML file.
    :param is_landing_page: If false then leaves out the landing page XML file, and the dataset's reference to it.
    :param is_clinical: If false then the policy is changed from clinical to non-clinical.
    :param version: The Bigpicture metadata version of the XML files.
    :return: object_names, and dictionary of file names and IO bytes.
    """

    objects, files = bp_objects(is_update, is_fix, version, is_clinical=is_clinical)
    if not is_landing_page:
        objects = bp_objects_without_landing_page(objects)
    processor, _, _ = BigpictureObjectSubmissionService._create_processor(objects)

    new_object_names: BigpictureObjectNames = {}

    def unique_object_name(_name: str) -> str:
        """Extract digits at the start of _id (before optional '_'), append '_' + value, and return the result."""
        match = re.match(r"^(\d+)", _name)
        if match:
            return f"{match.group(1)}_{uuid.uuid4()}"
        else:
            raise ValueError(f"Invalid id format: {_name}")

    def change_object_name(_schema_type: str, _object_type: str, _root_path: str, _original_object_name: str):
        keep_object_name = None
        if object_names is not None:
            if _schema_type in object_names:
                if _object_type in object_names[_schema_type]:
                    if _original_object_name in object_names[_schema_type][_object_type]:
                        keep_object_name = object_names[_schema_type][_object_type][_original_object_name]
        if keep_object_name is None:
            # Create a new unique object name,
            new_object_name = unique_object_name(_original_object_name)
        else:
            # Keep using a previously created unique object name.
            new_object_name = keep_object_name
        new_object_names.setdefault(_schema_type, {}).setdefault(_object_type, {})[_original_object_name] = (
            new_object_name
        )
        identifier = ObjectIdentifier(
            schema_type=_schema_type,
            object_type=_object_type,
            root_path=_root_path,
            name=_original_object_name,
            new_name=new_object_name,
        )
        if processor.is_object_name(identifier):
            processor.set_object_name(identifier)

    # Change object names.
    change_object_name(BP_DATASET_SCHEMA, BP_DATASET_OBJECT_TYPE, BP_DATASET_PATH, "1")
    change_object_name(BP_POLICY_SCHEMA, BP_POLICY_OBJECT_TYPE, BP_POLICY_PATH, "1")
    change_object_name(BP_IMAGE_SCHEMA, BP_IMAGE_OBJECT_TYPE, BP_IMAGE_PATH, "1")
    change_object_name(BP_IMAGE_SCHEMA, BP_IMAGE_OBJECT_TYPE, BP_IMAGE_PATH, "2")  # not in update
    change_object_name(BP_IMAGE_SCHEMA, BP_IMAGE_OBJECT_TYPE, BP_IMAGE_PATH, "3")  # in update
    change_object_name(BP_ANNOTATION_SCHEMA, BP_ANNOTATION_OBJECT_TYPE, BP_ANNOTATION_PATH, "1")
    change_object_name(BP_OBSERVATION_SCHEMA, BP_OBSERVATION_OBJECT_TYPE, BP_OBSERVATION_PATH, "1")
    change_object_name(BP_OBSERVER_SCHEMA, BP_OBSERVER_OBJECT_TYPE, BP_OBSERVER_PATH, "1")
    change_object_name(BP_SAMPLE_SCHEMA, BP_SAMPLE_BIOLOGICAL_BEING_OBJECT_TYPE, BP_SAMPLE_BIOLOGICAL_BEING_PATH, "1")
    change_object_name(BP_SAMPLE_SCHEMA, BP_SAMPLE_SLIDE_OBJECT_TYPE, BP_SAMPLE_SLIDE_PATH, "1")
    change_object_name(BP_SAMPLE_SCHEMA, BP_SAMPLE_SPECIMEN_OBJECT_TYPE, BP_SAMPLE_SPECIMEN_PATH, "1")
    change_object_name(BP_SAMPLE_SCHEMA, BP_SAMPLE_BLOCK_OBJECT_TYPE, BP_SAMPLE_BLOCK_PATH, "1")
    change_object_name(BP_SAMPLE_SCHEMA, BP_SAMPLE_CASE_OBJECT_TYPE, BP_SAMPLE_CASE_PATH, "1")
    change_object_name(BP_STAINING_SCHEMA, BP_STAINING_OBJECT_TYPE, BP_STAINING_PATH, "1")
    change_object_name(BP_LANDING_PAGE_SCHEMA, BP_LANDING_PAGE_OBJECT_TYPE, BP_LANDING_PAGE_PATH, "1")
    change_object_name(BP_REMS_SCHEMA, BP_REMS_OBJECT_TYPE, BP_REMS_PATH, "1")
    change_object_name(BP_ORGANISATION_SCHEMA, BP_ORGANISATION_OBJECT_TYPE, BP_ORGANISATION_PATH, "1")

    if version == BigpictureVersion.V3_0:
        # The second annotation, whose parent is the first one.
        change_object_name(BP_ANNOTATION_SCHEMA, BP_ANNOTATION_OBJECT_TYPE, BP_ANNOTATION_PATH, "2")
        # The objects introduced in 3.0.
        change_object_name(BP_ANNOTATOR_SCHEMA, BP_ANNOTATOR_OBJECT_TYPE, BP_ANNOTATOR_PATH, "1")
        change_object_name(BP_ONTOLOGY_SCHEMA, BP_ONTOLOGY_OBJECT_TYPE, BP_ONTOLOGY_PATH, "1")
        change_object_name(BP_ANNOTATION_TASK_SCHEMA, BP_ANNOTATION_TASK_OBJECT_TYPE, BP_ANNOTATION_TASK_PATH, "1")

    # Call processor callback to make any other changes to the XML files.
    if processor_callback is not None:
        processor_callback(processor)

        # Keep image file directory names aligned with renamed image aliases.
    for image_processor in processor.get_xml_object_processors(BP_IMAGE_SCHEMA, BP_IMAGE_PATH):
        alias = image_processor.xml.getroot().get("alias")
        if alias is None:
            continue

        for file_elem in image_processor.xml.xpath("/IMAGE/FILES/FILE"):
            filename = file_elem.get("filename")
            if not filename:
                continue

            _, sep, file_part = filename.rpartition("/")
            if not sep:
                continue

            file_elem.set("filename", f"IMAGES/IMAGE_{alias}/{file_part}")

    data = {}
    for doc_processor in processor.xml_processors:
        xml = doc_processor.xml
        xml_bytes = io.BytesIO()
        xml.write(xml_bytes, encoding="utf-8", xml_declaration=False)
        xml_bytes.seek(0)
        data[f"{doc_processor.schema_type}.xml"] = xml_bytes

    if is_datacite:
        data[DATACITE_XML] = io.BytesIO(files[DATACITE_XML].read_bytes())

    return new_object_names, data


def bp_submission_documents(
    *,
    is_datacite: bool,
    is_landing_page: bool = True,
    is_clinical: bool = True,
    is_fix: bool = False,
    object_names: BigpictureObjectNames | None = None,
    processor_callback: Callable[[XmlDocumentsProcessor], None] | None = None,
    version: BigpictureVersion = BigpictureVersion.V2_0,
) -> tuple[BigpictureObjectNames, dict[str, io.BytesIO]]:
    """Get BP XML test files for a new submission.

    Assigns unique object names, unless object_names is given, in which case matching object names
    (e.g. the dataset alias, which is used as the submission name) are reused instead of regenerated.

    :param is_datacite: If true then returns the Datacite XML file.
    :param is_landing_page: If false then leaves out the landing page XML file, and the dataset's reference to it.
    :param is_clinical: If false then the policy is changed from clinical to non-clinical.
    :param is_fix: If true then fixable XML files are used.
    :param object_names: Reuse these object names instead of generating new ones.
    :param processor_callback: Callback to make changes to the XML documents.
    :param version: The Bigpicture metadata version of the XML files.
    :return: object_names, and dictionary of file names and IO bytes.
    """

    return _bp_submission_documents(
        object_names=object_names,
        is_update=False,
        is_fix=is_fix,
        is_datacite=is_datacite,
        is_landing_page=is_landing_page,
        is_clinical=is_clinical,
        processor_callback=processor_callback,
        version=version,
    )


def bp_update_documents(
    object_names: BigpictureObjectNames,
    is_datacite: bool,
    is_fix: bool = False,
    processor_callback: Callable[[XmlDocumentsProcessor], None] | None = None,
    version: BigpictureVersion = BigpictureVersion.V2_0,
) -> tuple[BigpictureObjectNames, dict[str, io.BytesIO]]:
    """Get BP XML test files for a submission update.

    Assigns unique names for any new objects. The original object names in the
    XML files are suffixed with an underscore and a generated UUID4.

    :param object_names: The object names in the original submission.
    :param is_datacite: If true then returns the Datacite XML file.
    :param is_fix: If true then fixable XML files are used.
    :param processor_callback: Callback to make changes to the XML documents.
    :param version: The Bigpicture metadata version of the XML files.
    :return: object_names, and dictionary of file names and IO bytes.
    """

    return _bp_submission_documents(
        object_names=object_names,
        is_update=True,
        is_fix=is_fix,
        is_datacite=is_datacite,
        processor_callback=processor_callback,
        version=version,
    )


def sd_submission_document(submission: Submission | dict[str, Any] | None = None) -> dict[str, io.BytesIO]:
    """Get SD submission JSON for a new submission.

    :param submission: Use the provided submission document instead of using the test file.
    :return: dictionary of file names and IO bytes.
    """

    if submission:
        data = io.BytesIO(to_json(submission).encode("utf-8"))
        data.seek(0)
    else:
        file_path = SD_SUBMISSION_DIR / "submission.json"
        with open(file_path, "rb") as f:
            data = io.BytesIO(f.read())

    return {"submission.json": data}


def sd_submission_dict() -> dict[str, Any]:
    """Get SD submission metadata for a new submission as a dictionary.

    :return: SD submission metadata.
    """

    return json.loads(SD_SUBMISSION.read_text())


def get_test_es256_keypair() -> tuple[str, str]:
    """Get ES256 private and public test keys.

    :return: Tuple of (private_key, public_key).
    """

    private_key = b64decode((TEST_KEYS_DIR / "es256_private.txt").read_text(encoding="utf-8")).decode("utf-8")
    public_key = b64decode((TEST_KEYS_DIR / "es256_public.txt").read_text(encoding="utf-8")).decode("utf-8")
    return private_key, public_key


def generate_crypt4gh_keypair_env_values(tmp_path: Path, passphrase: str | None) -> tuple[str, str]:
    """Generate a Crypt4GH keypair and return base64-encoded PEM values for env vars."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    secret_key_path = tmp_path / "sender.sec"
    public_key_path = tmp_path / "recipient.pub"

    # crypt4gh changes process umask while generating key files; restore it even if generation fails.
    current_umask = os.umask(0)
    os.umask(current_umask)
    try:
        generate(str(secret_key_path), str(public_key_path), passphrase.encode("utf-8") if passphrase else None, None)
    finally:
        os.umask(current_umask)

    secret_key = b64encode(secret_key_path.read_bytes()).decode("utf-8")
    public_key = b64encode(public_key_path.read_bytes()).decode("utf-8")
    return secret_key, public_key
