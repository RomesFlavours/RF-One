# Run: python test_help_videos.py "<AWSSelection>/Selection" <output folder>  (throwaway SQLite, fake people, nothing sent)
"""Hiring videos page: one page with all six videos, sign-in required, files streamed locally or by a signed S3 link."""
import os, sys, tempfile
SEL = sys.argv[1]; OUT = sys.argv[2]
TMP = tempfile.mkdtemp(prefix='helpvid_')
os.environ.update(RFONE_DATABASE_URL='sqlite:///' + (TMP + '/t.db').replace(os.sep, '/'), RFONE_SELECTION_UPLOAD_DIR=TMP + '/up',
                  RFONE_SELECTION_REQUIRE_RFONE_LOGIN='1', RFONE_WEB_BASE_URL='https://rfone.example.test',
                  RFONE_FLASK_SECRET_KEY='help-videos-check')
for k in ('RFONE_SELECTION_DOCUMENT_BUCKET', 'RFONE_PUBLIC_BASE_URL', 'RFONE_SELECTION_AI', 'RFONE_SELECTION_AI_CV',
          'RFONE_SMS_ORIGINATION_IDENTITY', 'RFONE_SELECTION_CV_RECEIPT_CENTRAL'):
    os.environ.pop(k, None)
os.chdir(SEL); sys.path[:0] = [SEL, os.path.join(os.path.dirname(SEL), 'RF-One Data Store')]
import app
from rfone_data_store import models as m, rfone_account_service as accounts, rfone_web_session as shared
from workspace import routes, help_videos
m.Base.metadata.create_all(app._engine)
with app.SessionFactory() as db:
    owner = accounts.create_account(db, username='hirer', display_name='Hirer Example', password='synthetic-password-1', is_admin=True)
    accounts.set_domain_access(db, account_id=owner.id, domain_code=routes.SELECTION_DOMAIN, enabled=True, role_code='OWNER')
    db.commit(); oid, over = owner.id, owner.session_version
fails = 0


def check(cond, msg):
    global fails
    print(('PASS ' if cond else 'FAIL ') + msg)
    fails += 0 if cond else 1


anon = app.app.test_client()
r = anon.get('/selection/videos')
check(r.status_code in (302, 303) and 'videos' not in (r.headers.get('Location') or '').split('?')[0], 'signed-out visitor is sent to sign in, not shown the page')
check(anon.get('/selection/videos/1.mp4').status_code in (302, 303), 'signed-out visitor cannot open a video file')

staff = app.app.test_client()
with staff.session_transaction() as s:
    s[shared.SESSION_ACCOUNT_KEY] = oid
    s[shared.SESSION_VERSION_KEY] = over
    s[shared.SESSION_CSRF_KEY] = 'csrf-x'
page = staff.get('/selection/videos')
html = page.get_data(as_text=True)
check(page.status_code == 200, 'videos page opens for a signed-in user')
check(html.count('<video') == 6, 'all six videos are on the one page')
for n, title, _f, _t in help_videos.VIDEOS:
    check(f'{n}. {title}' in html and f'/selection/videos/{n}.mp4' in html, f'video {n} "{title}" is listed with its player')
check('Giovanna' not in html and 'Pino' not in html, 'no staff names on the page')
check('/selection/videos"' in staff.get('/selection/how-it-works').get_data(as_text=True), 'How it works links to the videos page')

folder = os.path.join(TMP, 'up', 'help-videos'); os.makedirs(folder, exist_ok=True)
with open(os.path.join(folder, '1-the-big-picture.mp4'), 'wb') as fh:
    fh.write(b'\x00' * 5000)
r = staff.get('/selection/videos/1.mp4')
check(r.status_code == 200 and r.mimetype == 'video/mp4' and len(r.data) == 5000, 'local: video file is served as video/mp4')
r = staff.get('/selection/videos/1.mp4', headers={'Range': 'bytes=0-99'})
check(r.status_code == 206 and len(r.data) == 100, 'local: phones can seek (byte ranges work)')
check(staff.get('/selection/videos/2.mp4').status_code == 404, 'local: a missing file is a clean 404')
check(staff.get('/selection/videos/9.mp4').status_code == 404, 'unknown video number is a 404')
check(staff.get('/selection/videos/..%2Fsecret.mp4').status_code == 404, 'no way to reach other files')


class FakeS3:
    kind = 'S3'; bucket = 'docs-bucket'

    class client:
        calls = []

        @staticmethod
        def generate_presigned_url(op, Params, ExpiresIn):
            FakeS3.client.calls.append((op, Params, ExpiresIn))
            return 'https://docs-bucket.s3.amazonaws.com/signed?k=' + Params['Key']


saved = routes._cfg.documents
routes._cfg.documents = FakeS3()
try:
    r = staff.get('/selection/videos/5.mp4')
    op, params, secs = FakeS3.client.calls[-1]
    check(r.status_code == 302 and r.headers['Location'].startswith('https://docs-bucket.s3.amazonaws.com/signed'), 'AWS: video opens through a signed link')
    check(op == 'get_object' and params == {'Bucket': 'docs-bucket', 'Key': 'selection/help-videos/5-hired-or-not-hired.mp4'} and secs <= 3600,
          'AWS: link is read-only, for the help-videos folder only, and expires within an hour')
finally:
    routes._cfg.documents = saved

print('FAILS', fails)
sys.exit(1 if fails else 0)
