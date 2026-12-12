"""The exit codes of the `aicomm` command: one definition, shared by its modules.

The codes are the command's contract (docs/aicomm.md), so they live in one small module
of their own instead of inside the spool data format. Nothing here but the numbers;
the standard library is the only thing this module may depend on.
"""

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_BACKEND = 2
EXIT_TIMEOUT = 3
# `--require-wake`: the message is delivered, but somebody was not woken. Never resend.
EXIT_NOT_WOKEN = 4
# `send --direct` (#701 B1): nothing was sent - the sidecar refused it explicitly, or it never
# got a connection - so resending is safe.
EXIT_REFUSED = 5
# `send --direct`: the sidecar may have taken the poke and we cannot tell. Never resend.
EXIT_UNKNOWN = 6
# `backfill` (#701 B2): at least one named record was not backfilled and needs a person -
# it is not `delivered`, it is corrupt, or it is not in the outbox. Nothing was posted for it.
EXIT_BACKFILL_MANUAL = 7
# `inbox` (#759): no explicit ANGAREION_IDENTITY, so nothing was read and no cursor was touched.
EXIT_NO_IDENTITY = 8
