"""stdmcp stands alone: it imports only the standard library and itself."""

import ast
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PACKAGE = HERE.parent / "src" / "stdmcp"
ALLOWED = set(sys.stdlib_module_names) | {"stdmcp"}
# stdmcp does no input or output. The host does that.
NO_IO = {"socket", "ssl", "http", "urllib", "subprocess", "select", "selectors", "asyncio"}


def first_names(path: Path) -> set[str]:
    """The first part of the name of each module that `path` imports."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(), str(path))):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


class Independent(unittest.TestCase):
    def test_stdmcp_imports_only_the_standard_library_and_itself(self) -> None:
        modules = sorted(PACKAGE.glob("*.py"))
        self.assertIn("protocol.py", [p.name for p in modules])
        for path in modules:
            names = first_names(path)
            with self.subTest(module=path.name):
                self.assertLessEqual(names, ALLOWED)
                self.assertFalse(names & NO_IO)

    def test_the_tests_import_only_the_standard_library_and_stdmcp(self) -> None:
        """They run outside Footfall's tests/conftest.py, which blocks sockets, so none may
        import what reaches a network either."""
        for path in sorted(HERE.glob("*.py")):
            names = first_names(path)
            with self.subTest(module=path.name):
                self.assertLessEqual(names, ALLOWED)
                self.assertFalse(names & NO_IO)


if __name__ == "__main__":
    unittest.main()
