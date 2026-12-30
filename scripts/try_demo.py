"""Send a short manual request using the locally saved demo access file."""
import argparse
import json
from pathlib import Path

import httpx


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('prompt', nargs='?', default='Say hello in one short sentence.')
    args = parser.parse_args()
    path = Path(__file__).resolve().parents[1] / 'artifacts/demo-access.json'
    access = json.loads(path.read_text())
    with httpx.Client(timeout=60) as client:
        response = client.post(access['gateway_url'].rstrip('/') + '/v1/chat/completions',
                               headers={'Authorization': 'Bearer ' + access['gateway_key']},
                               json={'model': 'default', 'messages': [
                                   {'role': 'user', 'content': args.prompt}], 'max_tokens': 64})
    print(f"HTTP {response.status_code}; provider: {response.headers.get('X-Provider', 'n/a')}")
    print(json.dumps(response.json(), indent=2))
    response.raise_for_status()


if __name__ == '__main__':
    main()
