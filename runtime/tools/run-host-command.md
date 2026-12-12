Request a command on the HOST, outside Docker, only when the task needs a host
operation. Use the guest shell for ordinary project work.

EVERY invocation requires a new single-use human approval, including repeats of an
identical command. No approvals are saved.

The default working directory is host_command_root from this project’s
.agentbox/config.json, or the project directory if unset. Pass an argument array; there
is no implicit shell.

This call waits for human approval AND command execution, then returns the actual output
and exit code. Keep the task active until the result arrives and report it. There is no
separate status-fetch step. Do not resubmit a command just because approval is pending.
