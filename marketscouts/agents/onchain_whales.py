from .base import Agent


class OnchainWhaleScout(Agent):
    name = "onchain-whales"

    def run(self) -> int:
        raise NotImplementedError("onchain-whales is not implemented yet")
