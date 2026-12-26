"""The repository says what anyone may do with it: the code under MIT, the measurement data under CC BY 4.0."""
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


class LicenceTest(unittest.TestCase):
    def test_the_code_is_mit_and_the_data_is_cc_by(self):
        code = (ROOT / "LICENSE").read_text()
        self.assertTrue(code.startswith("MIT License\n\nCopyright (c) 2026 Wafer, Inc.\n"))
        self.assertIn("Permission is hereby granted, free of charge, to any person obtaining a copy", code)
        self.assertIn('THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND', code)
        data = (ROOT / "LICENSE-DATA").read_text()
        self.assertTrue(data.startswith("Attribution 4.0 International\n"))
        self.assertIn("Creative Commons Attribution 4.0 International Public License", data)
        self.assertIn("Section 3 -- License Conditions.", data)

    def test_the_readme_says_which_licence_covers_what(self):
        readme = (ROOT / "README.md").read_text()
        section = readme.split("## Licence and sources", 1)[1]
        for needed in ("MIT", "`LICENSE`", "CC BY 4.0", "`LICENSE-DATA`", "`data/`", "OpenRouter"):
            self.assertIn(needed, section)
        self.assertNotIn("No licence has been chosen", readme)
        self.assertNotIn("none is granted", readme)


if __name__ == "__main__":
    unittest.main()
