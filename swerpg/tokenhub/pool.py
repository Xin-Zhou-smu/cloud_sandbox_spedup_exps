"""One platform per pool. Only the archive index is shared across platforms."""
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path

from experiment_results import PLATFORMS, atomic, read, refresh

CONFIG = Path(__file__).resolve().parents[2] / "sandbox_resources.json"
LIMITS = {"daytona": 25, "e2b": 10, "docker": 10}


def concurrency(cfg, platform):
    limit = cfg["max_concurrency"][platform]
    if type(limit) is not int or not 1 <= limit <= LIMITS[platform]:
        raise ValueError(f"Invalid {platform} concurrency limit")
    return limit


@contextmanager
def platform_lock(root, platform):
    if platform not in PLATFORMS:
        raise ValueError("Unknown pool")
    with (root/f".th-{platform}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield lock.fileno()


def check_spending(cfg, platform, billed, historical, reserved):
    if datetime.now(timezone.utc).strftime("%Y-%m") != "2026-12":
        raise RuntimeError("Reconcile billing period")
    amounts = [historical, reserved]
    if billed is not None:
        amounts.append(billed)
    if (platform == "daytona" and billed is None) or not all(math.isfinite(v) and v >= 0 for v in amounts):
        raise RuntimeError(f"{platform} spend unavailable")
    if max(historical, billed or 0) + reserved + 5 >= cfg["hard_stop_usd"][platform]:
        raise RuntimeError(f"{platform} budget insufficient for reserved attempts")


def history_usd(root, platform):
    total = 0
    for path in root.glob(f"*/*/*/*/*/{platform}/*/*/metadata.json"):
        m = read(path)
        if "running" in path.parts or m.get("cleanup") not in ("verified_deleted", "not_started"):
            raise RuntimeError(f"Check previous {platform} resources")
        minimum = .25 if "sandbox-capacity" in path.parts else 1
        total += max(minimum, m.get("sandbox_cost_usd") or 0)
    return total


class PlatformPool:
    """Provider adapters supply their own preflight and optional live billing."""
    # $1 per previous full attempt. For new 30-minute E2B/Docker jobs, $0.50
    # covers over an hour at the configured rates, including the grader.
    reserve_usd = .50

    def billed_usd(self):
        return None

    def run_waves(self, root, log, cfg, items, attempt, fd):
        platform = self.platform
        while items:
            if (log/"STOP").exists() or (log/"BUDGET_STOP").exists():
                raise SystemExit("paused")
            refresh()
            history = history_usd(root, platform)
            count = min(concurrency(cfg, platform), self.available(cfg), len(items))
            if count < 1:
                raise RuntimeError(f"No {platform} capacity")
            reserved = count * self.reserve_usd
            try:
                billed = self.billed_usd()
                check_spending(cfg, platform, billed, history, reserved)
            except Exception:
                (log/"BUDGET_STOP").touch()
                raise
            wave, items = items[:count], items[count:]
            reservation = json.dumps(dict(platform=platform, positions=[n for n,_ in wave],
                                     reserved_usd=reserved, historical_usd=history, billed_usd=billed))
            atomic(log/"wave.json", reservation)
            atomic(log/f"wave-{wave[0][0]:03}.json", reservation)
            with ThreadPoolExecutor(max_workers=count) as workers:
                futures = [workers.submit(attempt, item, fd) for item in wave]
                pending = futures
                while pending:
                    _, pending = wait(pending, timeout=15)
                    if pending:
                        try:
                            check_spending(read(CONFIG), platform, self.billed_usd(), history, reserved)
                        except Exception:
                            (log/"BUDGET_STOP").touch()
                            raise
                for future in futures:
                    future.result()


def verify_worker(root, log, cfg):
    platform = os.environ["TH_PLATFORM"]
    fd = int(os.environ["TH_POOL_FD"])
    if not os.path.samestat(os.fstat(fd), (root/f".th-{platform}.lock").stat()):
        raise ValueError(f"Wrong {platform} supervisor lock")
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    wave = read(log/"wave.json")
    positions = wave["positions"]
    if (wave["platform"] != platform or log.name != (root/f"tokenhub-current-{platform}").read_text().strip()
            or (log/"STOP").exists() or (log/"BUDGET_STOP").exists()
            or not 1 <= len(positions) <= concurrency(cfg, platform)
            or int(os.environ["TH_POSITION"]) not in positions):
        raise RuntimeError(f"Not in the admitted {platform} wave")
    check_spending(cfg, platform, wave["billed_usd"], wave["historical_usd"], wave["reserved_usd"])
