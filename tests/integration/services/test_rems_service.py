import random
import string
import uuid

import pytest

from metadata_backend.api.exceptions import ServiceHandlerSystemException, UserException
from metadata_backend.api.models.rems import (
    REMS_MAX_TITLE_LENGTH,
    RemsCatalogueItemLocalization,
    RemsLicense,
    RemsLicenseLocalization,
    RemsOrganization,
    RemsResource,
    RemsWorkflow,
    RemsWorkflowDetails,
)
from metadata_backend.api.services.rems import find_rems_catalogue_item, find_rems_resource
from metadata_backend.conf.discovery import discovery_config
from metadata_backend.services.rems_service import REMS_LICENSE_TYPE_TEXT, RemsServiceHandler

# Test service: https://rems-test.2.rahtiapp.fi/swagger-ui/index.htm
# Test data: https://github.com/CSCfi/rems/blob/master/src/clj/rems/service/test_data.clj

ORGANISATION = RemsOrganization(
    id="nbn", name={"fi": "NBN", "en": "NBN", "sv": "NBN"}, short_name={"fi": "NBN", "en": "NBN", "sv": "NBN"}
)


# A REMS title that REMS must return unchanged: every ASCII, Finnish and Swedish letter, the other letters of
# European languages written in the Latin alphabet, such as French, German, Spanish and Polish, in upper and lower
# case, and common punctuation and symbols outside ASCII.
NON_ASCII_REMS_TITLE = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZÅÄÖŠŽabcdefghijklmnopqrstuvwxyzåäöšž"
    "ÀÁÂÃÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕØÙÚÛÜÝÞŸẞŒàáâãæçèéêëìíîïðñòóôõøùúûüýþÿßœ"
    "ĂĄĆČĎĐĘĚĞİĹĽŁŃŇŐŔŘŚŞȘŤȚŮŰŹŻăąćčďđęěğıĺľłńňőŕřśşșťțůűźż"
    "‘’“”–—…«»¿¡€£©®™°±×µ§½"
)


def create_doi():
    suffix = "".join(random.choices(string.digits, k=9))
    return f"urn:nbn:fi:test-{suffix}"


async def test_get_licenses(secret_env):
    """Test REMS get licenses using test service and test data."""

    service = RemsServiceHandler()

    expected_license = RemsLicense(
        id="1",
        licensetype="link",
        localizations={
            "en": RemsLicenseLocalization(
                title="Demo license", textcontent="https://www.apache.org/licenses/LICENSE-2.0"
            ),
            "fi": RemsLicenseLocalization(
                title="Demolisenssi", textcontent="https://www.apache.org/licenses/LICENSE-2.0"
            ),
            "sv": RemsLicenseLocalization(
                title="Demolicens", textcontent="https://www.apache.org/licenses/LICENSE-2.0"
            ),
        },
        organization=RemsOrganization(
            id="nbn", name={"fi": "NBN", "en": "NBN", "sv": "NBN"}, short_name={"fi": "NBN", "en": "NBN", "sv": "NBN"}
        ),
    )

    licenses = await service.get_licenses()
    assert expected_license in licenses


async def test_get_or_create_license(secret_env):
    # REMS licenses cannot be deleted, only archived. THis test creates one new license.

    service = RemsServiceHandler()

    localizations = {
        "en": RemsLicenseLocalization(
            title=f"test_{uuid.uuid4()} {NON_ASCII_REMS_TITLE}", textcontent=f"License text: {NON_ASCII_REMS_TITLE}"
        ),
    }

    # No license matches the localizations, so one is created.
    license_id = await service.get_or_create_license(ORGANISATION.id, localizations)
    assert license_id is not None

    # The created license is found rather than a second one created.
    assert await service.get_or_create_license(ORGANISATION.id, localizations) == license_id

    # The created license is returned as it was given.
    rems_license = await service.get_license(ORGANISATION.id, license_id)
    assert rems_license.id == license_id
    assert rems_license.licensetype == REMS_LICENSE_TYPE_TEXT
    assert rems_license.localizations == localizations
    assert rems_license.organization == ORGANISATION

    # The created license is one of the active licenses.
    assert rems_license in await service.get_licenses()

    # The created license belongs to no other organisation.
    with pytest.raises(UserException, match="does not belong to REMS organization"):
        await service.get_license("other_organisation", license_id)


async def test_get_license_unknown_license(secret_env):
    service = RemsServiceHandler()
    with pytest.raises(UserException, match="Unknown REMS license"):
        await service.get_license(ORGANISATION.id, 999999999)


async def test_get_workflows(secret_env):
    """Test REMS get workflows using test service and test data."""

    service = RemsServiceHandler()

    expected_workflow = RemsWorkflow(
        id=1,
        archived=False,
        enabled=True,
        title="Default workflow",
        workflow=RemsWorkflowDetails(
            type="workflow/default",
            licenses=[
                RemsLicense(
                    id=7,
                    licensetype="link",
                    localizations={
                        "en": RemsLicenseLocalization(
                            title="CC Attribution 4.0",
                            textcontent="https://creativecommons.org/licenses/by/4.0/legalcode",
                            attachment_id=None,
                        ),
                        "fi": RemsLicenseLocalization(
                            title="CC Nimeä 4.0",
                            textcontent="https://creativecommons.org/licenses/by/4.0/legalcode.fi",
                            attachment_id=None,
                        ),
                        "sv": RemsLicenseLocalization(
                            title="CC Erkännande 4.0",
                            textcontent="https://creativecommons.org/licenses/by/4.0/legalcode.sv",
                            attachment_id=None,
                        ),
                    },
                    organization=RemsOrganization(
                        id="nbn",
                        name={"fi": "NBN", "en": "NBN", "sv": "NBN"},
                        short_name={"fi": "NBN", "en": "NBN", "sv": "NBN"},
                    ),
                ),
                RemsLicense(
                    id=8,
                    licensetype="text",
                    localizations={
                        "en": RemsLicenseLocalization(
                            title="General Terms of Use",
                            textcontent="License text in English. License text in English. License text in English. "
                            "License text in English. License text in English. License text in English. "
                            "License text in English. License text in English. License text in English. "
                            "License text in English. ",
                            attachment_id=None,
                        ),
                        "fi": RemsLicenseLocalization(
                            title="Yleiset käyttöehdot",
                            textcontent="Suomenkielinen lisenssiteksti. Suomenkielinen lisenssiteksti. Suomenkielinen "
                            "lisenssiteksti. Suomenkielinen lisenssiteksti. Suomenkielinen lisenssiteksti. "
                            "Suomenkielinen lisenssiteksti. Suomenkielinen lisenssiteksti. Suomenkielinen "
                            "lisenssiteksti. Suomenkielinen lisenssiteksti. Suomenkielinen lisenssiteksti. ",
                            attachment_id=None,
                        ),
                        "sv": RemsLicenseLocalization(
                            title="Allmänna villkor",
                            textcontent="Licens på svenska. Licens på svenska. Licens på svenska. Licens på svenska. "
                            "Licens på svenska. Licens på svenska. Licens på svenska. Licens på svenska. "
                            "Licens på svenska. Licens på svenska. ",
                            attachment_id=None,
                        ),
                    },
                    organization=RemsOrganization(
                        id="nbn",
                        name={"fi": "NBN", "en": "NBN", "sv": "NBN"},
                        short_name={"fi": "NBN", "en": "NBN", "sv": "NBN"},
                    ),
                ),
            ],
        ),
        organization=RemsOrganization(
            id="nbn", name={"fi": "NBN", "en": "NBN", "sv": "NBN"}, short_name={"fi": "NBN", "en": "NBN", "sv": "NBN"}
        ),
    )

    workflows = await service.get_workflows()
    assert expected_workflow in workflows


async def test_get_resources(secret_env):
    """Test REMS get resources using test service and test data."""

    service = RemsServiceHandler()

    expected_resource = RemsResource(
        id=1,
        resid="urn:nbn:fi:lb-201403262",
        organization=RemsOrganization(
            id="nbn", name={"fi": "NBN", "en": "NBN", "sv": "NBN"}, short_name={"fi": "NBN", "en": "NBN", "sv": "NBN"}
        ),
        licenses=[],
        archived=False,
        enabled=True,
    )

    resources = await service.get_resources()
    assert expected_resource in resources

    resources = await service.get_resources(doi="urn:nbn:fi:lb-201403262")
    assert [expected_resource] == resources


async def test_create_resource(secret_env):
    """Test REMS create resource using test service and test data."""

    service = RemsServiceHandler()

    doi = create_doi()
    resource_id = await service.create_resource(organization_id="nbn", license_ids=[1], resid=doi)
    assert resource_id is not None

    resources = await service.get_resources(doi=doi)
    assert len(resources) == 1
    assert resources[0].id == resource_id
    assert resources[0].resid == doi


async def test_create_catalogue_item(secret_env):
    """Test REMS create catalogue item using test service and test data."""

    handler = RemsServiceHandler()

    doi = create_doi()
    resource_id = await handler.create_resource(organization_id="nbn", license_ids=[1], resid=doi)

    title = f"test_{uuid.uuid4()} {NON_ASCII_REMS_TITLE}"
    discovery_url = discovery_config().DISCOVERY_URL.format(id=doi)
    item_id = await handler.create_catalogue_item(
        organization_id="nbn", workflow_id=1, resource_id=resource_id, title=title, discovery_url=discovery_url
    )

    item = await handler.get_catalogue_item(item_id)
    assert item.resource_id == resource_id
    assert item.resid == doi
    assert item.organization == ORGANISATION
    assert item.localizations == {"en": RemsCatalogueItemLocalization(title=title, discovery_url=discovery_url)}
    assert item.enabled
    assert not item.archived
    assert not item.expired


async def test_edit_catalogue_item(secret_env):
    """Test REMS edit catalogue item using test service and test data."""

    handler = RemsServiceHandler()

    doi = create_doi()
    resource_id = await handler.create_resource(organization_id="nbn", license_ids=[1], resid=doi)
    discovery_url = discovery_config().DISCOVERY_URL.format(id=doi)
    item_id = await handler.create_catalogue_item(
        organization_id="nbn", workflow_id=1, resource_id=resource_id, title="old", discovery_url=discovery_url
    )

    item = await handler.get_catalogue_item(item_id)
    assert item.localizations == {"en": RemsCatalogueItemLocalization(title="old", discovery_url=discovery_url)}

    title = f"test_{uuid.uuid4()} {NON_ASCII_REMS_TITLE}"
    await handler.edit_catalogue_item(
        item, {"en": RemsCatalogueItemLocalization(title=title, discovery_url=discovery_url)}
    )

    item = await handler.get_catalogue_item(item_id)
    assert item.localizations == {"en": RemsCatalogueItemLocalization(title=title, discovery_url=discovery_url)}


async def test_catalogue_item_title_length_limit(secret_env):
    """Test that REMS accepts a catalogue item title of REMS_MAX_TITLE_LENGTH characters, and refuses a longer one.

    REMS counts Unicode code points: a character outside the Basic Multilingual Plane, such as an emoji, counts as one
    character, although a Java string counts it as two.
    """

    handler = RemsServiceHandler()

    doi = create_doi()
    resource_id = await handler.create_resource(organization_id="nbn", license_ids=[1], resid=doi)
    discovery_url = discovery_config().DISCOVERY_URL.format(id=doi)
    item_id = await handler.create_catalogue_item(
        organization_id="nbn", workflow_id=1, resource_id=resource_id, title="old", discovery_url=discovery_url
    )

    async def edit_title(title: str) -> None:
        item = await handler.get_catalogue_item(item_id)
        await handler.edit_catalogue_item(
            item, {"en": RemsCatalogueItemLocalization(title=title, discovery_url=discovery_url)}
        )

    # The longest titles are accepted and returned unchanged, also with an emoji as the last character.
    for title in ("ä" * REMS_MAX_TITLE_LENGTH, "ä" * (REMS_MAX_TITLE_LENGTH - 1) + "\N{GRINNING FACE}"):
        await edit_title(title)
        item = await handler.get_catalogue_item(item_id)
        assert item.localizations["en"].title == title

    # A longer title is refused.
    with pytest.raises(ServiceHandlerSystemException):
        await edit_title("ä" * (REMS_MAX_TITLE_LENGTH + 1))


async def test_edit_catalogue_item_keeps_categories_and_languages(secret_env):
    """Test that editing a REMS catalogue item keeps its categories and its other languages.

    The test service's REMS version has no catalogue item children, so they are not tested here.
    """

    handler = RemsServiceHandler()

    doi = create_doi()
    resource_id = await handler.create_resource(organization_id="nbn", license_ids=[1], resid=doi)
    discovery_url = discovery_config().DISCOVERY_URL.format(id=doi)
    item_id = await handler.create_catalogue_item(
        organization_id="nbn", workflow_id=1, resource_id=resource_id, title="old", discovery_url=discovery_url
    )

    # Add the item to the test data category "Ordinary".
    category_id = 1
    response = await handler._request(
        method="PUT",
        path="/catalogue-items/edit",
        json_data={
            "id": item_id,
            "localizations": {"en": {"title": "old", "infourl": discovery_url}},
            "categories": [{"category/id": category_id}],
        },
    )
    assert response["success"], response
    item = await handler.get_catalogue_item(item_id)
    assert [category.id for category in item.categories] == [category_id]

    await handler.edit_catalogue_item(
        item, {"fi": RemsCatalogueItemLocalization(title=f"uusi {NON_ASCII_REMS_TITLE}", discovery_url=discovery_url)}
    )

    item = await handler.get_catalogue_item(item_id)
    assert [category.id for category in item.categories] == [category_id]
    assert item.localizations == {
        "en": RemsCatalogueItemLocalization(title="old", discovery_url=discovery_url),
        "fi": RemsCatalogueItemLocalization(title=f"uusi {NON_ASCII_REMS_TITLE}", discovery_url=discovery_url),
    }


async def test_get_catalogue_items(secret_env):
    """Test REMS get catalogue items of a resource using test service and test data."""

    handler = RemsServiceHandler()

    doi = create_doi()
    resource_id = await handler.create_resource(organization_id="nbn", license_ids=[1], resid=doi)
    item_id = await handler.create_catalogue_item(
        organization_id="nbn",
        workflow_id=1,
        resource_id=resource_id,
        title=f"test_{uuid.uuid4()}",
        discovery_url=discovery_config().DISCOVERY_URL.format(id=doi),
    )

    items = await handler.get_catalogue_items(doi)
    assert [(item.id, item.resource_id, item.resid, item.workflow_id) for item in items] == [
        (item_id, resource_id, doi, 1)
    ]

    assert await handler.get_catalogue_items(create_doi()) == []


async def test_find_rems_resource_and_catalogue_item(secret_env):
    """Test finding the REMS resource and catalogue item to reuse using test service and test data."""

    handler = RemsServiceHandler()

    doi = create_doi()
    assert await find_rems_resource(handler, doi, "nbn") is None

    resource_id = await handler.create_resource(organization_id="nbn", license_ids=[1], resid=doi)
    assert await find_rems_catalogue_item(handler, doi, "nbn", 1, resource_id) is None
    item_id = await handler.create_catalogue_item(
        organization_id="nbn",
        workflow_id=1,
        resource_id=resource_id,
        title=f"test_{uuid.uuid4()}",
        discovery_url=discovery_config().DISCOVERY_URL.format(id=doi),
    )

    resource = await find_rems_resource(handler, doi, "nbn")
    assert resource is not None and resource.id == resource_id
    item = await find_rems_catalogue_item(handler, doi, "nbn", 1, resource_id)
    assert item is not None and item.id == item_id

    with pytest.raises(UserException, match="not 'other'"):
        await find_rems_resource(handler, doi, "other")
    with pytest.raises(UserException, match="has REMS workflow '1', not '2'"):
        await find_rems_catalogue_item(handler, doi, "nbn", 2, resource_id)
    with pytest.raises(UserException, match=f"belongs to REMS resource '{resource_id}', not to an active"):
        await find_rems_catalogue_item(handler, doi, "nbn", 1, None)
