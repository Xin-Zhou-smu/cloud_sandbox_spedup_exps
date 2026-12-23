"""E2B account admission for the private 4 CPU template."""
from pathlib import Path
import requests
from dotenv import dotenv_values

from tokenhub.pool import PlatformPool, concurrency


class E2BPool(PlatformPool):
    platform = "e2b"

    def __init__(self, root):
        self.key = dotenv_values(Path.home()/".config/cloud-sandbox/credentials.env")["E2B_API_KEY"]

    def available(self, cfg):
        response = requests.get("https://api.e2b.app/v2/sandboxes",
                                headers={"X-API-Key":self.key}, timeout=15, allow_redirects=False)
        response.raise_for_status()
        if response.json() != []:
            raise RuntimeError("E2B resources still in use before wave")
        return concurrency(cfg, self.platform)
