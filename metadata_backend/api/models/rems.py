"""REMS models."""

from typing import TypeAlias

from pydantic import AliasChoices, BaseModel, Field

# REMS models used in the REMS API.
#


class RemsLicenseLocalization(BaseModel):
    """REMS license localisation."""

    title: str
    textcontent: str


# The longest catalogue item title REMS accepts, in characters (Unicode code points). REMS refuses a longer one
# with an unexplained server error.
REMS_MAX_TITLE_LENGTH = 256


class RemsCatalogueItemLocalization(BaseModel):
    """REMS catalogue item localisation."""

    model_config = {"populate_by_name": True}

    title: str
    # A catalogue item created outside this service may have no info URL.
    discovery_url: str | None = Field(default=None, alias="infourl")


class RemsOrganization(BaseModel):
    """REMS organisation."""

    model_config = {"populate_by_name": True}

    id: str = Field(alias="organization/id")
    name: dict[str, str] = Field(alias="organization/name")  # language, string
    short_name: dict[str, str] = Field(alias="organization/short-name")  # language, string


class RemsLicense(BaseModel):
    """REMS license."""

    model_config = {"populate_by_name": True}

    id: int = Field(validation_alias=AliasChoices("license/id", "id"))
    licensetype: str
    localizations: dict[str, RemsLicenseLocalization]  # language, localization
    organization: RemsOrganization


class RemsWorkflowDetails(BaseModel):
    """REMS workflow."""

    type: str
    licenses: list[RemsLicense]


class RemsWorkflow(BaseModel):
    """REMS workflows."""

    id: int
    title: str
    organization: RemsOrganization
    workflow: RemsWorkflowDetails
    archived: bool
    enabled: bool


class RemsResource(BaseModel):
    """REMS resource."""

    id: int
    resid: str
    organization: RemsOrganization
    licenses: list[RemsLicense]
    archived: bool
    enabled: bool


class RemsCategoryId(BaseModel):
    """The id of a REMS category, as a catalogue item refers to its categories."""

    model_config = {"populate_by_name": True}

    id: int = Field(alias="category/id")


class RemsCatalogueItemId(BaseModel):
    """The id of a REMS catalogue item, as a catalogue item refers to its children."""

    model_config = {"populate_by_name": True}

    id: int = Field(alias="catalogue-item/id")


class RemsCatalogueItem(BaseModel):
    """REMS catalogue item."""

    model_config = {"populate_by_name": True}

    id: int
    resource_id: int = Field(alias="resource-id")
    resid: str
    workflow_id: int | None = Field(default=None, alias="wfid")
    organization: RemsOrganization
    localizations: dict[str, RemsCatalogueItemLocalization]  # language, localization
    # Categories and children arrange the catalogue items shown in the REMS catalogue. An edit must send them
    # back, because REMS removes them if left out.
    categories: list[RemsCategoryId] = []
    children: list[RemsCatalogueItemId] = []
    archived: bool
    enabled: bool
    expired: bool


# REMS models used in the SD Submit API.
#


class License(BaseModel):
    """REMS license."""

    id: int
    title: str
    textcontent: str


class Workflow(BaseModel):
    """REMS workflow."""

    id: int
    title: str
    licenses: list[License]


class Organization(BaseModel):
    """REMS organisation."""

    id: str
    name: str
    workflows: list[Workflow]
    licenses: list[License]


OrganizationsMap: TypeAlias = dict[str, Organization]
Organizations: TypeAlias = list[Organization]
