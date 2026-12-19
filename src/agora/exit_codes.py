"""The exit codes of the `agora` command (leaf: stdlib only).

One place for every `EXIT_*`: `cli` re-exports them under the same names, `session_writeback`,
`remote_exit`, `show_remote` and `lease_cli` take them from here, so none keeps a copy (#744 C1b).
"""

EXIT_INPUT = 1       # cannot be done: unknown id, nothing to import, no ids (or a lone source that is already a merge), no --yes, has children
EXIT_ERROR = 2       # header, Drive, agent or unexpected error (argparse usage errors are 2 too)
EXIT_IN_OUTBOX = 3   # saved locally, not on Drive yet (N13)
EXIT_LOCKED = 4      # this Session is being continued by another run (#54); not an input error
EXIT_AGENT_FAILED = 5  # `continue`'s agent child died (#76); stderr has `agora-agent-failed rc=<code>`
EXIT_CAS_CONFLICT = 6  # `edit --expect-*`: an expectation did not hold, nothing written (#684); stderr `agora-cas-conflict <id>`
EXIT_LEASE_CONFLICT = 7  # #695 C-8: another machine holds the session, or the write was over a version that is gone; stderr `agora-lease-conflict <id>`
EXIT_LEASE_UNVERIFIED = 8  # #695 C-8: the lease or the base could not be confirmed; nothing written; stderr `agora-lease-unverified <id>`
EXIT_LOCAL_MISS = 9    # #744 C-4: `show --local-only`: no mirror document here (says nothing about the cloud); stderr `agora-local-miss <id>`
EXIT_LOCAL_ERROR = 10  # #744 C-5: `show --local-only`: the local document is unreadable or inconsistent; stderr `agora-local-error <id>`
EXIT_DEADLINE = 11     # #744 C-13: a remote read / write-back check ran out of its deadline (`agora-deadline …`)
EXIT_RATE_LIMITED = 12  # #744 C1c (C-32, C-39): Drive rate limit; stderr `agora-rate-limited` (once per command, C-73); `capabilities` `cli.rate_limited_exit_code`
EXIT_REMOTE_OFFLINE = 13  # #744 C-13: the remote cannot be reached (`agora-remote-offline`)
EXIT_REMOTE_MISS = 14  # #744 C-13: the remote says there is no such session (`agora-remote-miss`)
