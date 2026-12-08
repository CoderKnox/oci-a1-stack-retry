# OCI A1 stack retry

Run one saved **OCI Resource Manager** stack from an Ubuntu server. This does not create/edit a stack, resize the Intel VM, attach its disk, or upgrade a trial account. No infrastructure is deployed by publishing, cloning, or installing this repo. The installer does not start retries.

## Before starting

- In OCI Console, copy the **Stack OCID** from **Resource Manager → Stacks → your saved A1 stack**. Use its home region (Mumbai: `ap-mumbai-1`). Verify the plan targets **one VM.Standard.A1.Flex** with a compatible, Always Free ARM image and a default or explicit boot disk of **no more than 50 GB**. The code validates at most **2 OCPUs / 12 GB**, but OCI allocates free allowances across the account. In particular, leave room for every existing boot disk and any data volumes. The code does not promise pricing or decide your actual quota.
- Use credentials with the **minimum OCI permissions for that stack** and its target compartment. The default is an OCI **instance principal** on the machine running this tool. An administrator must authorize that specific identity and the Resource Manager and Compute actions it needs. Do not grant tenancy-wide admin rights. If you already have a restricted OCI CLI API profile instead, set `OCI_CLI_AUTH=api_key` and set `OCI_CLI_PROFILE` if needed. Keep all keys/configuration on the server, outside this repo. Do not reuse or copy your Windows SSH login key.
- The safety check permits **one VM creation and no other managed-resource changes**. If the saved stack still needs to create or update its VCN, subnet, routes or security rules, the tool **stops without an Apply**. Review that plan in Oracle and prepare or reference the network manually before using automatic retries. It never switches region or shape, or applies an unreviewed plan. Do not run it from multiple machines or run competing manual Applies.

## Ubuntu setup

```bash
sudo apt update
sudo apt install python3-venv git
git clone https://github.com/CoderKnox/oci-a1-stack-retry.git
cd oci-a1-stack-retry
bash setup.sh
nano ~/.config/oci-a1-stack-retry/config.env
bash setup.sh --check
```

The installer sets up a local Python venv, a pinned OCI CLI, and two systemd user services. The check submits one **Plan** job and never applies it. If OCI reports an unknown default boot size, verify the selected image defaults to at most 50 GB before setting `CONFIRM_IMAGE_DEFAULT_BOOT=yes`. Set `CONFIRM_FREE_QUOTA=yes` only after confirming the actual free quota and reviewing a passing check.

```bash
# Enable this only if the worker should run after you log out:
sudo loginctl enable-linger "$USER"
bash setup.sh --start
journalctl --user -u oci-a1-stack-retry -f
```

The worker starts its first attempt immediately. After a confirmed **Out of host capacity** failure, it waits a random **15–20 minutes** before attempting again. It never overlaps its jobs. It stops on any other failure, after **seven days from first start**, when a plan has nothing to create, or when a successful Apply has produced a **RUNNING** VM. If a successful Apply is not verifiable, or the process was interrupted after sending an Apply, it stops for manual inspection rather than sending another. An OCI job already submitted shortly before expiry or a local stop may still finish. The deadline and terminal outcome persist locally across reboots. No public endpoint, extra service, or new directory outside the user’s machine is provisioned by setup.

```bash
bash setup.sh --stop
```

This stops future retries without deleting or canceling Oracle resources. Check the Resource Manager job list for any job already submitted. Keep the state file until you have reconciled the stack if you plan to start a new seven-day run.

## Tests and references

```bash
python3 -m unittest discover -s tests -v
```

- [Resource Manager and one-job locking](https://docs.oracle.com/en-us/iaas/Content/ResourceManager/Concepts/resourcemanager.htm)
- [Securing Resource Manager](https://docs.oracle.com/en-us/iaas/Content/Security/Reference/resourcemanager_security.htm)
- [Always Free limits](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
