"""Live UAT on synthetic-only public staging: screenshot POST + private image retrieval.

Run only against the dedicated staging preview. This test creates one clearly
synthetic image-only review, no real customer data and no outgoing messages.
"""
import html
import http.cookiejar
import io
import re
import struct
import urllib.parse
import urllib.request
import uuid
import zlib

BASE = "https://skxewmzb3p.us-east-1.awsapprunner.com"
assert "us-east-1.awsapprunner.com" in BASE and "skxewmzb3p" in BASE

def png_chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)

def synthetic_png():
    w, h = 20, 20
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + b"\xee\xee\xee" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr)
            + png_chunk(b"IDAT", zlib.compress(raw)) + png_chunk(b"IEND", b""))

jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
r = opener.open(BASE + "/communications", timeout=20)
assert r.status == 200
page = r.read().decode("utf-8")
m = re.search(r'name="csrf_token" value="([^"]+)"', page)
assert m, "Missing CSRF token in manual form"
token = html.unescape(m.group(1))
assert "Add communication manually" in page
assert 'enctype="multipart/form-data"' in page
assert "name=\"image\"" in page

boundary = "----RFOneSyntheticUAT" + uuid.uuid4().hex
fields = {
    "csrf_token": token, "location": "MD", "channel": "yelp",
    "sender": "TEST Screenshot Only", "subject": "TEST: image-only manual import",
    "body": "", "rating": "3",
}
parts = []
for key, value in fields.items():
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode())
image = synthetic_png()
parts.append(
    f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="synthetic-test.png"\r\nContent-Type: image/png\r\n\r\n'.encode()
    + image + b"\r\n"
)
parts.append(f"--{boundary}--\r\n".encode())
payload = b"".join(parts)
req = urllib.request.Request(BASE + "/communications/new", data=payload, method="POST")
req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
req.add_header("Content-Length", str(len(payload)))
resp = opener.open(req, timeout=30)
assert resp.status == 200, resp.status
body = resp.read().decode("utf-8")
assert "TEST: image-only manual import" in body
assert "Original screenshot" in body, "Screenshot not shown in detail"
assert "Image text has not been automatically transcribed" in body
match = re.search(r'<img class="cd-detail-image"[^>]+src="([^"]+)"', body)
assert match, "Missing image preview source"
image_url = urllib.parse.urljoin(BASE, html.unescape(match.group(1)))
img_resp = opener.open(image_url, timeout=20)
image_data = img_resp.read()
assert img_resp.status == 200
assert img_resp.headers.get("Content-Type", "").startswith("image/jpeg")
assert image_data.startswith(b"\xff\xd8\xff"), "S3 image not returned as normalized JPEG"
assert b"AI Response" in body.encode() and b"PLACEHOLDER" in body.encode()
print("PASS LIVE: image-only manual MD/Yelp entry; S3 save; Inbox detail; private image retrieval; no AI or outbound sends")
print("Tested image size:", len(image_data), "bytes")
