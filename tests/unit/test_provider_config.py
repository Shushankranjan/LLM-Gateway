import httpx
import pytest

from app.budget import load_models
from app.main import ChatRequest
from app.providers import Provider


@pytest.mark.parametrize('base,path', [
    ('https://provider.example', '/v1/chat/completions'),
    ('https://provider.example/v1/', '/v1/chat/completions'),
    ('https://provider.example/openai/v1', '/openai/v1/chat/completions'),
])
def test_provider_api_paths(monkeypatch, base, path):
    monkeypatch.setenv('PRIMARY_BASE_URL', base)
    monkeypatch.setenv('PRIMARY_API_KEY', 'test-secret')
    client = httpx.AsyncClient()
    provider = Provider('primary', client)
    body = ChatRequest(messages=[{'role': 'user', 'content': 'hello'}])
    request = provider.request(body)
    assert request.url.path == path
    assert request.headers['Authorization'] == 'Bearer test-secret'


@pytest.mark.parametrize('source', ['null', '[]', '{}', '{',
    '{"default":{"primary":null,"backup":null}}'])
def test_invalid_model_configuration(monkeypatch, source):
    monkeypatch.setenv('MODELS_JSON', source)
    with pytest.raises(ValueError, match='Invalid model configuration'):
        load_models()
