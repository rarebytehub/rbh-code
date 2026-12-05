
from __future__ import annotations

import hashlib
import json
from collections import deque
from dataclasses import dataclass

from rbhcode.models.base import ToolCall
from rbhcode.tools.base import ToolResult

WINDOW = 24
MAX_PERIOD = 3


@dataclass
class LoopVerdict:
    level: str
    message: str
    summary: str


def _entry(call: ToolCall, result: ToolResult) -> tuple[str, str, bool]:
    args = json.dumps(call.arguments, sort_keys=True, default=str)
    digest = hashlib.sha1(result.output.encode("utf-8", errors="replace")).hexdigest()[:16]
    return f"{call.name} {args}", digest, result.is_error


class LoopDetector:
    def __init__(self, warn_after: int = 3, stop_after: int = 5):
        self.warn_after = warn_after
        self.stop_after = max(stop_after, warn_after + 1)
        self._recent: deque[tuple[str, str, bool]] = deque(maxlen=WINDOW)

    def reset(self) -> None:
        self._recent.clear()

    # Detects two patterns: the same call with the same result repeated, and a short cycle of 2 or 3 calls repeating.
    # First a warning is added to the tool result, then the turn is stopped.
    def record(self, call: ToolCall, result: ToolResult) -> LoopVerdict | None:
        entry = _entry(call, result)
        self._recent.append(entry)

        run = 0
        for e in reversed(self._recent):
            if e != entry:
                break
            run += 1
        if run >= self.warn_after:
            what = f"{call.name}({self._brief(call)})"
            same = "the same error" if result.is_error else "identical results"
            if run >= self.stop_after:
                return LoopVerdict(
                    "stop",
                    f"[loop detector] Same call {run} times in a row with {same}. Stopping this turn.",
                    f"{what} was repeated {run} times with {same}",
                )
            return LoopVerdict(
                "warn",
                f"[loop detector] You have made this exact call {run} times in a row and got {same} each time. "
                "Repeating it will not change the outcome. Change your approach: re-read the error, check your "
                "assumptions, try a different tool or arguments, or tell the user what is blocking you.",
                f"{what} repeated {run} times",
            )

        cycle = self._cycle()
        if cycle:
            period, reps = cycle
            names = ", ".join(e[0].split(" ", 1)[0] for e in list(self._recent)[-period:])
            if reps >= self.stop_after - 1:
                return LoopVerdict(
                    "stop",
                    f"[loop detector] Cycling through the same {period} calls ({names}) {reps} times. Stopping this turn.",
                    f"the agent kept cycling through the same {period} calls ({names})",
                )
            return LoopVerdict(
                "warn",
                f"[loop detector] You are repeating the same sequence of {period} calls ({names}) for the "
                f"{reps}th time without new results. Stop and try a different approach, or tell the user what is blocking you.",
                f"cycle of {period} calls repeated {reps} times",
            )
        return None

    def _cycle(self) -> tuple[int, int] | None:
        recent = list(self._recent)
        for period in range(2, MAX_PERIOD + 1):
            if len(recent) < period * self.warn_after:
                continue
            pattern = recent[-period:]
            if len(set(pattern)) < 2:
                continue
            reps = 1
            while len(recent) >= (reps + 1) * period and recent[-(reps + 1) * period : -reps * period] == pattern:
                reps += 1
            if reps >= self.warn_after:
                return period, reps
        return None

    @staticmethod
    def _brief(call: ToolCall) -> str:
        text = json.dumps(call.arguments, default=str)
        return text if len(text) <= 80 else text[:77] + "..."
