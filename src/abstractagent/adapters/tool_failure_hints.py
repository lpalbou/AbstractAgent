"""Reading a tool result as a failure. Nothing here speaks to the model.

History, because it is the reason this module is now one predicate.

2026-08-21: the loop said nothing useful when a call failed. A model called
`open_attachment(artifact_id="a1", handle="attachment")` twelve times and was
never told it had invented the value.

2026-08-22: the first answer classified the error TEXT with patterns and
attached a canned cause and a canned fix per class. Measured on three days of
runs (2026-11-17): 44 notes, and 31 of the 34 about a failed shell command told
the model either "that is a SERVICE-side failure … the same call is the right
call" (the pattern had matched `timeout=60` in the model's own echoed script;
the real failure was a bug in that script) or that its command "may be an
invented value" (every shell command is new text). All of it arrived under
"[Operator guidance — this amends the task; the final answer must satisfy it]".

2026-11-17, operator: "never say something that generic to the llm. always
build a dynamic and informative and accurate error response to the llm." A
second version kept one exact fact ("the tool's error quotes a value you
passed, and that text is in nothing you were given"). Replayed on recorded
runs it still misled: it flagged the path of a file that exists, because the
model had joined a directory and a file name it was given separately; and it
was false across turns, where earlier tool results are not replayed.

The lesson: the loop cannot say what a failure means, or which argument it is
about — only the tool knows. So the loop adds NOTHING to a failed call's
reply. The tool's reply is the error response, and making it specific is the
tool's job. What the loop does know is what it did itself: when it refuses to
run an identical call again it says so, quoting what that call returned
(`react_runtime._refusal_reply`).
"""

from __future__ import annotations

import re
from typing import Any

__all__ = ["output_reads_as_error"]


# Tools written before the executor normalised failures can return
# `success: True` with an error sentence as the body. The repeat guard's
# "every answer failed" test reads those as failures. Deliberately anchored at
# the START of the text: a tool that merely mentions the word "error" in a
# long report is not failing.
_ERROR_LEAD = re.compile(r"(?is)^\s*(?:\[[^\]]{1,40}\]\s*:?\s*)?(error\b|failed\b|exception\b|traceback\b|fatal\b)")


def output_reads_as_error(text: Any) -> bool:
    """True when a result's TEXT announces a failure, whatever the flag says."""
    if not isinstance(text, str) or not text.strip():
        return False
    return bool(_ERROR_LEAD.match(text))
