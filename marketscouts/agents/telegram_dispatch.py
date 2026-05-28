from .base import Agent


class TelegramDispatcher(Agent):
    name = "telegram-dispatch"

    def run(self) -> int:
        raise NotImplementedError("telegram-dispatch is not implemented yet")
