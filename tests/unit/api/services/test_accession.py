import os
import re
from unittest.mock import patch

import pytest

from metadata_backend.api.processors.xml.bigpicture import (
    BP_ANNOTATION_OBJECT_TYPE,
    BP_ANNOTATION_TASK_OBJECT_TYPE,
    BP_ANNOTATOR_OBJECT_TYPE,
    BP_DATASET_OBJECT_TYPE,
    BP_FILE_OBJECT_TYPE,
    BP_IMAGE_OBJECT_TYPE,
    BP_LANDING_PAGE_OBJECT_TYPE,
    BP_OBSERVATION_OBJECT_TYPE,
    BP_OBSERVER_OBJECT_TYPE,
    BP_ONTOLOGY_OBJECT_TYPE,
    BP_ORGANISATION_OBJECT_TYPE,
    BP_POLICY_OBJECT_TYPE,
    BP_REMS_OBJECT_TYPE,
    BP_SAMPLE_BIOLOGICAL_BEING_OBJECT_TYPE,
    BP_SAMPLE_BLOCK_OBJECT_TYPE,
    BP_SAMPLE_CASE_OBJECT_TYPE,
    BP_SAMPLE_SLIDE_OBJECT_TYPE,
    BP_SAMPLE_SPECIMEN_OBJECT_TYPE,
    BP_STAINING_OBJECT_TYPE,
)
from metadata_backend.api.services.accession import (
    generate_bp_accession,
    generate_sd_accession,
    is_bp_accession,
)
from metadata_backend.conf.bigpicture import bp_config


def test_generate_sd_accession_format():
    accession = generate_sd_accession()

    pattern = r"^[0-9A-HJKMNP-TV-Z]{26}$"
    assert re.match(pattern, accession), f"Generated accession '{accession}' is not a valid ULID"


def assert_bp_accession_format(center_id: str, accession_type: str, object_type: str):
    accession = generate_bp_accession(object_type)
    pattern = rf"^{center_id}-{accession_type}-[a-hjkmnp-z2-9]{{6}}-[a-hjkmnp-z2-9]{{6}}$"
    assert re.match(pattern, accession), f"Accession '{accession}' does not match the expected pattern '{pattern}'"


def test_generate_bp_accession_format():
    center_id = bp_config().BP_CENTER_ID
    assert_bp_accession_format(center_id, "Annotation", BP_ANNOTATION_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "AnnotationTask", BP_ANNOTATION_TASK_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Annotator", BP_ANNOTATOR_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Dataset", BP_DATASET_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Image", BP_IMAGE_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "LandingPage", BP_LANDING_PAGE_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Observation", BP_OBSERVATION_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Observer", BP_OBSERVER_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Ontology", BP_ONTOLOGY_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Organisation", BP_ORGANISATION_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Policy", BP_POLICY_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Rems", BP_REMS_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "BiologicalBeing", BP_SAMPLE_BIOLOGICAL_BEING_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Slide", BP_SAMPLE_SLIDE_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Specimen", BP_SAMPLE_SPECIMEN_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Block", BP_SAMPLE_BLOCK_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Case", BP_SAMPLE_CASE_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "Staining", BP_STAINING_OBJECT_TYPE)
    assert_bp_accession_format(center_id, "File", BP_FILE_OBJECT_TYPE)


def test_generate_bp_accession_invalid_type():
    with patch.dict(os.environ, {"BP_CENTER_ID": "TEST"}, clear=True):
        with pytest.raises(RuntimeError, match="Unsupported object type 'invalid'."):
            generate_bp_accession("invalid")


@pytest.mark.parametrize(
    "accession, object_type, expected",
    [
        ("aa-Dataset-acbdef-ghjkmn", BP_DATASET_OBJECT_TYPE, True),
        ("aa-BiologicalBeing-acbdef-ghjkmn", BP_SAMPLE_BIOLOGICAL_BEING_OBJECT_TYPE, True),
        # Different object type.
        ("aa-Image-acbdef-ghjkmn", BP_DATASET_OBJECT_TYPE, False),
        # Different sample object type.
        ("aa-Slide-acbdef-ghjkmn", BP_SAMPLE_BIOLOGICAL_BEING_OBJECT_TYPE, False),
        # Different center.
        ("bb-Dataset-acbdef-ghjkmn", BP_DATASET_OBJECT_TYPE, False),
        # Type not in PascalCase.
        ("aa-dataset-acbdef-ghjkmn", BP_DATASET_OBJECT_TYPE, False),
        ("aa-DATASET-acbdef-ghjkmn", BP_DATASET_OBJECT_TYPE, False),
        # Random part in uppercase.
        ("aa-Dataset-ACBDEF-GHJKMN", BP_DATASET_OBJECT_TYPE, False),
        # Reject characters i, l, o, 0 and 1 in the random part.
        ("aa-Dataset-acbdef-ghjkmi", BP_DATASET_OBJECT_TYPE, False),
        ("aa-Dataset-acbdef-ghjkml", BP_DATASET_OBJECT_TYPE, False),
        ("aa-Dataset-acbdef-ghjkmo", BP_DATASET_OBJECT_TYPE, False),
        ("aa-Dataset-acbdef-ghjkm0", BP_DATASET_OBJECT_TYPE, False),
        ("aa-Dataset-acbdef-ghjkm1", BP_DATASET_OBJECT_TYPE, False),
        # Random part of the wrong length.
        ("aa-Dataset-acbde-ghjkmn", BP_DATASET_OBJECT_TYPE, False),
        ("aa-Dataset-acbdef-ghjkmnp", BP_DATASET_OBJECT_TYPE, False),
        # Extra characters before or after.
        ("xaa-Dataset-acbdef-ghjkmn", BP_DATASET_OBJECT_TYPE, False),
        ("aa-Dataset-acbdef-ghjkmn-x", BP_DATASET_OBJECT_TYPE, False),
    ],
)
def test_is_bp_accession(monkeypatch, accession, object_type, expected):
    monkeypatch.setenv("BP_CENTER_ID", "aa")
    assert is_bp_accession(accession, object_type) is expected


def test_is_bp_accession_accepts_generated_accession():
    accession = generate_bp_accession(BP_DATASET_OBJECT_TYPE)
    assert is_bp_accession(accession, BP_DATASET_OBJECT_TYPE)
