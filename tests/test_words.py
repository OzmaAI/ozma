"""Ozma dismisses an event, keeps it, or leaves it unresolved, and says no more of it than that.

Nothing an agent is given here may use the words Ozma does not use of an event: the client, the
ledger checker, the skill, and this repository's own pages.

    python3 -m unittest tests/test_words.py
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOT_SAID = re.compile(r"candidate|detection|detected|signal of interest", re.IGNORECASE)
GIVEN = ["ozma.py", "check_ledger.py", "README.md", "CHECKING.md", "CHANGELOG.md", "RELEASING.md", "pyproject.toml", "skill/ozma/SKILL.md", "skill/ozma/main.py"]


class WordsTest(unittest.TestCase):
    def test_nothing_an_agent_is_given_uses_the_words(self):
        for name in GIVEN:
            with open(os.path.join(ROOT, name), encoding="utf-8") as f:
                found = NOT_SAID.search(f.read())
            self.assertIsNone(found, "%s uses a word Ozma does not use of an event: %r" % (name, found and found.group(0)))

    def test_the_check_can_fail(self):
        self.assertIsNotNone(NOT_SAID.search("a Candidate signal"))
        self.assertIsNotNone(NOT_SAID.search("first detection"))
        self.assertIsNone(NOT_SAID.search("a kept event is not yet explained"))


if __name__ == "__main__":
    unittest.main()
