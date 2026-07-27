class CtxgitError(Exception):
    """Base error for expected ctxgit failures."""


class CompatibilityError(CtxgitError):
    """The local Codex format is not safe to write."""


class RolloutError(CtxgitError):
    """A rollout is malformed or violates merge invariants."""


class MergeConflictError(CtxgitError):
    """The requested merge cannot be resolved deterministically."""


class JournalError(CtxgitError):
    """A journal or backup cannot be used safely."""

