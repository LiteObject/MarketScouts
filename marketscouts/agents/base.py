from __future__ import annotations

from abc import ABC, abstractmethod


class Agent(ABC):
    name: str

    @abstractmethod
    def run(self) -> int:
        """Run the agent once and return a process-style exit code."""
