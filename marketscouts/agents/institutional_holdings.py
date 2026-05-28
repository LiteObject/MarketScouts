from .base import Agent


class InstitutionalHoldingsScout(Agent):
    name = "institutional-holdings"

    def run(self) -> int:
        raise NotImplementedError("institutional-holdings is not implemented yet")
