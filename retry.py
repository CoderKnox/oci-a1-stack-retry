#!/usr/bin/env python3
"""Retry an OCI Ampere A1 launch from an Ubuntu host with an authenticated OCI CLI."""

import argparse
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

INSTANCE_NAME = "always-free-ubuntu"
SHAPE = "VM.Standard.A1.Flex"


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
    parser.add_argument("--attempts", type=int, default=72)
    parser.add_argument("--interval", type=int, default=300, help="Seconds between attempts.")
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--log-file", type=Path, default=Path.home() / "oci_retry.log")
    args = parser.parse_args()
    if args.attempts < 1 or args.interval < 1:
        parser.error("--attempts and --interval must be positive")
    if not (args.compartment.startswith(("ocid1.compartment.", "ocid1.tenancy."))
            and args.subnet.startswith("ocid1.subnet.") and args.image.startswith("ocid1.image.")):
        parser.error("--compartment, --subnet and --image require valid OCI IDs")
    return args


def call_oci(command):
    return subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)


def retry_launch(oci, args):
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
        log(lookup.stderr.strip() or lookup.stdout.strip() or "OCI instance lookup failed.")
        return 1
    for instance in json.loads(lookup.stdout)["data"]:
        if instance["lifecycle-state"] != "TERMINATED":
            log(f"{INSTANCE_NAME} already exists ({instance['lifecycle-state']}).")
            return 0

    launch = [
        *base, "launch", *options,
        "--availability-domain", args.availability_domain,
        "--subnet-id", args.subnet, "--image-id", args.image,
        "--shape", SHAPE, "--shape-config", '{"ocpus": 1, "memoryInGBs": 6}',
        "--boot-volume-size-in-gbs", "50", "--no-retry",
        "--ssh-authorized-keys-file", str(args.ssh_public_key),
    ]
    for attempt in range(1, args.attempts + 1):
        log(f"Attempt {attempt}/{args.attempts}.")
        result = call_oci(launch)
        if result.returncode == 0:
            instance_id = json.loads(result.stdout)["data"]["id"]
            if not isinstance(instance_id, str) or not instance_id.startswith("ocid1.instance."):
                log("Launch returned an unexpected result. Check OCI Console before restarting.")
                return 1
            log(f"Launch accepted: {instance_id}. Check the instance state in OCI Console.")
            return 0
        error = (result.stderr or result.stdout).strip()
        log(error or "OCI launch did not return an error message.")
        if "out of host capacity" not in error.lower():
            log("Stopped. Check OCI Console before restarting.")
            return 1
        if attempt < args.attempts:
            log(f"Retrying in {args.interval} seconds.")
            time.sleep(args.interval)
    log(f"No host capacity after {args.attempts} attempts. Stopped.")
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
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as error:
        log(f"Stopped after an unexpected result ({type(error).__name__}). "
            "Check OCI Console before restarting.")
        return 1
    except KeyboardInterrupt:
        log("Stopped. Check OCI Console before restarting.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
