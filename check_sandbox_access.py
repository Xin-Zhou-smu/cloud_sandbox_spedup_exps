"""Check cloud sandbox list permissions without creating resources."""
from pathlib import Path
import requests

def main():
    config = Path.home() / ".config/cloud-sandbox/credentials.env"
    keys = {}
    for line in config.read_text().splitlines():
        key, _, value = line.partition("=")
        keys[key.strip()] = value.strip().strip("\"'")
    failed = False
    for name, url, header, prefix in [
        ("DAYTONA", "https://app.daytona.io/api/sandbox", "Authorization", "Bearer "),
        ("E2B", "https://api.e2b.app/v2/sandboxes", "X-API-Key", ""),
    ]:
        token = keys.get(name + "_API_KEY")
        if not token:
            print(name, "missing key")
            failed = True
            continue
        try:
            with requests.get(url, headers={header: prefix + token}, timeout=10,
                              allow_redirects=False) as response:
                ok = response.status_code == 200 and isinstance(response.json(), (dict, list))
                print(name, "HTTP", response.status_code, "OK" if ok else "check failed")
                failed |= not ok
        except (requests.RequestException, ValueError) as error:
            print(name, type(error).__name__)
            failed = True
    return int(failed)

if __name__ == "__main__":
    raise SystemExit(main())
