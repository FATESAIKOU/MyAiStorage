"""The exit codes of the `aicomm` command: one definition, shared by its modules.

The codes are the command's contract (docs/aicomm.md), so they live in one small module
of their own instead of inside the spool data format. Nothing here but the five numbers;
the standard library is the only thing this module may depend on.
"""

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_BACKEND = 2
EXIT_TIMEOUT = 3
# `--require-wake`: the message is delivered, but somebody was not woken. Never resend.
EXIT_NOT_WOKEN = 4
