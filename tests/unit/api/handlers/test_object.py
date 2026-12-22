"""Test API endpoints from ObjectAPIHandler."""

import copy
import io
import json
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any, BinaryIO
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.exc import IntegrityError

from metadata_backend.api.models.models import File, Files, Object, Objects
from metadata_backend.api.models.submission import Submission, SubmissionWorkflow
from metadata_backend.api.processors.xml.bigpicture import (
    BP_ANNOTATION_OBJECT_TYPE,
    BP_ANNOTATION_PATH,
    BP_ANNOTATION_SCHEMA,
    BP_ANNOTATION_TASK_OBJECT_TYPE,
    BP_ANNOTATION_TASK_SCHEMA,
    BP_ANNOTATOR_OBJECT_TYPE,
    BP_ANNOTATOR_SCHEMA,
    BP_DATASET_OBJECT_TYPE,
    BP_DATASET_PATH,
    BP_DATASET_SCHEMA,
    BP_IMAGE_OBJECT_TYPE,
    BP_IMAGE_SCHEMA,
    BP_LANDING_PAGE_OBJECT_TYPE,
    BP_LANDING_PAGE_SCHEMA,
    BP_MANDATORY_OBJECT_TYPES,
    BP_OBSERVATION_OBJECT_TYPE,
    BP_OBSERVATION_PATH,
    BP_OBSERVATION_SCHEMA,
    BP_OBSERVER_OBJECT_TYPE,
    BP_OBSERVER_SCHEMA,
    BP_ONTOLOGY_OBJECT_TYPE,
    BP_ONTOLOGY_SCHEMA,
    BP_ORGANISATION_OBJECT_TYPE,
    BP_ORGANISATION_SCHEMA,
    BP_POLICY_OBJECT_TYPE,
    BP_POLICY_SCHEMA,
    BP_REMS_OBJECT_TYPE,
    BP_REMS_SCHEMA,
    BP_SAMPLE_BIOLOGICAL_BEING_OBJECT_TYPE,
    BP_SAMPLE_BLOCK_OBJECT_TYPE,
    BP_SAMPLE_CASE_OBJECT_TYPE,
    BP_SAMPLE_OBJECT_TYPES,
    BP_SAMPLE_SCHEMA,
    BP_SAMPLE_SLIDE_OBJECT_TYPE,
    BP_SAMPLE_SPECIMEN_OBJECT_TYPE,
    BP_SINGLE_OBJECT_TYPES,
    BP_STAINING_OBJECT_TYPE,
    BP_STAINING_SCHEMA,
    BP_XML_OBJECT_CONFIG_2,
    BP_XML_OBJECT_CONFIG_3,
    BigpictureVersion,
    get_xml_object_type_schema,
)
from metadata_backend.api.processors.xml.datacite import DATACITE_OBJECT_TYPE, DATACITE_SCHEMA, read_datacite_xml
from metadata_backend.api.processors.xml.processors import (
    XmlDocumentProcessor,
    XmlDocumentsProcessor,
    XmlObjectProcessor,
    XmlProcessor,
)
from metadata_backend.api.services.accession import generate_bp_accession_prefix
from metadata_backend.api.services.submission.bigpicture import BigpictureObjectSubmissionService
from metadata_backend.conf.deployment import deployment_config
from metadata_backend.database.postgres.services.file import FileService
from tests.unit.patches.user import (
    MOCK_PROJECT_ID,
    patch_get_user_projects,
    patch_verify_user,
    patch_verify_user_project,
)
from tests.utils import (
    BP_ANNOTATION_1_FILE,
    BP_ANNOTATION_2_FILE,
    BP_ANNOTATION_TASK_FILE,
    BP_ONTOLOGY_FILE,
    bp_submission_documents,
    bp_update_documents,
    sd_submission_dict,
)

from ..processors.xml.test_datacite import assert_datacite

TEST_ROOT_DIR = Path(__file__).parent.parent.parent.parent / "test_files"
BP_SUBMISSION_DIR = TEST_ROOT_DIR / "xml" / "bigpicture" / "2.0"
DATACITE_SUBMISSION_DIR = TEST_ROOT_DIR / "xml" / "datacite" / "4.5"


def prepare_file_data_sd(_bytes: BinaryIO | dict[str, Any]) -> list[tuple[str, tuple[str, BinaryIO, str]]]:
    """Prepare multipart file data for SD submission."""
    if isinstance(_bytes, dict):
        _bytes = io.BytesIO(json.dumps(_bytes).encode("utf-8"))  # type: ignore
    return [("file", ("submission.json", _bytes, "application/json"))]


def prepare_file_data_bp(_files) -> list[tuple[str, tuple[str, BinaryIO, str]]]:
    """Prepare multipart file data for BP submission."""
    files = []
    for name, _bytes in _files.items():
        files.append((name, (name, _bytes, "application/xml")))
    return files


async def test_submission_sd_invalid_json_rejected(csc_client):
    """Test that a submission.json that is not valid JSON is a user error."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1
    project_id = MOCK_PROJECT_ID

    with patch_verify_user_project, patch_verify_user:
        response = csc_client.post(
            f"{api_prefix_v1}/submit?projectId={project_id}", files=prepare_file_data_sd(io.BytesIO(b"{"))
        )
        assert response.status_code == 400
        problem_json = response.json()
        assert problem_json["detail"] == "User error"
        assert len(problem_json["errors"]) == 1
        assert problem_json["errors"][0].startswith("The 'submission.json' document is not valid JSON")

        response = csc_client.post(
            f"{api_prefix_v1}/submit?projectId={project_id}", files=prepare_file_data_sd(sd_submission_dict())
        )
        assert response.status_code == 200
        submission_id = Submission.model_validate(response.json()).submissionId

        response = csc_client.patch(
            f"{api_prefix_v1}/submit/{submission_id}?projectId={project_id}",
            files=prepare_file_data_sd(io.BytesIO(b"{")),
        )
        assert response.status_code == 400
        problem_json = response.json()
        assert problem_json["detail"] == "User error"
        assert len(problem_json["errors"]) == 1
        assert problem_json["errors"][0].startswith("The 'submission.json' document is not valid JSON")


async def test_submission_sd(csc_client):
    """Test SD submission."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1
    project_id = MOCK_PROJECT_ID

    submission_dict = sd_submission_dict()
    submission_name = submission_dict["name"]

    file_data = prepare_file_data_sd(submission_dict)

    with patch_verify_user_project, patch_verify_user:
        # Check that submission does not exists.
        response = csc_client.head(f"{api_prefix_v1}/submit/{submission_name}?projectId={project_id}")
        assert response.status_code == 404

        # Test create submission.
        #

        response = csc_client.post(f"{api_prefix_v1}/submit?projectId={project_id}", files=file_data)
        assert response.status_code == 200
        submission = Submission.model_validate(response.json())

        # Assert submission document.
        submission_id = submission.submissionId
        assert submission.name == submission_name
        assert submission.title == "TestTitle"
        assert submission.description == "TestDescription"
        assert submission_id is not None

        # Assert rems.
        assert submission.rems.workflowId == 1
        assert submission.rems.organizationId is None  # Optional

        # Assert datacite.
        assert_datacite(submission.metadata, saved=True)

        # Test get submission document.
        response = csc_client.get(f"{api_prefix_v1}/submissions/{submission_id}")
        assert response.status_code == 200
        assert submission == Submission.model_validate(response.json())

        async def _assert_update(_data: dict[str, Any]):
            assert submission.model_dump(exclude={"lastModified", "bucket"}) == Submission.model_validate(
                _data
            ).model_dump(exclude={"lastModified", "bucket"})

        async def _assert_not_allowed(_response):
            assert _response.status_code == 400
            assert "can't be changed to" in _response.text

        # Test update of full document with changed submission title and description.
        submission.title = "UpdatedTestTitle"
        submission.description = "UpdatedTestDescription"
        submission_dict["title"] = submission.title
        submission_dict["description"] = submission.description

        file_data = prepare_file_data_sd(submission_dict)

        response = csc_client.patch(f"{api_prefix_v1}/submit/{submission_id}?projectId={project_id}", files=file_data)
        assert response.status_code == 200

        response = csc_client.get(f"{api_prefix_v1}/submissions/{submission_id}")
        assert response.status_code == 200
        await _assert_update(response.json())

        # Test update of submission title and description only.
        submission.title = "UpdatedTestTitle2"
        submission.description = "UpdatedTestDescription2"

        file_data = prepare_file_data_sd({"title": submission.title, "description": submission.description})

        response = csc_client.patch(f"{api_prefix_v1}/submit/{submission_id}?projectId={project_id}", files=file_data)
        assert response.status_code == 200

        response = csc_client.get(f"{api_prefix_v1}/submissions/{submission_id}")
        assert response.status_code == 200
        await _assert_update(response.json())

        # Test set submission bucket.

        file_data = prepare_file_data_sd({"bucket": f"bucket_{uuid.uuid4()}"})
        response = csc_client.patch(f"{api_prefix_v1}/submit/{submission_id}?projectId={project_id}", files=file_data)
        assert response.status_code == 200

        response = csc_client.get(f"{api_prefix_v1}/submissions/{submission_id}")
        assert response.status_code == 200
        await _assert_update(response.json())

        # Test update of submission bucket (not allowed).

        file_data = prepare_file_data_sd({"bucket": f"bucket_{uuid.uuid4()}"})
        response = csc_client.patch(f"{api_prefix_v1}/submit/{submission_id}?projectId={project_id}", files=file_data)
        await _assert_not_allowed(response)

        # Test update of workflow (not allowed).

        file_data = prepare_file_data_sd(
            {
                "workflow": SubmissionWorkflow.BP.value,
            }
        )
        response = csc_client.patch(f"{api_prefix_v1}/submit/{submission_id}?projectId={project_id}", files=file_data)
        await _assert_not_allowed(response)

        # Test update of project id (not allowed).
        file_data = prepare_file_data_sd({"projectId": f"project_{uuid.uuid4()}"})
        response = csc_client.patch(f"{api_prefix_v1}/submit/{submission_id}?projectId={project_id}", files=file_data)
        await _assert_not_allowed(response)


async def test_submission_bp_v2(nbis_client):
    """Test Bigpicture metadata version 2.0 submission."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1
    project_id = MOCK_PROJECT_ID
    xml_config = BP_XML_OBJECT_CONFIG_2

    for is_datacite in [True, False]:
        for is_fix in [True, False]:
            # Read XML files.
            object_names, files = bp_submission_documents(is_datacite=is_datacite, is_fix=is_fix)
            file_data = prepare_file_data_bp(files)

            # The dataset alias is used as the submission name.
            submission_name = object_names[BP_DATASET_SCHEMA][BP_DATASET_OBJECT_TYPE]["1"]

            sample_object_types = {
                BP_SAMPLE_BIOLOGICAL_BEING_OBJECT_TYPE: ["1"],
                BP_SAMPLE_SLIDE_OBJECT_TYPE: ["1"],
                BP_SAMPLE_SPECIMEN_OBJECT_TYPE: ["1"],
                BP_SAMPLE_BLOCK_OBJECT_TYPE: ["1"],
                BP_SAMPLE_CASE_OBJECT_TYPE: ["1"],
            }
            for object_type, original_names in sample_object_types.items():
                sample_object_types[object_type] = [object_names[BP_SAMPLE_SCHEMA][object_type][original_names[0]]]

            object_types = {
                BP_ANNOTATION_OBJECT_TYPE: [object_names[BP_ANNOTATION_SCHEMA][BP_ANNOTATION_OBJECT_TYPE]["1"]],
                BP_DATASET_OBJECT_TYPE: [object_names[BP_DATASET_SCHEMA][BP_DATASET_OBJECT_TYPE]["1"]],
                BP_IMAGE_OBJECT_TYPE: [
                    object_names[BP_IMAGE_SCHEMA][BP_IMAGE_OBJECT_TYPE]["1"],
                    object_names[BP_IMAGE_SCHEMA][BP_IMAGE_OBJECT_TYPE]["2"],
                ],
                BP_LANDING_PAGE_OBJECT_TYPE: [object_names[BP_LANDING_PAGE_SCHEMA][BP_LANDING_PAGE_OBJECT_TYPE]["1"]],
                BP_OBSERVATION_OBJECT_TYPE: [object_names[BP_OBSERVATION_SCHEMA][BP_OBSERVATION_OBJECT_TYPE]["1"]],
                BP_OBSERVER_OBJECT_TYPE: [object_names[BP_OBSERVER_SCHEMA][BP_OBSERVER_OBJECT_TYPE]["1"]],
                BP_ORGANISATION_OBJECT_TYPE: [object_names[BP_ORGANISATION_SCHEMA][BP_ORGANISATION_OBJECT_TYPE]["1"]],
                BP_POLICY_OBJECT_TYPE: [object_names[BP_POLICY_SCHEMA][BP_POLICY_OBJECT_TYPE]["1"]],
                BP_REMS_OBJECT_TYPE: [object_names[BP_REMS_SCHEMA][BP_REMS_OBJECT_TYPE]["1"]],
                BP_STAINING_OBJECT_TYPE: [object_names[BP_STAINING_SCHEMA][BP_STAINING_OBJECT_TYPE]["1"]],
                **sample_object_types,
            }
            if is_datacite:
                object_types[DATACITE_OBJECT_TYPE] = None  # DataCite does not have an object name.

            with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
                # Check that submission does not exists.
                response = nbis_client.head(f"{api_prefix_v1}/submit/{submission_name}")
                assert response.status_code == 404

                # Test create submission.
                response = nbis_client.post(f"{api_prefix_v1}/submit", files=file_data)
                assert response.status_code == 200
                submission = Submission.model_validate(response.json())
                submission_id = submission.submissionId

                # Assert submission document.
                await _assert_bp_submission(submission, submission_id, submission_name)

                # Assert rems.
                await assert_bp_rems(submission)

                # Assert datacite.
                if is_datacite:
                    assert_datacite(submission.metadata, saved=True)

                # Assert metadata objects.
                await assert_bp_metadata_objects(nbis_client, submission, object_types, sample_object_types, xml_config)

                # Assert files.
                await assert_bp_files_v2(nbis_client, submission_id, object_types[BP_IMAGE_OBJECT_TYPE])

                created_objects = await list_metadata_objects(nbis_client, project_id, True, submission_name)

                # Dataset XML specific checks.

                docs_url = f"{api_prefix_v1}/submissions/{submission_id}/objects/docs?"
                response = nbis_client.get(f"{docs_url}objectType={BP_DATASET_OBJECT_TYPE}")
                assert response.status_code == 200
                dataset_processor = XmlDocumentProcessor(
                    BP_XML_OBJECT_CONFIG_2, XmlObjectProcessor.parse_xml(response.text)
                )

                # Check that all image references exist in dataset XML. The
                # first image alias is 1 and the second image alias is 2.
                image_refs = dataset_processor.xml.getroot().findall(".//IMAGE_REF")
                assert len(image_refs) == 2, f"Expected 2 IMAGE_REFs, found {len(image_refs)}"
                image_aliases = [ref.get("alias", "") for ref in image_refs]
                image_accessions = [ref.get("accession") for ref in image_refs]
                assert any(alias.startswith("1") for alias in image_aliases)
                assert any(a.startswith("2") for a in image_aliases)
                assert all(accession is not None for accession in image_accessions)

                # Check that all annotation references exist in dataset XML.
                annotation_refs = dataset_processor.xml.getroot().findall(".//ANNOTATION_REF")
                assert len(annotation_refs) == 1, f"Expected 1 ANNOTATION_REFs, found {len(annotation_refs)}"
                assert annotation_refs[0].get("alias", "").startswith("1")
                assert annotation_refs[0].get("accession") is not None

                # Check that all observation references exist in dataset XML.
                observation_refs = dataset_processor.xml.getroot().findall(".//OBSERVATION_REF")
                assert len(observation_refs) == 1, f"Expected 1 OBSERVATION_REFs, found {len(observation_refs)}"
                assert observation_refs[0].get("alias", "").startswith("1")
                assert observation_refs[0].get("accession") is not None

                # Test update submission (dataset and image changes).
                #

                # Read XML files.
                object_names, files = bp_update_documents(object_names, is_datacite)
                file_data = prepare_file_data_bp(files)

                updated_object_types = copy.deepcopy(object_types)
                updated_object_types[BP_IMAGE_OBJECT_TYPE] = [
                    object_names[BP_IMAGE_SCHEMA][BP_IMAGE_OBJECT_TYPE]["1"],
                    object_names[BP_IMAGE_SCHEMA][BP_IMAGE_OBJECT_TYPE]["3"],
                ]

                response = nbis_client.patch(f"{api_prefix_v1}/submit/{submission_id}", files=file_data)
                assert response.status_code == 200

                response = nbis_client.get(f"{api_prefix_v1}/submissions/{submission_id}")
                assert response.status_code == 200
                submission = Submission.model_validate(response.json())

                # Assert submission document.
                await _assert_bp_submission(submission, submission_id, submission_name, is_update=True)

                # Assert rems.
                await assert_bp_rems(submission)

                # Assert datacite.
                if is_datacite:
                    assert_datacite(submission.metadata, saved=True)

                # Assert metadata objects.
                await assert_bp_metadata_objects(
                    nbis_client, submission, updated_object_types, sample_object_types, xml_config
                )

                # Assert files.
                await assert_bp_files_v2(
                    nbis_client,
                    submission_id,
                    updated_object_types[BP_IMAGE_OBJECT_TYPE],
                    is_update=True,
                )

                def _assert_unchanged_object(_created_obj, _updated_obj):
                    assert _created_obj.objectId == _updated_obj.objectId
                    assert _created_obj.objectType == _updated_obj.objectType
                    assert _created_obj.submissionId == _updated_obj.submissionId
                    assert _created_obj.title == _updated_obj.title
                    assert _created_obj.description == _updated_obj.description
                    assert _created_obj.created == _updated_obj.created
                    assert _created_obj.modified < _updated_obj.modified

                # Assert submission document.
                await _assert_bp_submission(submission, submission_id, submission_name, is_update=True)

                # Assert rems.
                await assert_bp_rems(submission)

                # Assert datacite.
                if is_datacite:
                    assert_datacite(submission.metadata, saved=True)

                # Assert metadata objects.
                await assert_bp_metadata_objects(
                    nbis_client, submission, updated_object_types, sample_object_types, xml_config
                )

                # Assert files.
                await assert_bp_files_v2(
                    nbis_client,
                    submission_id,
                    updated_object_types[BP_IMAGE_OBJECT_TYPE],
                    is_update=True,
                )

                updated_objects = await list_metadata_objects(nbis_client, project_id, True, submission_name)

                created_object_lookup = {(o.objectType, o.name): o for o in created_objects}
                updated_object_lookup = {(o.objectType, o.name): o for o in updated_objects}

                # Assert that non-image and non-dataset metadata object rows have not been changed.
                for created_obj in created_objects:
                    if created_obj.objectType not in [
                        BP_DATASET_OBJECT_TYPE,
                        BP_IMAGE_OBJECT_TYPE,
                        DATACITE_OBJECT_TYPE,
                    ]:
                        updated_obj = updated_object_lookup.get((created_obj.objectType, created_obj.name))
                        assert updated_obj is not None, (
                            f"Updated '{created_obj.objectType}' metadata object '{created_obj.name}' not found"
                        )
                        _assert_unchanged_object(created_obj, updated_obj)

                # Assert image metadata objects.
                for created_obj in created_objects:
                    if created_obj.objectType == BP_IMAGE_OBJECT_TYPE:
                        updated_obj = updated_object_lookup.get((created_obj.objectType, created_obj.name))
                        if created_obj.name in updated_object_types[BP_IMAGE_OBJECT_TYPE]:
                            # Check that the object still exists.
                            assert updated_obj is not None, (
                                f"Updated '{created_obj.objectType}' metadata object '{created_obj.name}' not found"
                            )
                            _assert_unchanged_object(created_obj, updated_obj)
                        else:
                            # Check that the object has been removed.
                            assert updated_obj is None
                for updated_obj in updated_objects:
                    if updated_obj.objectType == BP_IMAGE_OBJECT_TYPE:
                        created_obj = created_object_lookup.get((updated_obj.objectType, updated_obj.name))
                        if updated_obj.name in object_types[BP_IMAGE_OBJECT_TYPE]:
                            # Check that the object was created previously.
                            assert created_obj is not None, (
                                f"Created '{updated_obj.objectType}' metadata object '{updated_obj.name}' not found"
                            )
                            _assert_unchanged_object(created_obj, updated_obj)
                        else:
                            # Check that the object has been assigned a new id.
                            assert updated_obj.objectId not in [o.objectId for o in created_objects]

                # Dataset XML specific checks.

                docs_url = f"{api_prefix_v1}/submissions/{submission_id}/objects/docs?"
                response = nbis_client.get(f"{docs_url}objectType={BP_DATASET_OBJECT_TYPE}")
                assert response.status_code == 200
                dataset_processor = XmlDocumentProcessor(
                    BP_XML_OBJECT_CONFIG_2, XmlObjectProcessor.parse_xml(response.text)
                )

                # Check that all image references exist in dataset XML. The
                # first image alias is 1 and the second image alias is 3 after update.
                image_refs = dataset_processor.xml.getroot().findall(".//IMAGE_REF")
                assert len(image_refs) == 2, f"Expected 2 IMAGE_REFs, found {len(image_refs)}"
                image_aliases = [ref.get("alias", "") for ref in image_refs]
                image_accessions = [ref.get("accession") for ref in image_refs]
                assert any(alias.startswith("1") for alias in image_aliases)
                assert any(a.startswith("3") for a in image_aliases)
                assert all(accession is not None for accession in image_accessions)

                # Check that all annotation references exist in dataset XML.
                annotation_refs = dataset_processor.xml.getroot().findall(".//ANNOTATION_REF")
                assert len(annotation_refs) == 1, f"Expected 1 ANNOTATION_REFs, found {len(annotation_refs)}"
                assert annotation_refs[0].get("alias", "").startswith("1")
                assert annotation_refs[0].get("accession") is not None

                # Check that all observation references exist in dataset XML.
                observation_refs = dataset_processor.xml.getroot().findall(".//OBSERVATION_REF")
                assert len(observation_refs) == 1, f"Expected 1 OBSERVATION_REFs, found {len(observation_refs)}"
                assert observation_refs[0].get("alias", "").startswith("1")
                assert observation_refs[0].get("accession") is not None


async def test_submission_bp_v3(nbis_client):
    """Test Bigpicture metadata version 3.0 submission.

    In addition to metadata version 2.0, annotator, ontology and annotation task objects are accessioned,
    references to them are resolved, and their files are registered.
    """

    api_prefix_v1 = deployment_config().API_PREFIX_V1
    project_id = MOCK_PROJECT_ID
    xml_config = BP_XML_OBJECT_CONFIG_3

    for is_datacite in [True, False]:
        for is_fix in [True, False]:
            # Read XML files.
            object_names, files = bp_submission_documents(
                is_datacite=is_datacite, is_fix=is_fix, version=BigpictureVersion.V3_0
            )
            file_data = prepare_file_data_bp(files)

            # The dataset alias is used as the submission name.
            submission_name = object_names[BP_DATASET_SCHEMA][BP_DATASET_OBJECT_TYPE]["1"]

            sample_object_types = {t: [object_names[BP_SAMPLE_SCHEMA][t]["1"]] for t in BP_SAMPLE_OBJECT_TYPES}
            object_types = {
                BP_ANNOTATION_OBJECT_TYPE: [
                    object_names[BP_ANNOTATION_SCHEMA][BP_ANNOTATION_OBJECT_TYPE]["1"],
                    object_names[BP_ANNOTATION_SCHEMA][BP_ANNOTATION_OBJECT_TYPE]["2"],
                ],
                BP_ANNOTATION_TASK_OBJECT_TYPE: [
                    object_names[BP_ANNOTATION_TASK_SCHEMA][BP_ANNOTATION_TASK_OBJECT_TYPE]["1"]
                ],
                BP_ANNOTATOR_OBJECT_TYPE: [object_names[BP_ANNOTATOR_SCHEMA][BP_ANNOTATOR_OBJECT_TYPE]["1"]],
                BP_DATASET_OBJECT_TYPE: [object_names[BP_DATASET_SCHEMA][BP_DATASET_OBJECT_TYPE]["1"]],
                BP_IMAGE_OBJECT_TYPE: [
                    object_names[BP_IMAGE_SCHEMA][BP_IMAGE_OBJECT_TYPE]["1"],
                    object_names[BP_IMAGE_SCHEMA][BP_IMAGE_OBJECT_TYPE]["2"],
                ],
                BP_LANDING_PAGE_OBJECT_TYPE: [object_names[BP_LANDING_PAGE_SCHEMA][BP_LANDING_PAGE_OBJECT_TYPE]["1"]],
                BP_OBSERVATION_OBJECT_TYPE: [object_names[BP_OBSERVATION_SCHEMA][BP_OBSERVATION_OBJECT_TYPE]["1"]],
                BP_OBSERVER_OBJECT_TYPE: [object_names[BP_OBSERVER_SCHEMA][BP_OBSERVER_OBJECT_TYPE]["1"]],
                BP_ONTOLOGY_OBJECT_TYPE: [object_names[BP_ONTOLOGY_SCHEMA][BP_ONTOLOGY_OBJECT_TYPE]["1"]],
                BP_ORGANISATION_OBJECT_TYPE: [object_names[BP_ORGANISATION_SCHEMA][BP_ORGANISATION_OBJECT_TYPE]["1"]],
                BP_POLICY_OBJECT_TYPE: [object_names[BP_POLICY_SCHEMA][BP_POLICY_OBJECT_TYPE]["1"]],
                BP_REMS_OBJECT_TYPE: [object_names[BP_REMS_SCHEMA][BP_REMS_OBJECT_TYPE]["1"]],
                BP_STAINING_OBJECT_TYPE: [object_names[BP_STAINING_SCHEMA][BP_STAINING_OBJECT_TYPE]["1"]],
                **sample_object_types,
            }
            if is_datacite:
                object_types[DATACITE_OBJECT_TYPE] = None  # DataCite does not have an object name.

            with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
                # Check that submission does not exists.
                response = nbis_client.head(f"{api_prefix_v1}/submit/{submission_name}")
                assert response.status_code == 404

                # Test create submission.
                response = nbis_client.post(f"{api_prefix_v1}/submit", files=file_data)
                assert response.status_code == 200
                submission = Submission.model_validate(response.json())
                submission_id = submission.submissionId

                # Assert submission document.
                await _assert_bp_submission(submission, submission_id, submission_name)

                # Assert rems.
                await assert_bp_rems(submission)

                # Assert datacite.
                if is_datacite:
                    assert_datacite(submission.metadata, saved=True)

                # Assert metadata objects.
                await assert_bp_metadata_objects(nbis_client, submission, object_types, sample_object_types, xml_config)

                # Assert files.
                await assert_bp_files_v3(nbis_client, submission_id, object_types[BP_IMAGE_OBJECT_TYPE])

                created_objects = await list_metadata_objects(nbis_client, project_id, True, submission_name)

                # Dataset XML specific checks.

                docs_url = f"{api_prefix_v1}/submissions/{submission_id}/objects/docs?"
                response = nbis_client.get(f"{docs_url}objectType={BP_DATASET_OBJECT_TYPE}")
                assert response.status_code == 200
                dataset_processor = XmlDocumentProcessor(
                    BP_XML_OBJECT_CONFIG_3, XmlObjectProcessor.parse_xml(response.text)
                )

                # Check that all image references exist in dataset XML. The
                # first image alias is 1 and the second image alias is 2.
                image_refs = dataset_processor.xml.getroot().findall(".//IMAGE_REF")
                assert len(image_refs) == 2, f"Expected 2 IMAGE_REFs, found {len(image_refs)}"
                image_aliases = [ref.get("alias", "") for ref in image_refs]
                image_accessions = [ref.get("accession") for ref in image_refs]
                assert any(alias.startswith("1") for alias in image_aliases)
                assert any(a.startswith("2") for a in image_aliases)
                assert all(accession is not None for accession in image_accessions)

                # Check that all annotation references exist in dataset XML.
                annotation_refs = dataset_processor.xml.getroot().findall(".//ANNOTATION_REF")
                assert len(annotation_refs) == 2, f"Expected 2 ANNOTATION_REFs, found {len(annotation_refs)}"
                annotation_aliases = [ref.get("alias", "") for ref in annotation_refs]
                annotation_accessions = [ref.get("accession") for ref in annotation_refs]
                assert any(alias.startswith("1") for alias in annotation_aliases)
                assert any(alias.startswith("2") for alias in annotation_aliases)
                assert all(accession is not None for accession in annotation_accessions)

                # Check that all observation references exist in dataset XML.
                observation_refs = dataset_processor.xml.getroot().findall(".//OBSERVATION_REF")
                assert len(observation_refs) == 1, f"Expected 1 OBSERVATION_REFs, found {len(observation_refs)}"
                assert observation_refs[0].get("alias", "").startswith("1")
                assert observation_refs[0].get("accession") is not None

                # Version 3.0 specific checks.

                object_ids = {(o.objectType, o.name): o.objectId for o in created_objects}
                annotation_id, annotator_id, ontology_id, annotation_task_id, landing_page_id = (
                    object_ids[(object_type, object_types[object_type][0])]
                    for object_type in (
                        BP_ANNOTATION_OBJECT_TYPE,
                        BP_ANNOTATOR_OBJECT_TYPE,
                        BP_ONTOLOGY_OBJECT_TYPE,
                        BP_ANNOTATION_TASK_OBJECT_TYPE,
                        BP_LANDING_PAGE_OBJECT_TYPE,
                    )
                )

                # Check the landing page reference.
                landing_page_refs = dataset_processor.xml.getroot().findall(".//LANDING_PAGE_REF")
                assert len(landing_page_refs) == 1, f"Expected 1 LANDING_PAGE_REFs, found {len(landing_page_refs)}"
                assert landing_page_refs[0].get("alias", "").startswith("1")
                assert landing_page_refs[0].get("accession") == landing_page_id

                # Check the annotation references.
                response = nbis_client.get(f"{docs_url}objectType={BP_ANNOTATION_OBJECT_TYPE}")
                assert response.status_code == 200
                annotations = {
                    p.get_xml_object_identifier().name: p.xml.getroot()
                    for p in XmlDocumentProcessor(
                        BP_XML_OBJECT_CONFIG_3, XmlObjectProcessor.parse_xml(response.text)
                    ).xml_processors
                }
                for annotation in annotations.values():
                    assert annotation.find("ANNOTATOR_REF").get("accession") == annotator_id
                    assert annotation.find("ONTOLOGY_REF").get("accession") == ontology_id
                    assert annotation.find("TASK_REF").get("accession") == annotation_task_id

                # Check the parent annotation reference.
                parent = annotations[object_types[BP_ANNOTATION_OBJECT_TYPE][1]].find("PARENT_ANNOTATION_REF")
                assert parent.get("alias") == object_types[BP_ANNOTATION_OBJECT_TYPE][0]
                assert parent.get("accession") == annotation_id

                # Test update submission (dataset, image and annotation changes).
                #

                # Read XML files.
                object_names, files = bp_update_documents(object_names, is_datacite, version=BigpictureVersion.V3_0)
                file_data = prepare_file_data_bp(files)

                updated_object_types = copy.deepcopy(object_types)
                updated_object_types[BP_IMAGE_OBJECT_TYPE] = [
                    object_names[BP_IMAGE_SCHEMA][BP_IMAGE_OBJECT_TYPE]["1"],
                    object_names[BP_IMAGE_SCHEMA][BP_IMAGE_OBJECT_TYPE]["3"],
                ]

                response = nbis_client.patch(f"{api_prefix_v1}/submit/{submission_id}", files=file_data)
                assert response.status_code == 200

                response = nbis_client.get(f"{api_prefix_v1}/submissions/{submission_id}")
                assert response.status_code == 200
                submission = Submission.model_validate(response.json())

                # Assert submission document.
                await _assert_bp_submission(submission, submission_id, submission_name, is_update=True)

                # Assert rems.
                await assert_bp_rems(submission)

                # Assert datacite.
                if is_datacite:
                    assert_datacite(submission.metadata, saved=True)

                # Assert metadata objects.
                await assert_bp_metadata_objects(
                    nbis_client, submission, updated_object_types, sample_object_types, xml_config
                )

                # Assert files.
                await assert_bp_files_v3(
                    nbis_client,
                    submission_id,
                    updated_object_types[BP_IMAGE_OBJECT_TYPE],
                    is_update=True,
                )

                def _assert_unchanged_object(_created_obj, _updated_obj):
                    assert _created_obj.objectId == _updated_obj.objectId
                    assert _created_obj.objectType == _updated_obj.objectType
                    assert _created_obj.submissionId == _updated_obj.submissionId
                    assert _created_obj.title == _updated_obj.title
                    assert _created_obj.description == _updated_obj.description
                    assert _created_obj.created == _updated_obj.created
                    assert _created_obj.modified < _updated_obj.modified

                # Assert submission document.
                await _assert_bp_submission(submission, submission_id, submission_name, is_update=True)

                # Assert rems.
                await assert_bp_rems(submission)

                # Assert datacite.
                if is_datacite:
                    assert_datacite(submission.metadata, saved=True)

                # Assert metadata objects.
                await assert_bp_metadata_objects(
                    nbis_client, submission, updated_object_types, sample_object_types, xml_config
                )

                # Assert files.
                await assert_bp_files_v3(
                    nbis_client,
                    submission_id,
                    updated_object_types[BP_IMAGE_OBJECT_TYPE],
                    is_update=True,
                )

                updated_objects = await list_metadata_objects(nbis_client, project_id, True, submission_name)

                created_object_lookup = {(o.objectType, o.name): o for o in created_objects}
                updated_object_lookup = {(o.objectType, o.name): o for o in updated_objects}

                # Assert that non-image and non-dataset metadata object rows have not been changed.
                for created_obj in created_objects:
                    if created_obj.objectType not in [
                        BP_DATASET_OBJECT_TYPE,
                        BP_IMAGE_OBJECT_TYPE,
                        DATACITE_OBJECT_TYPE,
                    ]:
                        updated_obj = updated_object_lookup.get((created_obj.objectType, created_obj.name))
                        assert updated_obj is not None, (
                            f"Updated '{created_obj.objectType}' metadata object '{created_obj.name}' not found"
                        )
                        _assert_unchanged_object(created_obj, updated_obj)

                # Assert image metadata objects.
                for created_obj in created_objects:
                    if created_obj.objectType == BP_IMAGE_OBJECT_TYPE:
                        updated_obj = updated_object_lookup.get((created_obj.objectType, created_obj.name))
                        if created_obj.name in updated_object_types[BP_IMAGE_OBJECT_TYPE]:
                            # Check that the object still exists.
                            assert updated_obj is not None, (
                                f"Updated '{created_obj.objectType}' metadata object '{created_obj.name}' not found"
                            )
                            _assert_unchanged_object(created_obj, updated_obj)
                        else:
                            # Check that the object has been removed.
                            assert updated_obj is None
                for updated_obj in updated_objects:
                    if updated_obj.objectType == BP_IMAGE_OBJECT_TYPE:
                        created_obj = created_object_lookup.get((updated_obj.objectType, updated_obj.name))
                        if updated_obj.name in object_types[BP_IMAGE_OBJECT_TYPE]:
                            # Check that the object was created previously.
                            assert created_obj is not None, (
                                f"Created '{updated_obj.objectType}' metadata object '{updated_obj.name}' not found"
                            )
                            _assert_unchanged_object(created_obj, updated_obj)
                        else:
                            # Check that the object has been assigned a new id.
                            assert updated_obj.objectId not in [o.objectId for o in created_objects]

                # Dataset XML specific checks.

                docs_url = f"{api_prefix_v1}/submissions/{submission_id}/objects/docs?"
                response = nbis_client.get(f"{docs_url}objectType={BP_DATASET_OBJECT_TYPE}")
                assert response.status_code == 200
                dataset_processor = XmlDocumentProcessor(
                    BP_XML_OBJECT_CONFIG_3, XmlObjectProcessor.parse_xml(response.text)
                )

                # Check that all image references exist in dataset XML. The
                # first image alias is 1 and the second image alias is 3 after update.
                image_refs = dataset_processor.xml.getroot().findall(".//IMAGE_REF")
                assert len(image_refs) == 2, f"Expected 2 IMAGE_REFs, found {len(image_refs)}"
                image_aliases = [ref.get("alias", "") for ref in image_refs]
                image_accessions = [ref.get("accession") for ref in image_refs]
                assert any(alias.startswith("1") for alias in image_aliases)
                assert any(a.startswith("3") for a in image_aliases)
                assert all(accession is not None for accession in image_accessions)

                # Check that all annotation references exist in dataset XML.
                annotation_refs = dataset_processor.xml.getroot().findall(".//ANNOTATION_REF")
                assert len(annotation_refs) == 2, f"Expected 2 ANNOTATION_REFs, found {len(annotation_refs)}"
                annotation_aliases = [ref.get("alias", "") for ref in annotation_refs]
                annotation_accessions = [ref.get("accession") for ref in annotation_refs]
                assert any(alias.startswith("1") for alias in annotation_aliases)
                assert any(alias.startswith("2") for alias in annotation_aliases)
                assert all(accession is not None for accession in annotation_accessions)

                # Check that all observation references exist in dataset XML.
                observation_refs = dataset_processor.xml.getroot().findall(".//OBSERVATION_REF")
                assert len(observation_refs) == 1, f"Expected 1 OBSERVATION_REFs, found {len(observation_refs)}"
                assert observation_refs[0].get("alias", "").startswith("1")
                assert observation_refs[0].get("accession") is not None

                # Version 3.0 specific checks.

                # Check that the annotation of the second image now references the third image.
                image_3_id = {(o.objectType, o.name): o.objectId for o in updated_objects}[
                    (BP_IMAGE_OBJECT_TYPE, updated_object_types[BP_IMAGE_OBJECT_TYPE][1])
                ]
                response = nbis_client.get(f"{docs_url}objectType={BP_ANNOTATION_OBJECT_TYPE}")
                assert response.status_code == 200
                annotations = {
                    p.get_xml_object_identifier().name: p.xml.getroot()
                    for p in XmlDocumentProcessor(
                        BP_XML_OBJECT_CONFIG_3, XmlObjectProcessor.parse_xml(response.text)
                    ).xml_processors
                }
                image_ref = annotations[object_types[BP_ANNOTATION_OBJECT_TYPE][1]].find("IMAGE_REF")
                assert image_ref.get("alias") == updated_object_types[BP_IMAGE_OBJECT_TYPE][1]
                assert image_ref.get("accession") == image_3_id


async def test_submission_bp_v3_rejects_unknown_parent_annotation(nbis_client):
    api_prefix_v1 = deployment_config().API_PREFIX_V1

    def processor_callback(processor: XmlDocumentsProcessor) -> None:
        for p in processor.get_xml_object_processors(BP_ANNOTATION_SCHEMA, BP_ANNOTATION_PATH):
            for element in p.xml.getroot().findall("PARENT_ANNOTATION_REF"):
                element.set("alias", "unknown")

    _, files = bp_submission_documents(
        is_datacite=False, version=BigpictureVersion.V3_0, processor_callback=processor_callback
    )

    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=prepare_file_data_bp(files))
        assert response.status_code == 400
        assert response.json()["errors"] == [f"Unknown '{BP_ANNOTATION_SCHEMA}' metadata object 'unknown' reference"]


@pytest.mark.parametrize(
    ("version", "update_version"),
    [
        (BigpictureVersion.V2_0, BigpictureVersion.V3_0),
        (BigpictureVersion.V3_0, BigpictureVersion.V2_0),
        (BigpictureVersion.V3_0, BigpictureVersion.V3_0),
    ],
)
async def test_submission_bp_update_metadata_version(nbis_client, version, update_version):
    """An update cannot change the Bigpicture metadata version of the submission."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1

    object_names, files = bp_submission_documents(is_datacite=False, version=version)

    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=prepare_file_data_bp(files))
        assert response.status_code == 200, response.text
        submission_id = response.json()["submissionId"]
        # The version is stored when the submission is created.
        assert response.json()["metadataVersion"] == version

        # The same objects, of the same or another version.
        _, files = bp_submission_documents(is_datacite=False, object_names=object_names, version=update_version)
        response = nbis_client.patch(f"{api_prefix_v1}/submit/{submission_id}", files=prepare_file_data_bp(files))

        if update_version == version:
            assert response.status_code == 200, response.text
            response = nbis_client.get(f"{api_prefix_v1}/submissions/{submission_id}")
            assert response.json()["metadataVersion"] == version
        else:
            assert response.status_code == 400
            assert response.json()["errors"] == [
                f"Bigpicture metadata version cannot be changed from {version} to {update_version} "
                "when updating a submission."
            ]


async def test_submission_bp_duplicate_dataset_alias_rejected(nbis_client):
    """Test that POST /v1/submit rejects a Bigpicture submission whose dataset alias is already in use."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1

    object_names, files = bp_submission_documents(is_datacite=False)
    dataset_alias = object_names[BP_DATASET_SCHEMA][BP_DATASET_OBJECT_TYPE]["1"]

    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        # Create the first submission.
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=prepare_file_data_bp(files))
        assert response.status_code == 200

        # A second submission whose dataset shares the same alias is rejected, because the
        # dataset alias is now used as the (project-unique) submission name.
        _, files = bp_submission_documents(is_datacite=False, object_names=object_names)
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=prepare_file_data_bp(files))
        assert response.status_code == 400
        problem_json = response.json()
        assert problem_json["detail"] == "User error"
        assert problem_json["errors"] == [
            f"Submission with name '{dataset_alias}' already exists in project '{MOCK_PROJECT_ID}'"
        ]


async def test_submission_bp_update_deletes_removed_object(nbis_client):
    """Test that an update deletes only the image although an observer has the same alias."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1
    alias = f"1_{uuid.uuid4()}"

    async def object_types_with_alias() -> list[str]:
        objects = await list_metadata_objects(nbis_client, None, False, submission_id)
        return sorted(obj.objectType for obj in objects if obj.name == alias)

    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        # 1. Create a submission where image "2" and observer "1" of the test XMLs have the same alias.
        #    The other objects are given unique aliases.
        object_names, files = bp_submission_documents(
            is_datacite=False,
            object_names={
                BP_IMAGE_SCHEMA: {BP_IMAGE_OBJECT_TYPE: {"2": alias}},
                BP_OBSERVER_SCHEMA: {BP_OBSERVER_OBJECT_TYPE: {"1": alias}},
            },
        )
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=prepare_file_data_bp(files))
        assert response.status_code == 200, response.text
        submission_id = response.json()["submissionId"]
        assert await object_types_with_alias() == [BP_IMAGE_OBJECT_TYPE, BP_OBSERVER_OBJECT_TYPE]

        # 2. Update with the XMLs in the update directory, whose image.xml has images "1" and "3" but no "2".
        #    The observer XML is unchanged.
        _, files = bp_update_documents(object_names, is_datacite=False)
        response = nbis_client.patch(f"{api_prefix_v1}/submit/{submission_id}", files=prepare_file_data_bp(files))
        assert response.status_code == 200, response.text

        # 3. The image is deleted and the observer is kept.
        assert await object_types_with_alias() == [BP_OBSERVER_OBJECT_TYPE]


async def test_submission_bp_update_datacite_object(nbis_client):
    """Test that an update keeps the DataCite object and its accession, and removes the DataCite object and
    metadata if datacite.xml is left out."""
    api_prefix_v1 = deployment_config().API_PREFIX_V1

    async def datacite_object_ids() -> list[str]:
        objects = await list_metadata_objects(nbis_client, None, False, submission_id)
        return [obj.objectId for obj in objects if obj.objectType == DATACITE_OBJECT_TYPE]

    def datacite_metadata() -> dict | None:
        response = nbis_client.get(f"{api_prefix_v1}/submissions/{submission_id}")
        assert response.status_code == 200, response.text
        return response.json().get("metadata")

    def update(is_datacite: bool) -> None:
        _, files = bp_submission_documents(is_datacite=is_datacite, object_names=object_names)
        response = nbis_client.patch(f"{api_prefix_v1}/submit/{submission_id}", files=prepare_file_data_bp(files))
        assert response.status_code == 200, response.text

    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        # 1. Create a submission with datacite.xml.
        object_names, files = bp_submission_documents(is_datacite=True)
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=prepare_file_data_bp(files))
        assert response.status_code == 200, response.text
        submission_id = response.json()["submissionId"]
        datacite_ids = await datacite_object_ids()
        assert len(datacite_ids) == 1
        metadata = datacite_metadata()
        assert metadata is not None

        # 2. Update with datacite.xml.
        update(is_datacite=True)
        assert await datacite_object_ids() == datacite_ids
        assert datacite_metadata() == metadata

        # 3. Update without datacite.xml.
        update(is_datacite=False)
        assert await datacite_object_ids() == []
        assert datacite_metadata() is None


async def test_submission_bp_user_error(nbis_client):
    """Test that a submitted document that is not well-formed is a user error on create and update."""
    api_prefix_v1 = deployment_config().API_PREFIX_V1

    def _files(*, invalid: bool):
        _, files = bp_submission_documents(is_datacite=False)
        if invalid:
            files["policy.xml"] = io.BytesIO(b"<POLICY>")
        return prepare_file_data_bp(files)

    def _assert_user_error(response):
        assert response.status_code == 400, response.text
        problem_json = response.json()
        assert problem_json["detail"] == "User error"
        assert problem_json["errors"] == [
            "Could not read file 'policy.xml': Premature end of data in tag POLICY line 1, line 1, column 9 "
            "(<string>, line 1)"
        ]

    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        _assert_user_error(nbis_client.post(f"{api_prefix_v1}/submit", files=_files(invalid=True)))

        response = nbis_client.post(f"{api_prefix_v1}/submit", files=_files(invalid=False))
        assert response.status_code == 200, response.text
        submission_id = Submission.model_validate(response.json()).submissionId

        _assert_user_error(nbis_client.patch(f"{api_prefix_v1}/submit/{submission_id}", files=_files(invalid=True)))


# A Bigpicture dataset title and description that must be stored and returned unchanged: every ASCII, Finnish and
# Swedish letter, the other letters of European languages written in the Latin alphabet, such as French, German,
# Spanish and Polish, in upper and lower case, and common punctuation and symbols outside ASCII.
NON_ASCII_BP_TEXT = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZÅÄÖŠŽabcdefghijklmnopqrstuvwxyzåäöšž"
    "ÀÁÂÃÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕØÙÚÛÜÝÞŸẞŒàáâãæçèéêëìíîïðñòóôõøùúûüýþÿßœ"
    "ĂĄĆČĎĐĘĚĞİĹĽŁŃŇŐŔŘŚŞȘŤȚŮŰŹŻăąćčďđęěğıĺľłńňőŕřśşșťțůűźż"
    "‘’“”–—…«»¿¡€£©®™°±×µ§½"
)


async def test_submission_bp_non_ascii(nbis_client):
    """Test that non-ASCII text in Bigpicture XMLs is stored, encrypted, and returned unchanged."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1
    title = f"Title: {NON_ASCII_BP_TEXT}"
    description = f"Description: {NON_ASCII_BP_TEXT}"

    def processor_callback(processor: XmlDocumentsProcessor):
        for dataset_processor in processor.get_xml_object_processors(BP_DATASET_SCHEMA, BP_DATASET_PATH):
            dataset_processor.xml.getroot().find("TITLE").text = title
            dataset_processor.xml.getroot().find("DESCRIPTION").text = description

    _, files = bp_submission_documents(is_datacite=False, processor_callback=processor_callback)

    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=prepare_file_data_bp(files))
        assert response.status_code == 200, response.text
        submission = Submission.model_validate(response.json())
        assert submission.title == title
        assert submission.description == description

        # The dataset XML is returned with its text unchanged.
        docs_url = f"{api_prefix_v1}/submissions/{submission.submissionId}/objects/docs"
        response = nbis_client.get(f"{docs_url}?objectType={BP_DATASET_OBJECT_TYPE}")
        assert response.status_code == 200, response.text
        dataset = XmlProcessor.parse_xml(response.content).getroot().find("DATASET")
        assert dataset.findtext("TITLE") == title
        assert dataset.findtext("DESCRIPTION") == description

        # The dataset's title and description are stored with the object too.
        objects = await list_metadata_objects(nbis_client, MOCK_PROJECT_ID, False, submission.submissionId)
        (dataset_object,) = [obj for obj in objects if obj.objectType == BP_DATASET_OBJECT_TYPE]
        assert dataset_object.title == title
        assert dataset_object.description == description


async def test_submission_bp_unknown_reference_rejected(nbis_client):
    api_prefix_v1 = deployment_config().API_PREFIX_V1

    def processor_callback(processor: XmlDocumentsProcessor):
        # Point the dataset's image reference at an image that is not submitted.
        for dataset_processor in processor.get_xml_object_processors(BP_DATASET_SCHEMA, BP_DATASET_PATH):
            dataset_processor.xml.getroot().find("IMAGE_REF").set("alias", "unknown-image")

    _, files = bp_submission_documents(is_datacite=False, processor_callback=processor_callback)

    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=prepare_file_data_bp(files))
        assert response.status_code == 400
        problem_json = response.json()
        assert problem_json["detail"] == "User error"
        assert problem_json["errors"] == ["Unknown 'image' metadata object 'unknown-image' reference"]


async def test_submission_bp_database_error_not_disclosed(nbis_client):
    """Test that POST /v1/submit does not return the text of an unexpected error, such as SQL."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1

    _, files = bp_submission_documents(is_datacite=False)
    error = IntegrityError("INSERT INTO files (path) VALUES (?)", ("secret-parameter",), Exception("UNIQUE"))

    with (
        patch_get_user_projects,
        patch_verify_user_project,
        patch_verify_user,
        patch.object(FileService, "add_file", new=AsyncMock(side_effect=error)),
    ):
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=prepare_file_data_bp(files))
        assert response.status_code == 500
        problem_json = response.json()
        assert problem_json["detail"] == "Unexpected error"
        assert "errors" not in problem_json
        assert "INSERT" not in response.text
        assert "secret-parameter" not in response.text


async def test_submission_bp_value_error(nbis_client):
    """Test that a ValueError during POST /v1/submit is a 500 error."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1

    _, files = bp_submission_documents(is_datacite=False)

    with (
        patch_get_user_projects,
        patch_verify_user_project,
        patch_verify_user,
        patch.object(BigpictureObjectSubmissionService, "prepare_files", side_effect=ValueError("value error")),
    ):
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=prepare_file_data_bp(files))
        assert response.status_code == 500
        problem_json = response.json()
        assert problem_json["detail"] == "Unexpected error"
        assert "errors" not in problem_json
        assert "value error" not in response.text


async def test_get_submission_by_id_or_name(nbis_client):
    """Test retrieving a Bigpicture submission by its submission id or name (the dataset alias)."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1
    other_project_id = f"project_{uuid.uuid4()}"

    object_names, files = bp_submission_documents(is_datacite=False)
    submission_name = object_names[BP_DATASET_SCHEMA][BP_DATASET_OBJECT_TYPE]["1"]
    file_data = prepare_file_data_bp(files)

    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        # Create the submission in the (mocked) default project.
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=file_data)
        assert response.status_code == 200
        submission = Submission.model_validate(response.json())
        assert submission.name == submission_name

        # The submission name (the dataset alias) resolves to the submission.
        response = nbis_client.get(f"{api_prefix_v1}/submissions/{submission_name}")
        assert response.status_code == 200
        assert Submission.model_validate(response.json()) == submission

        # The submission id resolves to the submission.
        response = nbis_client.get(f"{api_prefix_v1}/submissions/{submission.submissionId}")
        assert response.status_code == 200
        assert Submission.model_validate(response.json()) == submission

        # The same name is not found when scoped to a different project.
        response = nbis_client.get(f"{api_prefix_v1}/submissions/{submission_name}?projectId={other_project_id}")
        assert response.status_code == 404

        # An identifier matching no submission ID or name is not found.
        response = nbis_client.get(f"{api_prefix_v1}/submissions/unknown_{uuid.uuid4()}")
        assert response.status_code == 404


async def test_missing_object_type_submission_bp(nbis_client):
    """Test missing object type in Bigpicture submissions."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1
    is_datacite = True

    # Test missing mandatory XML object types.
    mandatory_object_types_by_file: dict[str, set[str]] = {}
    for object_type in BP_MANDATORY_OBJECT_TYPES:
        file = get_xml_object_type_schema(object_type) + ".xml"
        mandatory_object_types_by_file.setdefault(file, set()).add(object_type)

    for file, object_types in mandatory_object_types_by_file.items():
        # Read XML files.
        _, files = bp_submission_documents(is_datacite=is_datacite)
        # Remove the XML carrying the mandatory object types.
        del files[file]
        file_data = prepare_file_data_bp(files)
        with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
            # Test create submission.
            response = nbis_client.post(f"{api_prefix_v1}/submit", files=file_data)
            assert response.status_code == 400
            problem_json = response.json()
            assert problem_json["detail"] == "User error"
            assert len(problem_json["errors"]) == 1

            assert problem_json["errors"][0] in {
                f"Expecting {'exactly' if object_type in BP_SINGLE_OBJECT_TYPES else 'at least'} one "
                f"'{object_type}' metadata object but found 0."
                for object_type in object_types
            }


@pytest.mark.parametrize("version", list(BigpictureVersion))
async def test_missing_landing_page_clinical_submission_bp(nbis_client, version):
    """Test that a new Bigpicture submission with a clinical policy must have a landing page."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1

    # The test policy is clinical.
    _, files = bp_submission_documents(is_datacite=True, is_landing_page=False, version=version)

    file_data = prepare_file_data_bp(files)
    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=file_data)
        assert response.status_code == 400
        problem_json = response.json()
        assert problem_json["detail"] == "User error"
        assert problem_json["errors"] == [
            "A dataset with a clinical policy must have a 'landing_page' metadata object."
        ]


@pytest.mark.parametrize("version", list(BigpictureVersion))
async def test_update_non_clinical_with_datacite_submission_bp(nbis_client, version):
    """Test that an update of a Bigpicture submission with a non-clinical policy must not have a DataCite XML."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1

    def non_clinical_files(is_datacite: bool, object_names=None):
        # A non-clinical dataset must not have a landing page.
        object_names, files = bp_submission_documents(
            is_datacite=is_datacite,
            is_landing_page=False,
            is_clinical=False,
            object_names=object_names,
            version=version,
        )
        return object_names, prepare_file_data_bp(files)

    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        object_names, files = non_clinical_files(is_datacite=False)
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=files)
        assert response.status_code == 200, response.text
        submission_id = response.json()["submissionId"]

        _, files = non_clinical_files(is_datacite=True, object_names=object_names)
        response = nbis_client.patch(f"{api_prefix_v1}/submit/{submission_id}", files=files)
        assert response.status_code == 400, response.text
        assert response.json()["errors"] == [
            "A dataset with a non-clinical policy must not have a 'datacite.xml' file."
        ]


@pytest.mark.parametrize("version", list(BigpictureVersion))
async def test_mandatory_constraint_7_submission_bp(nbis_client, version):
    """Test no observation for observer (mandatory constraint 7) in Bigpicture submissions."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1
    is_datacite = True

    def processor_callback(processor: XmlDocumentsProcessor):
        # Remove OBSERVER_REF elements from Observations.
        for observation_processor in processor.get_xml_object_processors(BP_OBSERVATION_SCHEMA, BP_OBSERVATION_PATH):
            for elem in observation_processor.xml.getroot().findall(".//OBSERVER_REF"):
                parent = elem.getparent()
                parent.remove(elem)

    # Read XML files.
    _, files = bp_submission_documents(is_datacite=is_datacite, processor_callback=processor_callback, version=version)

    file_data = prepare_file_data_bp(files)
    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        # Test create submission.
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=file_data)
        assert response.status_code == 400
        problem_json = response.json()
        assert problem_json["detail"] == "User error"
        assert len(problem_json["errors"]) == 1
        assert str(problem_json["errors"][0]).startswith("1 observers are not associated with observations. Examples:")


async def _assert_bp_submission(submission, submission_id, submission_name, is_update: bool = False):
    assert submission.name == submission_name
    if is_update:
        assert submission.title == "updated_test_title"
        assert submission.description == "updated_test_description"
    else:
        assert submission.title == "test_title"
        assert submission.description == "test_description"
    assert submission_id.startswith(generate_bp_accession_prefix(BP_DATASET_OBJECT_TYPE))


async def assert_bp_rems(submission):
    assert submission.rems.workflowId == 1
    assert submission.rems.organizationId == "nbn"


async def assert_bp_metadata_objects(nbis_client, expected_submission, object_types, sample_object_types, xml_config):
    api_prefix_v1 = deployment_config().API_PREFIX_V1
    project_id = expected_submission.projectId
    submission_id = expected_submission.submissionId
    submission_name = expected_submission.name

    async def _assert_xml_objects(
        response_, object_names_: dict[str, list[str]], object_ids_: dict[str, dict[str, str]]
    ) -> None:
        """Assert that all XML documents are returned."""
        assert response_.status_code == 200

        xml_ = response_.content
        doc_processor_ = XmlDocumentProcessor(xml_config, XmlProcessor.parse_xml(xml_))
        try:
            # Assert processor object types.
            assert sorted(object_type_ for object_type_, names_ in object_names_.items() for _ in names_) == sorted(
                p.object_type for p in doc_processor_.xml_processors
            )
            # Assert processor object names.
            assert sorted(
                name_ for object_type_ in object_names_.keys() for name_ in object_names_[object_type_]
            ) == sorted(p.get_xml_object_identifier().name for p in doc_processor_.xml_processors)
            # Assert processor object ids.
            x = []
            for object_type_, names_ in object_names_.items():
                for name_ in names_:
                    try:
                        x.append(object_ids_[object_type_][name_])
                    except Exception as e:
                        raise e

            assert sorted(object_ids_[t][n] for t, names in object_names_.items() for n in names) == sorted(
                p.get_xml_object_identifier().id for p in doc_processor_.xml_processors
            )
        except Exception as e:
            raise e

    # Test get submission document.
    response = nbis_client.get(f"{api_prefix_v1}/submissions/{submission_id}")
    assert response.status_code == 200
    assert expected_submission == Submission.model_validate(response.json())

    # Retrieve both by submission id and submission name.
    for submission_id_or_name in (submission_id, submission_name):
        is_submission_name = submission_id_or_name == submission_name

        # Test list metadata objects.
        objects = await list_metadata_objects(nbis_client, project_id, is_submission_name, submission_id_or_name)
        object_ids = defaultdict(dict)
        for o in objects:
            object_ids[o.objectType][o.name] = o.objectId

        # Assert object names.
        for object_type, object_names in object_types.items():
            if object_names is not None:
                assert set(object_names) == set(o.name for o in objects if o.objectType == object_type)

        if is_submission_name:
            docs_url = f"{api_prefix_v1}/submissions/{submission_id_or_name}/objects/docs?projectId={project_id}&"
        else:
            docs_url = f"{api_prefix_v1}/submissions/{submission_id_or_name}/objects/docs?"

        for object_type, object_names in object_types.items():
            if object_type == DATACITE_OBJECT_TYPE:
                schema_type = DATACITE_SCHEMA
            else:
                schema_type = xml_config.get_schema_type(object_type)

            # Test get metadata documents by object type.
            response = nbis_client.get(f"{docs_url}objectType={object_type}")
            if object_type == DATACITE_OBJECT_TYPE:
                assert response.status_code == 200
                # Read and validate DataCite XML.
                read_datacite_xml(XmlProcessor.parse_xml(response.content))
            else:
                # Multiple documents may be returned.
                await _assert_xml_objects(
                    response, {k: v for k, v in object_types.items() if object_type == k}, object_ids
                )

            # Test get metadata documents by schema type.
            response = nbis_client.get(f"{docs_url}schemaType={schema_type}")
            if object_type in sample_object_types:
                # Multiple sample documents of different object types may be returned.
                await _assert_xml_objects(response, {k: v for k, v in sample_object_types.items()}, object_ids)
            elif object_type == DATACITE_OBJECT_TYPE:
                assert response.status_code == 200
                # Read and validate DataCite XML.
                read_datacite_xml(XmlProcessor.parse_xml(response.content))
            else:
                # Multiple documents may be returned.
                await _assert_xml_objects(
                    response, {k: v for k, v in object_types.items() if object_type == k}, object_ids
                )

            if object_names:
                for object_name in object_names:
                    object_id = object_ids[object_type][object_name]

                    # Test get metadata documents by object type and object name.
                    response = nbis_client.get(f"{docs_url}objectType={object_type}&objectName={object_name}")
                    await _assert_xml_objects(response, {object_type: [object_name]}, object_ids)

                    # Test get metadata documents by object type and object id.
                    response = nbis_client.get(f"{docs_url}objectType={object_type}&objectId={object_id}")
                    await _assert_xml_objects(response, {object_type: [object_name]}, object_ids)

                    # Test get metadata documents by schema type and object name.
                    response = nbis_client.get(f"{docs_url}schemaType={schema_type}&objectName={object_name}")
                    if object_type in sample_object_types:
                        # Multiple sample documents of different object types may be returned.
                        await _assert_xml_objects(
                            response,
                            {k: [object_name] for k, v in sample_object_types.items() if object_name in v},
                            object_ids,
                        )
                    else:
                        await _assert_xml_objects(response, {object_type: [object_name]}, object_ids)

                    # Test get metadata documents by schema type and object id. Returns a single document.
                    response = nbis_client.get(f"{docs_url}schemaType={schema_type}&objectId={object_id}")
                    await _assert_xml_objects(response, {object_type: [object_name]}, object_ids)


def _assert_file(
    _files, path: str, checksum_method: str, encrypted_checksum: str | None, unencrypted_checksum: str | None
):
    for file in _files:
        if file.path == path:
            assert file.checksumMethod == checksum_method
            assert file.encryptedChecksum == encrypted_checksum
            assert file.unencryptedChecksum == unencrypted_checksum
            return

    raise AssertionError(f"File with path {path!r} not found")


async def _get_bp_files(nbis_client, submission_id) -> list[File]:
    api_prefix_v1 = deployment_config().API_PREFIX_V1
    files_url = f"{api_prefix_v1}/submissions/{submission_id}/files"
    response = nbis_client.get(files_url)
    assert response.status_code == 200
    return Files.model_validate(response.json()).root


async def assert_bp_files_v2(nbis_client, submission_id, image_aliases: list[str], is_update=False):
    files = await _get_bp_files(nbis_client, submission_id)

    # Assert image files.
    if not is_update:
        _assert_file(
            files,
            f"DATASET_{submission_id}/IMAGES/IMAGE_{image_aliases[0]}/test.dcm.c4gh",
            "SHA256",
            "8c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
            "8c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
        )
        _assert_file(
            files,
            f"DATASET_{submission_id}/IMAGES/IMAGE_{image_aliases[1]}/test2.dcm.c4gh",
            "SHA256",
            "2c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
            "2c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
        )
    else:
        _assert_file(
            files,
            f"DATASET_{submission_id}/IMAGES/IMAGE_{image_aliases[0]}/test.dcm.c4gh",
            "SHA256",
            "8c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
            "8c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
        )
        _assert_file(
            files,
            f"DATASET_{submission_id}/IMAGES/IMAGE_{image_aliases[1]}/test3.dcm.c4gh",
            "SHA256",
            "3c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
            "3c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
        )

        # Assert annotation files.
        _assert_file(
            files,
            f"DATASET_{submission_id}/{BP_ANNOTATION_1_FILE}.c4gh",
            "SHA256",
            "8c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
            None,
        )


async def assert_bp_files_v3(nbis_client, submission_id, image_aliases: list[str], is_update=False):
    files = await _get_bp_files(nbis_client, submission_id)

    # Assert image files. The update replaces the second image with the third one.
    _assert_file(
        files,
        f"DATASET_{submission_id}/IMAGES/IMAGE_{image_aliases[0]}/test.dcm.c4gh",
        "SHA256",
        "8c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
        "8c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
    )
    if not is_update:
        _assert_file(
            files,
            f"DATASET_{submission_id}/IMAGES/IMAGE_{image_aliases[1]}/test2.dcm.c4gh",
            "SHA256",
            "2c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
            "2c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
        )
    else:
        _assert_file(
            files,
            f"DATASET_{submission_id}/IMAGES/IMAGE_{image_aliases[1]}/test3.dcm.c4gh",
            "SHA256",
            "3c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
            "3c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
        )

    # Assert annotation files. The encrypted checksum is optional since 3.0.
    _assert_file(
        files,
        f"DATASET_{submission_id}/{BP_ANNOTATION_1_FILE}.c4gh",
        "SHA256",
        None,
        "8c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
    )
    _assert_file(
        files,
        f"DATASET_{submission_id}/{BP_ANNOTATION_2_FILE}.c4gh",
        "SHA256",
        None,
        "6c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
    )

    # Assert ontology files.
    _assert_file(
        files,
        f"DATASET_{submission_id}/{BP_ONTOLOGY_FILE}.c4gh",
        "SHA256",
        None,
        "3c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
    )

    # Assert annotation task files.
    _assert_file(
        files,
        f"DATASET_{submission_id}/{BP_ANNOTATION_TASK_FILE}.c4gh",
        "SHA256",
        None,
        "5c3a51adf8f8b1b7a2625d7ac9c12a08dcf9e6a10e87a1f8a215e67f87e7d2a4",
    )


async def list_metadata_objects(client, project_id, is_submission_name, submission_id_or_name) -> list[Object]:
    api_prefix_v1 = deployment_config().API_PREFIX_V1
    if is_submission_name:
        objects_url = f"{api_prefix_v1}/submissions/{submission_id_or_name}/objects?projectId={project_id}"
    else:
        objects_url = f"{api_prefix_v1}/submissions/{submission_id_or_name}/objects"
    response = client.get(objects_url)
    assert response.status_code == 200
    objects = Objects.model_validate(response.json()).root
    return objects


@pytest.mark.parametrize("path", ["objects", "objects/docs"])
@pytest.mark.parametrize(("query", "message"), [("objectType", "object type"), ("schemaType", "schema type")])
async def test_get_objects_sd(csc_client, path, query, message):
    """Test that an object or schema type is a user error for an SD submission, which has no metadata objects."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1
    project_id = MOCK_PROJECT_ID

    with patch_verify_user_project, patch_verify_user:
        response = csc_client.post(
            f"{api_prefix_v1}/submit?projectId={project_id}", files=prepare_file_data_sd(sd_submission_dict())
        )
        assert response.status_code == 200
        submission_id = Submission.model_validate(response.json()).submissionId

        response = csc_client.get(
            f"{api_prefix_v1}/submissions/{submission_id}/{path}?projectId={project_id}&{query}=study"
        )
        assert response.status_code == 400
        assert f"Unknown {message}: study" in response.text


@pytest.mark.parametrize("path", ["objects", "objects/docs"])
async def test_get_objects_bp_unknown_type(nbis_client, path):
    """Test that an unknown schema or object type is a user error when listing or getting Bigpicture objects."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1
    _, files = bp_submission_documents(is_datacite=False)

    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=prepare_file_data_bp(files))
        assert response.status_code == 200
        submission_id = Submission.model_validate(response.json()).submissionId

        response = nbis_client.get(f"{api_prefix_v1}/submissions/{submission_id}/{path}?schemaType=unknown")
        assert response.status_code == 400
        assert "Unknown schema type: unknown" in response.text

        response = nbis_client.get(f"{api_prefix_v1}/submissions/{submission_id}/{path}?objectType=unknown")
        assert response.status_code == 400
        assert "Unknown object type: unknown" in response.text


# European letters, punctuation and symbols in windows-1252.
WINDOWS_1252_TEXT = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZÅÄÖŠŽabcdefghijklmnopqrstuvwxyzåäöšž"
    "ÀÁÂÃÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕØÙÚÛÜÝÞŸŒàáâãæçèéêëìíîïðñòóôõøùúûüýþÿßœ"
    "‘’“”–—…«»¿¡€£©®™°±×µ§½"
)


async def test_submission_bp_xml_encoding(nbis_client):
    """Test that XML is read in the encoding it declares, and stored and returned with its text unchanged."""

    api_prefix_v1 = deployment_config().API_PREFIX_V1
    encoding = "windows-1252"
    title = WINDOWS_1252_TEXT

    _, files = bp_submission_documents(is_datacite=False)
    dataset = files["dataset.xml"].getvalue().decode("utf-8").replace("test_title", title)
    files["dataset.xml"] = io.BytesIO(f'<?xml version="1.0" encoding="{encoding}"?>{dataset}'.encode(encoding))

    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        response = nbis_client.post(f"{api_prefix_v1}/submit", files=prepare_file_data_bp(files))
        assert response.status_code == 200, response.text
        submission = Submission.model_validate(response.json())
        assert submission.title == title

        docs_url = f"{api_prefix_v1}/submissions/{submission.submissionId}/objects/docs"
        response = nbis_client.get(f"{docs_url}?objectType={BP_DATASET_OBJECT_TYPE}")
        assert response.status_code == 200, response.text
        assert XmlProcessor.parse_xml(response.content).getroot().findtext("DATASET/TITLE") == title


async def test_submission_bp_schema_error_has_submitted_line_number(nbis_client):
    """Test that a schema validation error gives the line number in the submitted file, counting its comments."""

    _, files = bp_submission_documents(is_datacite=False)
    policy = files["policy.xml"].getvalue().decode("utf-8").replace("</POLICY>", "\n\n<INVALID/></POLICY>")
    policy = f'<?xml version="1.0" encoding="UTF-8"?>\n<!--\n  A comment\n-->\n{policy}'
    invalid_line = policy[: policy.index("<INVALID/>")].count("\n") + 1
    files["policy.xml"] = io.BytesIO(policy.encode("utf-8"))

    with patch_get_user_projects, patch_verify_user_project, patch_verify_user:
        response = nbis_client.post(f"{deployment_config().API_PREFIX_V1}/submit", files=prepare_file_data_bp(files))

    assert response.status_code == 400, response.text
    assert f"Line {invalid_line}: Element 'INVALID'" in response.json()["errors"][0]


async def test_submission_sd_non_utf8_refused(csc_client):
    """Test that a submission.json that is not UTF-8 is a user error."""

    files = prepare_file_data_sd(io.BytesIO('{"title": "ä"}'.encode("latin-1")))
    with patch_verify_user_project, patch_verify_user:
        response = csc_client.post(
            f"{deployment_config().API_PREFIX_V1}/submit?projectId={MOCK_PROJECT_ID}", files=files
        )

    assert response.status_code == 400, response.text
    assert response.json()["errors"] == ["Could not decode file 'submission.json' as UTF-8"]
