"""Daytona EU container quota and organization billing."""
from datetime import datetime, timezone
import math
import sys

from tokenhub.pool import PlatformPool, concurrency


def capacity(cfg, usage):
    """Take the smaller of the project limit and the EU container quota."""
    limit = concurrency(cfg, "daytona")
    region, = [r for r in usage["regionUsage"] if r["regionId"] == cfg["daytona"]["target"]
               and r["sandboxClass"] == "container"]
    size = cfg["per_sandbox"]
    for resource, need in (("Cpu", size["vcpus"]), ("Memory", size["memory_mib"]/1024),
                           ("Disk", size["disk_budget_gib"])):
        maximum = region["max" + resource + "PerSandbox"]
        if maximum is not None and maximum < need:
            raise RuntimeError("Daytona per-sandbox limit too low")
        free = region["total" + resource + "Quota"] - region["current" + resource + "Usage"]
        limit = min(limit, math.floor(free / need))
    if limit < 1:
        raise RuntimeError("No Daytona capacity")
    return limit


class DaytonaPool(PlatformPool):
    platform = "daytona"
    reserve_usd = 1

    def __init__(self, root):
        sys.path.insert(0, str(root.parent/"daytona-codex"))
        try:
            import check
        finally:
            sys.path.pop(0)
        self.api = check

    def available(self, cfg):
        api = self.api
        self.org = api.get(api.api + "/api-keys/current")["organizationId"]
        boxes = api.get(api.api + "/sandbox")
        usage = api.get(api.api + "/organizations/" + self.org + "/usage")
        if (boxes["items"] or boxes.get("nextCursor") or usage["currentSnapshotUsage"] or usage["currentVolumeUsage"]
                or any(r["currentCpuUsage"] or r["currentMemoryUsage"] or r["currentDiskUsage"]
                       for r in usage["regionUsage"])):
            raise RuntimeError("Daytona resources still in use before wave")
        return capacity(cfg, usage)

    def billed_usd(self):
        now = datetime.now(timezone.utc)
        return self.api.get(f"https://analytics.app.daytona.io/organization/{self.org}/usage/aggregated",
                            params={"from":"2026-12-01T00:00:00Z",
                                    "to":now.strftime("%Y-%m-%dT%H:%M:%SZ")})["totalPrice"]
