"""Test the OIDC configuration."""

import json

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm
from pydantic import ValidationError

from metadata_backend.conf.oidc import OIDCConfig


@pytest.mark.parametrize(
    ("base_url", "api_prefix", "expected"),
    [
        ("https://host", "", "https://host/callback"),
        ("https://host/", "", "https://host/callback"),
        ("https://host/app", "", "https://host/app/callback"),
        ("https://host/app/", "", "https://host/app/callback"),
        ("https://host/app", "/api", "https://host/app/api/callback"),
        ("https://host/app/", "/api/", "https://host/app/api/callback"),
        ("https://host", "api", "https://host/api/callback"),
    ],
)
def test_callback_url(monkeypatch, base_url, api_prefix, expected):
    monkeypatch.setenv("API_PREFIX", api_prefix)

    assert OIDCConfig(BASE_URL=base_url).callback_url == expected


def _jwks(jwk: dict) -> str:
    return json.dumps({"keys": [jwk]})


_P256_KEY = json.loads(ECAlgorithm.to_jwk(ec.generate_private_key(ec.SECP256R1())))

# OIDC_JWKS values that cannot sign DPoP proofs
INVALID_JWKS = [
    "not json",
    "[]",  # Not a JWKS object
    json.dumps({"keys": []}),
    json.dumps({"keys": "abc"}),
    json.dumps({"keys": {"a": 1}}),
    json.dumps({"keys": [1]}),
    _jwks({"kty": "EC", "crv": "P-256", "x": "AAAA", "y": "AAAA", "d": "AAAA"}),  # Not a valid EC key
    # A valid EC key, but not on P-256, so it cannot sign ES256 proofs
    _jwks(json.loads(ECAlgorithm.to_jwk(ec.generate_private_key(ec.SECP384R1())))),
    _jwks({k: v for k, v in _P256_KEY.items() if k != "d"}),  # A public key
]


# The keys are random, so the ids are fixed for pytest-xdist workers to collect the same tests
@pytest.mark.parametrize(
    "jwks",
    INVALID_JWKS,
    ids=[
        "not-json",
        "not-object",
        "no-keys",
        "keys-not-list",
        "keys-object",
        "key-not-object",
        "invalid-key",
        "p384-key",
        "public-key",
    ],
)
def test_invalid_jwks(monkeypatch, jwks):
    """Test that a DPoP key that cannot sign proofs fails the configuration, without showing the key."""
    monkeypatch.setenv("OIDC_JWKS", jwks)

    with pytest.raises(ValidationError, match="OIDC_JWKS") as e:
        OIDCConfig(BASE_URL="https://host", OIDC_DPOP=True)
    assert "input_value" not in str(e.value)


def test_invalid_jwks_hides_private_key(monkeypatch):
    """Test that an error for a key PyJWT cannot load does not show the private parameter."""
    monkeypatch.setenv("OIDC_JWKS", _jwks({**_P256_KEY, "alg": "ES265"}))

    with pytest.raises(ValidationError, match="OIDC_JWKS key is not a valid EC private key") as e:
        OIDCConfig(BASE_URL="https://host", OIDC_DPOP=True)
    assert _P256_KEY["d"] not in str(e.value)


def test_dpop_requires_jwks(monkeypatch):
    """Test that DPoP cannot be enabled without a key."""
    monkeypatch.delenv("OIDC_JWKS", raising=False)

    with pytest.raises(ValidationError, match="OIDC_JWKS is required when OIDC_DPOP is true"):
        OIDCConfig(BASE_URL="https://host", OIDC_DPOP=True)
    assert OIDCConfig(BASE_URL="https://host", OIDC_DPOP=False).dpop_key is None


def test_dpop_key(monkeypatch):
    """Test that the first key of the JWKS is the DPoP key."""
    other = json.loads(ECAlgorithm.to_jwk(ec.generate_private_key(ec.SECP256R1())))
    monkeypatch.setenv("OIDC_JWKS", json.dumps({"keys": [_P256_KEY, other]}))

    config = OIDCConfig(BASE_URL="https://host", OIDC_DPOP=True)

    assert config.dpop_key is not None
    assert config.dpop_key.jwk == _P256_KEY
    assert isinstance(config.dpop_key.key, ec.EllipticCurvePrivateKey)
    assert OIDCConfig(BASE_URL="https://host", OIDC_DPOP=False).dpop_key is None
