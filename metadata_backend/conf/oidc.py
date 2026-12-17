"""OIDC external service configuration."""

from typing import Any, NamedTuple

import jwt
import ujson
from pydantic import Field, PrivateAttr, SecretStr, field_validator, model_validator

from metadata_backend.conf.deployment import deployment_config
from metadata_backend.conf.secret import SecretSettings


class DPoPKey(NamedTuple):
    """The private key that signs DPoP proofs."""

    jwk: dict[str, Any]  # The private JWK, including its private parameter 'd'
    key: Any  # The same key as a cryptography key object


def parse_dpop_key(jwks: str) -> DPoPKey:
    """Parse the private DPoP key: the first key of a JWKS.

    The errors never include PyJWT's message, which can contain the whole key.

    :param jwks: JWKS JSON whose first key is a private EC key on curve P-256
    :returns: The first key
    :raises ValueError: If the JWKS or its first key is invalid
    """
    try:
        parsed = ujson.loads(jwks)
    except ValueError:
        raise ValueError("OIDC_JWKS must be a JWKS JSON object") from None
    if not isinstance(parsed, dict):
        raise ValueError("OIDC_JWKS must be a JWKS JSON object")
    keys = parsed.get("keys")
    if not isinstance(keys, list) or not keys:
        raise ValueError("OIDC_JWKS has no keys")

    jwk = keys[0]
    if not isinstance(jwk, dict):
        raise ValueError("OIDC_JWKS key must be a JSON object")
    if jwk.get("kty") != "EC":
        raise ValueError(f"OIDC_JWKS key must be EC type, got: {jwk.get('kty')}")
    # Proofs are signed with ES256, which needs a P-256 key
    if jwk.get("crv") != "P-256":
        raise ValueError(f"OIDC_JWKS key must be on curve P-256 for ES256, got: {jwk.get('crv')}")
    if "d" not in jwk:
        raise ValueError("OIDC_JWKS key must contain private parameter 'd' for signing")
    try:
        return DPoPKey(jwk, jwt.PyJWK(jwk).key)
    except jwt.PyJWTError:
        # PyJWT's message can include the whole JWK, its private parameter included
        raise ValueError("OIDC_JWKS key is not a valid EC private key") from None


class OIDCConfig(SecretSettings):
    """OIDC external service configuration."""

    model_config = {"extra": "allow"}  # Allow creation using the constructor.

    BASE_URL: str = Field(description="Application base URL. Used when sending callback URL to the OIDC server.")
    OIDC_URL: str = Field(description="OIDC provider URL")
    OIDC_REDIRECT_URL: str = Field(description="The URL where the user is redirected in the OIDC callback.")
    OIDC_CLIENT_ID: str = Field(
        description="OIDC client ID",
        validation_alias="OIDC_CLIENT_ID",
    )
    OIDC_CLIENT_SECRET: SecretStr = Field(
        description="OIDC client secret",
        validation_alias="OIDC_CLIENT_SECRET",
    )
    OIDC_SCOPE: str = Field(default="openid profile email", description="OIDC scopes")
    OIDC_DPOP: bool = Field(
        default=False, description="Enables DPoP (Demonstration of Proof-of-Possession) for OIDC requests."
    )
    OIDC_JWKS: SecretStr | None = Field(
        default=None,
        description=(
            "JWKS JSON whose first key, a private EC key on curve P-256, signs the DPoP proofs. "
            "Required when OIDC_DPOP is true."
        ),
    )

    OIDC_VERIFY_ID_TOKEN: bool = Field(
        default=True, description="Allow unsigned ID tokens. NEVER disable in production."
    )
    OIDC_SECURE_COOKIE: bool = Field(
        default=True, description="Set the Secure flag on session cookies. NEVER disable in production."
    )

    # The parsed OIDC_JWKS key when DPoP is enabled. Private, so it is left out of the config's repr.
    _dpop_key: DPoPKey | None = PrivateAttr(default=None)

    @field_validator("OIDC_SECURE_COOKIE", mode="before")
    @classmethod
    def _empty_secure_cookie_is_default(cls, value: object) -> object:
        """Treat an empty value, as docker compose passes for an unset variable, as the default."""
        return True if value == "" else value

    @model_validator(mode="after")
    def _parse_dpop_key(self) -> "OIDCConfig":
        """Parse the DPoP key once, so that an invalid one fails at startup rather than at every login."""
        if self.OIDC_JWKS is None:
            if self.OIDC_DPOP:
                raise ValueError("OIDC_JWKS is required when OIDC_DPOP is true")
            return self
        # Parsed even when DPoP is off, so that a broken key is found before DPoP is turned on
        key = parse_dpop_key(self.OIDC_JWKS.get_secret_value())
        self._dpop_key = key if self.OIDC_DPOP else None
        return self

    @property
    def dpop_key(self) -> DPoPKey | None:
        """The private key that signs DPoP proofs, or None if DPoP is disabled."""
        return self._dpop_key

    @property
    def callback_url(self) -> str:
        """Get callback URL."""
        prefix = deployment_config().API_PREFIX.strip("/")
        path = f"{prefix}/callback" if prefix else "callback"
        return f"{self.BASE_URL.rstrip('/')}/{path}"


def oidc_config() -> OIDCConfig:
    """Get OIDC configuration."""

    # Avoid loading environment variables when module is imported.
    return OIDCConfig()
