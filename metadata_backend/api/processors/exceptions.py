"""Metadata document processor exceptions."""

from collections.abc import Iterator
from contextlib import contextmanager

from ..exceptions import SystemException, UserException


class InvalidDocumentException(SystemException):
    """
    Exception raised when a metadata document is invalid.

    It is a system error because it may be raised by an invalid document in the database we have already accepted.
    Use invalid_documents_as_user_errors to convert these errors to users errors when documents are being submitted.
    """


@contextmanager
def invalid_documents_as_user_errors(filename: str | None = None) -> Iterator[None]:
    """
    Report invalid documents as user errors when documents are being submitted.

    :param filename: The name of the submitted file, to name in the error, if the document is one file.
    :raises UserException: If a submitted document is invalid.
    """
    try:
        yield
    except InvalidDocumentException as e:
        if filename is None:
            raise UserException(str(e)) from e
        raise UserException(f"Could not read file '{filename}': {e}") from e
