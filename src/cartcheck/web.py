"""Serves CartCheck on the local Wi-Fi: a bare page, and a JSON API over the CLI's commands.

Takes HTTP requests that carry a person's name and key, gives back JSON. Data stays on this Mac.
"""

from cartcheck.cli import Config

MIN_KEY_LENGTH = 16
MAKE_A_KEY = """python -c "import secrets; print(secrets.token_urlsafe(16))\""""


def check_keys(config: Config) -> None:
    """Refuses to serve unless every person has their own key of at least 16 characters."""
    for name in config.people:
        key = config.keys.get(name, "")
        if len(key) < MIN_KEY_LENGTH or key.startswith("change-me"):
            raise ValueError(
                f"In the config, {name} needs a key of at least {MIN_KEY_LENGTH} characters "
                f"that isn't the example's. Make one with: {MAKE_A_KEY}"
            )
    owners = {}
    for name, key in config.keys.items():
        if key in owners:
            raise ValueError(
                f"In the config, {owners[key]} and {name} have the same key. Give each their own."
            )
        owners[key] = name
