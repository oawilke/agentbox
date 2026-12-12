Request access to a specific HOST directory only when required for the user’s task. Use
the guest working directory and existing /linked folders first. Do NOT use this by
default to explore more of the project, discover unrelated files, or broaden access
speculatively. Give a concrete task-related reason.

A person must approve on the host. A new mount restarts the container and resumes the
saved session. The call waits for the decision automatically; do not poll or end the
task merely because approval is pending.

Session access lasts only until this launcher exits; permanent access survives later
launches.
