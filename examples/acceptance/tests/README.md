Put the hidden acceptance tests for a task here (for example tests/test_hidden_rounding.py).
They must live OUTSIDE the target repository, must fail on the base commit, and are copied over a
copy of the worktree only when orq checks the result. The executor never sees them.
