import re
from collections.abc import Iterable
from typing import TypeVar

Value = TypeVar("Value")

link_pattern = re.compile(r"(\w+://)(?:[^\s/'\"@?#]*@)?([^\s/'\"?#]+)[^\s'\"]*")
path_pattern = re.compile(r"(with url: (?:/bot<hidden>/\w+)?)\S*")
token_pattern = re.compile(r"\d{6,12}:[A-Za-z0-9_-]{30,}")
hidden_token = "<hidden>"
shortest_secret = 8
secrets: set[str] = set()


def keep_secret(values: Iterable[str]) -> None:
    secrets.update(value for value in values if len(value) >= shortest_secret)


def without_secrets(text: str) -> str:
    for secret in sorted(secrets, key=len, reverse=True):
        text = text.replace(secret, hidden_token)
    return token_pattern.sub(hidden_token, text)


def without_addresses(text: str) -> str:
    return path_pattern.sub(r"\1", link_pattern.sub(r"\1\2", text))


def not_none(value: Value | None, message: str = "expected a value, got none") -> Value:
    if value is None:
        raise ValueError(message)
    return value
