"""Read a compose file as text, a block for each service, so that no YAML library is needed."""

import re


def services(compose: str) -> dict[str, str]:
    """Each service's lines in the compose file's text, comments left out, keyed by its name."""
    body = compose.split("\nservices:\n", 1)[1]
    for next_key in ("\nnetworks:\n", "\nvolumes:\n"):
        body = body.split(next_key, 1)[0]
    blocks: dict[str, list[str]] = {}
    name = ""
    for line in body.splitlines():
        found = re.fullmatch(r"  ([a-z][a-z0-9_-]*):", line)
        if found:
            name = found.group(1)
            blocks[name] = []
        elif name and not line.strip().startswith("#"):
            blocks[name].append(line.split("  #")[0].rstrip())
    return {key: "\n".join(lines) for key, lines in blocks.items()}


def listed(block: str, key: str) -> list[str]:
    """The items of a service's list `key`, such as its volumes, comments left out."""
    found = re.search(rf"^    {key}:\n((?:      - .*\n?)+)", block, re.MULTILINE)
    return [] if found is None else re.findall(r"^      - (.*)$", found.group(1), re.MULTILINE)
