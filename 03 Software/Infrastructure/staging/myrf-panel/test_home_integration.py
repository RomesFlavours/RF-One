"""Unit contract: integrate My Schedule without replacing released-module navigation."""
import unittest
from jinja2 import Environment
from home_integration import integrate, LEGACY_TOP_LINK, MARKER


HOME_FIXTURE = """{% block content %}
""" + LEGACY_TOP_LINK + """
<header class="myrf-heading">
  <div class="myrf-identity">MyRF Owner</div>
  <div class="myrf-heading-actions">Access rights and profile</div>
</header>
{% if dashboard.release_only %}
<p>Role-dependent project dashboard</p>
{% else %}
<p>Role-dependent management dashboard</p>
{% endif %}
<h2 class="myrf-menu-title">RF-One modules</h2>
{% for domain in domains_view %}
<a href="{{ domain.href }}">{{ domain.display_name }}</a>
{% endfor %}
{% endblock %}
"""


class HomeIntegrationTests(unittest.TestCase):
    def test_keeps_role_dashboard_and_existing_modules(self):
        result = integrate(HOME_FIXTURE)
        self.assertIn(MARKER, result)
        self.assertEqual(result.count("myrf_schedule_home"), 3)
        self.assertNotIn("Personal execution calendar", result)
        self.assertIn('id="rfone-modules"', result)
        self.assertIn('<p>Role-dependent project dashboard</p>', result)
        self.assertIn('<p>Role-dependent management dashboard</p>', result)
        self.assertIn("{% for domain in domains_view %}", result)
        self.assertIn('{{ domain.href }}', result)
        self.assertIn('{% if myrf_schedule_count %}', result)
        Environment().parse(result)

    def test_reentrant_and_fail_closed(self):
        result = integrate(HOME_FIXTURE)
        self.assertEqual(integrate(result), result)
        with self.assertRaises(RuntimeError):
            integrate(HOME_FIXTURE.replace("RF-One modules", "Different heading"))


if __name__ == "__main__":
    unittest.main()
