"""A reply with buttons (Fix pass 1). Channels send `Reply.text` with its buttons; a pressed button comes back as
its `data`, read exactly like their typed words (channels/telegram.py)."""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Button:
    label: str
    data: str           # what comes back when it is pressed: their words ("want to work out now"), or a command
    row: str | None = None    # buttons with the same row name share a row (energy 1-5 on one row, soreness on the next)


@dataclass(frozen=True)
class Reply:
    text: str
    buttons: tuple[Button, ...] = field(default_factory=tuple)
    edit: bool = False      # replace the message whose button was pressed (ticks, a calendar month), not a new one


def text_of(reply) -> str | None:
    return reply.text if isinstance(reply, Reply) else reply


def is_edit(reply) -> bool:
    return isinstance(reply, Reply) and reply.edit


def buttons_of(reply) -> list[Button]:
    return list(reply.buttons) if isinstance(reply, Reply) else []
