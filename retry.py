#!/usr/bin/env python3
"""Retry an OCI Ampere A1 launch from an Ubuntu host with an authenticated OCI CLI."""

import argparse
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime
from itertools import count
from pathlib import Path

INSTANCE_NAME = "always-free-ubuntu"
SHAPE = "VM.Standard.A1.Flex"
RETRY_WINDOW_SECONDS = 15 * 24 * 60 * 60


def log(message):
    print(f"[{datetime.now().astimezone().isoformat(timespec='seconds')}] {message}", flush=True)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--region", required=True)
    parser.add_argument("--availability-domain", required=True)
    parser.add_argument("--compartment", required=True)
    parser.add_argument("--subnet", required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--ssh-public-key", type=Path, default=Path.home() / "target.pub")
    parser.add_argument("--config-file", type=Path, default=Path.home() / ".oci" / "config")
    parser.add_argument("--attempts", type=int, help="Optional cap within the 15-day retry window.")
    parser.add_argument("--interval", type=int, default=300, help="Seconds between attempts.")
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--log-file", type=Path, default=Path.home() / "oci_retry.log")
    args = parser.parse_args()
    if args.interval < 1 or (args.attempts is not None and args.attempts < 1):
        parser.error("--attempts and --interval must be positive")
    if not (args.compartment.startswith(("ocid1.compartment.", "ocid1.tenancy."))
            and args.subnet.startswith("ocid1.subnet.") and args.image.startswith("ocid1.image.")):
        parser.error("--compartment, --subnet and --image require valid OCI IDs")
    return args


def call_oci(command):
    operation = " ".join(command[1:4])
    try:
        return subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace",
                              timeout=120, check=False)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"OCI {operation} timed out after {error.timeout} seconds.") from error
    except OSError as error:
        raise RuntimeError(f"Could not run OCI {operation}: {error}") from error


def read_data(result, operation, *, empty_list=False):
    stdout = result.stdout.strip()
    # OCI CLI emits no JSON when a list response has no items or displayed headers.
    if empty_list and not stdout:
        return []
    try:
        return json.loads(stdout)["data"]
    except (ValueError, KeyError, TypeError) as error:
        detail = result.stderr.strip() or stdout[:240] or "(no output)"
        raise RuntimeError(f"OCI {operation} returned an unreadable response: {error}. "
                           f"CLI output: {detail}") from error


def retry_launch(oci, args):
    deadline = time.monotonic() + RETRY_WINDOW_SECONDS
    base = [
        oci, "compute", "instance",
    ]
    options = [
        "--region", args.region, "--config-file", str(args.config_file),
        "--profile", "DEFAULT", "--auth", "api_key", "--output", "json",
        "--compartment-id", args.compartment, "--display-name", INSTANCE_NAME,
    ]
    lookup = call_oci([*base, "list", *options, "--all"])
    if lookup.returncode:
        detail = lookup.stderr.strip() or lookup.stdout.strip() or "(no output)"
        log(f"OCI instance list failed (exit {lookup.returncode}): {detail}")
        return 1
    instances = read_data(lookup, "instance list", empty_list=True)
    if not isinstance(instances, list):
        raise RuntimeError("OCI instance list returned data that is not a list.")
    for instance in instances:
        state = instance.get("lifecycle-state") if isinstance(instance, dict) else None
        if not isinstance(state, str) or not state:
            raise RuntimeError("OCI instance list returned an instance without a lifecycle state.")
        if state != "TERMINATED":
            log(f"{INSTANCE_NAME} already exists ({state}).")
            return 0

    launch = [
        *base, "launch", *options,
        "--availability-domain", args.availability_domain,
        "--subnet-id", args.subnet, "--image-id", args.image,
        "--shape", SHAPE, "--shape-config", '{"ocpus": 1, "memoryInGBs": 6}',
        "--boot-volume-size-in-gbs", "50", "--no-retry",
        "--ssh-authorized-keys-file", str(args.ssh_public_key),
    ]
    for attempt in count(1):
        if time.monotonic() >= deadline:
            break
        limit = f"/{args.attempts}" if args.attempts is not None else ""
        log(f"Attempt {attempt}{limit}.")
        result = call_oci(launch)
        if result.returncode == 0:
            instance = read_data(result, "instance launch")
            instance_id = instance.get("id") if isinstance(instance, dict) else None
            if not isinstance(instance_id, str) or not instance_id.startswith("ocid1.instance."):
                log("OCI instance launch did not return a valid instance OCID. "
                    "Check OCI Console before restarting.")
                return 1
            log(f"Launch accepted: {instance_id}. Check the instance state in OCI Console.")
            return 0
        error = result.stderr.strip() or result.stdout.strip() or "(no output)"
        log(f"OCI instance launch failed (exit {result.returncode}): {error}")
        if "out of host capacity" not in error.lower():
            log("Stopped. Check OCI Console before restarting.")
            return 1
        if args.attempts is not None and attempt >= args.attempts:
            log(f"No host capacity after {args.attempts} attempts. Stopped.")
            return 2
        if time.monotonic() + args.interval >= deadline:
            break
        log(f"Retrying in {args.interval} seconds.")
        time.sleep(args.interval)
    log("No further attempt fits within the 15-day retry window. Stopped.")
    return 2


def detach(log_path):
    args = [argument for argument in sys.argv[1:] if argument != "--background"]
    with log_path.open("a", encoding="utf-8") as output:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), *args],
            stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    log(f"Background process started (PID {process.pid}). Log: {log_path}")


def main():
    import fcntl

    args = parse_args()
    oci = shutil.which("oci")
    if not oci or not args.config_file.is_file() or not args.ssh_public_key.is_file():
        log("The OCI CLI, OCI config, and SSH public-key file are required.")
        return 1
    lock_path = args.config_file.parent / "oci-a1-retry.lock"
    try:
        if args.background:
            detach(args.log_file)
            return 0
        with lock_path.open("a", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                log("Another retry process is already running.")
                return 1
            return retry_launch(oci, args)
    except (OSError, RuntimeError) as error:
        log(f"Stopped: {error} Check OCI Console before restarting.")
        return 1
    except KeyboardInterrupt:
        log("Stopped. Check OCI Console before restarting.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
