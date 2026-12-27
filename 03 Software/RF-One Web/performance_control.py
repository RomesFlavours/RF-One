from datetime import date, datetime
from zoneinfo import ZoneInfo
from flask import request, render_template

SITES = {"all": "Both locations", "wp": "Winter Park", "md": "Mount Dora"}


def register_performance(app, require_login):
    @app.get("/performance", strict_slashes=False)
    @require_login
    def performance_home():
        today = datetime.now(ZoneInfo("America/New_York")).date()
        site = request.args.get("site", "all")
        error = None
        if site not in SITES:
            site = "all"
            error = "Choose a valid location."
        try:
            start = date.fromisoformat(request.args.get("start", today.replace(day=1).isoformat()))
            end = date.fromisoformat(request.args.get("end", today.isoformat()))
            if start > end:
                error = "The start date must be on or before the end date."
        except ValueError:
            start, end = today.replace(day=1), today
            error = "Enter two valid dates."
        return render_template("performance_control.html", sites=SITES, site=site,
                               start=start, end=end, error=error), 400 if error else 200
