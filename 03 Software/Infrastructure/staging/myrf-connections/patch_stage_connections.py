"""Conservative RF1W overlay: separate connected-to-MyRF modules from navigation.

Never modifies Registry, Organization, Training, Projects or business models.
Keeps the previous MyRF Home dashboard, Operational Inbox, Performance panel,
Control Center and all existing release/module links intact.
"""
from pathlib import Path
from jinja2 import Environment
import ast

ROOT=Path("/app/RF-One Web")
PANEL=ROOT/"myrf_schedule_panel.py"
HOME=ROOT/"templates/home.html"
MARKER="<!-- MYRF_VERIFIED_CONNECTED_SOURCES_20261227 -->"

CARDS = '''<!-- MYRF_VERIFIED_CONNECTED_SOURCES_20261227 -->
{% if myrf_connected_modules %}
<section class="myrf-panel" aria-label="Moduli collegati a MyRF">
  <div class="myrf-section">
    <h2>Moduli collegati a MyRF</h2>
    <p class="myrf-muted">Qui compaiono solo i moduli che alimentano davvero MyRF con attività, corsi o segnalazioni autorizzate. Il numero 0 indica che non hai elementi aperti; non che il collegamento sia assente.</p>
    <nav class="myrf-action-grid" aria-label="Moduli con flusso dati MyRF">
      {% for module in myrf_connected_modules %}
      <a class="myrf-action" {{ nav_attr(module.url) }}>
        <strong>{{ module.name }}</strong>
        <span>{{ module.description }}</span>
        <small>{{ module.task_count }} · {{ module.type }}</small>
      </a>
      {% endfor %}
    </nav>
  </div>
</section>
{% endif %}
'''

def update_panel(source):
    if "myrf_connected_modules" in source:
        return source
    start='    @app.context_processor\n    def myrf_schedule_home_preview():'
    stop='    @app.get("/myrf/schedule")'
    if source.count(start)!=1 or source.count(stop)!=1:
        raise RuntimeError("MyRF schedule integration layout changed")
    a=source.index(start)
    b=source.index(stop,a+len(start))
    part=source[a:b]
    old='''            items = attach_schedule(db, account, canonical_items(db, account))
            return {"myrf_schedule_items": items[:4],
                    "myrf_schedule_count": len(items),
                    **summarize_work(items)}'''
    new='''            from myrf_connected_sources import modules_for_user
            items = attach_schedule(db, account, canonical_items(db, account))
            return {"myrf_schedule_items": items[:4],
                    "myrf_schedule_count": len(items),
                    "myrf_connected_modules": modules_for_user(db, account, app, items),
                    **summarize_work(items)}'''
    if part.count(old)!=1:
        raise RuntimeError("MyRF live source projection changed")
    result=source[:a]+part.replace(old,new,1)+source[b:]
    ast.parse(result,filename=str(PANEL))
    return result

def update_home(source):
    if MARKER in source:
        return source
    # The verified list appears in MyRF's personal dashboard, not among
    # the general RF-One navigation links. Existing cards are never deleted.
    anchor='<h2 class="myrf-menu-title" id="rfone-modules">RF-One modules</h2>'
    if source.count(anchor)!=1:
        raise RuntimeError("RF-One released module navigation changed")
    result=source.replace(anchor,
        CARDS+"\n"+anchor+
        '\n<p class="myrf-muted">Le applicazioni qui sotto sono collegamenti RF-One autorizzati; non tutte alimentano ancora l’agenda MyRF.</p>',1)
    if source.count('{% for domain in domains_view %}')!=1:
        raise RuntimeError("Domain release/navigation loop is missing")
    Environment().parse(result)
    return result

def main():
    if not PANEL.is_file() or not HOME.is_file():
        raise RuntimeError("Unsupported RF1W source image")
    oldp=PANEL.read_text(encoding="utf8")
    oldh=HOME.read_text(encoding="utf8")
    p=update_panel(oldp)
    h=update_home(oldh)
    PANEL.write_text(p,encoding="utf8")
    HOME.write_text(h,encoding="utf8")
    print("MYRF_CONNECTED_MODULES_STAGE_PATCH_PASS: original module links and sources preserved")

if __name__=="__main__":
    main()
