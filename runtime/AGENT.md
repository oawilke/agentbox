# Agentbox workspace

Shared host folders are under `/linked/<name>`. Run `ls /linked` to see the
available names. Use these guest paths, not paths from the host filesystem.
Read a linked project's own AGENTS.md or CLAUDE.md before editing its files.
Some shares are read-only; excluded subfolders are intentionally inaccessible.
Folders containing exclusions cannot be moved or removed. Cross-directory
renames may return EXDEV at mount boundaries; for allowed files, copy successfully
before deleting the source when a move needs that fallback.

Your persistent working directory is `/agent-data/work`. Keep notes, scratch
files, and other session data here. Edit shared project files in their linked
folder. Agent settings and logins also persist separately in `/agent-data`.

Request additional folders only when a specific task requires them, not for
routine exploration. Host commands require a separate human approval every time.
