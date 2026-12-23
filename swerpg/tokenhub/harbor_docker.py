"""Per-attempt egress policy for Docker Cloud Sandboxes REST v0."""
import json
from pathlib import Path
from urllib.parse import quote

from experiment_results import atomic
from run_attempt import sandbox_lifetime

POLICIES = "https://public-api.docker.com/v0/policies"
DESTINATIONS = ["**", "0.0.0.0/0", "::/0"]


def policy_url(policy_id):
    return POLICIES + "/" + quote(policy_id, safe="")


def effective_policy(api, box):
    # A successful create alone does not confirm which rules took effect.
    response = api.s.get(box.u+"/network-policy", timeout=12)
    response.raise_for_status()
    policy = response.json()["effective"]
    denied = [item["network"] for item in policy["deny_networks"] if item["layer"] == "attached"]
    if policy["mode"] != "deny_all" or not set(DESTINATIONS).issubset(denied):
        raise RuntimeError("Docker Cloud did not confirm the attached deny policy")
    return dict(mode=policy["mode"], denied=denied)


def create(api, out, resources):
    # The account's Open allow rule is additive. An explicit attached deny wins.
    payload = dict(display_name="swerpg-" + out.name[-32:], applies_to="attached_sandboxes",
                   rules=[dict(decision="deny", actions=["connect_tcp", "connect_udp"],
                               targets=DESTINATIONS)])
    response = api.s.post(POLICIES, json=payload, timeout=15)
    response.raise_for_status()
    policy = response.json()
    atomic(out/"policy.id", policy["id"])
    if policy.get("applies_to") != "attached_sandboxes":
        raise RuntimeError("Unexpected Docker policy scope")
    body = dict(resources, policy_ids=[policy["id"]], timeout_seconds=sandbox_lifetime("agent"),
                on_timeout="delete")
    response = api.s.post(api.url, json=body, timeout=60)
    response.raise_for_status()
    box = api.Box(response.json()["id"])
    atomic(Path("agent.id"), box.id)
    api.wait(response)
    atomic(out/"docker-policy.json", json.dumps(effective_policy(api, box), indent=2))
    return box


def remove_policy(api, out):
    path = out/"policy.id"
    if not path.exists():
        return
    url = policy_url(path.read_text())
    # Called only after the sandbox has been confirmed gone.
    api.s.delete(url, timeout=15).raise_for_status()
    if api.s.get(url, timeout=15).status_code != 404:
        raise RuntimeError("Docker policy deletion unconfirmed " + path.read_text())
