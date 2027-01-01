"""The New course form has buttons named "action", so `form.action` returns those
buttons instead of the save address. The script must read the attribute."""
from pathlib import Path
import re
import unittest

HERE = Path(__file__).resolve().parent


class CourseFormAddressTest(unittest.TestCase):
    def test_course_save_reads_the_address_from_the_attribute(self):
        page = (HERE / "templates/training_workspace/content.html").read_text(encoding="utf-8")
        script = (HERE / "static/js/training-courses.js").read_text(encoding="utf-8")
        self.assertIn('name="action" value="publish"', page)
        self.assertIn("url_for('tw_save_course')", page)
        self.assertIn("fetch(form.getAttribute('action')", script)
        self.assertIsNone(re.search(r"fetch\(\s*form\.action\b", script))


if __name__ == "__main__":
    unittest.main()
