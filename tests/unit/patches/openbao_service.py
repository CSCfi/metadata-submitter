from tests.unit.openbao import MockOpenBaoService


def patch_create_openbao_service(monkeypatch) -> None:
    """Encrypt the metadata objects of the app with an in-memory OpenBao service.

    Required by an NBIS app, which encrypts its metadata objects.
    """
    monkeypatch.setattr("metadata_backend.server.create_openbao_service", MockOpenBaoService)
