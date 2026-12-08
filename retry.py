#!/usr/bin/env python3
"""Bounded OCI Resource Manager retries; run in dry-run mode first."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
import time

DAYS = 7 * 86400
MIN_INTERVAL = 15 * 60
MAX_INTERVAL = 20 * 60
ACTIVE = {"ACCEPTED", "IN_PROGRESS", "CANCELING", "CANCELLING"}
CAPACITY = re.compile(r"\bout of (?:host )?capacity\b", re.I)

class Stop(Exception):
    pass

def log(message):
    print(time.strftime("%Y-%m-%d %H:%M:%S %Z"), message, flush=True)

def capacity_only(logs):
    logs = re.sub(r"\x1b\[[0-9;]*m", "", logs)
    errors = re.split(r"(?im)^.*?\bError:\s*", logs)[1:]
    if errors:
        return all(CAPACITY.search(block) for block in errors)
    return bool(CAPACITY.search(logs)) and not re.search(
        r"\b(unauthorized|not authorized|not authenticated|quota exceeded|limit exceeded|"
        r"too many requests|invalid parameter|forbidden|permission denied)\b", logs, re.I)


def one_block(value):
    if isinstance(value, dict):
        return value
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        return value[0]
    return {}

def validate(plan):
    if plan.get("errored") or plan.get("complete") is False:
        raise Stop("Plan did not complete.")
    changes = []
    for resource in plan.get("resource_changes", []):
        actions = resource.get("change", {}).get("actions")
        if actions == ["no-op"] or (resource.get("mode") == "data" and actions == ["read"]):
            continue
        changes.append(resource)
    if not changes:
        return None
    if len(changes) != 1:
        raise Stop("Plan must create exactly one VM, with no other changes.")
    item = changes[0]
    change = item["change"]
    if item.get("mode") != "managed" or item.get("type") != "oci_core_instance" or change.get("actions") != ["create"]:
        raise Stop("Plan would change, destroy, replace, or create a non-VM resource.")
    values = change.get("after") or {}
    config = one_block(values.get("shape_config"))
    source = one_block(values.get("source_details"))
    unknown = change.get("after_unknown") or {}
    source_unknown = one_block(unknown.get("source_details"))
    try:
        cores = float(config["ocpus"])
        memory = float(config["memory_in_gbs"])
        boot_size = float(source.get("boot_volume_size_in_gbs") or 50)
        boot_vpu = float(source.get("boot_volume_vpus_per_gb") or 10)
    except (ValueError, TypeError, KeyError):
        raise Stop("The plan does not establish known CPU, RAM, and boot values.")
    if values.get("shape") != "VM.Standard.A1.Flex" or not (1 <= cores <= 2 and cores <= memory <= 12):
        raise Stop("Only A1 Flex at up to 2 OCPUs and 12 GB is allowed.")
    if str(source.get("source_type") or "").lower() != "image" or not source.get("source_id") or unknown.get("source_details") is True:
        raise Stop("The new VM must use a known image, not an existing boot volume.")
    if source_unknown.get("boot_volume_size_in_gbs") and not source.get("boot_volume_size_in_gbs"):
        # OCI may mark the default as computed. Fail closed for any override
        # that is not explicitly known; the verified image must have a <=50 GB default.
        if os.environ.get("CONFIRM_IMAGE_DEFAULT_BOOT") != "yes":
            raise Stop("The image default boot size is unknown in the plan. Verify it is <=50 GB, then set CONFIRM_IMAGE_DEFAULT_BOOT=yes.")
    if not (0 < boot_size <= 50 and 0 <= boot_vpu <= 10):
        raise Stop("Boot volume must be at most 50 GB and Balanced or lower.")
    if (values.get("capacity_reservation_id") or values.get("dedicated_vm_host_id")
            or values.get("is_preemptible") or values.get("preemptible_instance_config")):
        raise Stop("Only regular on-demand capacity is allowed.")
    image = os.environ.get("EXPECTED_IMAGE_OCID")
    if image and source.get("source_id") != image:
        raise Stop("Image does not match EXPECTED_IMAGE_OCID.")
    return values

class Client:
    def __init__(self, region):
        self.base = [os.environ.get("OCI_BIN", "oci"), "--region", region, "--no-retry", "--output", "json"]
        self.base += ["--auth", os.environ.get("OCI_CLI_AUTH", "instance_principal")]
        self.base += ["--profile", os.environ.get("OCI_CLI_PROFILE", "DEFAULT")]

    def run(self, *args):
        result = subprocess.run(self.base + list(args), capture_output=True, text=True, timeout=75, check=False)
        if result.returncode:
            details = result.stderr
            status = re.search(r'"status"\s*:\s*(\d+)', details)
            suffix = (" (HTTP " + status.group(1) + ")") if status else ""
            raise Stop("OCI command failed: " + " ".join(args[:3]) + suffix + ". Check the OCI Console.")
        return result.stdout

    def job(self, command, *args):
        return self.run("resource-manager", "job", command, *args)

    def data(self, command, *args):
        return json.loads(self.job(command, *args))["data"]

    def file(self, command, job, *args):
        with tempfile.TemporaryDirectory(prefix="oci-a1-") as directory:
            p = Path(directory) / "result.json"
            self.job(command, "--job-id", job, "--file", str(p), *args)
            return json.loads(p.read_text(encoding="utf-8"))

def save_state(path, state):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state), encoding="utf-8")
    temp.replace(path)

def no_active_job(client, stack):
    jobs = client.data("list", "--stack-id", stack, "--limit", "30")
    if any(job.get("lifecycle-state") in ACTIVE for job in jobs):
        raise Stop("A job is already active for this stack; no new job was submitted.")

def wait_job(client, job, deadline):
    while time.time() < deadline:
        info = client.data("get", "--job-id", job)
        status = info["lifecycle-state"]
        if status not in ACTIVE:
            return status
        time.sleep(10)
    raise Stop("Wait limit reached; check the existing job in OCI before doing anything else.")

def wait_running(client, job, deadline):
    state = client.file("get-job-tf-state", job)
    instances = [inst["attributes"]["id"] for res in state["resources"]
                 if res.get("mode") == "managed" and res.get("type") == "oci_core_instance"
                 for inst in res.get("instances", [])]
    if len(instances) != 1:
        raise Stop("Apply succeeded; confirm the instance manually. No further attempts will run.")
    while time.time() < deadline:
        response = client.run("compute", "instance", "get", "--instance-id", instances[0])
        status = json.loads(response)["data"]["lifecycle-state"]
        if status == "RUNNING":
            return
        if status not in {"PROVISIONING", "STARTING", "CREATING"}:
            break
        time.sleep(10)
    raise Stop("Apply succeeded but RUNNING was not verified. Check the existing VM; no retry was submitted.")

def attempt(client, stack, state, path, deadline, dry_run):
    if time.time() >= deadline:
        raise Stop("Retry window ended.")
    no_active_job(client, stack)
    plan = client.data("create-plan-job", "--stack-id", stack, "--display-name", "a1-retry-plan")["id"]
    if wait_job(client, plan, min(deadline, time.time() + 1800)) != "SUCCEEDED":
        raise Stop("Plan failed. Check its logs in OCI; no apply submitted.")
    values = validate(client.file("get-job-tf-plan", plan, "--tf-plan-format", "JSON"))
    if values is None:
        return "no_changes"
    log("Plan permits exactly one A1 Flex VM; no replacement or deletion.")
    if dry_run:
        return "plan_ok"
    if time.time() >= deadline:
        raise Stop("Retry window ended before apply.")
    # A crash or timed-out submit can leave a live job. Persist the intent first;
    # restarting after that ambiguity requires manual reconciliation, not a second Apply.
    state["apply_in_flight"] = True
    save_state(path, state)
    job = client.data("create-apply-job", "--stack-id", stack,
                      "--execution-plan-strategy", "FROM_PLAN_JOB_ID",
                      "--execution-plan-job-id", plan, "--display-name", "a1-retry-apply")["id"]
    state["apply_job"] = job
    save_state(path, state)
    status = wait_job(client, job, min(deadline, time.time() + 1800))
    if status == "SUCCEEDED":
        state["apply_completed"] = True
        save_state(path, state)
        wait_running(client, job, min(deadline, time.time() + 600))
        return "running"
    if status == "FAILED" and capacity_only(client.job("get-job-logs-content", "--job-id", job)):
        state["apply_in_flight"] = False
        return "capacity"
    raise Stop("Apply did not succeed and was not an Out of host capacity failure. Check OCI job logs.")

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="Enable the bounded retry loop; otherwise run one plan.")
    args = parser.parse_args()
    stack = os.environ.get("STACK_OCID", "")
    region = os.environ.get("OCI_REGION", "ap-mumbai-1")
    if not re.fullmatch(r"ocid1\.ormstack\.[A-Za-z0-9.-]+\.[A-Za-z0-9_-]+", stack) or not re.fullmatch(r"[a-z]{2,5}(?:-[a-z0-9]+)+-\d+", region):
        raise Stop("Set STACK_OCID and OCI_REGION in your private configuration.")
    if args.apply and os.environ.get("CONFIRM_FREE_QUOTA") != "yes":
        raise Stop("Verify home region, compatible image, and remaining Always Free compute/disk quota, then set CONFIRM_FREE_QUOTA=yes.")
    client = Client(region)
    if not args.apply:
        outcome = attempt(client, stack, {}, None, time.time() + 1800, True)
        log("Dry run: " + outcome + ". No resources created.")
        return
    import fcntl
    os.umask(0o077)
    root = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "oci-a1-stack-retry"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    slug = hashlib.sha256((region + ":" + stack).encode()).hexdigest()[:16]
    path = root / (slug + ".json")
    with (root / (slug + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop("This worker is already running on this host.")
        now = time.time()
        state = json.loads(path.read_text()) if path.exists() else {"deadline": now + DAYS, "next": now}
        if state.get("outcome") or state.get("apply_in_flight"):
            log("Run already stopped, or an earlier apply needs manual checking. No new job.")
            return
        save_state(path, state)
        deadline = state["deadline"]
        while time.time() < deadline:
            if state["next"] >= deadline:
                break
            time.sleep(max(0, state["next"] - time.time()))
            if time.time() >= deadline:
                break
            try:
                outcome = attempt(client, stack, state, path, deadline, False)
            except (Stop, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as err:
                state["outcome"] = "manual_check"
                save_state(path, state)
                raise Stop(str(err) if isinstance(err, Stop) else "Could not verify OCI result; check the existing job before retrying.")
            if outcome != "capacity":
                state["outcome"] = outcome
                save_state(path, state)
                log("Stopped: " + outcome + ".")
                return
            delay = random.randint(MIN_INTERVAL, MAX_INTERVAL)
            state["next"] = time.time() + delay
            save_state(path, state)
            log("Out of host capacity. Next attempt in " + str(delay // 60) + " minutes.")
        state["outcome"] = "expired"
        save_state(path, state)
        log("Seven-day retry window ended.")

if __name__ == "__main__":
    try:
        main()
    except Stop as err:
        log("Stopped: " + str(err))
        sys.exit(2)
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        log("Stopped: an OCI command or local state could not be verified. No automatic retry.")
        sys.exit(2)
