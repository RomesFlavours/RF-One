from pathlib import Path
from flask import Flask
from performance_control import register_performance

app = Path("app.py")
home = Path("templates/home.html")
anchor = "from control_center_routes import register_control_center_routes"
block = "{% block content %}"
assert app.read_text().count(anchor) == home.read_text().count(block) == 1
assert "register_performance(" not in app.read_text()
app.write_text(app.read_text().replace(anchor, """from performance_control import register_performance
register_performance(app, require_login)
""" + anchor))
home.write_text(home.read_text().replace(block, block + """
<nav style="margin:1rem 0"><a style="color:#16554a;font-weight:600" href="{{ url_for('performance_home') }}">Performance Control →</a></nav>
"""))
test = Flask(__name__)
test.add_url_rule("/", "home", lambda: "")
register_performance(test, lambda f: f)
test.testing = True
for name in ["home.html", "performance_control.html"]:
    test.jinja_env.parse(Path("templates", name).read_text())
from jinja2 import ChoiceLoader, DictLoader
test.jinja_loader = ChoiceLoader([DictLoader({"base.html": "{% block content %}{% endblock %}"}), test.jinja_loader])
client = test.test_client()
for query, status, expected in [
    ("", 200, "Both locations ·"),
    ("?site=md", 200, "Mount Dora ·"),
    ("?site=wp&start=2026-12-01&end=2026-12-10", 200, "Winter Park · Dec 01, 2026 – Dec 10, 2026"),
    ("?site=x", 400, "valid location"),
    ("?start=invalid", 400, "valid dates"),
    ("?start=2026-12-10&end=2026-12-01", 400, "before the end")]:
    response = client.get("/performance" + query)
    assert response.status_code == status and expected in response.text, response.status_code
print("Performance Home: 6 checks passed")
