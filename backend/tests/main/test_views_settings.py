import json
from unittest import mock

import pytest
import yaml
from django.test.client import RequestFactory

from backend.main import views_settings
from backend.protzilla.constants.paths import CUSTOM_AI_SETTINGS_FILE_STEM


def _get_status(settings_dir):
    request = RequestFactory().get("api/ai_settings_status")
    with mock.patch.object(views_settings, "SETTINGS_PATH", settings_dir):
        response = views_settings.ai_settings_status(request)
    return response.status_code, json.loads(response.content)


def _write_ai_settings(settings_dir, content: dict):
    path = settings_dir / f"{CUSTOM_AI_SETTINGS_FILE_STEM}.yaml"
    path.write_text(yaml.safe_dump(content))


def test_ai_settings_status_without_file(tmp_path):
    status_code, data = _get_status(tmp_path)

    assert status_code == 200
    assert data["configured"] is False
    assert "No AI settings found" in data["message"]


def test_ai_settings_status_incomplete(tmp_path):
    _write_ai_settings(tmp_path, {"provider": "openai", "model": "", "api_key": ""})

    status_code, data = _get_status(tmp_path)

    assert status_code == 200
    assert data["configured"] is False
    assert "model" in data["message"] and "api_key" in data["message"]


def test_ai_settings_status_configured(tmp_path):
    _write_ai_settings(
        tmp_path, {"provider": "openai", "model": "gpt-4o", "api_key": "secret"}
    )

    status_code, data = _get_status(tmp_path)

    assert status_code == 200
    assert data == {"configured": True, "message": ""}


@pytest.mark.parametrize("content", ["", "just a string\n"])
def test_ai_settings_status_empty_or_malformed_file(tmp_path, content):
    (tmp_path / f"{CUSTOM_AI_SETTINGS_FILE_STEM}.yaml").write_text(content)

    _, data = _get_status(tmp_path)

    assert data["configured"] is False


def test_ai_settings_status_rejects_post(tmp_path):
    request = RequestFactory().post("api/ai_settings_status")
    response = views_settings.ai_settings_status(request)

    assert response.status_code == 405
