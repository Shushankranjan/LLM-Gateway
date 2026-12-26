"""Exercise a running Compose stack with a key stored in its real Redis service."""
import subprocess

import httpx

key = subprocess.check_output(
    ["docker", "compose", "exec", "-T", "gateway", "python", "scripts/create_key.py",
     "--app", "smoke", "--rpm", "10", "--budget-usd", "5"],
    text=True,
).strip()
url = "http://localhost:8000/v1/chat/completions"
body = {"model": "default", "messages": [{"role": "user", "content": "Hello"}]}
with httpx.Client(timeout=10) as client:
    assert client.get("http://localhost:8000/readyz").status_code == 200
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, json=body, headers={"Authorization": "Bearer wrong"}).status_code == 401
    headers = {"Authorization": f"Bearer {key}"}
    response = client.post(url, json=body, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["choices"][0]["message"]["content"] == "Mock answer"
    assert response.headers["X-Provider"] == "primary"
    assert response.headers["X-Request-ID"]
    assert client.post(url, content="{", headers=headers).status_code == 400
print("Compose smoke test passed")
