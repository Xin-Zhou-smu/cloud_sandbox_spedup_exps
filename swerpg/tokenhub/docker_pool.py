"""Docker Cloud account admission and pacing for its file API."""
import fcntl
from pathlib import Path
import time

import requests
from dotenv import dotenv_values
from tokenhub.pool import PlatformPool, concurrency


class DockerPool(PlatformPool):
    platform = "docker"

    def __init__(self, root):
        self.keys = dotenv_values(Path.home()/".config/cloud-sandbox/credentials.env")

    def available(self, cfg):
        auth = requests.post("https://hub.docker.com/v2/auth/token",
                             json={"identifier": self.keys["DOCKER_API_USERNAME"],
                                   "secret": self.keys["DOCKER_API_PAT"]}, timeout=12, allow_redirects=False)
        auth.raise_for_status()
        response = requests.get("https://public-api.docker.com/v0/sandboxes",
                                headers={"Authorization": "Bearer "+auth.json()["access_token"]},
                                timeout=12, allow_redirects=False)
        response.raise_for_status()
        if response.json()["total_count"] != 0:
            raise RuntimeError("Docker Cloud resources still in use before wave")
        return concurrency(cfg, self.platform)


def pace_files(session, log):
    """Space file requests across worker processes. Never delay deletion or retry a 429."""
    request = session.request

    def paced(method, url, **kwargs):
        if url.partition("?")[0].endswith("/files/content"):
            with (log/".docker-files").open("a+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                lock.seek(0)
                previous = float(lock.read() or 0)
                time.sleep(max(0, min(.5, previous + .5 - time.monotonic())))
                lock.seek(0)
                lock.truncate()
                lock.write(str(time.monotonic()))
        return request(method, url, **kwargs)

    session.request = paced
