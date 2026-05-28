from .base import Agent


class PortfolioDriftScout(Agent):
    name = "portfolio-drift"

    def run(self) -> int:
        raise NotImplementedError("portfolio-drift is not implemented yet")
