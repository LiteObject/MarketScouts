from .base import Agent


class ConsensusEngine(Agent):
    name = "consensus"

    def run(self) -> int:
        raise NotImplementedError("consensus is not implemented yet")
