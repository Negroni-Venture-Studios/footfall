"""Skills and resources: a directory of skills served through the skills extension.

Each rule is pinned to where it comes from: the skills extension at
``modelcontextprotocol.io/extensions/skills`` and, for resources, the path under
``docs/specification/`` in modelcontextprotocol/modelcontextprotocol, revision
``2026-07-28``.
"""

import base64
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any

from stdmcp import App, Skills, dispatch

MODERN = "2026-07-28"
SKILLS = "io.modelcontextprotocol/skills"
SKILL_MD = (
    "---\n"
    "name: testing\n"
    "description: Use when a change to a web app needs testing by strangers.\n"
    "---\n"
    "\n"
    "# Testing\n"
    "\n"
    "Start a run, then read its findings.\n"
)
CHECKLIST = "# Checklist\n\n- Read each finding in full: a naïve reading misses things.\n"
# Eight bytes that are not UTF-8: 0xFF never starts a character.
WALL = bytes([0x89, 0x50, 0x4E, 0x47, 0xFF, 0xFE, 0x00, 0x80])
FILES: dict[str, str | bytes] = {
    "testing/SKILL.md": SKILL_MD,
    "testing/references/checklist.md": CHECKLIST,
    "testing/images/wall.png": WALL,
}
SERVER_INFO = {
    "name": "example",
    "title": "Example",
    "version": "1.0.0",
    "description": "A server for tests.",
}
MIB = 1024 * 1024


def write(root: Path, files: dict[str, str | bytes]) -> Path:
    for path, data in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            target.write_text(data, encoding="utf-8")
        else:
            target.write_bytes(data)
    return root


def app(skills: Skills | None) -> App:
    return App(
        name="example",
        version="1.0.0",
        title="Example",
        description="A server for tests.",
        instructions="Ask about runs.",
        url="https://f.test/mcp",
        tools=(),
        skills=skills,
    )


def modern(
    method: str, params: dict[str, Any] | None = None, name: str | None = None
) -> tuple[dict[str, str], dict[str, Any]]:
    """A 2026-07-28 request. Mcp-Name is the address it reads, unless told otherwise."""
    params = dict(params or {})
    params["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    headers = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    if name is not None or "uri" in params:
        headers["Mcp-Name"] = name if name is not None else params["uri"]
    return headers, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}


def digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


ENTRY = {
    "uri": "skill://testing/SKILL.md",
    "frontmatter": {
        "name": "testing",
        "description": "Use when a change to a web app needs testing by strangers.",
    },
    "resources": [
        {
            "uri": "skill://testing/SKILL.md",
            "digest": digest(SKILL_MD.encode()),
            "size": len(SKILL_MD.encode()),
        },
        {"uri": "skill://testing/images/wall.png", "digest": digest(WALL), "size": 8},
        {
            "uri": "skill://testing/references/checklist.md",
            "digest": digest(CHECKLIST.encode()),
            "size": len(CHECKLIST.encode()),
        },
    ],
}


class Loaded(unittest.TestCase):
    """Each test has the skill ``testing`` loaded from a directory of its own."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.app = app(Skills.load(write(self.root, FILES)))

    def send(self, request: tuple[dict[str, str], dict[str, Any]]) -> tuple[int, Any]:
        return dispatch(self.app, *request)

    def loads(self, files: dict[str, str | bytes]) -> Skills:
        """The skills loaded from a new directory that holds ``files``."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Skills.load(write(Path(directory.name), files))

    def refusal(self, files: dict[str, str | bytes]) -> str:
        """The message of the ValueError that loading ``files`` raises."""
        with self.assertRaises(ValueError) as refused:
            self.loads(files)
        return str(refused.exception)


class SkillsTests(Loaded):
    # "skills/list": each skill's frontmatter and a manifest of its files.
    def test_skills_list_gives_each_skill_its_frontmatter_and_files(self) -> None:
        status, body = self.send(modern("skills/list"))
        self.assertEqual(status, 200)
        self.assertEqual(
            body["result"],
            {
                "resultType": "complete",
                "skills": [ENTRY],
                "ttlMs": 3600000,
                "cacheScope": "public",
                "_meta": {"io.modelcontextprotocol/serverInfo": SERVER_INFO},
            },
        )

    # "skills/get": one skill, by the address of its SKILL.md.
    def test_skills_get_takes_the_address_of_a_skill_md(self) -> None:
        status, body = self.send(modern("skills/get", {"uri": "skill://testing/SKILL.md"}))
        self.assertEqual(status, 200)
        self.assertEqual(
            body["result"],
            {
                "resultType": "complete",
                "skill": ENTRY,
                "ttlMs": 3600000,
                "cacheScope": "public",
                "_meta": {"io.modelcontextprotocol/serverInfo": SERVER_INFO},
            },
        )
        for uri in ("skill://testing/references/checklist.md", "skill://triage/SKILL.md", 7):
            with self.subTest(uri=uri):
                status, body = self.send(modern("skills/get", {"uri": uri}, name=str(uri)))
                self.assertEqual(status, 200)
                self.assertEqual(
                    body["error"], {"code": -32602, "message": "Invalid params: no such skill"}
                )

    def test_skills_are_listed_by_name(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        manifest = SKILL_MD.replace("name: testing", "name: manifest")
        root = write(Path(directory.name), {**FILES, "manifest/SKILL.md": manifest})
        skills = Skills.load(root)
        self.assertEqual([skill.name for skill in skills.skills], ["manifest", "testing"])

    # "Capabilities": a server with skills declares resources and the extension.
    def test_discover_declares_resources_and_skills(self) -> None:
        status, body = self.send(modern("server/discover"))
        self.assertEqual(status, 200)
        capabilities = body["result"]["capabilities"]
        self.assertEqual(capabilities["resources"], {})
        self.assertEqual(capabilities["extensions"], {SKILLS: {}})
        status, body = dispatch(app(None), *modern("server/discover"))
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["capabilities"], {"tools": {}})  # type: ignore[index]

    def test_a_cursor_stdmcp_never_issued_is_refused(self) -> None:
        for method in ("skills/list", "resources/list", "resources/templates/list"):
            with self.subTest(method=method):
                status, body = self.send(modern(method, {"cursor": "page-2"}))
                self.assertEqual(status, 200)
                self.assertEqual(
                    body["error"], {"code": -32602, "message": "Invalid params: unknown cursor"}
                )

    def test_skills_answer_2026_07_28_only(self) -> None:
        methods = ("resources/read", "resources/list", "resources/templates/list", "skills/list")
        for method in (*methods, "skills/get"):
            with self.subTest(method=method):
                message = {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": method,
                    "params": {"uri": "skill://testing/SKILL.md"},
                }
                status, body = self.send(({"MCP-Protocol-Version": "2025-11-25"}, message))
                self.assertEqual(status, 200)
                self.assertEqual(body["error"]["code"], -32601)
        for method in ("resources/read", "skills/list"):
            with self.subTest(method=method, skills=None):
                request = modern(method, {"uri": "skill://testing/SKILL.md"})
                status, body = dispatch(app(None), *request)
                self.assertEqual(status, 404)
                self.assertEqual(body["error"]["code"], -32601)  # type: ignore[index]


class ResourcesTests(Loaded):
    # server/resources.mdx, "Reading Resources": text as text, binary data as base64.
    def test_resources_read_serves_the_bytes_it_digested(self) -> None:
        status, body = self.send(modern("resources/read", {"uri": "skill://testing/SKILL.md"}))
        self.assertEqual(status, 200)
        self.assertEqual(
            body["result"]["contents"],
            [{"uri": "skill://testing/SKILL.md", "mimeType": "text/markdown", "text": SKILL_MD}],
        )
        uri = "skill://testing/images/wall.png"
        status, body = self.send(modern("resources/read", {"uri": uri}))
        self.assertEqual(status, 200)
        self.assertEqual(
            body["result"]["contents"],
            [{"uri": uri, "mimeType": "image/png", "blob": base64.b64encode(WALL).decode()}],
        )

    # server/resources.mdx, "Listing Resources".
    # The skills extension: a SKILL.md's resource SHOULD carry its name and description.
    def test_resources_list_lists_every_file(self) -> None:
        status, body = self.send(modern("resources/list"))
        self.assertEqual(status, 200)
        self.assertEqual(
            body["result"]["resources"],
            [
                {
                    "uri": "skill://testing/SKILL.md",
                    "name": "testing",
                    "description": "Use when a change to a web app needs testing by strangers.",
                    "mimeType": "text/markdown",
                    "size": len(SKILL_MD.encode()),
                },
                {
                    "uri": "skill://testing/images/wall.png",
                    "name": "testing/images/wall.png",
                    "mimeType": "image/png",
                    "size": 8,
                },
                {
                    "uri": "skill://testing/references/checklist.md",
                    "name": "testing/references/checklist.md",
                    "mimeType": "text/markdown",
                    "size": len(CHECKLIST.encode()),
                },
            ],
        )

    # The server declares resources, so it answers for templates too: it has none.
    def test_resources_templates_list_is_empty(self) -> None:
        status, body = self.send(modern("resources/templates/list"))
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(result["resourceTemplates"], [])
        self.assertEqual(result["resultType"], "complete")
        self.assertEqual((result["ttlMs"], result["cacheScope"]), (3_600_000, "public"))

    def test_a_skill_address_is_matched_exactly(self) -> None:
        for uri in (
            "skill://testing/../testing/SKILL.md",
            "skill://testing/SKILL.md/",
            "skill://Testing/SKILL.md",
            "skill://testing/%53KILL.md",
            "skill://testing/./SKILL.md",
            "skill://testing//SKILL.md",
            "file:///etc/passwd",
            "skill://testing/../../etc/passwd",
            "",
        ):
            with self.subTest(uri=uri):
                status, body = self.send(modern("resources/read", {"uri": uri}, name=uri))
                self.assertEqual(status, 200)
                self.assertEqual(
                    body["error"], {"code": -32602, "message": "Invalid params: no such resource"}
                )

    # basic/transports/streamable-http.mdx, "Standard Headers": Mcp-Name mirrors the body.
    def test_mcp_name_must_be_the_resource_address(self) -> None:
        request = modern(
            "resources/read",
            {"uri": "skill://testing/SKILL.md"},
            name="skill://testing/references/checklist.md",
        )
        status, body = self.send(request)
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], -32020)

    def test_a_file_type_comes_from_a_fixed_table(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        files: dict[str, str | bytes] = {
            "testing/SKILL.md": SKILL_MD,
            "testing/notes.txt": "Plain notes.\n",
            "testing/odd.txt": WALL,
            "testing/data.json": '{"a": 1}\n',
            "testing/run.py": "print('hi')\n",
            "testing/tool.toml": "a = 1\n",
            "testing/logo.svg": "<svg/>\n",
            "testing/README": "No extension.\n",
            "testing/archive.bin": WALL,
        }
        skills = Skills.load(write(Path(directory.name), files))
        expected = {
            "notes.txt": ("text/plain", "text"),
            "odd.txt": ("text/plain", "blob"),
            "data.json": ("application/json", "text"),
            "run.py": ("text/x-python", "text"),
            "tool.toml": ("application/toml", "text"),
            "logo.svg": ("image/svg+xml", "text"),
            "README": ("text/plain", "text"),
            "archive.bin": ("application/octet-stream", "blob"),
        }
        for path, (mime_type, kind) in expected.items():
            with self.subTest(path=path):
                found = skills.file(f"skill://testing/{path}")
                assert found is not None
                contents = found.contents()
                self.assertEqual(contents["mimeType"], mime_type)
                self.assertIn(kind, contents)
                self.assertEqual(found.digest, digest(found.data))


class LoadingTests(Loaded):
    # The skills extension, "Frontmatter", read without YAML: plain lines of key: value.
    def test_the_frontmatter_must_be_plain_lines(self) -> None:
        refused = {
            "folded": "---\nname: testing\ndescription: >\n  Folded text.\n---\n",
            "unclosed": "---\nname: testing\ndescription: Tests.\n",
            "unopened": "name: testing\ndescription: Tests.\n---\n",
            "twice": "---\nname: testing\nname: testing\ndescription: Tests.\n---\n",
            "nameless": "---\ndescription: Tests.\n---\n",
            "undescribed": "---\nname: testing\n---\n",
            "upper": "---\nname: Testing\ndescription: Tests.\n---\n",
            "other": "---\nname: triage\ndescription: Tests.\n---\n",
            "long": "---\nname: testing\ndescription: " + "d" * 1025 + "\n---\n",
            "nested": "---\nname: testing\ndescription: Tests.\nmetadata:\n  a: b\n---\n",
            "colon": "---\nname: testing\ndescription: Use when: testing.\n---\n",
            "half-quoted": '---\nname: testing\ndescription: "Tests.\n---\n',
        }
        for case, text in refused.items():
            directory = "Testing" if case == "upper" else "testing"
            with self.subTest(case=case):
                message = self.refusal({f"{directory}/SKILL.md": text})
                self.assertIn("SKILL.md", message)
        quoted = (
            "---\nname: 'testing'\ndescription: \"Use when: testing.\"\nlicense: MIT\n---\n# T\n"
        )
        skills = self.loads({"testing/SKILL.md": quoted})
        self.assertEqual(
            dict(skills.skills[0].frontmatter),
            {"name": "testing", "description": "Use when: testing.", "license": "MIT"},
        )
        self.loads(
            {"testing/SKILL.md": "---\nname: testing\ndescription: " + "d" * 1024 + "\n---\n"}
        )

    # The skills extension: the host parses the frontmatter as YAML and compares it field by
    # field, so each value must read as the same text in YAML 1.1 and 1.2.
    def test_a_value_yaml_reads_as_more_than_text_must_be_quoted(self) -> None:
        def skill_md(line: str) -> dict[str, str | bytes]:
            text = f"---\nname: testing\ndescription: Tests.\n{line}\n---\n"
            return {"testing/SKILL.md": text}

        unquoted = {
            "version": "1",
            "disable-model-invocation": "false",
            "name-note": "x # c",
            "tabbed-note": "x\t# c",
            "hex": "0x1F",
            "octal": "0o17",
            "old-octal": "017",
            "binary": "0b101",
            "grouped": "1_000",
            "sexagesimal": "1:30",
            "float": "1.0",
            "exponent": "1e3",
            "half": ".5",
            "infinity": ".inf",
            "negative-infinity": "-.Inf",
            "not-a-number": ".NaN",
            "date": "2026-12-10",
            "timestamp": "2026-12-10T09:30:00Z",
            "spaced-timestamp": "2026-12-10 09:30:00.5 +01:00",
            "flag-yes": "Yes",
            "flag-no": "NO",
            "flag-y": "y",
            "flag-on": "on",
            "flag-off": "Off",
            "flag-true": "TRUE",
            "nothing": "Null",
            "tilde": "~",
            "merge": "<<",
            "value": "=",
            "flow": "[a, b]",
            "mapping": "{a: b}",
            "anchor": "&a x",
            "alias": "*a",
            "tag": "!x y",
            "literal": "|",
            "folded": ">",
            "directive": "%x",
            "at": "@x",
            "backtick": "`x`",
            "tabbed-colon": "a:\tb",
        }
        for key, value in unquoted.items():
            with self.subTest(key=key):
                message = self.refusal(skill_md(f"{key}: {value}"))
                self.assertRegex(message, rf"^testing/SKILL\.md: {key} .*quotes")
        for key, value in unquoted.items():
            for quote in ("'", '"'):
                with self.subTest(key=key, quote=quote):
                    skills = self.loads(skill_md(f"{key}: {quote}{value}{quote}"))
                    self.assertEqual(skills.skills[0].frontmatter[key], value)
        self.assertRegex(self.refusal(skill_md("on: x")), r"^testing/SKILL\.md: on ")
        plain = self.loads(skill_md("version: 1.0.0"))
        self.assertEqual(plain.skills[0].frontmatter["version"], "1.0.0")

    # The skills extension: a name is lowercase words joined by single hyphens.
    def test_a_name_has_single_hyphens_between_words(self) -> None:
        for name in ("-testing", "testing-", "a--b", "a" * 65):
            with self.subTest(name=name):
                text = f"---\nname: '{name}'\ndescription: Tests.\n---\n"
                self.assertIn("name", self.refusal({f"{name}/SKILL.md": text}))
        for name in ("a" * 64, "web-app-2"):
            with self.subTest(name=name):
                self.loads({f"{name}/SKILL.md": f"---\nname: {name}\ndescription: Tests.\n---\n"})

    def test_a_refusal_names_the_skills_directory(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        with self.assertRaises(ValueError) as missing:
            Skills.load(root / "missing")
        self.assertIn(str(root / "missing"), str(missing.exception))
        write(root, {**FILES, "README.md": "x"})
        with self.assertRaises(ValueError) as stray:
            Skills.load(root)
        self.assertIn("README.md", str(stray.exception))
        self.assertIn(str(root), str(stray.exception))

    # The skills extension, "Limits": at most 512 files and 16 MiB in a skill.
    def test_a_skill_is_refused_for_what_it_holds(self) -> None:
        self.assertIn("my notes.md", self.refusal({**FILES, "testing/my notes.md": "x"}))
        self.assertIn("SKILL.md", self.refusal({"testing/references/checklist.md": "x"}))
        self.assertIn("README.md", self.refusal({**FILES, "README.md": "x"}))

        def notes(count: int) -> dict[str, str | bytes]:
            return {f"testing/notes/{n}.md": "x" for n in range(count)}

        self.assertIn("testing", self.refusal({**FILES, **notes(510)}))
        self.loads({**FILES, **notes(509)})
        room = 16 * MIB - len(SKILL_MD.encode())
        big: dict[str, str | bytes] = {"testing/SKILL.md": SKILL_MD, "testing/big.bin": bytes(room)}
        self.loads(big)
        self.assertIn("testing", self.refusal({**big, "testing/big.bin": bytes(room + 1)}))

    def test_a_symbolic_link_is_refused(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = write(Path(directory.name), FILES)
        (root / "testing" / "passwd").symlink_to("/etc/passwd")
        with self.assertRaises(ValueError) as refused:
            Skills.load(root)
        self.assertIn("passwd", str(refused.exception))
        (root / "testing" / "passwd").unlink()
        (root / "testing" / "outside").symlink_to(root.parent, target_is_directory=True)
        with self.assertRaises(ValueError) as refused:
            Skills.load(root)
        self.assertIn("outside", str(refused.exception))

    def test_a_refusal_says_which_skill_or_file_is_at_fault(self) -> None:
        refused = self.refusal({**FILES, "my skill/SKILL.md": SKILL_MD})
        self.assertRegex(refused, r"^my skill: .*only letters, digits")
        self.assertRegex(self.refusal({"testing/SKILL.md": WALL}), r"^testing/SKILL\.md: .*UTF-8")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = write(Path(directory.name), FILES)
        (root / "linked").symlink_to(root / "testing", target_is_directory=True)
        with self.assertRaises(ValueError) as linked:
            Skills.load(root)
        self.assertRegex(str(linked.exception), r"^linked: .*symbolic link")
        (root / "linked").unlink()
        os.mkfifo(root / "testing" / "pipe")
        with self.assertRaises(ValueError) as piped:
            Skills.load(root)
        self.assertRegex(str(piped.exception), r"^testing/pipe: .*only files and directories")

    def test_hidden_files_are_left_out(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        hidden: dict[str, str | bytes] = {
            "testing/.DS_Store": WALL,
            "testing/.cache/my notes.md": "x",
            ".git/config": "x",
        }
        skills = Skills.load(write(Path(directory.name), {**FILES, **hidden}))
        (skill,) = skills.skills
        self.assertEqual(
            [file.uri for file in skill.files],
            [
                "skill://testing/SKILL.md",
                "skill://testing/images/wall.png",
                "skill://testing/references/checklist.md",
            ],
        )


if __name__ == "__main__":
    unittest.main()
