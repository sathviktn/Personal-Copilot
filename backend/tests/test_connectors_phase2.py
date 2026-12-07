"""Phase 2 connector contract and request-schema tests.

The connector layer now supports both local folders and Google Drive.
These tests keep the discriminated request model and connector factory
aligned so future source additions do not break the existing contract.
"""

from pathlib import Path

import pytest
from pydantic import ValidationError


def test_local_source_config_parses_discriminated_ingest_request(
    tmp_path: Path,
) -> None:
    """`POST /ingest` accepts a typed local source config."""
    from app.models.schemas import IngestRequest, LocalSourceConfig

    req = IngestRequest.model_validate(
        {"source": {"type": "local", "folder_path": str(tmp_path)}}
    )

    assert isinstance(req.source, LocalSourceConfig)
    assert req.source.folder_path == str(tmp_path)


def test_phase_1_ingest_payload_is_rejected(tmp_path: Path) -> None:
    """The Phase 1 `{folder_path, source_type}` shape is gone (#255).

    Every client sends the typed ``source`` object, so the untyped shape now
    fails validation instead of being coerced.
    """
    from app.models.schemas import IngestRequest

    with pytest.raises(ValidationError):
        IngestRequest.model_validate(
            {"folder_path": str(tmp_path), "source_type": "local"}
        )


def test_google_drive_source_builds_real_connector() -> None:
    """Drive config should build the concrete connector implementation."""
    from app.connectors.base import connector_from_source
    from app.connectors.google_drive import GoogleDriveConnector
    from app.models.schemas import GoogleDriveSourceConfig

    source = GoogleDriveSourceConfig(folder_id="root")

    connector = connector_from_source(source)

    assert isinstance(connector, GoogleDriveConnector)
    assert connector.folder_id == "root"


def test_unknown_source_type_is_rejected() -> None:
    """The discriminated union rejects unsupported connector types."""
    from app.models.schemas import IngestRequest

    with pytest.raises(ValidationError):
        IngestRequest.model_validate(
            {"source": {"type": "dropbox", "folder_path": "/tmp/docs"}}
        )
