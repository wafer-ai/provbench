"""The repository tells a coding agent or an answer engine how to read it: AGENTS.md and CITATION.cff.

Both repeat things the README and the protocol say. These tests keep them in step, so that neither can go on saying
something the README has stopped saying, or leave out who runs the benchmark."""
import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
OPERATOR = "Run by Wafer, which operates some of the endpoints measured."
NONE_YET = "No result has been published yet."


class AgentsFileTest(unittest.TestCase):
    def setUp(self):
        self.readme = (ROOT / "README.md").read_text()
        self.agents = (ROOT / "AGENTS.md").read_text()

    def test_it_says_who_runs_the_benchmark_in_the_readme_s_own_words(self):
        self.assertIn(OPERATOR, self.readme)
        self.assertIn(OPERATOR, self.agents)

    def test_it_says_there_is_no_result_for_exactly_as_long_as_the_readme_does(self):
        self.assertEqual(NONE_YET in self.agents, NONE_YET in self.readme)

    def test_it_says_a_trial_is_never_a_result_and_where_the_trials_are(self):
        self.assertIn("A trial is never part of a result", self.agents)
        self.assertIn("`data/pilot/`", self.agents)

    def test_every_command_it_gives_is_one_the_readme_or_the_protocol_gives(self):
        known = self.readme + (ROOT / "PROTOCOL.md").read_text()
        commands = re.findall(r"^    (python3 -m \S+(?: \S+)*)$", self.agents, re.M)
        self.assertTrue(commands)
        for command in commands:
            self.assertIn(" ".join(command.split()[:3]), known, command)

    def test_it_names_the_files_a_change_must_not_touch_casually(self):
        from provbench import run
        for name in run.MEASURING + run.ANALYSIS:
            self.assertIn("`%s`" % name, self.agents)

    def test_it_has_no_provider_s_name_but_the_operator_s_and_the_router_s(self):
        for name in ("Fireworks", "Together", "DeepInfra", "Groq", "Cerebras", "Baseten", "Novita", "Parasail"):
            self.assertNotIn(name, self.agents)

    def test_the_readme_lists_both_files(self):
        section = self.readme.split("## What is here", 1)[1].split("\n## ", 1)[0]
        self.assertIn("`AGENTS.md`", section)
        self.assertIn("`CITATION.cff`", section)


class CitationFileTest(unittest.TestCase):
    def setUp(self):
        self.text = (ROOT / "CITATION.cff").read_text()
        self.fields = dict(re.findall(r"^([a-z-]+): (.+)$", self.text, re.M))

    def test_it_is_a_citation_file_for_this_repository(self):
        self.assertEqual(self.fields["cff-version"], "1.2.0")
        self.assertEqual(self.fields["title"], "provbench")
        self.assertEqual(self.fields["type"], "software")
        self.assertEqual(self.fields["repository-code"], '"https://github.com/wafer-ai/provbench"')
        self.assertEqual(self.fields["license"], "MIT")
        self.assertIn('  - name: "Wafer, Inc."', self.text)

    def test_it_claims_no_release_and_no_result_while_the_readme_claims_none(self):
        readme = (ROOT / "README.md").read_text()
        if NONE_YET in readme:
            self.assertNotIn("date-released", self.fields)
            self.assertNotIn("version", self.fields)
            self.assertNotIn("doi", self.fields)
            self.assertIn(NONE_YET, self.text)

    def test_it_says_who_runs_it_and_which_licence_covers_the_data(self):
        self.assertIn(OPERATOR, self.text)
        self.assertIn("CC BY 4.0", self.text)


if __name__ == "__main__":
    unittest.main()
