"""Skills, served through the skills extension, and their files as resources.

``Skills.load`` reads a directory of skills once, when the host starts. Each skill is a
directory that holds a ``SKILL.md``. Every file is served from the bytes read then, with the
size and the digest of those same bytes, so a change on disk needs a restart. A file is
found only by an exact match of its address, ``skill://<name>/<path>``. No address is ever
joined to a path on disk.
"""

import base64
import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from types import MappingProxyType

# The skills extension's limits for one skill.
MAX_FILES = 512
MAX_BYTES = 16 * 1024 * 1024
SCHEME = "skill://"

_PART = re.compile(r"[A-Za-z0-9._-]+")
_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_MAX_NAME = 64
_MAX_DESCRIPTION = 1024
_FIELD = re.compile(r"([A-Za-z][A-Za-z0-9_-]*): (.*)")
# A plain YAML value cannot start with these. A value that does goes in quotes.
_INDICATORS = frozenset("-?:,[]{}#&*!|>'\"%@`")
# A comment, or a value that is a mapping in turn.
_STRUCTURE = re.compile(r"\s#|:\s|:$")
# Plain values that YAML 1.1 or 1.2 reads as something other than text: booleans and null,
# the merge and value keys, integers, floats, and timestamps. Floats follow the readers
# rather than the 1.1 schema, whose own pattern would also take 1.0.0.
_NOT_TEXT = re.compile(
    r"""
    y|n|yes|no|true|false|on|off|null|~|<<|=
    | [-+]?[0-9][0-9_]*
    | [-+]?0x[0-9a-f_]+ | [-+]?0o[0-7_]+ | [-+]?0b[01_]+
    | [-+]?[0-9][0-9_]*(:[0-5]?[0-9])+(\.[0-9_]*)?
    | [-+]?[0-9][0-9_]*\.[0-9_]*(e[-+]?[0-9]+)?
    | [-+]?\.[0-9][0-9_]*(e[-+]?[0-9]+)?
    | [-+]?[0-9]+e[-+]?[0-9]+
    | [-+]?\.inf | \.nan
    | [0-9]{4}-[0-9]{1,2}-[0-9]{1,2}
      ( (t|[ \t]+) [0-9]{1,2}:[0-9]{2}:[0-9]{2} (\.[0-9]*)?
        ([ \t]* (z|[-+][0-9]{1,2}(:[0-9]{2})?))? )?
    """,
    re.IGNORECASE | re.VERBOSE,
)
# Fixed, because mimetypes reads files that differ from one machine to the next.
_TYPES = {
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".json": "application/json",
    ".py": "text/x-python",
    ".toml": "application/toml",
    ".png": "image/png",
    ".svg": "image/svg+xml",
}


def _text(data: bytes) -> str | None:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


@dataclass(frozen=True)
class SkillFile:
    """One file of a skill: its address, its bytes, and its type."""

    uri: str
    data: bytes
    mime_type: str

    @cached_property
    def digest(self) -> str:
        """``sha256:`` and the lowercase hexadecimal digest of the bytes served."""
        return "sha256:" + hashlib.sha256(self.data).hexdigest()

    def contents(self) -> dict[str, object]:
        """The file as ``resources/read`` gives it: text when it is UTF-8, else base64."""
        contents: dict[str, object] = {"uri": self.uri, "mimeType": self.mime_type}
        text = None if self.mime_type == "image/png" else _text(self.data)
        if text is None:
            contents["blob"] = base64.b64encode(self.data).decode("ascii")
        else:
            contents["text"] = text
        return contents


@dataclass(frozen=True)
class Skill:
    """A skill: its name, its frontmatter, and its files, ``SKILL.md`` first."""

    name: str
    frontmatter: Mapping[str, str]
    files: tuple[SkillFile, ...]

    @property
    def uri(self) -> str:
        return f"{SCHEME}{self.name}/SKILL.md"

    def entry(self) -> dict[str, object]:
        """The skill as ``skills/list`` and ``skills/get`` give it."""
        return {
            "uri": self.uri,
            "frontmatter": dict(self.frontmatter),
            "resources": [
                {"uri": file.uri, "digest": file.digest, "size": len(file.data)}
                for file in self.files
            ],
        }


@dataclass(frozen=True)
class Skills:
    """Every skill a server offers, sorted by name."""

    skills: tuple[Skill, ...]
    _files: Mapping[str, SkillFile] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        ordered = tuple(sorted(self.skills, key=lambda skill: skill.name))
        object.__setattr__(self, "skills", ordered)
        files = {file.uri: file for skill in ordered for file in skill.files}
        object.__setattr__(self, "_files", MappingProxyType(files))

    @classmethod
    def load(cls, directory: Path) -> "Skills":
        """Every skill in ``directory``, one to a directory beside the others.

        Raises ``ValueError`` naming the file at fault. Files and directories whose names
        start with a dot are left out.
        """
        if not directory.is_dir():
            raise ValueError(f"{directory}: the skills directory does not exist")
        skills = []
        for entry in sorted(directory.iterdir()):
            if entry.name.startswith("."):
                continue
            if entry.is_symlink():
                raise ValueError(f"{entry.name}: a skill cannot be a symbolic link")
            if not entry.is_dir():
                raise ValueError(
                    f"{entry.name} in {directory}: each file belongs in a skill's directory"
                )
            skills.append(_load(entry))
        return cls(tuple(skills))

    def skill(self, uri: str) -> Skill | None:
        """The skill whose ``SKILL.md`` has this address."""
        return next((skill for skill in self.skills if skill.uri == uri), None)

    def file(self, uri: str) -> SkillFile | None:
        """The file with exactly this address."""
        return self._files.get(uri)


def _load(root: Path) -> Skill:
    name = root.name
    if not _PART.fullmatch(name):
        raise ValueError(f"{name}: a skill's name may use only letters, digits, ., _, and -")
    paths: dict[str, Path] = {}
    # Every path is checked before any file is read, so no link can lead out of the skill.
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        where = f"{name}/{relative.as_posix()}"
        if any(part.startswith(".") for part in relative.parts):
            continue
        if path.is_symlink():
            raise ValueError(f"{where}: a skill cannot hold a symbolic link")
        if not all(_PART.fullmatch(part) for part in relative.parts):
            raise ValueError(f"{where}: a path may use only letters, digits, ., _, and -")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError(f"{where}: a skill holds only files and directories")
        paths[relative.as_posix()] = path
    if len(paths) > MAX_FILES:
        raise ValueError(f"{name}: a skill holds at most {MAX_FILES} files")
    found: dict[str, bytes] = {}
    total = 0
    for relative_path, path in paths.items():
        data = path.read_bytes()
        total += len(data)
        if total > MAX_BYTES:
            raise ValueError(f"{name}: a skill holds at most {MAX_BYTES} bytes")
        found[relative_path] = data
    if "SKILL.md" not in found:
        raise ValueError(f"{name}/SKILL.md: a skill needs a SKILL.md")
    text = _text(found["SKILL.md"])
    if text is None:
        raise ValueError(f"{name}/SKILL.md: SKILL.md must be UTF-8")
    frontmatter = _frontmatter(f"{name}/SKILL.md", text)
    if frontmatter["name"] != name:
        raise ValueError(
            f"{name}/SKILL.md: the name {frontmatter['name']} differs from the directory's"
        )
    files = tuple(
        SkillFile(f"{SCHEME}{name}/{path}", found[path], _type(path, found[path]))
        for path in sorted(found, key=lambda path: (path != "SKILL.md", path))
    )
    return Skill(name, MappingProxyType(frontmatter), files)


def _type(path: str, data: bytes) -> str:
    suffix = Path(path).suffix
    if suffix in _TYPES:
        return _TYPES[suffix]
    return "text/plain" if _text(data) is not None else "application/octet-stream"


def _frontmatter(where: str, text: str) -> dict[str, str]:
    """The lines of ``key: value`` between two lines of ``---``. Anything else is refused."""
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        raise ValueError(f"{where}: the frontmatter opens with a line of ---")
    if "---" not in lines[1:]:
        raise ValueError(f"{where}: the frontmatter closes with a line of ---")
    fields: dict[str, str] = {}
    for line in lines[1 : lines.index("---", 1)]:
        match = _FIELD.fullmatch(line)
        if match is None:
            raise ValueError(f"{where}: each line of the frontmatter is key: value")
        key = match.group(1)
        if key in fields:
            raise ValueError(f"{where}: {key} is given twice")
        if _NOT_TEXT.fullmatch(key):
            raise ValueError(f"{where}: {key} is not text to YAML, so it cannot be a key")
        fields[key] = _value(where, key, match.group(2).strip())
    name, description = fields.get("name"), fields.get("description")
    if name is None or len(name) > _MAX_NAME or not _NAME.fullmatch(name):
        raise ValueError(
            f"{where}: name is 1 to {_MAX_NAME} lowercase letters and digits, "
            "with single hyphens between them"
        )
    if description is None or not 1 <= len(description) <= _MAX_DESCRIPTION:
        raise ValueError(f"{where}: description is 1 to {_MAX_DESCRIPTION} characters")
    return fields


def _value(where: str, key: str, raw: str) -> str:
    """A value as YAML reads it, for the values this parser can read without YAML."""
    if raw[:1] in ("'", '"'):
        quote, inner = raw[0], raw[1:-1]
        if len(raw) < 2 or raw[-1] != quote or quote in inner or "\\" in inner:
            raise ValueError(
                f"{where}: {key} is one quoted value, with no quote or backslash inside it"
            )
        return inner
    if not raw or raw[0] in _INDICATORS or _STRUCTURE.search(raw) or _NOT_TEXT.fullmatch(raw):
        raise ValueError(f"{where}: {key} is not plain text to YAML, so put its value in quotes")
    return raw
