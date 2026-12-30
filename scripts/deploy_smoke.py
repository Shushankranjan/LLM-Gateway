"""Run inside the ECS gateway task; readiness/auth checks incur no provider cost."""
import os

import httpx


def main():
    base = os.getenv('GATEWAY_URL', 'http://127.0.0.1:8000').rstrip('/')
    with httpx.Client(base_url=base, timeout=30) as client:
        for path in ('/healthz', '/readyz'):
            response = client.get(path)
            response.raise_for_status()
        assert client.get('/metrics').status_code == 404
        response = client.post('/v1/chat/completions', json={
            'messages': [{'role': 'user', 'content': 'Hi'}], 'max_tokens': 1,
        })
        assert response.status_code == 401
        assert response.headers.get('X-Request-ID')
    print('Deployment readiness and authentication smoke checks passed')


if __name__ == '__main__':
    main()
