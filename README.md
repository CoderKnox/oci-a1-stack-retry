# OCI A1 retry

Run directly from your existing Ubuntu VM over SSH. This Python script uses the
authenticated OCI CLI to launch one Ampere A1 VM in the supplied compartment and
subnet. It requests **1 OCPU, 6 GB of RAM, and a 50 GB boot volume**.

Before starting, confirm that the region is your tenancy home region and that
this VM fits your remaining compute and boot-volume allowance. Check the image
is an Always Free eligible ARM image for the region. Stop any older retry job
and check OCI Console for an instance or a launch still in progress.
[Oracle Always Free limits](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)

## Start over SSH

1. Clone this repo on the Ubuntu VM, or run `git pull --ff-only` if it is already
   checked out.
2. Activate the environment containing the OCI CLI. Verify your existing API
   signing key and keep the new instance's SSH public key at `~/target.pub`.
   Use the SSH key associated with the client that will connect to the new VM.

   ```bash
   oci os ns get --config-file "$HOME/.oci/config" --profile DEFAULT --auth api_key
   ```

3. Set `REGION`, `AD`, `COMPARTMENT`, `SUBNET`, and `IMAGE` for your target.
   In the same shell, start the job with one Python invocation:

   ```bash
   python3 retry.py --background \
     --region "$REGION" --availability-domain "$AD" \
     --compartment "$COMPARTMENT" --subnet "$SUBNET" --image "$IMAGE"
   ```

The first attempt runs immediately. On `Out of host capacity`, the job waits
five minutes and tries again. It starts no new launch requests 15 days after
the worker starts. Use `--attempts` to set a lower cap for a particular run.
A successful launch request ends the job. Check the instance lifecycle state
in OCI Console before connecting. Other failures, including a request timeout,
end the job for manual inspection.

The process checks for an existing `always-free-ubuntu` instance in the
target compartment. It holds a local lock while it runs. The process stays in
the background after SSH disconnects while the Ubuntu VM remains running.
To follow its output:

```bash
tail -f ~/oci_retry.log
```

The log identifies the failing OCI command and includes the CLI error message.
For live terminal output, run the same Python command with `--background` omitted.

The start command prints its process ID. To stop future attempts, send that
process `SIGTERM`. Inspect OCI Console for a request already submitted before
starting again.

## Tests

```bash
python3 -m unittest discover -s tests -v
```
